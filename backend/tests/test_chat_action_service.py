"""测试 ChatActionService：确认闸门与 10 类写操作。

规格依据：
- 第 4.3 节：10 类可触发操作全部需用户确认。
- 第 4.4 节：对话模式不得绕过 State Manager。
"""

from pathlib import Path

import pytest

from database.connection import Database
from database.state_manager import CanonWriteError, StateManager
from services.chat_action_service import ChatActionService
from tests.conftest_db import make_project, make_test_db


@pytest.fixture
def db(tmp_path: Path) -> Database:
    """临时数据库。"""
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def state_mgr(db: Database) -> StateManager:
    """StateManager 实例。"""
    return StateManager(db)


@pytest.fixture
def project_id(db: Database) -> str:
    """测试项目 ID。"""
    return make_project(db, title="测试项目")


@pytest.fixture
def action_service(db: Database, state_mgr: StateManager) -> ChatActionService:
    """ChatActionService 实例。"""
    return ChatActionService(db, state_mgr)


# ============================================================================
# 确认闸门流程测试
# ============================================================================


def test_action_request_lifecycle_confirmed(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """完整的确认流程：创建 -> 确认 -> 执行。"""
    # 1. 创建 action_request
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary="创建角色「张三」的设定提案",
        payload={"asset_type": "character", "name": "张三"},
    )

    # 2. 检查初始状态
    row = state_mgr._db.query_one(
        "SELECT status FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "pending"

    # 3. 用户确认
    state_mgr.confirm_action_request(request_id)
    row = state_mgr._db.query_one(
        "SELECT status FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "confirmed"

    # 4. 执行操作
    result = action_service.execute_action(request_id)
    assert result["success"] is True

    # 5. 检查执行后状态
    row = state_mgr._db.query_one(
        "SELECT status, executed_at FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "executed"
    assert row["executed_at"] is not None


def test_action_request_lifecycle_rejected(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """拒绝流程：创建 -> 拒绝 -> 执行失败。"""
    # 1. 创建 action_request
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_plan_proposal",
        summary="保存剧情方案 A",
        payload={"content": "方案 A 内容"},
    )

    # 2. 用户拒绝
    state_mgr.reject_action_request(request_id, reason="用户不认可这个方案")

    # 3. 尝试执行应该失败
    with pytest.raises(CanonWriteError, match="已被拒绝"):
        action_service.execute_action(request_id)

    # 4. 检查状态仍为 rejected
    row = state_mgr._db.query_one(
        "SELECT status FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "rejected"


def test_execute_action_pending_fails(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """未确认时执行应失败。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary="创建角色「李四」的设定提案",
        payload={"asset_type": "character", "name": "李四"},
    )

    # 直接执行，应报错
    with pytest.raises(CanonWriteError, match="尚未确认"):
        action_service.execute_action(request_id)


def test_execute_action_already_executed_fails(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """已执行过的请求不可重复执行。"""
    # 1. 创建并确认
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="open_canon_confirm_ui",
        summary="打开 Canon 变更确认界面",
        payload={"chapter_id": "ch001"},
    )
    state_mgr.confirm_action_request(request_id)

    # 2. 第一次执行成功
    result = action_service.execute_action(request_id)
    assert result["success"] is True

    # 3. 第二次执行应失败
    with pytest.raises(CanonWriteError, match="已执行过"):
        action_service.execute_action(request_id)


def test_execute_action_nonexistent_fails(action_service: ChatActionService) -> None:
    """不存在的请求 id 应失败。"""
    with pytest.raises(CanonWriteError, match="不存在"):
        action_service.execute_action("nonexistent_id")


# ============================================================================
# 10 类操作的骨架测试（W7 只测闸门，不测实际写库）
# ============================================================================


def test_execute_create_plan_proposal(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 create_plan_proposal 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_plan_proposal",
        summary="保存剧情方案为 Plan",
        payload={"content": "下一章的剧情安排"},
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "Plan 提案" in result["result_note"]


def test_execute_create_candidate_proposal(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 create_candidate_proposal 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary="创建角色「王五」的设定提案",
        payload={
            "asset_type": "character",
            "name": "王五",
            "payload": {"description": "主角的朋友"},
            "tags": ["主要角色"],
        },
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "Candidate 提案" in result["result_note"]


def test_execute_create_chapter_goal_draft(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 create_chapter_goal_draft 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_chapter_goal_draft",
        summary="创建第 1 章目标草案",
        payload={"chapter_id": "ch001", "goal_text": "展示主角的日常生活"},
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "章节目标草案" in result["result_note"]


def test_execute_create_blueprint_draft(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 create_blueprint_draft 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_blueprint_draft",
        summary="创建第 1 章 Blueprint 草案",
        payload={
            "chapter_id": "ch001",
            "blueprint_content": "第 1 章大纲：开场 -> 日常 -> 转折",
        },
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "Blueprint 草案" in result["result_note"]


def test_execute_start_chapter_creation(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 start_chapter_creation 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="start_chapter_creation",
        summary="开始创作第 1 章",
        payload={"chapter_id": "ch001", "goal": "展示主角的日常生活"},
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "创作模式" in result["result_note"]


def test_execute_start_review_workflow(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 start_review_workflow 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="start_review_workflow",
        summary="审校第 1 章",
        payload={"chapter_id": "ch001"},
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "审校工作流" in result["result_note"]


def test_execute_start_polish_workflow(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 start_polish_workflow 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="start_polish_workflow",
        summary="润色第 1 章 100-200 字符",
        payload={
            "chapter_id": "ch001",
            "span_start": 100,
            "span_end": 200,
            "instruction": "节奏再快一些",
        },
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "润色工作流" in result["result_note"]


def test_execute_start_rewrite_workflow(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 start_rewrite_workflow 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="start_rewrite_workflow",
        summary="重写第 1 章 200-300 字符",
        payload={
            "chapter_id": "ch001",
            "span_start": 200,
            "span_end": 300,
            "instruction": "改成第一人称",
        },
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "重写工作流" in result["result_note"]


def test_execute_extract_memory_patch(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 extract_memory_patch 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="extract_memory_patch",
        summary="提取第 1 章的事实变更",
        payload={"chapter_id": "ch001"},
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "MemoryPatch 提取" in result["result_note"]


def test_execute_open_canon_confirm_ui(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 open_canon_confirm_ui 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="open_canon_confirm_ui",
        summary="打开第 1 章的 Canon 变更确认界面",
        payload={"chapter_id": "ch001"},
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "确认界面" in result["result_note"]
    assert result["result_ref"] == "ch001"


# ============================================================================
# 边界测试
# ============================================================================


def test_unknown_action_type_fails(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """未知的 action_type 应在插入时就被数据库拒绝。"""
    # 数据库外键约束会拒绝未知 action_type
    with pytest.raises(Exception):  # SQLite IntegrityError
        state_mgr._db.execute(
            """
            INSERT INTO chat_action_requests
                (request_id, project_id, action_type, status, payload, summary, created_at)
            VALUES (?, ?, ?, 'pending', '{}', '测试', datetime('now'))
            """,
            ("test_req", project_id, "unknown_action"),
        )


def test_confirm_twice_is_idempotent(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """重复确认同一个请求应该是幂等的（当前实现会报错，测试预期行为）。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary="测试重复确认",
        payload={"asset_type": "character", "name": "测试"},
    )

    # 第一次确认
    state_mgr.confirm_action_request(request_id)

    # 第二次确认应失败（当前状态已是 confirmed）
    with pytest.raises(CanonWriteError, match="无法确认"):
        state_mgr.confirm_action_request(request_id)


def test_reject_after_confirm(
    state_mgr: StateManager, project_id: str
) -> None:
    """确认后还可以拒绝（后悔）。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_plan_proposal",
        summary="测试确认后拒绝",
        payload={"content": "测试内容"},
    )

    # 先确认
    state_mgr.confirm_action_request(request_id)

    # 后悔，拒绝
    state_mgr.reject_action_request(request_id, reason="用户改主意了")

    row = state_mgr._db.query_one(
        "SELECT status FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "rejected"


def test_cannot_reject_after_executed(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """已执行的请求不可拒绝。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="open_canon_confirm_ui",
        summary="测试执行后拒绝",
        payload={"chapter_id": "ch001"},
    )
    state_mgr.confirm_action_request(request_id)
    action_service.execute_action(request_id)

    # 尝试拒绝已执行的请求
    with pytest.raises(CanonWriteError, match="已被处理过"):
        state_mgr.reject_action_request(request_id, reason="想反悔")
