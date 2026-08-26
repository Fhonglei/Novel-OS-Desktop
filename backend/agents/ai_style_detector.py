"""AI 味检测 Agent（规格第 15 章、增补文档 3.1/3.2）。

ai_style_detector Agent 检测正文中的 AI 味特征：
- 规则层：硬编码词表扫描（"首先"、"总之"、"值得注意的是"等）
- 统计层骨架：检查 StyleProfile，不存在时 stats_skipped=True + 原因
- 禁止模型层（硬约束 16）：ai_style_includes_model_layer 恒为 False

输入：
- prose_draft：待检测的正文初稿

输出：
- AiStyleReport：规则层命中 + 统计层状态（不含模型层）

硬约束：
1. 模型层不得实现（硬约束 16）
2. stats_skipped 时必须显式说明原因（硬约束 18）
"""

from __future__ import annotations

import json
import re
from typing import Any

from agents.base import AgentExecutionResult, BaseAgent
from agents.prompt_loader import load_prompt_metadata
from providers.base import CompletionRequest, ModelProvider, ProviderError, ProviderErrorType
from schemas.style_profile import StyleProfile
from schemas.writing import AiStyleReport, AiStyleRuleHit, FindingSeverity
from services.style_statistics import compare_style_profile
from utils.async_bridge import run_coroutine_sync

#: AI 味词表（规则层，硬编码）
#: 增补文档 3.2 列出的 15 个高频 AI 味词汇
AI_STYLE_PATTERNS: list[tuple[str, FindingSeverity, str]] = [
    ("首先", FindingSeverity.MAJOR, "删除或改为场景描写开篇"),
    ("其次", FindingSeverity.MAJOR, "删除或改为自然过渡"),
    ("然后", FindingSeverity.MINOR, "减少使用，改为动作描写"),
    ("最后", FindingSeverity.MINOR, "避免总结式结尾"),
    ("总之", FindingSeverity.BLOCKER, "删除，小说不需要总结"),
    ("综上所述", FindingSeverity.BLOCKER, "删除，小说不是论文"),
    ("值得注意的是", FindingSeverity.BLOCKER, "删除，不要用说明文口吻"),
    ("需要指出的是", FindingSeverity.BLOCKER, "删除，不要用说明文口吻"),
    ("显而易见", FindingSeverity.MAJOR, "删除或改为角色视角的观察"),
    ("毋庸置疑", FindingSeverity.MAJOR, "删除或改为角色的确信"),
    ("不言而喻", FindingSeverity.MAJOR, "删除或通过场景展示"),
    ("可以说", FindingSeverity.MAJOR, "删除，直接叙述即可"),
    ("换句话说", FindingSeverity.MAJOR, "删除或改为角色对话"),
    ("事实上", FindingSeverity.MINOR, "减少使用，改为具体事件"),
    ("实际上", FindingSeverity.MINOR, "减少使用，改为具体事件"),
]


class AiStyleDetectorAgent(BaseAgent[AiStyleReport]):
    """AI 味检测 Agent。

    规则层（词表）+ 统计层骨架（StyleProfile 检查）。
    模型层不实现（硬约束 16）。
    """

    def __init__(
        self,
        *,
        provider: ModelProvider,
        model_id: str,
        model_config_id: str | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
    ) -> None:
        super().__init__(
            agent_id="ai_style_detector",
            # `ai_style_detection` 而不是 `quality_reasoning`：后者不是
            # `CapabilitySlot` 的合法值。库里 `agents.ai_style_detector` 这一行
            # 写的是 `ai_style_detection`，而这个槽位刻意是**可选**槽位
            # （未绑定时降级运行并在 UI 明示，见 CLAUDE.md 能力槽位一节）。
            # 槽位名写错会让降级判断找不到对应绑定，本该「降级并说明」的路径
            # 变成按未知槽位处理。
            capability_slot="ai_style_detection",
            output_schema=AiStyleReport,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
        )
        self._provider = provider

    def detect_ai_style(
        self,
        *,
        prose_draft: str,
        job_id: str | None = None,
        node_name: str | None = None,
        style_profile: StyleProfile | None = None,
    ):
        """执行 AI 味检测，返回 Envelope[AiStyleReport]。"""
        # 规则层：硬编码词表扫描（本地执行，不调用模型）
        rule_hits = self._scan_patterns(prose_draft)

        stats_summary: dict[str, Any] = {}
        if style_profile is None:
            stats_skipped = True
            stats_skip_reason = "无 StyleProfile 基线，未运行统计层。"
            style_deviation_status = "skipped"
            style_deviation = stats_skip_reason
        else:
            comparison = compare_style_profile(prose_draft, style_profile)
            stats_summary = comparison["metrics"]
            stats_skipped = False
            stats_skip_reason = ""
            style_deviation_status = "checked"
            style_deviation = (
                "正文统计全部在 StyleProfile 容许区间内。"
                if comparison["within_tolerance"]
                else f"正文有 {comparison['outside_tolerance_count']} 项统计指标超出容许区间。"
            )

        report = AiStyleReport(
            rule_hits=rule_hits,
            rules_skipped=False,
            stats_skipped=stats_skipped,
            stats_skip_reason=stats_skip_reason,
            stats_summary=stats_summary,
            style_deviation_status=style_deviation_status,
            style_deviation=style_deviation,
            model_layer_status="unavailable",
            model_layer_reason="E3 模型层未配置；本次仅运行本地规则层与统计层，未发起网络或 Provider 调用。",
            model_layer={},
        )

        # 模型层：禁止实现（硬约束 16）
        # ai_style_includes_model_layer 恒为 False（由 QualityAssessment 的校验器强制）

        # 包装成信封（本地检测不消耗 token，usage 为 0）
        from agents.envelope import AgentRunStatus
        from providers.base import TokenUsage

        return self._envelope(
            job_id=job_id,
            node_name=node_name,
            input_packet_hash=self._compute_input_hash({"prose_draft": prose_draft}),
            output=report,
            usage=TokenUsage(),  # 本地检测不消耗 token
            latency_ms=0,
            status=AgentRunStatus.OK,
            retry_count=0,
        )

    def _scan_patterns(self, text: str) -> list[AiStyleRuleHit]:
        """扫描硬编码词表，返回命中列表。"""
        hits: list[AiStyleRuleHit] = []
        for pattern, severity, suggestion in AI_STYLE_PATTERNS:
            # 子串匹配（不是正则）
            offset = 0
            while True:
                pos = text.find(pattern, offset)
                if pos == -1:
                    break
                # 提取前后文（最多 100 字）
                start = max(0, pos - 50)
                end = min(len(text), pos + len(pattern) + 50)
                matched_text = text[start:end]
                hits.append(
                    AiStyleRuleHit(
                        pattern=pattern,
                        match_type="substring",
                        severity=severity,
                        suggestion=suggestion,
                        matched_text=matched_text,
                        offset=pos,
                    )
                )
                offset = pos + 1  # 继续查找下一个

        return hits

    def _execute(self, prompt: str, retry_count: int):
        """本 Agent 不调用模型，此方法不应被调用。"""
        raise NotImplementedError(
            "ai_style_detector 规则层是本地扫描，不调用模型。"
            "使用 detect_ai_style() 方法代替 run()。"
        )
