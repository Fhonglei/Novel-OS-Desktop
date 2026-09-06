"""对话会话的写入与只读访问（迁移 006 + State Manager + ChatRepository）。

规格依据：
- 第 4 章开头：对话模式与创作模式必须历史独立、状态独立、权限独立、
  可切换、可分别清空。**这是本阶段最容易漏的一条**，因此本文件用
  独立的一节逐条断言。
- 第 4.3 节：10 类可触发操作全部需用户确认，不得直接落库。
- 第 4.4 节：不得绕过 State Manager。
- 第 26.4 节：8 个对话接口的数据层支撑。

数据库层的闸门行为在 `test_migrations.py::TestChatActionGate`；
本文件断言的是应用层 API 的行为。两处都要有：触发器保证「绕过服务层
也拦得住」，服务层保证「正常调用路径给出的是中文可懂的错误」。

测试数据一律用中性占位符（角色A、势力甲、条目X）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from database.repositories import ChatRepository
from database.state_manager import CanonWriteError, StateManager
from tests.conftest_db import make_project, make_test_db


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def state(db: Database) -> StateManager:
    return StateManager(db)


@pytest.fixture
def repo(db: Database) -> ChatRepository:
    return ChatRepository(db)


@pytest.fixture
def project(db: Database) -> str:
    return make_project(db, title="项目甲")


class TestModeIsolation:
    """规格第 4 章开头三句：历史独立、状态独立、权限独立、可切换、可分别清空。

    这一节是本 Phase 的核心约束，不在任何小节标题之下，最容易漏。
    """

    def test_histories_do_not_mix(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        """两个模式的消息在任何查询里都不相遇。"""
        chat = state.create_chat_session(project_id=project, mode="chat")
        create = state.create_chat_session(project_id=project, mode="create")

        state.append_chat_message(session_id=chat, role="user", content="条目X 是什么")
        state.append_chat_message(session_id=chat, role="assistant", content="条目X 的说明")
        state.append_chat_message(session_id=create, role="user", content="创作下一章")

        assert repo.count_messages(project, mode="chat") == 2
        assert repo.count_messages(project, mode="create") == 1

        chat_messages = repo.list_messages(chat)
        assert all(m["session_id"] == chat for m in chat_messages)
        assert len(chat_messages) == 2

    def test_sessions_are_listed_per_mode(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        state.create_chat_session(project_id=project, mode="chat")
        state.create_chat_session(project_id=project, mode="chat")
        state.create_chat_session(project_id=project, mode="create")

        assert repo.count_sessions(project, mode="chat") == 2
        assert repo.count_sessions(project, mode="create") == 1
        assert len(repo.list_sessions(project, mode="create")) == 1

    def test_clearing_one_mode_leaves_the_other_intact(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        """「可分别清空」：清对话模式，创作模式一条不动。"""
        chat = state.create_chat_session(project_id=project, mode="chat")
        create = state.create_chat_session(project_id=project, mode="create")
        state.append_chat_message(session_id=chat, role="user", content="条目X")
        state.append_chat_message(session_id=chat, role="assistant", content="说明")
        state.append_chat_message(session_id=create, role="user", content="创作下一章")

        removed = state.clear_chat_history(project_id=project, mode="chat")

        assert removed == 2
        assert repo.count_messages(project, mode="chat") == 0
        assert repo.count_messages(project, mode="create") == 1

    def test_clearing_keeps_session_row_with_timestamp(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        """会话行保留并记下清空时点：用户该看到「这里曾有对话」。"""
        chat = state.create_chat_session(project_id=project, mode="chat")
        state.append_chat_message(session_id=chat, role="user", content="条目X")

        state.clear_chat_history(project_id=project, mode="chat")

        session = repo.get_session(chat)
        assert session is not None
        assert session["cleared_at"] is not None
        assert session["last_message_at"] is None

    def test_switching_mode_means_new_session(
        self, state: StateManager, db: Database, project: str
    ) -> None:
        """「可切换」的实现是换 session，不是改同一行的 mode。"""
        chat = state.create_chat_session(project_id=project, mode="chat")
        with pytest.raises(Exception, match="会话模式不可变更"):
            db.execute(
                "UPDATE chat_sessions SET mode='create' WHERE session_id = ?", (chat,)
            )

    def test_clearing_preserves_action_request_audit(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        """清空历史不该带走审计记录。

        单据对应库里真实存在的资产，「这条设定当初是谁批准的」
        不能因为用户清了聊天记录就查不到。
        """
        chat = state.create_chat_session(project_id=project, mode="chat")
        request_id = state.create_action_request(
            project_id=project, session_id=chat,
            action_type="create_plan_proposal", summary="把条目X存为 Plan 提案",
        )

        state.clear_chat_history(project_id=project, mode="chat")

        assert repo.get_action_request(request_id) is not None


class TestMessageAppend:
    def test_seq_increments_within_session(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        session = state.create_chat_session(project_id=project, mode="chat")
        for _ in range(3):
            state.append_chat_message(session_id=session, role="user", content="条目X")

        assert [m["seq"] for m in repo.list_messages(session)] == [1, 2, 3]

    def test_seq_is_per_session(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        first = state.create_chat_session(project_id=project, mode="chat")
        second = state.create_chat_session(project_id=project, mode="chat")
        state.append_chat_message(session_id=first, role="user", content="条目X")
        state.append_chat_message(session_id=second, role="user", content="条目Y")

        assert repo.list_messages(first)[0]["seq"] == 1
        assert repo.list_messages(second)[0]["seq"] == 1

    def test_cards_are_written_with_message(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        session = state.create_chat_session(project_id=project, mode="chat")
        message_id = state.append_chat_message(
            session_id=session, role="assistant", content="给你几个选择",
            cards=[
                {"card_type": "view_character", "title": "查看角色A详情"},
                {"card_type": "save_as_plan", "title": "保存为 Plan",
                 "requires_confirmation": True, "payload": {"target": "条目X"}},
            ],
        )

        cards = repo.list_cards(message_id)
        assert [c["position"] for c in cards] == [0, 1]
        assert cards[0]["requires_confirmation"] == 0
        assert cards[1]["requires_confirmation"] == 1
        # 读出来的是契约形状：参数提到顶层，`payload` 那一列不外露。
        # 原先这里断言的是 `"条目X" in cards[1]["payload"]`（payload 是 JSON
        # 字符串），但前端读的是顶层字段——两边不同形，卡刷新后就成了死钮。
        assert cards[1]["target"] == "条目X"
        assert "payload" not in cards[1]

    def test_intent_and_clarifying_question_are_stored(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        """unknown 意图的反问文案单独存一列，与用户原话分开。"""
        session = state.create_chat_session(project_id=project, mode="chat")
        message_id = state.append_chat_message(
            session_id=session, role="user", content="那个东西怎么办",
            intent="unknown", intent_confidence=0.3,
            clarifying_question="你指的是哪一条设定？可以说出名称或所在章节。",
        )

        message = repo.get_message(message_id)
        assert message is not None
        assert message["intent"] == "unknown"
        assert "哪一条设定" in message["clarifying_question"]

    def test_recent_turns_returned_in_ascending_order(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        session = state.create_chat_session(project_id=project, mode="chat")
        for index in range(5):
            state.append_chat_message(
                session_id=session, role="user", content=f"条目{index}"
            )

        turns = repo.list_recent_turns(session, limit=3)
        assert [t["seq"] for t in turns] == [3, 4, 5]


class TestActionRequestGate:
    """确认闸门的应用层行为（规格 4.3、4.4）。"""

    def test_new_request_is_pending(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        request_id = state.create_action_request(
            project_id=project, action_type="create_plan_proposal",
            summary="把条目X存为 Plan 提案",
        )
        assert repo.get_action_request(request_id)["status"] == "pending"

    def test_summary_is_required(self, state: StateManager, project: str) -> None:
        """确认界面必须能说清用户在批准什么（规格 23.1）。"""
        with pytest.raises(CanonWriteError, match="中文说明"):
            state.create_action_request(
                project_id=project, action_type="create_plan_proposal", summary="   ",
            )

    def test_confirm_then_execute(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        request_id = state.create_action_request(
            project_id=project, action_type="create_candidate_proposal",
            summary="把条目X整理为角色设定提案",
        )
        state.confirm_action_request(request_id)
        assert repo.get_action_request(request_id)["confirmed_at"] is not None

        state.mark_action_request_executed(
            request_id, result_ref="asset-1", result_note="已创建 Candidate 提案",
        )
        row = repo.get_action_request(request_id)
        assert row["status"] == "executed" and row["result_ref"] == "asset-1"

    def test_execute_without_confirm_is_rejected(
        self, state: StateManager, project: str
    ) -> None:
        """未经确认不得执行。数据库触发器是唯一裁判，这里断言它确实生效。"""
        request_id = state.create_action_request(
            project_id=project, action_type="create_plan_proposal",
            summary="把条目X存为 Plan 提案",
        )
        with pytest.raises(Exception, match="非法的操作请求状态流转"):
            state.mark_action_request_executed(request_id)

    def test_confirm_twice_gives_readable_error(
        self, state: StateManager, project: str
    ) -> None:
        """重复确认要给用户看得懂的中文，而不是触发器的开发者文案。"""
        request_id = state.create_action_request(
            project_id=project, action_type="create_plan_proposal",
            summary="把条目X存为 Plan 提案",
        )
        state.confirm_action_request(request_id)
        with pytest.raises(CanonWriteError, match="当前状态是"):
            state.confirm_action_request(request_id)

    def test_reject_requires_reason(self, state: StateManager, project: str) -> None:
        request_id = state.create_action_request(
            project_id=project, action_type="create_plan_proposal",
            summary="把条目X存为 Plan 提案",
        )
        with pytest.raises(CanonWriteError, match="原因"):
            state.reject_action_request(request_id, reason="")

    def test_reject_records_reason(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        request_id = state.create_action_request(
            project_id=project, action_type="create_plan_proposal",
            summary="把条目X存为 Plan 提案",
        )
        state.reject_action_request(request_id, reason="设定与势力甲的现有描述冲突")

        row = repo.get_action_request(request_id)
        assert row["status"] == "rejected"
        assert "势力甲" in row["reject_reason"]

    def test_missing_request_gives_chinese_error(
        self, state: StateManager
    ) -> None:
        with pytest.raises(CanonWriteError, match="不存在"):
            state.confirm_action_request("no-such-request")

    @pytest.mark.parametrize("terminal", ["rejected", "executed"])
    def test_rejecting_a_handled_request_gives_user_level_error(
        self, state: StateManager, project: str, terminal: str
    ) -> None:
        """重复拒绝要给中文用户级错误，不是触发器那句面向开发者的文案。

        规格 23.1：面向用户的错误必须说明发生了什么、可以怎么做。
        """
        request_id = state.create_action_request(
            project_id=project, action_type="create_plan_proposal",
            summary="把条目X存为 Plan 提案",
        )
        if terminal == "rejected":
            state.reject_action_request(request_id, reason="暂时不需要")
        else:
            state.confirm_action_request(request_id)
            state.mark_action_request_executed(request_id, result_ref="asset-1")

        with pytest.raises(CanonWriteError, match="已被处理过") as excinfo:
            state.reject_action_request(request_id, reason="再拒一次")

        # 不该泄漏触发器的开发者文案。
        assert "非法的操作请求状态流转" not in str(excinfo.value)

    def test_rejecting_confirmed_request_is_still_allowed(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        """confirmed -> rejected 是合法边，前置判断不能把它挡掉。"""
        request_id = state.create_action_request(
            project_id=project, action_type="create_plan_proposal",
            summary="把条目X存为 Plan 提案",
        )
        state.confirm_action_request(request_id)
        state.reject_action_request(request_id, reason="又想了想，先不写")

        assert repo.get_action_request(request_id)["status"] == "rejected"

    def test_pending_count_for_ui(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        for _ in range(3):
            state.create_action_request(
                project_id=project, action_type="create_plan_proposal",
                summary="把条目X存为 Plan 提案",
            )
        one = repo.list_action_requests(project, status="pending")[0]["request_id"]
        state.reject_action_request(one, reason="不需要了")

        assert repo.count_pending_actions(project) == 2

    def test_allowed_operations_are_the_ten_from_spec(
        self, repo: ChatRepository
    ) -> None:
        """规格 4.3 的 10 类操作，取值集合由数据库定义。"""
        operations = repo.list_allowed_operations()
        assert len(operations) == 10

    def test_action_statuses_seeded(self, repo: ChatRepository) -> None:
        statuses = {row["status"]: row["is_terminal"] for row in repo.list_action_statuses()}
        assert set(statuses) == {"pending", "confirmed", "rejected", "executed"}


class TestSessionDeletion:
    def test_delete_removes_messages(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        session = state.create_chat_session(project_id=project, mode="chat")
        state.append_chat_message(session_id=session, role="user", content="条目X")

        state.delete_chat_session(session)

        assert repo.get_session(session) is None
        assert repo.list_messages(session) == []

    def test_delete_keeps_action_request_but_clears_link(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        """会话删了，单据仍在（ON DELETE SET NULL），审计链不断。"""
        session = state.create_chat_session(project_id=project, mode="chat")
        request_id = state.create_action_request(
            project_id=project, session_id=session,
            action_type="create_plan_proposal", summary="把条目X存为 Plan 提案",
        )

        state.delete_chat_session(session)

        row = repo.get_action_request(request_id)
        assert row is not None and row["session_id"] is None

    def test_delete_missing_session_errors(self, state: StateManager) -> None:
        with pytest.raises(CanonWriteError, match="不存在"):
            state.delete_chat_session("no-such-session")


class TestSessionNaming:
    """会话标题：用第一句话起名。

    `chat_sessions.title` 从迁移 006 就在，但一直没人写、前端也写死了
    「会话」两个字——三段对话在列表里长得一模一样，只有时间戳不同。
    """

    def test_first_message_becomes_the_title(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        session = state.create_chat_session(project_id=project, mode="chat")
        title = state.name_session_from_first_message(session, "帮我想想第三章的冲突")

        assert title == "帮我想想第三章的冲突"
        listed = repo.list_sessions(project, mode="chat")
        assert listed[0]["title"] == "帮我想想第三章的冲突"

    def test_long_message_is_truncated_with_ellipsis(
        self, state: StateManager, project: str
    ) -> None:
        session = state.create_chat_session(project_id=project, mode="chat")
        title = state.name_session_from_first_message(session, "一" * 80)

        assert title is not None
        # 侧栏放不下 80 个字，截断后要有省略号表明「还有」。
        assert len(title) == state._SESSION_TITLE_MAX + 1
        assert title.endswith("…")

    def test_existing_title_is_not_overwritten(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        """已有标题不覆盖——以后用户能自己改名时，不该被第二句话冲掉。"""
        session = state.create_chat_session(
            project_id=project, mode="chat", title="我自己起的名"
        )
        assert state.name_session_from_first_message(session, "随便说一句") is None
        assert repo.list_sessions(project, mode="chat")[0]["title"] == "我自己起的名"

    def test_second_call_does_not_rename(
        self, state: StateManager, project: str
    ) -> None:
        """重复调用安全：服务层在每条用户消息上都调，不能每句都改名。"""
        session = state.create_chat_session(project_id=project, mode="chat")
        first = state.name_session_from_first_message(session, "第一句")
        assert first == "第一句"
        assert state.name_session_from_first_message(session, "第二句") is None

    def test_blank_message_leaves_title_empty(
        self, state: StateManager, repo: ChatRepository, project: str
    ) -> None:
        """只有空白的话不起名，留给下一句——总比一个空标题好。"""
        session = state.create_chat_session(project_id=project, mode="chat")
        assert state.name_session_from_first_message(session, "   \n  ") is None
        assert not (repo.list_sessions(project, mode="chat")[0]["title"] or "")

    def test_missing_session_returns_none(self, state: StateManager) -> None:
        """不存在的会话不抛异常：起名是附带动作，不该让发消息整条失败。"""
        assert state.name_session_from_first_message("no-such-session", "话") is None
