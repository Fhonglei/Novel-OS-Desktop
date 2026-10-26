"""测试 ChatQueryService 的 12 类只读查询。
验证点：
1. 基础查询（8 类）返回正确的数据结果
2. 空查询（4 类）返回明确的中文说明
3. 全部查询走 Repository，不直接查库
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from database.repositories import (
    BibleRepository,
    ChapterRepository,
    FactRepository,
    ProjectRepository,
)
from database.state_manager import StateManager
from services.chat_query_service import ChatQueryService
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_project,
    make_test_db,
    make_volume,
)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    """创建测试数据库。"""
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def query_service(db: Database) -> ChatQueryService:
    """构造查询服务。"""
    return ChatQueryService(
        project_repo=ProjectRepository(db),
        bible_repo=BibleRepository(db),
        chapter_repo=ChapterRepository(db),
        fact_repo=FactRepository(db),
    )


@pytest.fixture
def state_manager(db: Database) -> StateManager:
    """State Manager fixture for data setup."""
    return StateManager(db)


@pytest.fixture
def sample_project(db: Database, state_manager: StateManager) -> str:
    """创建一个包含完整数据的测试项目。"""
    # 1. 创建项目
    project_id = make_project(
        db,
        title="测试小说",
        genre="玄幻",
        chapter_target_words=3000,
        chapter_word_tolerance=0.20,
    )

    # 2. 创建卷和章节
    volume_id = make_volume(db, project_id, number=1, title="第一卷")
    chapter_id = make_chapter(
        db,
        project_id,
        volume_id,
        number=1,
        title="第一章",
        content="这是第一章的内容。",
        status="committed",
    )

    # 3. 创建角色（使用 State Manager 确保 canon 状态）
    char_id = make_asset(
        db,
        project_id,
        asset_type="character",
        name="林烬",
        payload={
            "description": "主角，剑修",
            "age": "25岁",
            "background": "来自东海林家",
        },
        status="candidate",
    )
    state_manager.promote_asset_to_canon(char_id, confirmed_by="user")

    # 4. 创建地点
    loc_id = make_asset(
        db,
        project_id,
        asset_type="location",
        name="青云峰",
        payload={
            "description": "宗门主峰",
            "features": "云雾缭绕",
        },
        status="candidate",
    )
    state_manager.promote_asset_to_canon(loc_id, confirmed_by="user")

    # 5. 创建物品
    item_id = make_asset(
        db,
        project_id,
        asset_type="item",
        name="玄铁剑",
        payload={
            "description": "林烬的佩剑",
            "properties": "锋利无比",
        },
        status="candidate",
    )
    state_manager.promote_asset_to_canon(item_id, confirmed_by="user")

    # 6. 创建红线
    redline_id = make_asset(
        db,
        project_id,
        asset_type="redline",
        name="主角不能使用禁术",
        payload={
            "description": "禁术会损害根基",
            "severity": "high",
        },
        status="candidate",
    )
    state_manager.promote_asset_to_canon(redline_id, confirmed_by="user")

    return project_id


class TestBasicQueries:
    """测试 8 类基础查询（有数据）。"""

    def test_query_project_info(
        self, query_service: ChatQueryService, sample_project: str
    ) -> None:
        """1. 查询项目基本信息。"""
        result = query_service.query_project_info(sample_project)

        assert "error" not in result
        assert result["project_id"] == sample_project
        assert result["title"] == "测试小说"
        assert result["genre"] == "玄幻"
        assert "stats" in result
        assert result["stats"]["volume_count"] == 1
        assert result["stats"]["chapter_count"] == 1

    def test_query_creation_params(
        self, query_service: ChatQueryService, sample_project: str
    ) -> None:
        """2. 查询创作参数。"""
        result = query_service.query_creation_params(sample_project)

        assert "error" not in result
        assert result["project_id"] == sample_project
        assert result["genre"] == "玄幻"
        assert result["chapter_target_words"] == 3000
        assert result["pov_mode"] == "third_limited"

    def test_query_characters_list(
        self,
        query_service: ChatQueryService,
        sample_project: str,
        state_manager: StateManager,
    ) -> None:
        """3. 查询角色列表。"""
        # 创建测试角色
        state_manager.create_asset(
            project_id=sample_project,
            asset_type="character",
            name="测试角色",
            summary="测试用角色",
            payload={"age": 25, "occupation": "剑客"},
            status="canon",
            confirmed_by="user",
        )

        result = query_service.query_characters(sample_project)

        assert "error" not in result
        assert "characters" in result
        assert len(result["characters"]) >= 1
        assert any(ch["name"] == "测试角色" for ch in result["characters"])

    def test_query_character_detail(
        self,
        query_service: ChatQueryService,
        sample_project: str,
        state_manager: StateManager,
    ) -> None:
        """3. 查询单个角色详情。"""
        asset_id = state_manager.create_asset(
            project_id=sample_project,
            asset_type="character",
            name="详情测试角色",
            summary="用于测试详情查询",
            payload={"age": 30, "skill": "剑术"},
            status="canon",
            confirmed_by="user",
        )

        result = query_service.query_characters(sample_project, character_id=asset_id)

        assert "error" not in result
        assert result["character_id"] == asset_id
        assert result["name"] == "详情测试角色"
        assert "payload" in result
        assert result["payload"]["age"] == 30

    def test_query_locations_list(
        self,
        query_service: ChatQueryService,
        sample_project: str,
        state_manager: StateManager,
    ) -> None:
        """4. 查询地点列表。"""
        state_manager.create_asset(
            project_id=sample_project,
            asset_type="location",
            name="测试城池",
            summary="测试用地点",
            payload={"type": "城市", "population": 100000},
            status="canon",
            confirmed_by="user",
        )

        result = query_service.query_locations(sample_project)

        assert "error" not in result
        assert "locations" in result
        assert len(result["locations"]) >= 1
        assert any(loc["name"] == "测试城池" for loc in result["locations"])

    def test_query_location_detail(
        self,
        query_service: ChatQueryService,
        sample_project: str,
        state_manager: StateManager,
    ) -> None:
        """4. 查询单个地点详情。"""
        asset_id = state_manager.create_asset(
            project_id=sample_project,
            asset_type="location",
            name="详情测试地点",
            summary="用于测试详情查询",
            payload={"type": "山脉", "height": 3000},
            status="canon",
            confirmed_by="user",
        )

        result = query_service.query_locations(sample_project, location_id=asset_id)

        assert "error" not in result
        assert result["location_id"] == asset_id
        assert result["name"] == "详情测试地点"
        assert result["payload"]["type"] == "山脉"

    def test_query_items_list(
        self,
        query_service: ChatQueryService,
        sample_project: str,
        state_manager: StateManager,
    ) -> None:
        """5. 查询物品列表。"""
        state_manager.create_asset(
            project_id=sample_project,
            asset_type="item",
            name="测试法宝",
            summary="测试用物品",
            payload={"type": "法宝", "power": "强大"},
            status="canon",
            confirmed_by="user",
        )

        result = query_service.query_items(sample_project)

        assert "error" not in result
        assert "items" in result
        assert len(result["items"]) >= 1
        assert any(item["name"] == "测试法宝" for item in result["items"])

    def test_query_item_detail(
        self,
        query_service: ChatQueryService,
        sample_project: str,
        state_manager: StateManager,
    ) -> None:
        """5. 查询单个物品详情。"""
        asset_id = state_manager.create_asset(
            project_id=sample_project,
            asset_type="item",
            name="详情测试物品",
            summary="用于测试详情查询",
            payload={"type": "武器", "material": "玄铁"},
            status="canon",
            confirmed_by="user",
        )

        result = query_service.query_items(sample_project, item_id=asset_id)

        assert "error" not in result
        assert result["item_id"] == asset_id
        assert result["name"] == "详情测试物品"
        assert result["payload"]["type"] == "武器"

    def test_query_outline(
        self, query_service: ChatQueryService, sample_project: str
    ) -> None:
        """6. 查询大纲（三级结构）。"""
        result = query_service.query_outline(sample_project)

        assert "error" not in result
        assert "project_id" in result
        assert "volumes" in result
        assert len(result["volumes"]) == 1
        assert result["volumes"][0]["title"] == "第一卷"
        assert len(result["volumes"][0]["chapters"]) == 1

    def test_query_chapter_content(
        self, query_service: ChatQueryService, sample_project: str, db: Database
    ) -> None:
        """7. 查询章节正文。"""
        # 通过 Repository 获取章节
        chapter_repo = ChapterRepository(db)
        chapters = chapter_repo.list_by_project(sample_project)
        assert len(chapters) > 0, "应该至少有一个章节"
        chapter_number = chapters[0]["chapter_number"]

        result = query_service.query_chapter_content(sample_project, chapter_number)

        assert "error" not in result
        assert result["chapter_number"] == chapter_number
        assert result["title"] == "第一章"
        assert result["content"] == "这是第一章的内容。"

    def test_uncommitted_content_is_not_exposed_as_fact(self, query_service, sample_project, db):
        db.execute("UPDATE chapters SET status='drafting',draft_content='尚未确认的合成草稿' WHERE project_id=?",(sample_project,))
        result=query_service.query_chapter_content(sample_project,1)
        assert result['error_type']=='chapter_not_committed'
        assert result['chapter_id'] and result['status']=='drafting'
        assert 'content' not in result and 'draft_content' not in result

    def test_query_redlines(
        self, query_service: ChatQueryService, sample_project: str
    ) -> None:
        """8. 查询红线清单。"""
        result = query_service.query_redlines(sample_project)

        assert "error" not in result
        assert "redlines_by_scope" in result
        # 检查 global scope 中有红线
        assert len(result["redlines_by_scope"]["global"]) >= 1
        assert any(
            r["name"] == "主角不能使用禁术"
            for r in result["redlines_by_scope"]["global"]
        )


class TestEmptyQueries:
    """测试 4 类空查询（Phase 5 无数据）。"""

    def test_query_truth_events_empty(
        self, query_service: ChatQueryService, sample_project: str
    ) -> None:
        """9. 查询 TruthEvent（Phase 7 产生）。"""
        result = query_service.query_truth_events(sample_project)

        assert result["available"] is False
        assert "reason" in result
        assert "章节生成" in result["reason"] or "审校流程" in result["reason"]

    def test_query_review_findings_empty(
        self, query_service: ChatQueryService, sample_project: str
    ) -> None:
        """10. 查询审校发现（Phase 8 产生）。"""
        result = query_service.query_review_findings(sample_project)

        assert result["available"] is False
        assert "reason" in result
        assert "审校" in result["reason"]

    def test_query_run_logs_empty(
        self, query_service: ChatQueryService, sample_project: str
    ) -> None:
        """11. 查询运行日志摘要（Phase 9 产生）。"""
        result = query_service.query_run_logs_summary(sample_project)

        assert result["available"] is False
        assert "reason" in result
        assert "运行日志" in result["reason"] or "Agent" in result["reason"]

    def test_query_narrative_threads_empty(
        self, query_service: ChatQueryService, sample_project: str
    ) -> None:
        """12. 查询叙事线数据（部分字段 Phase 7+ 产生）。"""
        result = query_service.query_narrative_threads(sample_project)

        assert result["available"] is False
        assert "reason" in result
        # 可能返回通用说明或特定说明
        assert ("章节生成" in result["reason"] or "审校流程" in result["reason"] or
                "叙事线" in result["reason"] or "后续流程" in result["reason"])
