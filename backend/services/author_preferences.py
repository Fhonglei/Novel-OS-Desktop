"""把作者偏好档案（规格第 10 章第 14 类）交给写手。

## 补的是什么

`author_preference` 这类资产的 schema 早就在（`schemas/bible.py` 的
`AuthorPreferencePayload`），但此前没有任何生成链读取它，设定库也不能录入。
作者写下「对白不要加『他说』以外的说话动词」，写手永远看不到。

## 哪些进 prompt

只取 **Canon**：candidate 绝不自动进上下文（最高原则 17），一次随口的记录不该
影响后续所有生成；表单录入的条目默认是 candidate，要作者在「待确认设定」里转正。

Canon 里再排除「未确认的推断」：`confirmed_by_user=False` 且带 `evidence_chapters`
的那种。schema 的注释写明未确认的推断不注入——这一类将来由提交后闭环按修订行为
推断产生（规格 16 章第 10 项，目前未实现）。手动录入的条目没有证据章节，作者
亲手写下又亲手转正，本身就是确认，不要求再勾一次。

不走 ContextPacket：规格 11.2 的十类来源是固定的，偏好与 StyleProfile、
CraftReference 同属「写法控制」，那两样也是入口查库后放进 state、节点不查库。
"""

from __future__ import annotations

from typing import Any

from database.connection import Database
from database.repositories import BibleRepository

#: 注入写手的上限。偏好是约束，条数越多模型越顾此失彼；超出时优先保留置信度高的。
MAX_INJECTED_PREFERENCES = 20


def injectable_author_preferences(db: Database, project_id: str) -> list[dict[str, Any]]:
    """本作品应当让写手看到的作者偏好，按置信度降序。"""
    selected: list[dict[str, Any]] = []
    for record in BibleRepository(db).list_canon(project_id, "author_preference"):
        payload = record.payload or {}
        pattern = str(payload.get("observed_pattern") or "").strip()
        if not pattern:
            continue
        inferred = bool(payload.get("evidence_chapters"))
        if inferred and not payload.get("confirmed_by_user"):
            continue
        selected.append({
            "name": record.name,
            "observed_pattern": pattern,
            "suggested_action": str(payload.get("suggested_action") or "").strip() or None,
            "confidence": float(payload.get("confidence", 0.5) or 0.5),
        })
    selected.sort(key=lambda item: item["confidence"], reverse=True)
    return selected[:MAX_INJECTED_PREFERENCES]
