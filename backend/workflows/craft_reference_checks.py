"""CraftReference 驱动的确定性节奏/伏笔检查。

只接收工作流数据，不访问数据库；阈值与来源由入口注入 ChapterWorkflowState。
"""
from __future__ import annotations

from typing import Any


def check_pacing_payoff(*, prose: str, interval_words: int, source: str, reason: str) -> list[dict[str, Any]]:
    if interval_words <= 0:
        return []
    words = len(prose)
    payoff_markers = ("终于", "回报", "揭开", "兑现", "反击", "真相")
    if words > interval_words and not any(marker in prose for marker in payoff_markers):
        return [{
            "source_agent": "pacing_threshold_checker",
            "category": "pacing", "severity": "major", "finding_kind": "flat",
            "span_start": 0, "span_end": min(words, interval_words),
            "description": f"正文长度 {words} 超过爽点间隔阈值 {interval_words}，尚未检测到回报节点。",
            "evidence": prose[: min(100, len(prose))],
            "suggestion": "在配置的爽点间隔内安排冲突升级或局部回报。",
            "auto_fixable": False, "revision_round": 0,
            "threshold": interval_words, "threshold_source": source, "threshold_reason": reason,
        }]
    return []


def check_foreshadow_span(*, foreshadow_plan: dict[str, Any] | None, typical_span: int, source: str, reason: str) -> list[dict[str, Any]]:
    if typical_span <= 0 or not foreshadow_plan:
        return []
    findings: list[dict[str, Any]] = []
    for item in foreshadow_plan.get("items", []) or []:
        span = item.get("span") or item.get("payoff_span")
        if isinstance(span, int) and span > typical_span:
            findings.append({
                "source_agent": "foreshadow_threshold_checker",
                "category": "pacing", "severity": "minor", "finding_kind": "flat",
                "span_start": None, "span_end": None,
                "description": f"伏笔跨度 {span} 超过典型跨度 {typical_span}。",
                "evidence": str(item.get("description", "")),
                "suggestion": "缩短伏笔回收跨度，或在提案中说明延迟回收的理由。",
                "auto_fixable": False, "revision_round": 0,
                "threshold": typical_span, "threshold_source": source, "threshold_reason": reason,
            })
    return findings
