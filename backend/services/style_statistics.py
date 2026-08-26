"""AI 味统计层的纯计算实现。"""
from __future__ import annotations

from typing import Any

from schemas.style_profile import StyleProfile, StyleSourceType
from services.style_profile_distiller import distill_style_profile


def _flatten(profile: StyleProfile) -> dict[str, float]:
    result: dict[str, float] = {}
    for group in ("sentence_length", "paragraph_length", "vocabulary", "syntax", "emotion"):
        values = getattr(profile, group).model_dump()
        for name, value in values.items():
            if isinstance(value, (int, float)):
                result[f"{group}.{name}"] = float(value)
    return result


def compare_style_profile(text: str, baseline: StyleProfile) -> dict[str, Any]:
    """返回逐指标 actual/baseline/tolerance/deviation/within_tolerance。"""
    actual_profile = distill_style_profile(
        text, source_type=StyleSourceType.SELF_WRITTEN, version=baseline.version,
        source_note="检测正文统计，不写入资产。",
    )
    actual = _flatten(actual_profile)
    expected = _flatten(baseline)
    metrics: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for name, baseline_value in expected.items():
        if name not in actual:
            missing.append(name)
            continue
        value = actual[name]
        tolerance = float(baseline.tolerance.get(name, 0.0))
        scale = max(abs(baseline_value), 1.0)
        deviation = abs(value - baseline_value) / scale
        metrics[name] = {
            "actual": value, "baseline": baseline_value, "tolerance": tolerance,
            "deviation": deviation, "within_tolerance": deviation <= tolerance,
        }
    checked = list(metrics.values())
    outside = sum(1 for item in checked if not item["within_tolerance"])
    return {
        "metrics": metrics,
        "missing_metrics": missing,
        "outside_tolerance_count": outside,
        "metric_count": len(checked),
        "within_tolerance": outside == 0 and not missing,
    }
