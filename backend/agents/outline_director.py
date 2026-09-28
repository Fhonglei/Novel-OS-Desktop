"""大纲导演 Agent（规格 7.1、第 13 章、12.3 节）。

职责：维护三级大纲，滚动更新近纲。输入卷纲、已完成章节、叙事线状态，
输出 OutlinePatch（规格 7.1 表格第 2 行）。

输出 Schema：schemas.outline.OutlinePatch

## 这个 Agent 不做什么

**不查库、不写库。** 它只接收三样东西：已经组装好的 ContextPacket 序列化
文本、结构化任务（`OutlineDirectorTask`）、结构化停滞告警
（`NarrativeLineStallAlert` 列表）。三样都由服务层准备好传进来
（规格 7.5、9.7 第 3 条，架构守卫 test_architecture_guards.py 钉住这一点）。

**不决定确定性约束。** 「第一卷」「第 1 到 5 章」这类范围由服务层算好写进
任务里（规格 7.5：确定性任务用普通代码不做成 Agent）。Agent 只负责写内容，
范围对不上时由服务层拒绝，而不是相信 Agent 自己填对了。

**不写 Canon。** 输出的 `target_status` 只能是 candidate 或 plan，
由 `OutlineWriteStatus` 在契约层强制。Canon 只能由 State Manager 的正式
确认路径写入（规格最高原则 11、12）。
"""

from __future__ import annotations

import json
import threading
from typing import Any

from agents.base import AgentExecutionResult, AgentOutputFormatError, BaseAgent
from agents.envelope import AgentEnvelope
from agents.prompt_loader import load_prompt_metadata
from providers.base import (
    CompletionRequest,
    ModelProvider,
    ProviderError,
    ProviderErrorType,
)
from schemas.outline import (
    NarrativeLineStallAlert,
    OutlineDirectorTask,
    OutlinePatch,
)
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

#: 单次输出的 token 上限。大纲 Patch 是结构化文本，不是正文，
#: 几千 token 足够；给太大只会让失控的输出跑更久才被截断。
#: 不是模型名也不是 Provider 配置，因此可以留在代码里（规格最高原则 15）。
DEFAULT_MAX_OUTPUT_TOKENS = 4096

#: 温度取不到 meta.yaml 时的兜底值。正常路径一律读 meta.yaml，
#: 与数据库 agents.temperature 由 test_prompt_files.py 钉住一致。
FALLBACK_TEMPERATURE = 0.6


class OutlineDirectorAgent(BaseAgent[OutlinePatch]):
    """大纲导演 Agent（`outline_director`，`planning_reasoning` 槽位）。

    输入 context（由 run() 组装，全部是字符串）：
    - context_packet: 已组装好的 ContextPacket 序列化文本
    - outline_task: 结构化任务的 JSON
    - stall_alerts: 结构化停滞告警的 JSON（规格 12.3）
    - completed_chapters: 已完成章节号
    - existing_outlines: 现有大纲快照（含 revision，供填 expected_revision）
    - output_schema: OutlinePatch 的 JSON Schema

    输出：OutlinePatch（含 patch_id、project_id、items、reason 等）
    """

    def __init__(
        self,
        provider: ModelProvider,
        *,
        model_id: str,
        model_config_id: str | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
        max_cost: float | None = None,
        model_max_output_tokens: int | None = None,
        max_attempts: int = 3,
        prompt_version: str | None = None,
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    ) -> None:
        """初始化。

        Args:
            provider: 已构造好的 Provider 实例。由调用方注入——
                Agent 不认识 Provider 注册表，也不解析模型配置。
            model_id: 模型标识（格式 "provider/model_name"），仅用于信封溯源。
            prompt_version: prompt 版本。
            max_output_tokens: 单次输出上限。
        """
        super().__init__(
            agent_id="outline_director",
            capability_slot="planning_reasoning",
            output_schema=OutlinePatch,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
            max_cost=max_cost,
            model_max_output_tokens=model_max_output_tokens,
            max_attempts=max_attempts,
            prompt_version=prompt_version,
        )
        self._provider = provider
        self._max_output_tokens = max_output_tokens

    # ------------------------------------------------------------------
    # 对外入口
    # ------------------------------------------------------------------

    def run(
        self,
        task: OutlineDirectorTask,
        *,
        context_packet: str = "",
        stall_alerts: list[NarrativeLineStallAlert] | None = None,
        job_id: str | None = None,
        node_name: str | None = None,
    ) -> AgentEnvelope[OutlinePatch]:
        """运行大纲导演。

        Args:
            task: 结构化任务。范围、卷号、目标层级都已由服务层定好。
            context_packet: 已组装好的 ContextPacket 序列化文本。
                Agent 不自己组装，也无从组装——它拿不到数据库。
            stall_alerts: 结构化停滞告警（规格 12.3）。
            job_id: 任务 ID（可选）。
            node_name: 节点名称（可选）。

        Returns:
            AgentEnvelope[OutlinePatch]。失败时 status 为 schema_error
            或 model_error，output 为 None，error_detail 是中文说明。
        """
        alerts = list(stall_alerts or [])

        context = {
            "context_packet": context_packet or "（本次没有可注入的已确认上下文。）",
            "outline_task": self._render_task(task),
            "stall_alerts": self._render_stall_alerts(alerts),
            "completed_chapters": self._render_completed_chapters(task),
            "existing_outlines": self._render_existing_outlines(task),
            "output_schema": json.dumps(
                OutlinePatch.model_json_schema(), ensure_ascii=False, indent=2
            ),
        }

        return super().run(context, job_id=job_id, node_name=node_name)

    # ------------------------------------------------------------------
    # 输入渲染
    #
    # 全部渲染成人类可读的文本或紧凑 JSON。不做成「让模型自己去查」的
    # 引用式输入：Agent 没有取数能力，引用等于空指针。
    # ------------------------------------------------------------------

    @staticmethod
    def _render_task(task: OutlineDirectorTask) -> str:
        return json.dumps(task.model_dump(mode="json"), ensure_ascii=False, indent=2)

    @staticmethod
    def _render_stall_alerts(alerts: list[NarrativeLineStallAlert]) -> str:
        """停滞告警（规格 12.3）。

        没有告警时明确写出来，而不是留空字符串：空白会让模型以为这一段
        没供上，进而自己猜测有哪些线停滞了。
        """
        if not alerts:
            return "（当前没有停滞的进行中叙事线。）"
        return json.dumps(
            [alert.model_dump(mode="json") for alert in alerts],
            ensure_ascii=False,
            indent=2,
        )

    @staticmethod
    def _render_completed_chapters(task: OutlineDirectorTask) -> str:
        if not task.completed_chapters:
            return "（还没有已完成章节，这是全书起点。）"
        numbers = "、".join(f"第 {n} 章" for n in task.completed_chapters)
        return f"已完成 {len(task.completed_chapters)} 章：{numbers}"

    @staticmethod
    def _render_existing_outlines(task: OutlineDirectorTask) -> str:
        if not task.existing_outlines:
            return "（项目里还没有已确认的大纲。）"
        return json.dumps(
            [snapshot.model_dump(mode="json") for snapshot in task.existing_outlines],
            ensure_ascii=False,
            indent=2,
        )

    # ------------------------------------------------------------------
    # 模型调用
    # ------------------------------------------------------------------

    def _execute(self, prompt: str, retry_count: int) -> AgentExecutionResult[OutlinePatch]:
        """调用注入的 Provider，把响应解析成 OutlinePatch。

        三类失败都交给 BaseAgent 归一化处理（见 agents/base.py 的说明）：

        - Provider 抛 ProviderError（超时 / 限流 / 404）→ model_error
        - 响应为空 → 归一化成 ProviderError(EMPTY_RESPONSE) → model_error
        - 响应不是合法 JSON → AgentOutputFormatError → schema_error
        - JSON 合法但不合契约 → Pydantic ValidationError → schema_error

        Raises:
            ProviderError: 调不通模型，或模型返回空内容。
            AgentOutputFormatError: 响应不是可解析的 JSON 对象。
            ValidationError: JSON 不符合 OutlinePatch 契约。
        """
        request = CompletionRequest(
            model_name=self.model_id.split("/", 1)[-1],
            system_prompt=None,
            messages=[{"role": "user", "content": prompt}],
            max_output_tokens=self._output_tokens(self._max_output_tokens),
            temperature=self._temperature(),
            response_schema=OutlinePatch.model_json_schema(),
        )

        response = _run_sync(self._provider.complete(request))
        # 成本闸门要算上失败的那几次：解析失败也已经花了钱（规格 3.3）。
        self._charge(response.usage)
        payload = self._parse_json_object(response.text)

        # 校验（会触发 OutlinePatch 与 OutlinePatchItem 的 model_validator，
        # 包括「不得请求 Canon」与「更新必须带 expected_revision」）。
        return AgentExecutionResult(output=OutlinePatch(**payload), usage=response.usage)

    def _temperature(self) -> float:
        """从 meta.yaml 读建议温度（规格 28.1）。

        读不到就用兜底值。这里不让整次运行失败：温度缺失不影响输出契约，
        而 prompt 文件的完整性由 test_prompt_files.py 静态钉住。
        """
        try:
            meta = load_prompt_metadata(self.agent_id)
        except (FileNotFoundError, OSError):
            return FALLBACK_TEMPERATURE
        hint = meta.get("temperature_hint") if isinstance(meta, dict) else None
        return float(hint) if isinstance(hint, (int, float)) else FALLBACK_TEMPERATURE

    @staticmethod
    def _parse_json_object(text: str) -> dict[str, Any]:
        """把响应文本解析成 JSON 对象。

        空响应单独归类成 ProviderError：它不是「输出格式错了」而是
        「根本没输出」，改 prompt 解决不了，错误归因应指向模型服务
        （规格 23.1 要求错误说明可以怎么做）。
        """
        stripped = (text or "").strip()
        if not stripped:
            raise ProviderError(
                ProviderErrorType.EMPTY_RESPONSE,
                "模型返回了空内容，没有产出任何大纲 Patch。"
                "可以重试，或在设置中检查该能力槽位绑定的模型是否可用。",
            )

        # 容忍模型习惯性套的 ```json 围栏：去掉围栏比让整次运行失败更有用，
        # 且不放松契约——去掉围栏后仍要通过 json.loads 与 Pydantic 校验。
        if stripped.startswith("```"):
            lines = stripped.splitlines()
            if len(lines) >= 2:
                body = lines[1:-1] if lines[-1].strip().startswith("```") else lines[1:]
                stripped = "\n".join(body).strip()

        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as error:
            raise AgentOutputFormatError(
                f"模型响应不是合法 JSON（{error.msg}，第 {error.lineno} 行第 {error.colno} 列）。"
                "大纲导演必须输出符合 OutlinePatch 契约的结构化 JSON，不能只返回自然语言。"
            ) from error

        if not isinstance(payload, dict):
            raise AgentOutputFormatError(
                f"模型响应的顶层是 {type(payload).__name__}，不是 JSON 对象。"
                "OutlinePatch 要求顶层为对象，含 patch_id、project_id、items、reason。"
            )
        return payload


def _run_sync(coro: Any) -> Any:
    """在同步上下文里跑协程。

    BaseAgent.run() 是同步的（三次重试是顺序语义），而 ModelProvider 的接口
    是异步的，这个桥不可避免。放在模块级函数而不是方法里，方便测试直接调。

    实现在 `utils.async_bridge`：CrewAI 的 `BaseLLM.call()`（`providers/crew_llm.py`）
    需要同一个桥，两处各写一份的结果是只有一处会被修对。分层方向是
    providers → agents，因此共享实现必须放在两边都能依赖的中立位置，
    而不是让 providers 反向导入 agents。行为与语义见该模块的说明。

    执行器实例仍由本模块持有（`_BRIDGE_EXECUTOR`），因此桥线程名是
    `outline-director-bridge`，日志与线程转储里能直接看出是大纲导演在等模型。
    """
    return run_coroutine_sync(coro, _bridge_executor)


#: 事件循环内调用时复用的单线程执行器。惰性创建：绝大多数调用走
#: `asyncio.run()` 分支，没必要为它们付一个常驻线程。
#:
#: 线程本身由 `ThreadPoolExecutor` 在解释器退出时通过其 atexit 钩子 join 掉
#: （Python 3.9 起工作线程是非 daemon 的），空闲线程会立刻响应关闭信号，
#: 因此不会挂住 sidecar 退出。
_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()

#: 桥线程名前缀。测试按它统计线程数，改名要同步改 test_outline_async_bridge.py。
BRIDGE_THREAD_NAME_PREFIX = "outline-director-bridge"


def _bridge_executor() -> Any:
    """取模块级单线程执行器（惰性、线程安全）。"""
    return ensure_single_thread_executor(
        lambda: _BRIDGE_EXECUTOR,
        _set_bridge_executor,
        _BRIDGE_LOCK,
        thread_name_prefix=BRIDGE_THREAD_NAME_PREFIX,
    )


def _set_bridge_executor(executor: Any) -> None:
    global _BRIDGE_EXECUTOR
    _BRIDGE_EXECUTOR = executor
