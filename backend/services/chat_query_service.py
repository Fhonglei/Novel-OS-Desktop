"""对话模式的 12 类只读查询服务。

规格依据：
- 第 4.2 节：对话模式只读能力（12 类查询）。
- 最高原则 11：Agent 不得自行查库，全部经 Repository。
- Phase 5 交付范围：四类空查询（TruthEvent、Review Findings、运行日志摘要、
  部分叙事线数据）返回结构化中文说明。

## 这一层负责什么

1. **封装 12 类查询逻辑**：全部通过 Repository 查询，不直接操作数据库。
2. **空查询处理**：四类 Phase 5 无数据的查询返回明确说明，而非空列表。
3. **数据组装**：将 Repository 返回的原始记录组装成对话 Agent 可用的结构。

## 查询分类

基础查询（8 类，有数据）：
1. 查询项目基本信息
2. 查询创作参数
3. 查询角色列表 / 单个角色详情
4. 查询地点列表 / 单个地点详情
5. 查询物品列表 / 单个物品详情
6. 查询大纲（三级结构）
7. 查询章节正文
8. 查询红线清单

空查询（4 类，Phase 5-8 产生）：
9. 查询 TruthEvent（Phase 7 章节生成后回写）
10. 查询审校发现（Phase 8 审校工作流）
11. 查询运行日志摘要（Phase 9 Agent 运行日志）
12. 查询叙事线数据（部分字段 Phase 7+ 产生）

## 这一层不做什么

**不查数据库。** 所有查询都调 Repository，本模块没有
`from database.connection import Database` 的调用。
"""

from __future__ import annotations

from typing import Any

from schemas.bible import AssetType
from database.repositories.summary_evidence import SummaryEvidenceRepository
from utils.summary_evidence import compose_volume_memory

from database.repositories import (
    BibleRepository,
    ChapterRepository,
    FactRepository,
    LorebookRepository,
    ProjectRepository,
)


class ChatQueryService:
    """对话模式的只读查询服务。

    全部方法通过 Repository 查询，返回结构化数据或明确的空查询说明。
    """

    def __init__(
        self,
        project_repo: ProjectRepository,
        bible_repo: BibleRepository,
        chapter_repo: ChapterRepository,
        fact_repo: FactRepository,
        lorebook_repo: LorebookRepository | None = None,
    ) -> None:
        self._project_repo = project_repo
        self._bible_repo = bible_repo
        self._chapter_repo = chapter_repo
        self._fact_repo = fact_repo
        self._lorebook_repo = lorebook_repo or LorebookRepository(fact_repo._db)
        self._summary_evidence = SummaryEvidenceRepository(chapter_repo._db)

    # ========================================================================
    # 基础查询（8 类，有数据）
    # ========================================================================

    def query_project_info(self, project_id: str) -> dict[str, Any]:
        """1. 查询项目基本信息。

        返回项目元数据 + 统计数据（卷数、章节数、字数、资产数）。
        """
        project = self._project_repo.get(project_id)
        if not project:
            return {"error": "项目不存在"}

        stats = self._project_repo.get_stats(project_id)
        return {
            "project_id": project["project_id"],
            "title": project["title"],
            "genre": project["genre"],
            "target_total_words": project.get("target_total_words"),
            "created_at": project["created_at"],
            "updated_at": project["updated_at"],
            "stats": stats,
        }

    def query_creation_params(self, project_id: str) -> dict[str, Any]:
        """2. 查询创作参数。

        返回项目的创作参数（风格、结构要求等）。
        """
        project = self._project_repo.get(project_id)
        if not project:
            return {"error": "项目不存在"}

        return {
            "project_id": project["project_id"],
            "genre": project["genre"],
            "chapter_target_words": project["chapter_target_words"],
            "chapter_word_tolerance": project["chapter_word_tolerance"],
            "scenes_per_chapter_min": project["scenes_per_chapter_min"],
            "scenes_per_chapter_max": project["scenes_per_chapter_max"],
            "hook_required": project["hook_required"],
            "pov_mode": project["pov_mode"],
            "revision_max_rounds": project["revision_max_rounds"],
            "candidate_count": project["candidate_count"],
            "chapter_token_budget": project.get("chapter_token_budget"),
        }

    def query_characters(
        self, project_id: str, *, character_id: str | None = None
    ) -> dict[str, Any]:
        """3. 查询角色列表 / 单个角色详情。

        Args:
            project_id: 项目 ID
            character_id: 指定则返回单个角色详情，否则返回列表
        """
        if character_id:
            record = self._bible_repo.get(character_id)
            if not record or record.asset_type != "character":
                return {"error": "角色不存在"}
            return {
                "character_id": record.asset_id,
                "name": record.name,
                "summary": record.summary,
                "status": record.status,
                "tags": list(record.tags),
                "payload": record.payload,
            }

        records = self._bible_repo.list_by_type(project_id, "character")
        return {
            "characters": [
                {
                    "character_id": r.asset_id,
                    "name": r.name,
                    "summary": r.summary,
                    "status": r.status,
                    "tags": list(r.tags),
                }
                for r in records
            ]
        }

    def query_locations(
        self, project_id: str, *, location_id: str | None = None
    ) -> dict[str, Any]:
        """4. 查询地点列表 / 单个地点详情。

        Args:
            project_id: 项目 ID
            location_id: 指定则返回单个地点详情，否则返回列表
        """
        if location_id:
            record = self._bible_repo.get(location_id)
            if not record or record.asset_type != "location":
                return {"error": "地点不存在"}
            return {
                "location_id": record.asset_id,
                "name": record.name,
                "summary": record.summary,
                "status": record.status,
                "tags": list(record.tags),
                "payload": record.payload,
            }

        records = self._bible_repo.list_by_type(project_id, "location")
        return {
            "locations": [
                {
                    "location_id": r.asset_id,
                    "name": r.name,
                    "summary": r.summary,
                    "status": r.status,
                    "tags": list(r.tags),
                }
                for r in records
            ]
        }

    def query_items(
        self, project_id: str, *, item_id: str | None = None
    ) -> dict[str, Any]:
        """5. 查询物品列表 / 单个物品详情。

        Args:
            project_id: 项目 ID
            item_id: 指定则返回单个物品详情，否则返回列表
        """
        if item_id:
            record = self._bible_repo.get(item_id)
            if not record or record.asset_type != "item":
                return {"error": "物品不存在"}
            return {
                "item_id": record.asset_id,
                "name": record.name,
                "summary": record.summary,
                "status": record.status,
                "tags": list(record.tags),
                "payload": record.payload,
            }

        records = self._bible_repo.list_by_type(project_id, "item")
        return {
            "items": [
                {
                    "item_id": r.asset_id,
                    "name": r.name,
                    "summary": r.summary,
                    "status": r.status,
                    "tags": list(r.tags),
                }
                for r in records
            ]
        }

    def query_outline(self, project_id: str) -> dict[str, Any]:
        """6. 查询大纲（三级结构：项目 → 卷 → 章节）。

        返回完整的项目结构树，不包含章节正文。
        """
        project = self._project_repo.get(project_id)
        if not project:
            return {"error": "项目不存在"}

        volumes = self._project_repo.list_volumes(project_id)
        outline = {
            "project_id": project["project_id"],
            "title": project["title"],
            "volumes": [],
        }

        for volume in volumes:
            chapters = self._chapter_repo.list_by_volume(volume["volume_id"])
            memories = {
                ch["chapter_id"]: self._summary_evidence.get(ch["chapter_id"], project_id=project_id)
                for ch in chapters
            }
            volume_memory = compose_volume_memory([
                (int(ch["chapter_number"]), memories[ch["chapter_id"]].text)
                for ch in chapters if memories[ch["chapter_id"]].text
            ])
            outline["volumes"].append({
                "volume_id": volume["volume_id"],
                "volume_number": volume["volume_number"],
                "title": volume["title"],
                "summary": volume_memory or None,
                "summary_status": "source_excerpt" if volume_memory else "unverified_summary",
                "summary_note": "仅使用已核对的正文摘录；可能只保留靠后章节，不代表完整卷综述。",
                "chapters": [
                    {
                        "chapter_id": ch["chapter_id"],
                        "chapter_number": ch["chapter_number"],
                        "title": ch["title"],
                        "word_count": ch["word_count"],
                        "status": ch["status"],
                        "summary": memories[ch["chapter_id"]].text or None,
                        "summary_status": memories[ch["chapter_id"]].reason or "source_excerpt",
                    }
                    for ch in chapters
                ],
            })

        return outline

    def query_chapter_content(
        self, project_id: str, chapter_number: int
    ) -> dict[str, Any]:
        """7. 查询章节正文。

        只返回已提交（status='committed'）的章节内容，
        草稿不是事实（规格最高原则 13）。
        """
        content = self._chapter_repo.get_committed_content(project_id, chapter_number)
        # 按章号点查，不再全取项目章节表：原来的写法两条分支各扫一遍全表，
        # 只为找出其中一行。百万字规模下那是把几百段摘要读两遍。
        chapter_info = self._chapter_repo.get_meta_by_number(project_id, chapter_number) or {}
        if content is None:
            if not chapter_info:
                return {"error": f"第 {chapter_number} 章不存在"}
            if chapter_info["status"] != "committed":
                return {"error": f"第 {chapter_number} 章尚未提交，暂无已提交正文",
                    "error_type": "chapter_not_committed", "chapter_id": chapter_info['chapter_id'],
                    "chapter_number": chapter_number, "status": chapter_info['status']}
            return {"error": f"第 {chapter_number} 章无正文内容"}

        memory = self._summary_evidence.get(chapter_info["chapter_id"], project_id=project_id)
        return {
            "chapter_number": chapter_number,
            "title": chapter_info.get("title"),
            "word_count": chapter_info.get("word_count"),
            "summary": memory.text or None,
            "summary_status": memory.reason or "source_excerpt",
            "content": content,
            "committed_at": chapter_info.get("committed_at"),
        }

    def query_redlines(self, project_id: str) -> dict[str, Any]:
        """8. 查询红线清单。

        返回项目内所有的红线（创作禁区），按生效范围分组。
        """
        records = self._bible_repo.list_by_type(project_id, "redline")

        grouped: dict[str, list[dict[str, Any]]] = {
            "global": [],
            "volume": [],
            "character": [],
            "plot": [],
        }

        for r in records:
            scope = r.payload.get("scope", "global")
            grouped.setdefault(scope, []).append({
                "redline_id": r.asset_id,
                "name": r.name,
                "summary": r.summary,
                "status": r.status,
                "scope": scope,
                "scope_ref_id": r.payload.get("scope_ref_id"),
                "applies_until_chapter": r.payload.get("applies_until_chapter"),
                "tags": list(r.tags),
            })

        return {"redlines_by_scope": grouped}

    def query_foreshadows(
        self, project_id: str, *, foreshadow_id: str | None = None
    ) -> dict[str, Any]:
        """查询伏笔；严格限定 `foreshadow`，不混入叙事线。"""
        if foreshadow_id:
            record = self._bible_repo.get(foreshadow_id)
            if not record or record.project_id != project_id or record.asset_type != "foreshadow":
                return {"error": "伏笔不存在。"}
            return {"foreshadow": self._asset_detail(record)}

        records = self._bible_repo.list_by_type(project_id, "foreshadow")
        if not records:
            return self._no_result("当前项目尚未录入伏笔。")
        return {"foreshadows": [self._asset_summary(record) for record in records]}

    def query_timeline(self, project_id: str) -> dict[str, Any]:
        """查询作者维护的时间线事件，不以 TruthEvent 代替。"""
        records = self._bible_repo.list_by_type(project_id, "timeline_event")
        if not records:
            return self._no_result("当前项目尚未录入时间线事件。")
        events = [self._asset_detail(record) for record in records]
        events.sort(
            key=lambda event: (
                event["payload"].get("timeline_position") is None,
                event["payload"].get("timeline_position", 0),
                event["name"],
            )
        )
        return {"timeline_events": events}

    def query_lorebook(self, project_id: str, *, keyword: str | None = None) -> dict[str, Any]:
        """查询 Lorebook 条目；空关键词列出项目内全部条目。"""
        entries = self._lorebook_repo.list_by_project(project_id)
        normalized = self._normalize_search_keyword(keyword)
        if keyword is not None and not normalized:
            return self._invalid_keyword("请输入至少一个文字或数字再查询 Lorebook。")
        if normalized:
            lowered = normalized.casefold()
            entries = [
                entry for entry in entries
                if lowered in entry["title"].casefold() or lowered in entry["content"].casefold()
            ]
        if not entries:
            return self._no_result("没有找到匹配的 Lorebook 条目，请换一个关键词再试。")
        return {"lorebook_entries": entries}

    def query_fulltext(self, project_id: str, keyword: str) -> dict[str, Any]:
        """全文检索章节；三字符起走 MATCH，短词由搜索模块安全回退 LIKE。"""
        normalized = self._normalize_search_keyword(keyword)
        if not normalized:
            return self._invalid_keyword("请输入至少一个文字或数字再进行全文检索。")

        hits = self._chapter_repo.search_fulltext(project_id, normalized)
        if not hits:
            return self._no_result("没有找到包含该关键词的已提交章节，请换一个关键词再试。")
        return {
            "query": normalized,
            "strategy": hits[0].strategy,
            "hits": [
                {
                    "chapter_id": hit.chapter_id,
                    "chapter_number": hit.chapter_number,
                    "title": hit.title,
                    "snippet": hit.snippet,
                    "rank": hit.rank,
                    "strategy": hit.strategy,
                }
                for hit in hits
            ],
        }

    @staticmethod
    def _asset_summary(record: Any) -> dict[str, Any]:
        return {
            "asset_id": record.asset_id,
            "name": record.name,
            "summary": record.summary,
            "status": record.status,
            "tags": list(record.tags),
        }

    @classmethod
    def _asset_detail(cls, record: Any) -> dict[str, Any]:
        return {**cls._asset_summary(record), "payload": record.payload}

    @staticmethod
    def _normalize_search_keyword(keyword: str | None) -> str:
        if keyword is None:
            return ""
        normalized = "".join(keyword.split())
        return normalized if any(char.isalnum() for char in normalized) else ""

    @staticmethod
    def _invalid_keyword(reason: str) -> dict[str, Any]:
        return {"available": False, "reason": reason, "kind": "invalid_query"}

    @staticmethod
    def _no_result(reason: str) -> dict[str, Any]:
        return {"available": False, "reason": reason, "kind": "no_result"}

    # ========================================================================
    # 空查询（4 类，Phase 5-8 产生）
    # ========================================================================

    def query_truth_events(self, project_id: str) -> dict[str, Any]:
        """9. 查询 TruthEvent（Phase 7 章节生成后回写产生）。

        Phase 5 无此数据，返回明确说明。
        """
        # Phase 5-8 无 TruthEvent 表，直接返回空查询说明
        return {
            "available": False,
            "reason": "该数据由章节生成与审校流程产出，当前项目尚无记录",
        }

    def query_review_findings(
        self, project_id: str, chapter_number: int | None = None
    ) -> dict[str, Any]:
        """10. 查询审校发现（Phase 8 审校工作流产生）。

        Phase 5 无此数据，返回明确说明。
        """
        # Phase 5-7 无审校工作流
        return {
            "available": False,
            "reason": "该数据由章节审校流程产出，当前项目尚无记录",
        }

    def query_run_logs_summary(
        self, project_id: str, *, run_id: str | None = None
    ) -> dict[str, Any]:
        """11. 查询运行日志摘要（Phase 9 Agent 运行日志产生）。

        Phase 5 无此数据，返回明确说明。
        """
        # Phase 5-8 无 Agent 运行日志表
        return {
            "available": False,
            "reason": "该数据由 Agent 运行流程产出，当前项目尚无记录",
        }

    def query_narrative_threads(
        self, project_id: str, *, thread_id: str | None = None
    ) -> dict[str, Any]:
        """12. 查询叙事线数据（部分字段 Phase 7+ 产生）。

        Phase 5 可能有 narrative_thread 资产，但部分字段（进度、完结章节等）
        需 Phase 7+ 章节生成后回写。若无任何叙事线资产，返回空查询说明。
        """
        if thread_id:
            record = self._bible_repo.get(thread_id)
            if not record or record.asset_type != "narrative_thread":
                return {"error": "叙事线不存在"}
            return {
                "thread_id": record.asset_id,
                "name": record.name,
                "summary": record.summary,
                "status": record.status,
                "tags": list(record.tags),
                "payload": record.payload,
                "note": "部分字段（进度、完结章节等）由章节生成后回写，当前可能为空",
            }

        records = self._bible_repo.list_by_type(project_id, "narrative_thread")
        if not records:
            return {
                "available": False,
                "reason": "该数据由章节生成与审校流程产出，当前项目尚无记录",
            }

        return {
            "narrative_threads": [
                {
                    "thread_id": r.asset_id,
                    "name": r.name,
                    "summary": r.summary,
                    "status": r.status,
                    "tags": list(r.tags),
                }
                for r in records
            ],
            "note": "部分字段（进度、完结章节等）由章节生成后回写，当前可能为空",
        }
