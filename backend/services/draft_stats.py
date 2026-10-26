"""草稿快照单独计数，不能与正式正文相加或充当日产出。"""

from database.connection import Database
from database.state_manager import count_chinese_words


def draft_words_by_project(db: Database, project_id: str | None = None) -> dict[str, int]:
    params = (project_id,) if project_id is not None else ()
    scope = " AND project_id = ?" if project_id is not None else ""
    rows = db.query_all(
        "SELECT project_id, draft_content FROM active_chapters "
        "WHERE draft_content IS NOT NULL" + scope, params,
    )
    totals: dict[str, int] = {}
    for row in rows:
        key = row["project_id"]
        totals[key] = totals.get(key, 0) + count_chinese_words(row["draft_content"])
    return totals
