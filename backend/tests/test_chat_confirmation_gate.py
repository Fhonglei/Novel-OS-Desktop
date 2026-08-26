"""测试确认闸门机制。

规格依据：
- 第 4.3 节：10 类可触发操作全部需用户确认。
- 第 4.4 节：不得绕过 ActionRequest 直接写库。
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
def action_service(db: Database, state_mgr: StateManager) -> ChatActionService:
    """ChatActionService 实例。"""
    return ChatActionService(db, state_mgr)


@pytest.fixture
def project_id(db: Database) -> str:
    """测试项目 ID。"""
    return make_project(db, title="测试项目")


# ============================================================================
# 确认闸门测试
# ============================================================================


def test_state_manager_allows_direct_write_but_requires_confirmation(
    state_mgr: StateManager, project_id: str
) -> None:
    """State Manager 本身不阻止写入，但写 Canon 需要 confirmed_by。

    State Manager 是数据层，服务于对话模式和创作模式。它不做模式检查，
    但通过 confirmed_by 参数强制写入来源的可追溯性。

    对话模式的闸门在 ChatActionService 层：所有写操作必须先创建
    action_request，确认后才执行。
    """
    # State Manager 允许创建 candidate（不需要 confirmed_by）
    asset_id = state_mgr.create_asset(
        project_id=project_id,
        asset_type="character",
        name="张三",
        payload={"description": "测试角色"},
        status="candidate",
    )
    assert asset_id is not None

    # 提升到 Canon 需要 confirmed_by='user' 或 'import'
    state_mgr.promote_asset_to_canon(asset_id, confirmed_by="user")

    # 验证已提升
    row = state_mgr._db.query_one(
        "SELECT status FROM bible_assets WHERE asset_id = ?", (asset_id,)
    )
    assert row["status"] == "canon"


def test_action_service_enforces_confirmation(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """ChatActionService 强制走确认流程。

    所有写操作必须：
    1. 先创建 action_request (status=pending)
    2. 用户确认 (status=confirmed)
    3. 调用 execute_action() 执行

    跳过任何一步都会失败。
    """
    # 1. 创建 action_request
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary="创建角色「李四」的设定提案",
        payload={"asset_type": "character", "name": "李四"},
    )

    # 2. 未确认时执行失败
    with pytest.raises(CanonWriteError, match="尚未确认"):
        action_service.execute_action(request_id)

    # 3. 确认后可以执行
    state_mgr.confirm_action_request(request_id)
    result = action_service.execute_action(request_id)
    assert result["success"] is True

    # 4. 已执行的请求不可重复执行
    with pytest.raises(CanonWriteError, match="已执行过"):
        action_service.execute_action(request_id)


def test_cannot_skip_pending_status(
    state_mgr: StateManager, project_id: str
) -> None:
    """不能跳过 pending 状态直接执行。

    action_request 的状态流转由数据库触发器守护（迁移 006）：
    - 只能插入 pending
    - pending -> confirmed / rejected
    - confirmed -> executed / rejected
    - rejected 和 executed 是终态

    尝试直接插入 confirmed 或 executed 会被触发器拒绝。
    """
    # 尝试直接插入 confirmed 状态的请求
    with pytest.raises(Exception):  # IntegrityError from trigger
        state_mgr._db.execute(
            """
            INSERT INTO chat_action_requests
                (request_id, project_id, action_type, status, payload, summary, created_at)
            VALUES (?, ?, ?, 'confirmed', '{}', '测试', datetime('now'))
            """,
            ("test_req_1", project_id, "create_candidate_proposal"),
        )

    # 尝试直接插入 executed 状态的请求
    with pytest.raises(Exception):  # IntegrityError from trigger
        state_mgr._db.execute(
            """
            INSERT INTO chat_action_requests
                (request_id, project_id, action_type, status, payload, summary, created_at)
            VALUES (?, ?, ?, 'executed', '{}', '测试', datetime('now'))
            """,
            ("test_req_2", project_id, "create_candidate_proposal"),
        )


def test_confirmation_gate_full_lifecycle(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """完整的确认闸门生命周期。

    1. Agent 输出卡片
    2. 服务层创建 action_request (pending)
    3. 前端展示确认界面
    4. 用户点确认 (confirmed)
    5. 服务层执行 (executed)
    """
    # 1-2. 创建请求
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_plan_proposal",
        summary="保存剧情方案为 Plan",
        payload={"content": "第5章的剧情安排"},
    )

    # 验证初始状态
    row = state_mgr._db.query_one(
        "SELECT status, confirmed_at, executed_at FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "pending"
    assert row["confirmed_at"] is None
    assert row["executed_at"] is None

    # 3-4. 用户确认
    state_mgr.confirm_action_request(request_id)
    row = state_mgr._db.query_one(
        "SELECT status, confirmed_at, executed_at FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "confirmed"
    assert row["confirmed_at"] is not None
    assert row["executed_at"] is None

    # 5. 执行
    result = action_service.execute_action(request_id)
    assert result["success"] is True

    row = state_mgr._db.query_one(
        "SELECT status, executed_at FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "executed"
    assert row["executed_at"] is not None


def test_rejection_prevents_execution(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """用户拒绝后，请求不可执行。"""
    # 创建请求
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary="创建角色「王五」的设定提案",
        payload={"asset_type": "character", "name": "王五"},
    )

    # 用户拒绝
    state_mgr.reject_action_request(request_id, reason="用户不认可这个角色设定")

    # 尝试执行失败
    with pytest.raises(CanonWriteError, match="已被拒绝"):
        action_service.execute_action(request_id)

    # 验证状态
    row = state_mgr._db.query_one(
        "SELECT status, reject_reason FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "rejected"
    assert row["reject_reason"] == "用户不认可这个角色设定"


def test_cannot_confirm_twice(state_mgr: StateManager, project_id: str) -> None:
    """不能重复确认同一个请求。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="open_canon_confirm_ui",
        summary="打开 Canon 变更确认界面",
        payload={"chapter_id": "ch001"},
    )

    # 第一次确认
    state_mgr.confirm_action_request(request_id)

    # 第二次确认失败（当前状态已是 confirmed）
    with pytest.raises(CanonWriteError, match="无法确认"):
        state_mgr.confirm_action_request(request_id)


def test_can_reject_after_confirm(state_mgr: StateManager, project_id: str) -> None:
    """用户确认后还可以拒绝（后悔机制）。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_plan_proposal",
        summary="测试确认后拒绝",
        payload={"content": "测试内容"},
    )

    # 先确认
    state_mgr.confirm_action_request(request_id)
    row = state_mgr._db.query_one(
        "SELECT status FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "confirmed"

    # 后悔，拒绝
    state_mgr.reject_action_request(request_id, reason="用户改主意了")
    row = state_mgr._db.query_one(
        "SELECT status FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "rejected"


def test_cannot_reject_after_execution(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """已执行的请求不可拒绝。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="open_canon_confirm_ui",
        summary="测试执行后拒绝",
        payload={"chapter_id": "ch001"},
    )

    # 确认并执行
    state_mgr.confirm_action_request(request_id)
    action_service.execute_action(request_id)

    # 尝试拒绝已执行的请求
    with pytest.raises(CanonWriteError, match="已被处理过"):
        state_mgr.reject_action_request(request_id, reason="想反悔")
