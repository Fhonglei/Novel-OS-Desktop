"""摘要证据的确定性校验。只证明摘录来自正文，不替模型的归纳背书。"""

from __future__ import annotations

import hashlib
import re
from typing import Any

EVIDENCE_VERSION = "paragraph-extract-v1"
MAX_EVIDENCE_CHARS = 2400
MEMORY_NOTICE = "【正文证据摘录：仅代表原文表述；人物猜测、传闻与否定仍按原意理解，不能据此认定新事实。】"


class SummaryEvidenceError(ValueError):
    """证据缺失、无法定位或被截去了同段限定语。"""


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _whole_sentence_context(source: str, start: int, end: int, left: int, right: int) -> tuple[int, int]:
    """长段落按句拆分，并附带相邻句。句内从句不算边界，闭引号跟随句末。"""
    spans = []
    position = left
    for match in re.finditer(r'[。！？!?]+[”’」』"\']*', source[left:right]):
        boundary = left + match.end()
        spans.append((position, boundary))
        position = boundary
    if source[position:right].strip():
        spans.append((position, right))
    first = next((i for i, (a, b) in enumerate(spans) if a <= start < b), None)
    last = next((i for i, (a, b) in enumerate(spans) if a < end <= b), None)
    if first is None or last is None or source[spans[first][0]:start].strip() or source[end:spans[last][1]].strip():
        raise SummaryEvidenceError("长段落证据必须保留完整句子，不能截去猜测、否定等句内限定语。")
    return spans[max(0, first - 1)][0], spans[min(len(spans) - 1, last + 1)][1]


def verify_evidence(source: str, evidence: Any) -> list[dict[str, Any]]:
    """逐字匹配，核对半开字符区间，并强制保留所在完整段落。

    模型可以只返回 quote，位置由代码找；重复出现的原文必须给出明确位置。
    不做模糊匹配、补标点或语义推断，失败时由后处理队列记录并供用户重试。
    """
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= 8:
        raise SummaryEvidenceError("摘要必须提供 1 至 8 条完整原文段落证据。")
    verified: list[dict[str, Any]] = []
    for item in evidence:
        if not isinstance(item, dict):
            raise SummaryEvidenceError("摘要证据必须是结构化对象。")
        quote = item.get("quote")
        if not isinstance(quote, str) or not quote.strip():
            raise SummaryEvidenceError("摘要证据原文不能为空。")
        start, end = item.get("span_start"), item.get("span_end")
        if start is None and end is None:
            start = source.find(quote)
            if start < 0 or source.find(quote, start + 1) >= 0:
                raise SummaryEvidenceError("摘要证据无法在正文唯一定位，请逐字摘录并为重复段落提供位置。")
            end = start + len(quote)
        if (type(start) is not int or type(end) is not int
                or not 0 <= start < end <= len(source)
                or source[start:end] != quote):
            raise SummaryEvidenceError("摘要证据位置越界或与正文不完全一致。")
        # 已保存的扩展摘录带着原始选择坐标；按原选择重算，保持重复校验幂等。
        selected_start = item.get("selection_start", start)
        selected_end = item.get("selection_end", end)
        if (type(selected_start) is not int or type(selected_end) is not int
                or not start <= selected_start < selected_end <= end):
            raise SummaryEvidenceError("摘要证据的原始选择位置无效。")
        line_start = source.rfind("\n", 0, selected_start) + 1
        line_end = source.find("\n", selected_end)
        if line_end < 0:
            line_end = len(source)
        expanded_start, expanded_end = selected_start, selected_end
        if "\n" not in source[line_start:line_end] and line_end - line_start > MAX_EVIDENCE_CHARS:
            expanded_start, expanded_end = _whole_sentence_context(
                source, selected_start, selected_end, line_start, line_end
            )
        elif source[line_start:selected_start].strip() or source[selected_end:line_end].strip():
            raise SummaryEvidenceError("摘要证据必须保留完整段落，不能截去猜测、否定等限定语。")
        if "selection_start" in item and (start != expanded_start or end != expanded_end):
            raise SummaryEvidenceError("摘要证据的上下文扩展与原始选择不一致。")
        verified.append({
            "quote": source[expanded_start:expanded_end],
            "span_start": expanded_start, "span_end": expanded_end,
            "selection_start": selected_start, "selection_end": selected_end,
        })
    verified.sort(key=lambda item: item["span_start"])
    if any(a["span_end"] > b["span_start"] for a, b in zip(verified, verified[1:])):
        raise SummaryEvidenceError("摘要证据不能重复或相互重叠。")
    if sum(len(item["quote"]) for item in verified) > MAX_EVIDENCE_CHARS:
        raise SummaryEvidenceError(f"摘要证据总长度不能超过 {MAX_EVIDENCE_CHARS} 字符。")
    return verified


def render_memory(evidence: list[dict[str, Any]]) -> str:
    """只拼接核对后的原文，不混入 summary/key_points 等自由生成字段。"""
    parts = [MEMORY_NOTICE]
    for item in evidence:
        parts.append(f"【正文字符 {item['span_start']}:{item['span_end']}】\n{item['quote']}")
    return "\n".join(parts)


def compose_volume_memory(labelled: list[tuple[int, str]], budget: int = 4000) -> str:
    """从近到远保留完整章节摘录，绝不截断证据或限定语。"""
    kept: list[str] = []
    used = 0
    for number, content in sorted(labelled, reverse=True):
        part = f"【第 {number} 章】{content}"
        extra = len(part) + bool(kept)
        if used + extra > budget:
            break
        kept.append(part)
        used += extra
    return "\n".join(reversed(kept))
