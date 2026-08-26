"""FTS5 全文检索。

规格依据：第 21.1 节第 4 项、第 26.2 节 `POST /api/search`。

## trigram 的 2 字限制（Phase 1 实测发现）

`chapters_fts` 用 trigram 分词。它把文本切成 3 字符片段建索引，
因此 `MATCH` 查询**少于 3 个字符必然返回 0 命中**：

    MATCH '林烬'    -> 0 命中   （2 字，无法构成 trigram）
    MATCH '林烬睁'  -> 1 命中   （3 字，正常）

而中文人名大量是 2 字（林烬、苏挽），这是必须处理的问题，
不是可以忽略的边界情况。

好在 trigram 分词器同时会加速 `LIKE '%…%'` 查询
（SQLite 官方文档：trigram 是唯一支持 LIKE/GLOB 优化的 FTS5 分词器）。
实测 `LIKE '%林烬%'` 与 `LIKE '%黑焰%'` 都能正常命中。

因此检索层按查询长度分派：

| 查询长度 | 策略 | 原因 |
| --- | --- | --- |
| >= 3 字符 | `MATCH` | 走 FTS5 索引，有 rank 排序与 snippet 高亮 |
| <= 2 字符 | `LIKE` | trigram 仍加速，但没有 rank，按章节号排序 |

这是确定性逻辑，用普通代码实现，不做成 Agent（规格 7.5）。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Literal

from database.connection import Database

logger = logging.getLogger("novel_os.search")

#: trigram 的最小可 MATCH 长度。SQLite trigram 分词器固定为 3。
TRIGRAM_MIN_LENGTH = 3

#: 单次检索返回上限，防止在百万字库上一次拉回太多行。
DEFAULT_LIMIT = 50
MAX_LIMIT = 500


@dataclass(frozen=True)
class SearchHit:
    chapter_id: str
    project_id: str
    chapter_number: int
    title: str
    #: 命中片段。MATCH 路径由 FTS5 的 snippet() 生成，LIKE 路径由代码截取。
    snippet: str
    #: MATCH 路径有 rank（越小越相关），LIKE 路径为 None。
    rank: float | None
    #: 本次命中走的是哪条路径，便于 UI 与排错时区分。
    strategy: Literal["match", "like"]


def _escape_fts_query(raw: str) -> str:
    """把用户输入转成安全的 FTS5 查询串。

    FTS5 的查询语法里 `"` `*` `:` `^` `-` `(` `)` 等有特殊含义。
    用户搜小说正文时不该被迫理解这套语法，也不能让一个引号导致
    `fts5: syntax error near ...`。

    做法：整串包在双引号里当作短语查询，内部的双引号翻倍转义。
    这样任何输入都是合法的短语搜索。
    """
    return '"' + raw.replace('"', '""') + '"'


def _escape_like_pattern(raw: str) -> tuple[str, str]:
    """转义 LIKE 的通配符，返回 (pattern, escape_char)。

    `%` 与 `_` 在 LIKE 里是通配符。用户搜「50%」时不该匹配到任意内容。
    """
    escaped = raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%", "\\"


def _make_snippet(content: str, needle: str, *, radius: int = 40) -> str:
    """LIKE 路径的片段生成。

    MATCH 路径用 FTS5 内置的 snippet()，它懂 token 边界。
    LIKE 路径只能自己截：找到首个出现位置，前后各取 radius 个字符。
    """
    idx = content.lower().find(needle.lower())
    if idx < 0:
        return content[: radius * 2].strip()

    start = max(0, idx - radius)
    end = min(len(content), idx + len(needle) + radius)
    fragment = content[start:end].replace("\n", " ").strip()

    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(content) else ""
    return f"{prefix}{fragment}{suffix}"


def normalize_query(raw: str) -> str:
    """规范化查询串：去首尾空白、压缩内部连续空白。"""
    return re.sub(r"\s+", " ", raw).strip()


def choose_strategy(query: str) -> Literal["match", "like"]:
    """决定用哪条检索路径。

    判定依据是**字符数**，不是字节数或 token 数：
    trigram 按 Unicode 码点切片，「林烬」是 2 个字符。
    """
    return "match" if len(query) >= TRIGRAM_MIN_LENGTH else "like"


def search_chapters(
    db: Database,
    query: str,
    *,
    project_id: str | None = None,
    limit: int = DEFAULT_LIMIT,
    include_drafts: bool = False,
) -> list[SearchHit]:
    """检索章节正文与标题。

    Args:
        query: 用户输入的检索词。
        project_id: 限定项目。None 表示跨项目搜索。
        limit: 返回条数上限。
        include_drafts: 是否包含未提交章节。默认只搜已有正文的章节——
            草稿不是事实（规格最高原则 13），搜索结果里混入草稿容易误导。

    Returns:
        命中列表。空查询返回空列表，不报错。
    """
    normalized = normalize_query(query)
    if not normalized:
        return []

    capped_limit = max(1, min(limit, MAX_LIMIT))
    strategy = choose_strategy(normalized)

    if strategy == "match":
        return _search_via_match(
            db, normalized, project_id=project_id, limit=capped_limit,
            include_drafts=include_drafts,
        )
    return _search_via_like(
        db, normalized, project_id=project_id, limit=capped_limit,
        include_drafts=include_drafts,
    )


def _search_via_match(
    db: Database,
    query: str,
    *,
    project_id: str | None,
    limit: int,
    include_drafts: bool,
) -> list[SearchHit]:
    """>= 3 字符：走 FTS5 MATCH，有 rank 排序与 snippet 高亮。"""
    conditions = ["chapters_fts MATCH ?"]
    params: list[object] = [_escape_fts_query(query)]

    if project_id is not None:
        conditions.append("c.project_id = ?")
        params.append(project_id)
    if not include_drafts:
        conditions.append("c.content != ''")

    params.append(limit)

    sql = f"""
        SELECT
            c.chapter_id,
            c.project_id,
            c.chapter_number,
            c.title,
            snippet(chapters_fts, 1, '', '', '…', 24) AS snippet,
            rank AS rank_value
        FROM chapters_fts
        JOIN chapters AS c ON c.rowid = chapters_fts.rowid
        WHERE {' AND '.join(conditions)}
        ORDER BY rank
        LIMIT ?
    """

    try:
        rows = db.query_all(sql, params)
    except Exception as exc:
        # FTS5 语法错误不应让整个检索接口 500。
        # 转义已尽力避免，这里是兜底：退化到 LIKE 路径。
        logger.warning("FTS5 MATCH 查询失败，退化到 LIKE 路径：%s", exc)
        return _search_via_like(
            db, query, project_id=project_id, limit=limit, include_drafts=include_drafts
        )

    return [
        SearchHit(
            chapter_id=row["chapter_id"],
            project_id=row["project_id"],
            chapter_number=row["chapter_number"],
            title=row["title"],
            snippet=row["snippet"] or "",
            rank=row["rank_value"],
            strategy="match",
        )
        for row in rows
    ]


def _search_via_like(
    db: Database,
    query: str,
    *,
    project_id: str | None,
    limit: int,
    include_drafts: bool,
) -> list[SearchHit]:
    """<= 2 字符：走 LIKE。

    trigram 索引仍会加速这个查询，但没有 rank，
    因此按章节号升序返回——对小说来说这是最自然的顺序。
    """
    pattern, escape_char = _escape_like_pattern(query)

    conditions = [f"(c.content LIKE ? ESCAPE '{escape_char}' OR c.title LIKE ? ESCAPE '{escape_char}')"]
    params: list[object] = [pattern, pattern]

    if project_id is not None:
        conditions.append("c.project_id = ?")
        params.append(project_id)
    if not include_drafts:
        conditions.append("c.content != ''")

    params.append(limit)

    sql = f"""
        SELECT c.chapter_id, c.project_id, c.chapter_number, c.title, c.content
        FROM active_chapters AS c
        WHERE {' AND '.join(conditions)}
        ORDER BY c.project_id, c.chapter_number
        LIMIT ?
    """

    rows = db.query_all(sql, params)

    return [
        SearchHit(
            chapter_id=row["chapter_id"],
            project_id=row["project_id"],
            chapter_number=row["chapter_number"],
            title=row["title"],
            snippet=_make_snippet(row["content"], query),
            rank=None,
            strategy="like",
        )
        for row in rows
    ]


def rebuild_fts_index(db: Database) -> None:
    """重建 FTS5 索引。

    正常情况下触发器会保持同步。这个函数用于：
    - 批量导入后（导入时可能临时禁用触发器以提速）
    - 索引损坏的修复
    - 将来更换分词器后的重建

    规格最高原则 14：向量数据库只是可删除、可重建的检索索引。
    FTS5 同理——它是从 chapters 表派生的，任何时候都能重建。
    """
    logger.info("正在重建 FTS5 索引…")
    db.execute("INSERT INTO chapters_fts(chapters_fts) VALUES ('rebuild')")
    logger.info("FTS5 索引重建完成。")
