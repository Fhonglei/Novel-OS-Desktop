"""测试 ContextBuilder 的对话模式（chapter_id=None）。

对话模式下：
- chapter_id=None，不加载章节特定上下文
- 红线按 current_progress_chapter 解析
- 章节目标缺失时记 no_data
- 对话历史不混入 sections
"""

from __future__ import annotations

import pytest
from pathlib import Path

from database.connection import Database
from schemas.context import ContextSourceType
from services.context_builder import ContextBuilder
from tests.conftest_db import make_asset, make_project, make_test_db


@pytest.fixture
def db(tmp_path: Path) -> Database:
    """创建临时测试数据库。"""
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def project_id(db: Database) -> str:
    """创建测试项目，current_progress_chapter=5。"""
    return make_project(
        db=db,
        title="测试项目",
        current_progress_chapter=5,
    )


@pytest.fixture
def builder(db: Database) -> ContextBuilder:
    """创建 ContextBuilder 实例。"""
    return ContextBuilder(db)


class TestContextBuilderChat:
    """测试对话模式的 ContextPacket 构建。"""

    def test_build_for_chat_basic(
        self, builder: ContextBuilder, project_id: str
    ) -> None:
        """基本测试：chapter_id=None，正常返回 ContextPacket。"""
        packet = builder.build_for_chat(
            project_id=project_id,
            persist=False,
            use_cache=False,
        )

        assert packet.chapter_id is None
        assert packet.project_id == project_id

    def test_redline_uses_current_progress_chapter(
        self, builder: ContextBuilder, project_id: str, db: Database
    ) -> None:
        """红线按当前进度章号解析（从 project.current_progress_chapter）。"""
        # 创建一条适用范围为"第 10 章之前"的红线
        make_asset(
            db=db,
            project_id=project_id,
            asset_type="redline",
            name="测试红线",
            payload={
                "statement": "禁止 XXX",
                "applies_until_chapter": 10,
                "scope": "global",
            },
            status="canon",
        )

        # current_progress_chapter=5，第 5 章 < 10，红线应该生效
        packet = builder.build_for_chat(
            project_id=project_id,
            persist=False,
            use_cache=False,
        )

        # 检查红线是否注入
        redline_sections = [
            s for s in packet.sections if s.source_type == ContextSourceType.REDLINE
        ]
        assert len(redline_sections) == 1
        assert "禁止 XXX" in redline_sections[0].content  # 检查 statement 内容
        assert "第 5 章" in redline_sections[0].content  # 显示当前章号

    def test_chapter_target_missing_marks_no_data(
        self, builder: ContextBuilder, project_id: str, db: Database
    ) -> None:
        """章节目标缺失时，ContextPacket 中应标记 no_data。"""
        # current_progress_chapter=5，但不创建对应的章节目标
        packet = builder.build_for_chat(
            project_id=project_id,
            persist=False,
            use_cache=False,
        )

        # 检查 source_manifest 中 CHAPTER_GOAL 被标记为 no_data
        chapter_goal_entries = [
            entry for entry in packet.source_manifest
            if entry.source_type == ContextSourceType.CHAPTER_GOAL
        ]
        assert len(chapter_goal_entries) == 1
        assert chapter_goal_entries[0].excluded_reason == "no_data"

    def test_chat_history_not_in_sections(
        self, builder: ContextBuilder, project_id: str
    ) -> None:
        """对话历史不应混入 sections（sections 只含 11.2 规定的十类）。"""
        recent_turns = [
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": "你好，有什么可以帮你的？"},
        ]

        packet = builder.build_for_chat(
            project_id=project_id,
            recent_turns=recent_turns,
            persist=False,
            use_cache=False,
        )

        # 检查 sections 中不包含对话历史
        for section in packet.sections:
            assert "你好" not in section.content
            assert "有什么可以帮你的" not in section.content

        # 对话历史应该在独立字段中（如果实现了的话）
        # 这里只验证不在 sections 中即可
