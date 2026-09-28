"""CrewAI LLM 适配器：把本项目的 ModelProvider 包装成 CrewAI 的 BaseLLM。

规格依据：第 9.7 节第 6 条（硬性约束）：

> **Crew 的 LLM 必须显式注入。** 每个 Agent 的 `llm` 由本项目按 agent_id 与
> 能力槽位解析后传入，不允许 CrewAI 读环境变量自行选模型。

## 为什么必须包一层

CrewAI 默认会读 `OPENAI_API_KEY` 之类的环境变量自己构造 LLM。这与本项目冲突：

1. 模型选择必须走能力槽位四级解析（规格 3.2），不能由环境变量决定。
2. API Key 受数据不出本机的约束（规格 19.4），必须经本项目的
   SecretStore 与 Provider 层。
3. 每次调用的 token 用量要能记进 `agent_runs`（规格 3.6）。

因此每个 Crew Agent 的 `llm` 都必须是本类的实例。
`workflows/crews/factory.py`（Phase 8）会强制这一点，并有测试断言。

## 同步与异步的桥接

CrewAI 的 `BaseLLM.call()` 是同步方法（vendor 源码
`crewai/llms/base_llm.py:315` 标了 `@abstractmethod`），
而本项目的 Provider 是异步的。这里用 `_run_sync()` 桥接。

Crew 内部本来就是顺序执行（规格 9.7 第 4 条只允许 `Process.sequential`），
所以阻塞等待不损失并发度。
"""

from __future__ import annotations

import logging
import hashlib
import json
import time
import threading
from typing import Any
from pydantic import BaseModel, Field
from agents.envelope import AgentEnvelope, AgentRunStatus
from agents.prompt_loader import current_prompt_version, load_prompt

from crewai.llms.base_llm import BaseLLM

from providers.base import (
    CompletionRequest,
    ModelProvider,
    ProviderError,
)
# 超时默认值只有一个来源，避免两处各写一个数字后悄悄分叉。
from providers.litellm_provider import DEFAULT_TIMEOUT_SECONDS
from schemas.model_config import ModelResolution
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

logger = logging.getLogger("novel_os.providers.crew_llm")


class CrewTextOutput(BaseModel):
    """原始成员输出，只有节点确认任务结果有效后才作为成功记录。"""
    text: str


#: 已有事件循环时复用的惰性单线程执行器。W19 与大纲导演收敛到
#: `utils.async_bridge` 的同一实现；实例仍留在 Provider 模块，线程转储里
#: 可直接区分 Crew 调用与大纲导演调用，测试也能独立重置各自的状态。
_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()
BRIDGE_THREAD_NAME_PREFIX = "crew-llm-bridge"


def _run_sync(coro: Any) -> Any:
    """在同步上下文里跑协程，保持既有返回值与异常透传语义不变。

    CrewAI 的 `BaseLLM.call()` 是同步方法，而 Provider 接口是异步的。共享
    实现在 `utils.async_bridge`，避免继续保留「事件循环中每次调用新建一个
    ThreadPoolExecutor」的旧实现。无事件循环仍直接 `asyncio.run()`；已有
    事件循环时仍在独立的单线程里跑新循环并等待结果。
    """
    return run_coroutine_sync(coro, _bridge_executor)


def _bridge_executor() -> Any:
    """取 Provider 模块持有的单线程桥执行器（惰性、线程安全）。"""
    return ensure_single_thread_executor(
        lambda: _BRIDGE_EXECUTOR,
        _set_bridge_executor,
        _BRIDGE_LOCK,
        thread_name_prefix=BRIDGE_THREAD_NAME_PREFIX,
    )


def _set_bridge_executor(executor: Any) -> None:
    global _BRIDGE_EXECUTOR
    _BRIDGE_EXECUTOR = executor


class NovelOSCrewLLM(BaseLLM):
    """把本项目的 ModelProvider 暴露成 CrewAI 可用的 LLM。

    继承 CrewAI 的 `BaseLLM`（Pydantic BaseModel + ABC），
    唯一必须实现的抽象方法是 `call()`。
    """

    # BaseLLM 要求的字段。model 必填——它的 mode="before" 校验器在
    # Pydantic 填默认值之前就检查 model 是否存在，所以 __init__ 里要显式补。
    model: str
    llm_type: str = "novel_os"

    # 本项目自己的字段。用 Pydantic 字段而非普通属性，
    # 因为 BaseLLM 是 BaseModel，非声明字段的赋值会走 __setattr__ 的兜底分支。
    provider_ref: Any = None
    resolution_ref: Any = None
    max_output_tokens_value: int = 4096

    #: 累计用量，供节点在 Crew 跑完后写 agent_runs（规格 3.6）。
    call_count: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cached_tokens: int = 0
    total_cost: float = 0.0
    attempt_count: int = 0
    job_id_value: str | None = None
    node_name_value: str | None = None
    prompt_version_value: str = 'crew_builtin'
    prompt_text_value: str = ''
    audit_callback: Any = None
    audit_frames: list[Any] = Field(default_factory=list)
    task_output: Any = None

    def __init__(
        self,
        *,
        provider: ModelProvider,
        resolution: ModelResolution,
        max_output_tokens: int | None = None,
        job_id: str | None = None,
        audit_callback: Any = None,
        **kwargs: Any,
    ) -> None:
        """
        Args:
            provider: 已构造好的 Provider 实例（内含解密后的 Key）。
            resolution: 四级解析的结果。带着它便于日志追溯
                「这个 Agent 用了哪个模型、是哪一级定的」。
            max_output_tokens: 单次输出上限。默认取模型配置里的值。
        """
        resolved = resolution.resolved_model
        limit = max_output_tokens or resolved.max_output_tokens or 4096

        super().__init__(
            model=resolved.model_name,
            temperature=kwargs.pop("temperature", None),
            provider_ref=provider,
            resolution_ref=resolution,
            max_output_tokens_value=limit,
            job_id_value=job_id,
            audit_callback=audit_callback,
            **kwargs,
        )

    def configure_prompt(self, context: dict[str, Any], usage: str, node_name: str) -> str:
        self.node_name_value = node_name
        self.prompt_version_value = current_prompt_version(self.agent_id, usage)
        self.prompt_text_value = load_prompt(self.agent_id, context, self.prompt_version_value)
        return self.prompt_text_value

    def accept_task_output(self, output: BaseModel) -> None:
        """任务层校验后标记本成员的结果，其他成员失败不能改变这条事实。"""
        self.task_output = output

    def flush_audit(self, *, accepted: bool, error: str | None = None) -> None:
        """解析完成后再给成功状态；模型失败始终保留原始失败归因。"""
        frames, self.audit_frames = self.audit_frames, []
        for frame in frames:
            if self.task_output is not None and frame.status is AgentRunStatus.OK:
                frame = frame.model_copy(update={'output': self.task_output})
            elif not accepted and frame.status is AgentRunStatus.OK:
                frame = frame.model_copy(update={'status': AgentRunStatus.SCHEMA_ERROR, 'output': None,
                    'error_type': 'crew_output_invalid', 'error_detail': error or '协作节点未形成可验证的完整结果。'})
            if self.audit_callback is not None:
                self.audit_callback(frame)

    # ---------- 便捷访问 ----------
    #
    # 注意不能定义名为 `provider` 的属性：BaseLLM 自己有一个
    # `provider: str = Field(default="openai")` 字段（vendor 源码
    # base_llm.py:183），它的 mode="before" 校验器还会用 `_extract_provider()`
    # 往里填值。同名 @property 会被该字段遮蔽，取到的是字符串而不是
    # Provider 实例——实测报 `'str' object has no attribute 'complete'`。

    @property
    def model_provider(self) -> ModelProvider:
        """本项目的 Provider 实例。"""
        return self.provider_ref

    @property
    def resolution(self) -> ModelResolution:
        return self.resolution_ref

    @property
    def agent_id(self) -> str:
        return self.resolution_ref.agent_id

    # ---------- BaseLLM 接口 ----------

    def call(
        self,
        messages: str | list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        callbacks: list[Any] | None = None,
        available_functions: dict[str, Any] | None = None,
        from_task: Any | None = None,
        from_agent: Any | None = None,
        response_model: type | None = None,
    ) -> str:
        """执行一次模型调用。

        `tools` 与 `available_functions` 一律忽略：规格 9.7 第 3 条禁止
        Crew 的 Agent 用 Tools 自行查库，上下文只能来自 ContextPacket。
        """
        if tools:
            logger.warning(
                "Agent %s 的 Crew 调用传入了 %s 个 tool，已忽略。"
                "规格 9.7 第 3 条禁止 Agent 自行查库，上下文只能来自 ContextPacket。",
                self.agent_id, len(tools),
            )

        system_prompt, chat_messages = self._split_messages(messages)

        request = CompletionRequest(
            model_name=self.model,
            system_prompt=system_prompt,
            messages=chat_messages,
            max_output_tokens=self.max_output_tokens_value,
            temperature=self.temperature,
        )
        started = time.monotonic()
        model = self.resolution.resolved_model
        audit_base = dict(job_id=self.job_id_value, node_name=self.node_name_value,
            agent_id=self.agent_id, capability_slot=self.resolution.capability_slot.value,
            prompt_version=self.prompt_version_value, model_id=f'{model.provider_type.value}/{model.model_name}',
            model_config_id=model.model_config_id,
            input_packet_hash=hashlib.sha256(json.dumps([system_prompt, chat_messages], ensure_ascii=False, sort_keys=True).encode()).hexdigest())
        if self.resolution.max_cost is not None and self.total_cost > self.resolution.max_cost:
            detail = (
                f'已累计花费 {self.total_cost:.4f}，超过该 Agent 的单次成本上限 '
                f'{self.resolution.max_cost}，已停止后续调用。可调整上限后重跑。'
            )
            self.audit_frames.append(AgentEnvelope(**audit_base, status=AgentRunStatus.BLOCKED,
                error_type='cost_limit_exceeded', error_detail=detail))
            raise RuntimeError(detail)
        if self.attempt_count >= self.resolution.max_attempts:
            # 保留最后一次真实失败的归因，不能用“次数耗尽”遮掉模型错误。
            raise RuntimeError(f'该 Agent 已达到 {self.resolution.max_attempts} 次调用上限，请检查创作日志后重试。')
        self.attempt_count += 1
        try:
            response = _run_sync(self.model_provider.complete(request))
        except ProviderError as exc:
            # 不吞异常：让 LangGraph 节点按规格 17.5 与 23.1 决定重试或上报。
            logger.warning("Agent %s 的模型调用失败：%s", self.agent_id, exc)
            self.audit_frames.append(AgentEnvelope(**audit_base, status=AgentRunStatus.MODEL_ERROR, output=None,
                error_type=exc.error_type.value, error_detail=str(exc), latency_ms=int((time.monotonic()-started)*1000)))
            raise

        # 累计用量，供节点写 agent_runs（规格 3.6）。
        self.call_count += 1
        self.total_input_tokens += response.usage.input_tokens
        self.total_output_tokens += response.usage.output_tokens
        self.total_cached_tokens += response.usage.cached_tokens
        cost = 0.0 if model.price_input_per_1m is None or model.price_output_per_1m is None else (
            response.usage.input_tokens * model.price_input_per_1m
            + response.usage.output_tokens * model.price_output_per_1m
        ) / 1_000_000
        self.total_cost += cost
        self.audit_frames.append(AgentEnvelope(**audit_base, status=AgentRunStatus.OK, output=CrewTextOutput(text=response.text),
            tokens_in=response.usage.input_tokens, tokens_out=response.usage.output_tokens,
            cached_tokens=response.usage.cached_tokens, cost=cost, latency_ms=int((time.monotonic()-started)*1000)))

        return response.text

    @staticmethod
    def _split_messages(
        messages: str | list[dict[str, Any]],
    ) -> tuple[str | None, list[dict[str, str]]]:
        """把 CrewAI 的消息拆成 system 与对话两部分。

        CrewAI 可能传字符串，也可能传消息列表。system 要单独拿出来：
        Anthropic 的 system 是顶层字段（见 providers/anthropic.py）。
        """
        if isinstance(messages, str):
            return None, [{"role": "user", "content": messages}]

        system_parts: list[str] = []
        chat: list[dict[str, str]] = []

        for message in messages:
            role = message.get("role", "user")
            content = message.get("content", "")
            if not isinstance(content, str):
                # 多模态内容降级成字符串。本项目是纯文本小说场景，
                # 正常不会走到这里。
                content = str(content)

            if role == "system":
                system_parts.append(content)
            else:
                chat.append({"role": role, "content": content})

        if not chat:
            # 全是 system 消息时补一条空的 user，否则上游会拒绝。
            chat.append({"role": "user", "content": "请按上述要求输出。"})

        return ("\n\n".join(system_parts) if system_parts else None), chat

    # ---------- BaseLLM 的可选覆写 ----------

    def supports_function_calling(self) -> bool:
        """不支持工具调用。

        规格 9.7 第 3 条：不使用 CrewAI 的 Tools 让 Agent 自行查库。
        返回 False 让 CrewAI 不去尝试构造 tool 调用。
        """
        return False

    def supports_stop_words(self) -> bool:
        return False

    def get_context_window_size(self) -> int:
        """上下文窗口取自模型配置，不写死。"""
        return self.resolution_ref.resolved_model.context_window


def build_crew_llm(
    *,
    agent_id: str,
    resolver: Any,
    secret_store: Any,
    job_id: str | None = None,
    # 不在这里另写一个数字：Crew 成员的调用与普通 Agent 走同一个上游、
    # 同一档输出长度，超时理由完全相同（见 DEFAULT_TIMEOUT_SECONDS 的注释）。
    # 此处曾写死 120，导致 Planning Crew 的第一个成员反复超时——而
    # `litellm.Timeout` 看起来像网络问题，实际是本地掐断了正常的长文生成。
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    transport: Any = None,
    audit_callback: Any = None,
) -> NovelOSCrewLLM:
    """按 agent_id 解析模型并构造 Crew 用的 LLM。

    这是 Crew 节点获取 LLM 的**唯一**入口（规格 9.7 第 6 条）。
    强制走四级解析，因此不可能出现 CrewAI 自行选模型的情况。

    Args:
        resolver: `ModelResolver` 实例。
        secret_store: `SecretStore` 实例。
        transport: 测试注入 `httpx.MockTransport`。

    Raises:
        ModelResolutionError: 解析失败。调用方应把它转成面向用户的中文提示。
    """
    from providers.registry import build_provider

    resolution = resolver.resolve(agent_id, job_id=job_id)
    provider = build_provider(
        resolution.resolved_model,
        secret_store,
        timeout_seconds=timeout_seconds,
        transport=transport,
    )

    return NovelOSCrewLLM(provider=provider, resolution=resolution, job_id=job_id, audit_callback=audit_callback)
