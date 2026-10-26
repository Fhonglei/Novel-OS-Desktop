"""按需调查的引用入口：给出层级、版本、范围和可继续读取的位置。"""

import hashlib
import json
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request


def _source(row, kind, source):
    if kind == "asset":
        return json.dumps({"summary": row["summary"], "payload": json.loads(row["payload"])}, ensure_ascii=False), row["status"]
    if source == "draft":
        if row["draft_content"] is None:
            raise HTTPException(404, "该章没有独立草稿，请读取已保存正文。")
        return row["draft_content"], "draft"
    if source == "canon" and row["status"] != "committed":
        raise HTTPException(404, "该章尚未定稿，没有正式正文；草稿不能作为正式事实。")
    if source == "current" and row["draft_content"] is not None:
        return row["draft_content"], "draft"
    return row["content"] or "", "canon" if row["status"] == "committed" else "manuscript"


def build_workspace_evidence_router():
    router = APIRouter(prefix="/api/projects/{project_id}", tags=["项目调查"])

    @router.get("/evidence")
    def read_evidence(project_id: str, request: Request, kind: Literal["chapter", "asset"],
                      object_id: str | None = None, offset: int = Query(default=0, ge=0),
                      limit: int = Query(default=8000, ge=1, le=20000),
                      page: int = Query(default=0, ge=0), query: str = Query(default="", max_length=100),
                      expected_hash: str | None = None, volume_id: str | None = None,
                      source: Literal["current", "manuscript", "draft", "canon"] = "current",
                      status: str | None = Query(default=None, max_length=30), search_content: bool = False):
        db = request.app.state.db
        if not db.query_one("SELECT 1 FROM projects WHERE project_id=?", (project_id,)):
            raise HTTPException(404, "作品不存在。")
        table, key, title = ("chapters", "chapter_id", "title") if kind == "chapter" else ("bible_assets", "asset_id", "name")
        conditions, params = ["t.project_id=?"], [project_id]
        if volume_id is not None:
            if kind != "chapter" or not db.query_one("SELECT 1 FROM volumes WHERE volume_id=? AND project_id=?", (volume_id, project_id)):
                raise HTTPException(404, "卷不存在或不属于当前作品。")
            conditions.append("t.volume_id=?")
            params.append(volume_id)
        if status is not None:
            conditions.append("t.status=?")
            params.append(status)
        if kind == "chapter":
            conditions.append("NOT EXISTS (SELECT 1 FROM chapter_lifecycle l WHERE l.chapter_id=t.chapter_id)")
            if source == "canon":
                conditions.append("t.status='committed'")
            if source == "draft":
                conditions.append("t.draft_content IS NOT NULL")
        elif source == "canon":
            conditions.append("t.status='canon'")
        if object_id is None:
            if query:
                term = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                if search_content:
                    text_column = ("COALESCE(t.draft_content,t.content,'')" if source == "current" else
                                   "COALESCE(t.draft_content,'')" if source == "draft" else "COALESCE(t.content,'')") if kind == "chapter" else "(t.summary || t.payload)"
                    conditions.append(f"(t.{title} LIKE ? ESCAPE '\\' OR {text_column} LIKE ? ESCAPE '\\')")
                    params.extend([term, term])
                else:
                    conditions.append(f"t.{title} LIKE ? ESCAPE '\\'")
                    params.append(term)
            rows = db.query_all(f"SELECT t.* FROM {table} t WHERE " + " AND ".join(conditions)
                + " ORDER BY t.rowid LIMIT 51 OFFSET ?", (*params, page * 50))
            objects = []
            for row in rows[:50]:
                item = {column: row[column] for column in (key, title, "status", "updated_at")}
                if kind == "chapter":
                    item.update(volume_id=row["volume_id"], chapter_number=row["chapter_number"], has_draft=row["draft_content"] is not None)
                else:
                    item["asset_type"] = row["asset_type"]
                if query and search_content:
                    content, layer = _source(row, kind, source)
                    match = re.search(re.escape(query), content, re.IGNORECASE)
                    hit = match.start() if match else -1
                    start = max(0, hit - 80)
                    end = min(len(content), max(hit, 0) + len(query) + 160)
                    content_hash = hashlib.sha256(content.encode()).hexdigest()
                    item.update(source_layer=layer, excerpt=content[start:end], total_chars=len(content),
                        citation={"object_id": row[key], "content_hash": content_hash, "start": start, "end": end})
                objects.append(item)
            return {"project_id": project_id, "kind": kind, "objects": objects, "source": source,
                    "next_page": page + 1 if len(rows) > 50 else None,
                    "coverage": "这是所选范围的对象索引及命中片段，不代表已经通读；按 object_id、source 与引用 hash 继续调查。"}
        conditions.append(f"t.{key}=?")
        row = db.query_one(f"SELECT t.* FROM {table} t WHERE " + " AND ".join(conditions), (*params, object_id))
        if row is None:
            raise HTTPException(404, "引用对象不存在或不属于当前作品。")
        content, layer = _source(row, kind, source)
        digest = hashlib.sha256(content.encode()).hexdigest()
        if expected_hash is not None and digest != expected_hash:
            raise HTTPException(409, "引用内容已更新，请从头读取并更新证据，不要拼接不同版本。")
        if offset > len(content):
            raise HTTPException(400, "读取起点超过正文长度，请按上次返回的 next_offset 继续。")
        end = min(len(content), offset + limit)
        return {"project_id": project_id, "kind": kind, "object_id": object_id, "title": row[title],
                "source_layer": layer, "version": row["updated_at"], "content_hash": digest,
                "text": content[offset:end], "offset": offset, "total_chars": len(content),
                "next_offset": end if end < len(content) else None,
                "citation": {"object_id": object_id, "content_hash": digest, "start": offset, "end": end},
                "notice": "只有 canon 是正式事实；草稿、候选和计划可供比较，不能视为正式设定。"}
    return router
