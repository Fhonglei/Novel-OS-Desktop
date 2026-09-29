"""近几章反复出现的短语，确定性地从已提交正文里数出来，交给写手避开。

## 补的是什么

真实模型 12 章长跑里，「虎口那道旧疤压着木纹，白了一线」「落在老地方」「船头偏右」
「他没有回头」一章接一章地出现，后者几乎是每章的最后一句。原因不难猜：最近几章的
正文就在上下文里，写手照着它的语感写，连口头禅一起继承了下来。审校看的是单章，
单章里出现一两次不算毛病，于是没有任何一环拦得住。

## 为什么由代码数而不是让模型自查

「哪些句子前几章用过」是能精确回答的问题，让模型凭印象判断只会漏报。这里只负责
把事实摆出来；要不要换、怎么换，仍由写手决定——人名、地名本来就会重复。

## 口径

按标点切成小句，取小句内 4 到 12 个字的片段；出现在至少两章里的才算。互相包含的
只留最长的那条（「落在老地方」不再拆出「在老地方」）。
"""

from __future__ import annotations

import re
from collections import Counter

from database.connection import Database

#: 往前看几章。只看最近的：更早的章节不在写手的上下文里，它不会从那里学口头禅。
LOOKBACK_CHAPTERS = 3
#: 最多列多少条。列太多写手会当成清单逐条躲，反而写得别扭。
MAX_PHRASES = 12
MIN_LENGTH = 4
MAX_LENGTH = 12

_CLAUSE_BREAK = re.compile(r"[\s，。！？；：、,.!?;:“”‘’「」『』（）()《》〈〉…—\-·]+")


def recurring_phrases(db: Database, chapter_id: str | None) -> list[str]:
    """本章之前最近几章里、在至少两章出现过的短语，按跨章数与次数排序。"""
    if not chapter_id:
        return []
    current = db.query_one(
        "SELECT project_id, chapter_number FROM chapters WHERE chapter_id = ?", (chapter_id,)
    )
    if current is None:
        return []
    rows = db.query_all(
        """
        SELECT content FROM active_chapters
        WHERE project_id = ? AND status = 'committed' AND chapter_number < ?
        ORDER BY chapter_number DESC LIMIT ?
        """,
        (current["project_id"], current["chapter_number"], LOOKBACK_CHAPTERS),
    )
    return find_recurring_phrases([row["content"] or "" for row in rows])


def find_recurring_phrases(texts: list[str], *, limit: int = MAX_PHRASES) -> list[str]:
    """纯函数部分，便于单测。"""
    chapter_count: Counter[str] = Counter()
    occurrences: Counter[str] = Counter()
    for text in texts:
        seen: set[str] = set()
        for clause in _CLAUSE_BREAK.split(text):
            for size in range(MIN_LENGTH, min(MAX_LENGTH, len(clause)) + 1):
                for start in range(len(clause) - size + 1):
                    piece = clause[start:start + size]
                    occurrences[piece] += 1
                    seen.add(piece)
        chapter_count.update(seen)

    candidates = [p for p, n in chapter_count.items() if n >= 2]
    # 长的先占位：短片段若被一条跨章数不低于它的长片段包含，就只是长片段的一部分。
    candidates.sort(key=lambda p: (-len(p), p))
    kept: list[str] = []
    for piece in candidates:
        if any(piece in longer and chapter_count[longer] >= chapter_count[piece] for longer in kept):
            continue
        kept.append(piece)

    kept.sort(key=lambda p: (-chapter_count[p], -occurrences[p], -len(p), p))
    return kept[:limit]
