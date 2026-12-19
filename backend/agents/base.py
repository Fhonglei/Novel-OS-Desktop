"""Agent 基类（规格 17.5 重试逻辑）。

BaseAgent 是所有具体 Agent 的抽象基类，统一处理：
1. 重试逻辑（第二次追加严格输出要求，第三次追加错误上下文）
2. Schema 校验失败的处理
3. Provider 调用失败（超时 / 限流 / 空响应等）的归一化处理
4. AgentEnvelope 的构造与真实 token 用量传递
5. 单次运行的成本闸门（`agents.max_cost`，规格 3.3）

子类必须实现 `_execute()`，返回已通过 Pydantic 校验的业务输出及该次
Provider 调用的 TokenUsage。原始 CompletionResponse 与 raw_meta 不跨越此边界。

模型输出不合契约归为 schema_error；调不通模型归为 model_error。两类失败最终
都返回统一信封而非伪造业务 output。retry_count 保持 0-indexed：第三次也是
最后一次失败时为 2。

## 重试次数不是固定的三次

上限来自 `agents.max_retries`（规格 3.3），由 composition root 传入
`max_attempts`，默认 3 与迁移 001 的列默认值一致。

而且不是所有失败都重试：只有「换个 prompt 有可能改变结果」的失败才重试，
判据见 `_AGENT_RETRYABLE_PROVIDER_ERRORS`。超时与限流由 `RetryingProvider`
负责，本层不再叠一遍。
"""

from __future__ import annotations

import hashlib
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError

from agents.envelope import AgentEnvelope, AgentRunStatus
from agents.prompt_loader import load_prompt, current_prompt_version
from providers.base import ProviderError, ProviderErrorType, TokenUsage

# 子类的输出类型（必须是 Pydantic BaseModel）。
OutputT = TypeVar("OutputT", bound=BaseModel)

#: 本层值得重试的 Provider 错误类型。**其余一律立刻失败，不再重试。**
#:
#: ## 为什么必须收窄
#:
#: 重试有两层：`RetryingProvider`（规格 17.5，最多 3 次调用）在内，本层在外。
#: 两层相乘 = 一个持续超时最多 9 次上游调用，每次都计费、每次都要等退避。
#: `providers/retrying.py` 的模块 docstring 自己写着「重试必须由本项目控制，
#: 且只能有一层」——那条约定此前被本层违反了。
#:
#: ## 判据：换个 prompt 有没有可能改变结果
#:
#: 本层重试做的唯一一件事是给 prompt 追加「请严格遵守上述 JSON Schema」
#: （见 `_build_prompt_for_retry`）。所以它只对「模型没按契约输出」有意义：
#:
#: - TIMEOUT / RATE_LIMITED / UPSTREAM_UNAVAILABLE：内层已经带退避重试过了，
#:   本层再试是把同样的等待乘三。更糟的是追加提醒让 prompt 变长，而超时本就
#:   可能是长度引起的。
#: - AUTH_FAILED / NOT_FOUND / INVALID_REQUEST / NETWORK：Key 错了、模型名错了、
#:   本机断网了——没有哪句提醒能修好，只会让用户多等两轮才看到真正的错误。
#:   规格 25.1.1 那条教训（404 要立刻把请求 URL 摆出来）在这里同样成立。
#: - EMPTY_RESPONSE / INVALID_RESPONSE：**保留**。内层刻意不重试它们（原样重发
#:   大概率还是一样），但本层重发的不是同一个请求——prompt 变了。空响应与
#:   不可解析响应恰恰常由「模型被 schema 绕晕了」引起，这是本层唯一能救的那类。
_AGENT_RETRYABLE_PROVIDER_ERRORS: frozenset[ProviderErrorType] = frozenset({
    ProviderErrorType.EMPTY_RESPONSE,
    ProviderErrorType.INVALID_RESPONSE,
})


@dataclass(frozen=True)
class AgentExecutionResult(Generic[OutputT]):
    """一次成功 Provider 调用的已校验业务输出与真实用量。

    Provider 原始响应和 raw_meta 绝不跨越 Agent 业务边界；只有 text 经解析、
    Pydantic 校验后的 output 与 usage 可进入统一信封。
    """

    output: OutputT
    usage: TokenUsage


class AgentOutputFormatError(ValueError):
    """模型响应不是可解析的结构化输出。

    JSON 解析失败发生在 Pydantic 校验之前，故与 ValidationError 分开定义；
    两者都必须归类为 schema_error，允许严格提示后的重试。
    """

    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


# Provider 错误类型 → 面向用户的中文说明（规格 23.1）。
_PROVIDER_ERROR_LABELS: dict[str, str] = {
    "timeout": "模型调用超时",
    "rate_limited": "模型服务限流",
    "auth_failed": "模型服务鉴权失败",
    "not_found": "模型服务返回 404",
    "invalid_response": "模型返回了无法解析的响应",
    "empty_response": "模型返回了空内容",
    "network": "网络连接失败",
    "unknown": "模型调用失败",
}


class BaseAgent(ABC, Generic[OutputT]):
    """所有具体 Agent 的重试、归类和信封构造边界。"""

    def __init__(
        self,
        agent_id: str,
        capability_slot: str,
        output_schema: type[OutputT],
        *,
        model_id: str,
        model_config_id: str | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
        prompt_version: str | None = None,
        max_cost: float | None = None,
        model_max_output_tokens: int | None = None,
        max_attempts: int = 3,
    ) -> None:
        """初始化运行审计所需的不可变模型元数据。

        `max_cost` 是本次运行（含全部重试）的成本上限，来自 `agents.max_cost`
        （规格 3.3）。由外部按解析结果传入——架构守卫禁止本目录访问数据库。

        `model_max_output_tokens` 是**模型**声明的输出上限
        （`model_configs.max_output_tokens`，用户填的）。同样由外部传入，
        用途见 `_output_tokens()`。

        `max_attempts` 是本次运行的总尝试次数上限（`agents.max_retries`，
        规格 3.3）。默认 3 与迁移 001 的列默认值一致。
        """
        self.agent_id = agent_id
        self.capability_slot = capability_slot
        self.output_schema = output_schema
        self.model_id = model_id
        self.model_config_id = model_config_id
        self.price_input_per_1m = price_input_per_1m
        self.price_output_per_1m = price_output_per_1m
        self.prompt_version = prompt_version if prompt_version is not None else current_prompt_version(agent_id)
        self.max_cost = max_cost
        self.model_max_output_tokens = model_max_output_tokens
        # 至少 1：0 或负数意味着「一次都不许调」，那不是重试策略而是禁用，
        # 库里那一列没有表达禁用的意图（它的 CHECK 只保证非空）。
        self.max_attempts = max(1, int(max_attempts))

    def run(
        self,
        context: dict[str, Any],
        job_id: str | None = None,
        node_name: str | None = None,
    ) -> AgentEnvelope[OutputT]:
        """运行 Agent，按 `max_attempts` 重试并返回唯一的统一信封。"""
        input_packet_hash = self._compute_input_hash(context)
        base_prompt = load_prompt(self.agent_id, context, self.prompt_version)
        from agent_customizations import audit_prompt_version
        self._effective_prompt_version = audit_prompt_version(self.prompt_version, base_prompt)
        errors: list[str] = []
        last_failure: tuple[AgentRunStatus, str] | None = None
        # 本次 run 的累计花费从零起算：上限是「单次任务」的上限（规格 3.3），
        # 不是进程生命期的。
        self._spent = 0.0
        self._run_usage = TokenUsage()

        for retry_count in range(self.max_attempts):
            prompt = self._build_prompt_for_retry(base_prompt, retry_count, errors)
            start_time = time.time()
            try:
                result = self._execute(prompt, retry_count)
                latency_ms = int((time.time() - start_time) * 1000)
                return self._envelope(
                    job_id=job_id,
                    node_name=node_name,
                    input_packet_hash=input_packet_hash,
                    output=result.output,
                    usage=result.usage,
                    latency_ms=latency_ms,
                    status=AgentRunStatus.OK,
                    retry_count=retry_count,
                )
            except (ValidationError, AgentOutputFormatError, ProviderError) as error:
                if isinstance(error, ProviderError) and error.usage is not None:
                    self._charge(error.usage)
                latency_ms = int((time.time() - start_time) * 1000)
                last_failure = self._classify_failure(error)
                errors.append(
                    f"第 {retry_count + 1} 次尝试失败：{self._describe_failure(error)}"
                )
                # 成本闸门在**重试之前**判：这一次的钱已经花掉了，拦不住；
                # 能拦的是下一次。判在这里而不是循环顶部，是因为只有失败路径
                # 才会再花一次钱——成功路径直接返回了。
                over_budget = self._over_budget()
                if (
                    retry_count >= self.max_attempts - 1
                    or over_budget is not None
                    or not self._worth_retrying(error)
                ):
                    status, error_type = last_failure
                    if over_budget is not None:
                        errors.append(over_budget)
                        status = AgentRunStatus.MODEL_ERROR
                        error_type = "cost_limit_exceeded"
                    return self._envelope(
                        job_id=job_id,
                        node_name=node_name,
                        input_packet_hash=input_packet_hash,
                        output=None,
                        usage=TokenUsage(),
                        latency_ms=latency_ms,
                        status=status,
                        error_type=error_type,
                        error_detail="\n".join(errors),
                        retry_count=retry_count,
                    )

        raise RuntimeError(
            f"{self.max_attempts} 次尝试全部失败，但未正确返回失败信封。"
        )

    def _output_tokens(self, preferred: int) -> int:
        """把本 Agent 想要的输出长度夹到模型声明的上限之内。

        ## 为什么必须夹

        `max_output_tokens` 原样进上游请求体的 `max_tokens`
        （litellm_provider.py:599）。各 Agent 此前都写死自己的数字——正文 8192、
        审稿 4096、摘要 2048——而这些数字与**用户配的模型**毫无关系。

        用户填的 `model_configs.max_output_tokens` 一直只有 CrewAI 那条路在读
        （crew_llm.py:123）。于是绑一个输出上限 4096 的模型去写正文，请求带着
        `max_tokens=8192` 发出去：严格的服务商直接 400，宽松的静默截断。

        400 那一支尤其难查——错误来自上游、文案是英文的、而用户的模型配置
        「明明填对了」。这正是规格 25.1.1 那条教训的同一形状：本地请求构造有
        差异，却先去怀疑服务商。

        ## 为什么取 min 而不是直接用模型的上限

        Agent 想要的数字是**需求**（摘要要不了 8192），模型的数字是**天花板**。
        直接用天花板会让摘要也去申请一万多 token 的额度，在按额度预留显存的
        本地推理后端上会明显变慢。

        模型没填上限时不猜，用 Agent 自己的偏好值：那一列可空，猜一个数字
        与写死无异。
        """
        ceiling = self.model_max_output_tokens
        if ceiling is None or ceiling <= 0:
            return preferred
        return min(preferred, int(ceiling))

    def _charge(self, usage: TokenUsage) -> None:
        """记一次真实调用的花费，供成本闸门累计（`agents.max_cost`，规格 3.3）。

        ## 为什么要子类显式调一次

        闸门要拦的是**失败后的重试**：一次 Schema 校验失败意味着钱已经花了、
        还要再花一次。而失败路径上 usage 拿不到——`_execute()` 抛异常时
        `AgentExecutionResult` 根本没构造出来，那次调用的 usage 就丢了。
        只按成功路径累计的话，「三次都失败」这条最贵的路径恰好完全不计费。

        所以每个 Agent 在拿到 Provider 响应之后、解析之前调一次本方法。
        这条约定由 `test_architecture_guards.py` 的结构守卫静态强制：
        调了 `_provider.complete()` 却没调 `_charge()` 会直接测试失败。
        靠人记住是不够的——新增 Agent 时漏掉不会有任何报错，
        只会让那个 Agent 的成本上限静默失效。
        """
        self._spent = getattr(self, "_spent", 0.0) + self._cost(usage)
        previous = getattr(self, "_run_usage", TokenUsage())
        self._run_usage = TokenUsage(
            input_tokens=previous.input_tokens + usage.input_tokens,
            output_tokens=previous.output_tokens + usage.output_tokens,
            cached_tokens=previous.cached_tokens + usage.cached_tokens,
        )

    def _over_budget(self) -> str | None:
        """超限说明，未超限返回 None。

        单价缺失时 `_cost()` 一律返回 0，因此永远不会超限——那是刻意的：
        算不出花费就不该凭空拦人。解析阶段已经就此发过
        `cost_limit_unenforceable` 警告。
        """
        if self.max_cost is None:
            return None
        spent = getattr(self, "_spent", 0.0)
        if spent <= self.max_cost:
            return None
        return (
            f"已累计花费 {spent:.4f}，超过该 Agent 的单次成本上限 "
            f"{self.max_cost}，已停止重试。"
            "可在 Agent 配置里调高上限，或换用更便宜的模型后重跑。"
        )

    def _envelope(
        self,
        *,
        job_id: str | None,
        node_name: str | None,
        input_packet_hash: str,
        output: OutputT | None,
        usage: TokenUsage,
        latency_ms: int,
        status: AgentRunStatus,
        retry_count: int,
        error_type: str | None = None,
        error_detail: str | None = None,
    ) -> AgentEnvelope[OutputT]:
        """将业务输出、真实 usage 和模型审计元数据封装为信封。"""
        # 格式失败也已经发生调用；最终信封必须包含之前失败尝试的真实用量。
        measured = getattr(self, "_run_usage", TokenUsage())
        if measured.input_tokens or measured.output_tokens or measured.cached_tokens:
            usage = measured
        return AgentEnvelope(
            job_id=job_id,
            node_name=node_name,
            capability_slot=self.capability_slot,
            agent_id=self.agent_id,
            prompt_version=getattr(self, "_effective_prompt_version", self.prompt_version),
            model_id=self.model_id,
            model_config_id=self.model_config_id,
            input_packet_hash=input_packet_hash,
            output=output,
            tokens_in=usage.input_tokens,
            tokens_out=usage.output_tokens,
            cached_tokens=usage.cached_tokens,
            cost=self._cost(usage),
            latency_ms=latency_ms,
            status=status,
            error_type=error_type,
            error_detail=error_detail,
            retry_count=retry_count,
        )

    def _cost(self, usage: TokenUsage) -> float:
        """在两个公开单价齐备时，按当次真实 usage 计算成本。"""
        if self.price_input_per_1m is None or self.price_output_per_1m is None:
            return 0.0
        return (
            usage.input_tokens * self.price_input_per_1m
            + usage.output_tokens * self.price_output_per_1m
        ) / 1_000_000

    @abstractmethod
    def _execute(
        self, prompt: str, retry_count: int
    ) -> AgentExecutionResult[OutputT]:
        """执行一次真实调用，返回已校验输出与 Provider usage。"""

    @staticmethod
    def _worth_retrying(error: Exception) -> bool:
        """这个失败换个 prompt 再试有没有可能成功。

        非 `ProviderError` 一律值得重试：`ValidationError` 与
        `AgentOutputFormatError` 说的正是「模型没按契约输出」，而本层重试
        追加的就是契约提醒。

        `ProviderError` 只重试白名单里那两类，理由见
        `_AGENT_RETRYABLE_PROVIDER_ERRORS` 的注释。
        """
        if isinstance(error, AgentOutputFormatError):
            return error.retryable
        if isinstance(error, ProviderError):
            # 达到输出上限时，追加更长的格式提醒没有解决依据；保留失败与用量。
            if error.finish_reason == "length":
                return False
            return error.error_type in _AGENT_RETRYABLE_PROVIDER_ERRORS
        return True

    @staticmethod
    def _classify_failure(error: Exception) -> tuple[AgentRunStatus, str]:
        """把异常归一化成 (status, error_type)，保持历史归因值不变。"""
        if isinstance(error, ProviderError):
            return AgentRunStatus.MODEL_ERROR, f"provider_{error.error_type.value}"
        if isinstance(error, AgentOutputFormatError):
            return AgentRunStatus.SCHEMA_ERROR, "output_format_error"
        return AgentRunStatus.SCHEMA_ERROR, "validation_error"

    @staticmethod
    def _describe_failure(error: Exception) -> str:
        """生成带 Provider 分类标签的中文失败说明。"""
        if isinstance(error, ProviderError):
            label = _PROVIDER_ERROR_LABELS.get(
                error.error_type.value,
                _PROVIDER_ERROR_LABELS["unknown"],
            )
            return f"{label}：{error}"
        return str(error)

    def _build_prompt_for_retry(
        self,
        base_prompt: str,
        retry_count: int,
        errors: list[str],
    ) -> str:
        """按规格 17.5 的次序构造重试 prompt。

        - 第 1 次尝试：原样。
        - 第 2 次（第 1 次失败后）：**附带错误信息**重试。
        - 第 3 次（第 2 次失败后）：错误信息之外，再**换更严格的输出提示**。

        此前前两步顺序反了：第 2 次只加一句「严格遵守 Schema」、不告诉模型错在
        哪，到第 3 次才附错误。模型不知道错在哪时，笼统的「严格」几乎不改变
        结果，等于白花一次调用。错误信息最能改变下一次输出，所以最先给。
        """
        if retry_count == 0:
            return base_prompt

        prompt = base_prompt + "\n\n---\n【重试上下文】\n" + "\n".join(errors)
        if retry_count >= 2:
            prompt += "\n\n---\n【重要提醒】\n" + self._strict_output_reminder(base_prompt)
        return prompt

    def _strict_output_reminder(self, base_prompt: str) -> str:
        """第 3 次尝试追加的「更严格的输出提示」。

        默认是 JSON Schema 提醒。输出纯文本的 Agent（正文写手 v2 模板）必须覆盖它：
        对着「只输出正文」的模板追加「严格遵守 JSON Schema」，等于在最后一次机会
        上亲手把输出格式改错。
        """
        return (
            "请严格遵守上述 JSON Schema。字段名、类型、必填项必须完全一致。"
            "不要增删字段，不要改写字段名，不要为了填满字段而编造内容。"
        )

    @staticmethod
    def _compute_input_hash(context: dict[str, Any]) -> str:
        """计算稳定的 Context 输入 hash，不记录完整 prompt。"""
        stable_str = str(sorted(context.items()))
        return hashlib.sha256(stable_str.encode("utf-8")).hexdigest()[:16]
