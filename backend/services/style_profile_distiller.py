"""C1 的无模型、确定性 StyleProfile 统计工具。

这些指标是可解释启发式基线，不宣称语言学精确。所有比例以有效汉字数或
句子数归一化，零分母固定返回 0，确保同输入及算法版本结果确定。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from statistics import fmean

from schemas.style_profile import (
    EmotionStats, ParagraphLengthStats, SentenceLengthStats, StyleProfile,
    StyleSourceType, SyntaxStats, VocabularyStats,
)

MIN_SAMPLE_WORDS = 20
MAX_SAMPLE_WORDS = 200_000
DEFAULT_TOLERANCE = {
    "sentence_length.mean": 0.35, "sentence_length.variance": 0.60,
    "sentence_length.p10": 0.50, "sentence_length.p50": 0.35,
    "sentence_length.p90": 0.50, "paragraph_length.mean": 0.50,
    "paragraph_length.variance": 0.75, "vocabulary.richness": 0.20,
    "vocabulary.idiom_density": 0.10, "vocabulary.modifier_density": 0.10,
    "syntax.dialogue_ratio": 0.15, "syntax.parallel_freq": 0.10,
    "syntax.summary_sentence_freq": 0.10, "syntax.rhetorical_freq": 0.10,
    "emotion.direct_naming_ratio": 0.10, "emotion.show_vs_tell": 0.20,
}
_MODIFIERS = set("很太更最极其十分颇为略微格外特别异常相当非常尤为")
_EMOTIONS = ("高兴", "开心", "愤怒", "难过", "悲伤", "害怕", "恐惧", "紧张", "激动", "愧疚", "嫉妒")
_SHOW_MARKERS = ("看见", "听见", "闻到", "摸到", "颤", "握", "走", "跑", "笑", "泪")


def _words(text: str) -> list[str]:
    return re.findall(r"[一-鿿]", text)


def _sentences(text: str) -> list[str]:
    return [item.strip() for item in re.split(r"[。！？!?]+", text) if _words(item)]


def _variance(values: list[int]) -> float:
    if not values:
        return 0.0
    mean = fmean(values)
    return sum((value - mean) ** 2 for value in values) / len(values)


def _quantile(values: list[int], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return float(ordered[max(0, min(len(ordered) - 1, int((len(ordered) - 1) * percentile)))])


def distill_style_profile(
    text: str, *, source_type: StyleSourceType = StyleSourceType.SELF_WRITTEN,
    tolerance: dict[str, float] | None = None, version: int = 1,
    source_note: str | None = None,
) -> StyleProfile:
    """从本人样章产生稳定的统计指纹；不调用 Provider 或网络。"""
    if source_type is not StyleSourceType.SELF_WRITTEN:
        raise ValueError("蒸馏入口仅接受 source_type=self_written；非本人样章不得伪装为本人文本。")
    chars = _words(text)
    n = len(chars)
    if not n:
        raise ValueError("样章不能为空，无法蒸馏 StyleProfile。")
    if n < MIN_SAMPLE_WORDS:
        raise ValueError(f"样章过短（{n} 字），至少需要 {MIN_SAMPLE_WORDS} 字。")
    if n > MAX_SAMPLE_WORDS:
        raise ValueError(f"样章过长（{n} 字），最多允许 {MAX_SAMPLE_WORDS} 字。")
    supplied = tolerance or {}
    unknown = set(supplied) - set(DEFAULT_TOLERANCE)
    if unknown or any(not isinstance(v, (int, float)) or v < 0 or v > 10 for v in supplied.values()):
        raise ValueError("tolerance 包含未知指标或非法范围。")
    sentences = _sentences(text)
    lengths = [len(_words(sentence)) for sentence in sentences]
    paragraphs = [part for part in re.split(r"\n\s*\n", text) if _words(part)] or [text]
    para_lengths = [len(_words(item)) for item in paragraphs]
    dialogue_chars = sum(len(_words(part)) for part in re.findall(r"[“\"]([^”\"]*)[”\"]", text))
    idioms = len(re.findall(r"(?=([一-鿿]{4}))", text))
    parallel = sum(1 for sentence in sentences if len(re.findall(r"[，、】【]", sentence)) >= 2)
    summary = sum(1 for sentence in sentences if re.search(r"(总之|可见|因此|这说明|归根结底)", sentence))
    rhetorical = sum(1 for sentence in sentences if "？" in sentence or "?" in sentence)
    emotion = sum(text.count(word) for word in _EMOTIONS)
    show = sum(text.count(word) for word in _SHOW_MARKERS)
    tell = emotion + sum(text.count(word) for word in ("觉得", "感到", "意识到"))
    return StyleProfile(
        source_type=source_type, sample_word_count=n,
        sentence_length=SentenceLengthStats(mean=fmean(lengths), variance=_variance(lengths), p10=_quantile(lengths,.1), p50=_quantile(lengths,.5), p90=_quantile(lengths,.9)),
        paragraph_length=ParagraphLengthStats(mean=fmean(para_lengths), variance=_variance(para_lengths)),
        vocabulary=VocabularyStats(richness=len(set(chars))/n, idiom_density=idioms/n, modifier_density=sum(ch in _MODIFIERS for ch in chars)/n),
        syntax=SyntaxStats(dialogue_ratio=dialogue_chars/n, parallel_freq=parallel/len(sentences), summary_sentence_freq=summary/len(sentences), rhetorical_freq=rhetorical/len(sentences)),
        emotion=EmotionStats(direct_naming_ratio=emotion/n, show_vs_tell=show/(show+tell) if show+tell else 0),
        tolerance={**DEFAULT_TOLERANCE, **{key: float(value) for key, value in supplied.items()}},
        distilled_at=datetime.now(timezone.utc), version=version, source_note=source_note,
    )
