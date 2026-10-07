"""正文修订 Agent（规格 8.1 第 14 步、增补文档 4.3）。

draft_revisor Agent 根据审校 Findings 对正文进行定点修订：
- 输入：prose_draft + findings + chapter_blueprint
- 输出：RevisionPatch（定点 diff，不整章重写）
- edits 列表：span_start/end + original/revised text

硬约束 17：不整章重写，只产出 diff。

注意：数据库注册名为 'reviser'，类名为 DraftRevisorAgent 保持代码语义清晰。
"""

from __future__ import annotations

from utils.json_text import fence_body
import hashlib
import json
import threading
from datetime import datetime, timezone
from typing import Any

from agents.base import AgentExecutionResult, AgentOutputFormatError, BaseAgent
from agents.prompt_loader import load_prompt_metadata
from providers.base import CompletionRequest, ModelProvider, ProviderError, ProviderErrorType
from schemas.writing import RevisionPatch
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()

#: `RevisionPatch` 里由调用方而非模型提供的必填字段。
#:
#: 单独抽出来是因为有第二个读者：prompt 正例的契约校验
#: （`tests/test_prompt_files.py`）。prompt 明确告诉模型不要给这两个值，
#: 于是正例 JSON 本身不是一个完整的 `RevisionPatch`——校验它必须先补上
#: 同样的字段。测试里另抄一份字段名，会在这里增删字段时静默失效：
#: 那时 prompt 与契约已经对不上，而测试照旧全绿。
CALLER_OWNED_FIELDS = ("base_draft_hash", "created_at")


def _bridge_executor() -> Any:
    """模块级单例桥执行器，惰性创建。"""
    return ensure_single_thread_executor(
        lambda: _BRIDGE_EXECUTOR,
        _set_bridge_executor,
        _BRIDGE_LOCK,
        thread_name_prefix="draft_revisor-bridge",
    )


def _set_bridge_executor(executor: Any) -> None:
    global _BRIDGE_EXECUTOR
    _BRIDGE_EXECUTOR = executor


class DraftRevisorAgent(BaseAgent[RevisionPatch]):
    """正文修订 Agent。

    根据 Findings 产出定点修订补丁，不整章重写。
    """

    def __init__(
        self,
        *,
        provider: ModelProvider,
        model_id: str,
        model_config_id: str | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
        max_cost: float | None = None,
        model_max_output_tokens: int | None = None,
        max_attempts: int = 3,
    ) -> None:
        super().__init__(
            agent_id="reviser",  # 数据库注册名
            # `creative_longform` 而不是 `creative_writing`：后者不是
            # `CapabilitySlot` 的合法值，`capability_bindings` 表里也没有这一行。
            # `BaseAgent` 不校验这个参数（自由字符串），所以写错不会报错——它会
            # 一路进审计信封，落到 `agent_runs.capability_slot` 上，于是运行记录
            # 里这个 Agent 用的槽位与库里 `agents.capability_slot` 说的不一致，
            # 而按槽位聚合用量或排查「哪个槽位在烧钱」时会漏掉这些行。
            capability_slot="creative_longform",
            output_schema=RevisionPatch,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
            max_cost=max_cost,
            model_max_output_tokens=model_max_output_tokens,
            max_attempts=max_attempts,
        )
        self._provider = provider
        self._active_draft_hash: str | None = None
        #: 当前待修订的正文。用来把模型给的 offset 锚回真实坐标，见 `_anchor_span`。
        self._active_draft: str = ""

    def revise_draft(
        self,
        *,
        prose_draft: str,
        findings: list[dict[str, Any]],
        chapter_blueprint: dict[str, Any],
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        """执行修订，返回 Envelope[RevisionPatch]。"""
        context = {
            "prose_draft": prose_draft,
            "findings": json.dumps(findings, ensure_ascii=False, indent=2),
            "chapter_blueprint": json.dumps(chapter_blueprint, ensure_ascii=False, indent=2),
            "output_schema": json.dumps(
                self.output_schema.model_json_schema(), ensure_ascii=False, indent=2
            ),
        }
        self._active_draft_hash = hashlib.sha256(prose_draft.encode("utf-8")).hexdigest()
        self._active_draft = prose_draft
        return super().run(context, job_id=job_id, node_name=node_name)

    def _execute(self, prompt: str, retry_count: int):
        response = run_coroutine_sync(
            self._provider.complete(
                CompletionRequest(
                    model_name=self.model_id.split("/", 1)[-1],
                    system_prompt=None,
                    messages=[{"role": "user", "content": prompt}],
                    max_output_tokens=self._output_tokens(4096),
                    temperature=float(load_prompt_metadata(self.agent_id)["temperature_hint"]),
                    response_schema=self.output_schema.model_json_schema(),
                )
            ),
            _bridge_executor,
        )

        # 成本闸门要算上失败的那几次：解析失败也已经花了钱（规格 3.3）。
        self._charge(response.usage)

        stripped = (response.text or "").strip()
        if not stripped:
            raise ProviderError(ProviderErrorType.EMPTY_RESPONSE, "模型返回了空内容。")

        if stripped.startswith("```"):
            lines = stripped.splitlines()
            stripped = "\n".join(
                fence_body(lines)
            ).strip()

        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as error:
            raise AgentOutputFormatError(
                f"模型响应不是合法 JSON（{error.msg}，第 {error.lineno} 行第 {error.colno} 列）。"
            ) from error

        if not isinstance(payload, dict):
            raise AgentOutputFormatError("模型响应顶层必须是 JSON 对象。")

        payload = self._fill_caller_owned_fields(payload)
        payload = self._anchor_span(payload)

        raw = self.output_schema.model_validate(payload)
        return AgentExecutionResult(output=raw, usage=response.usage)

    def _fill_caller_owned_fields(self, payload: dict[str, Any]) -> dict[str, Any]:
        """把只有调用方知道的字段填上，不要求模型猜。

        `base_draft_hash` 与 `created_at` 都是 `RevisionPatch` 的必填字段，
        而两者模型都无从得知：前者是待修订正文的 SHA-256（模型看到的是正文
        本身，不是它的摘要），后者是本机时间。

        原先这两个字段完全交给模型：`base_draft_hash` 还带
        `pattern=^[0-9a-f]{64}$`，于是模型必须**编**一个 64 位十六进制串才能
        过校验，编不出来（或老实写「未知」）就是一次
        `string_pattern_mismatch`，三次尝试全烧在这上面。校验通过之后，
        代码又立刻用真实哈希覆盖掉那个编出来的值——也就是说，那次校验
        从头到尾没有保护任何东西，纯粹在制造失败。

        改成校验**之前**注入：哈希与时间都以调用方为准，
        `base_draft_hash` 仍是必填且仍走 pattern 校验（值由我们给，一定合规），
        应用补丁时的「草稿变了就拒绝」那条保护完全不变。

        这里填的字段名以 `CALLER_OWNED_FIELDS` 为准，改动要连带那个常量。
        """
        filled = dict(payload)
        if self._active_draft_hash is not None:
            # 无条件覆盖：这个值的权威来源是调用方，模型给什么都不算。
            filled["base_draft_hash"] = self._active_draft_hash
        if not filled.get("created_at"):
            filled["created_at"] = datetime.now(timezone.utc).isoformat()
        return filled

    def _anchor_span(self, payload: dict[str, Any]) -> dict[str, Any]:
        """用 `original_text` 在正文里的真实位置校正 offset。

        ## 为什么不能信模型给的 offset

        `RevisionPatch.validate_span` 要求
        `end_offset - start_offset == len(original_text)`，而应用补丁时是
        字面切片：`current[:start] + replacement + current[end:]`，
        并且会断言 `original_text == current[start:end]`。

        也就是说 offset 必须**精确到字**。让模型数几千字正文里某句话的字符
        下标，是它最不擅长的一类任务：数错一个字，好的情况是补丁在应用时被
        拒（白跑一轮修订），坏的情况是区间恰好也合法，于是改到了**别的
        句子**上——而这种错误在几十章之后才会被发现。

        `original_text` 是模型真正擅长给的（照抄一段原文）。所以以它为锚：
        在正文里找这段文本，找到就用真实坐标。offset 从「模型的答案」
        降级成「模型的提示」——多处匹配时用它挑最近的那一处。

        找不到就必须失败：那意味着模型引用了一段正文里不存在的文字，
        此时任何坐标都是编的。这条错误信息会进重试提示，而重试有意义
        （换一次输出可能就照抄对了）。
        """
        draft = self._active_draft
        if not draft:
            return payload

        original = payload.get("original_text")
        if not isinstance(original, str):
            return payload

        anchored = dict(payload)
        try:
            hinted = int(payload.get("start_offset") or 0)
        except (TypeError, ValueError):
            hinted = 0

        if original == "":
            # 插入形态：没有可锚的原文，只能用模型给的位置，但要夹进正文范围内，
            # 否则应用时会因 end_offset > len(current) 被拒。
            position = min(max(hinted, 0), len(draft))
            anchored["start_offset"] = position
            anchored["end_offset"] = position
            return anchored

        positions: list[int] = []
        cursor = draft.find(original)
        while cursor != -1:
            positions.append(cursor)
            cursor = draft.find(original, cursor + 1)

        if not positions:
            raise AgentOutputFormatError(
                "修订补丁的 original_text 在待修订正文里找不到。"
                "定点修订必须照抄正文中真实存在的片段，不能改写或概述它。"
            )

        # 多处匹配时按模型给的 offset 就近取：那是它唯一还能提供的线索。
        start = min(positions, key=lambda value: abs(value - hinted))
        anchored["start_offset"] = start
        anchored["end_offset"] = start + len(original)
        return anchored
