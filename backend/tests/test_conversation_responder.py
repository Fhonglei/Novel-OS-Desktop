"""对话回复 Agent 与只读回复路径（迁移 019）。

## 这些测试在守什么

规格 3.1 给 `conversation_reasoning` 槽位定的职责是四件：
对话、问设定、剧情讨论、自然语言控制。第 27 章的名册里绑到这个槽位的
只有 `intent_dispatcher`，它的契约 `IntentResult` 里没有任何字段能放一段回复。

于是前三件事的回复长期是 `chat_service.py` 里的固定字符串：闲聊永远回
「收到，我在听。」，查询永远回「当前共有 N 个角色：……」。**用户配了模型
也感觉不到模型存在** —— 这不是观感问题，是那条路径根本没有模型参与。

这一组测试钉住三件事：
1. 只读意图的回复来自模型，不来自模板。
2. 查到的真实数据确实被喂给了模型（否则它只能凭空作答）。
3. 「声称有依据却列不出依据」的输出构造不出来。
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from database.connection import Database
from database.state_manager import StateManager
from schemas.chat import ConversationReply, IntentType
from services.chat_service import ChatService
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def state(db: Database) -> StateManager:
    return StateManager(db)


@pytest.fixture
def service(db: Database, state: StateManager) -> ChatService:
    return ChatService(db, state)


class _Intent:
    """意图判定结果的替身。

    **不用 `Mock`**：分发靠 `intent == IntentType.X` 比较，而 `Mock` 与任何
    枚举都不相等，于是每个分支都会掉进 else 的「暂未实现」——测试会以一堆
    看不出根因的断言失败呈现，而实现其实没问题。
    """

    def __init__(self, intent: IntentType) -> None:
        self.intent = intent
        self.confidence = 0.9
        self.needs_clarification = False
        self.clarifying_question = None


def _intent(intent: IntentType) -> _Intent:
    return _Intent(intent)


def _capture_intent(
    service: ChatService, intent: IntentType = IntentType.CASUAL_CHAT
) -> list[dict]:
    """替换意图分发 Agent，记录每次调用的参数。

    返回真枚举而不是 `Mock`：理由同 `_Intent` 的 docstring。
    """
    calls: list[dict] = []

    def fake_run(**kwargs):
        calls.append(kwargs)
        envelope = Mock()
        envelope.output = _Intent(intent)
        return envelope

    service._intent_agent.run = fake_run
    return calls


def _capture(service: ChatService, reply: str = "（模型回复）") -> list[dict]:
    """替换回复 Agent，记录每次调用的参数。"""
    calls: list[dict] = []

    def fake_run(**kwargs):
        calls.append(kwargs)
        envelope = Mock()
        output = Mock()
        output.reply = reply
        output.grounded_in = []
        output.answered_from_data = False
        envelope.output = output
        return envelope

    service._responder_agent.run = fake_run
    return calls


# ============================================================================
# 输出契约
# ============================================================================


class TestConversationReplyContract:
    """`grounded_in` 与 `answered_from_data` 必须一致。

    这条约束的目的是让「有没有编」可核对：声称依据了项目数据，就必须
    列得出依据；列不出来，那句「依据项目数据」就是空话。
    """

    def test_grounded_reply_needs_sources(self) -> None:
        with pytest.raises(ValueError, match="却没有列出任何依据条目"):
            ConversationReply(
                reply="目前有三条伏笔快到期了。",
                grounded_in=[],
                answered_from_data=True,
            )

    def test_ungrounded_reply_must_not_list_sources(self) -> None:
        with pytest.raises(ValueError, match="却列出了依据条目"):
            ConversationReply(
                reply="在。",
                grounded_in=["角色A"],
                answered_from_data=False,
            )

    def test_casual_reply_is_valid_without_sources(self) -> None:
        reply = ConversationReply(
            reply="在。要接着上一章往下捋吗？",
            grounded_in=[],
            answered_from_data=False,
        )
        assert reply.answered_from_data is False

    def test_empty_reply_is_rejected(self) -> None:
        """空回复不是回复。前端会渲染出一个空气泡，用户以为卡住了。"""
        with pytest.raises(ValueError):
            ConversationReply(reply="", grounded_in=[], answered_from_data=False)


# ============================================================================
# 闲聊不再是模板
# ============================================================================


class TestCasualChatGoesThroughTheModel:
    def test_casual_chat_calls_the_responder(self, service: ChatService, db: Database) -> None:
        """闲聊必须过模型。

        迁移 019 之前这里返回写死的「收到，我在听。」——**无论用户说什么**。
        「在不」和「你是什么模型？」会得到完全相同的一句话，
        因为那句话跟用户的输入无关。
        """
        project_id = make_project(db, title="测试项目")
        calls = _capture(service, reply="在。要接着上一章往下捋吗？")

        response = service._handle_query(
            project_id, _intent(IntentType.CASUAL_CHAT), "在不"
        )

        assert len(calls) == 1, "闲聊没有调用回复 Agent，说明还在走模板"
        assert response["content"] == "在。要接着上一章往下捋吗？"
        assert response["content"] != "收到，我在听。"

    def test_casual_chat_is_told_not_to_use_data(self, service: ChatService, db: Database) -> None:
        """闲聊场景要明确告诉模型没有数据可依。

        不说清的话，模型面对空的 `retrieved_data` 会倾向于「帮忙补全」——
        编出几个人物名字来，让回复显得有用。
        """
        project_id = make_project(db, title="测试项目")
        calls = _capture(service)

        service._handle_query(project_id, _intent(IntentType.CASUAL_CHAT), "你好")

        assert calls[0]["retrieved_data"] == ""
        assert "不要依据数据作答" in calls[0]["reply_task"]
        assert "不要编造" in calls[0]["reply_task"]


# ============================================================================
# 查询结果必须真的喂进去
# ============================================================================


class TestRetrievedDataReachesTheModel:
    def test_character_query_feeds_real_records(
        self, service: ChatService, db: Database, state: StateManager
    ) -> None:
        """查到的角色要出现在喂给模型的数据里。

        这是「不许编」的前提：数据没喂进去，模型除了编没有别的选择，
        而 `grounded_in` 的可核对性也就无从谈起。
        """
        project_id = make_project(db, title="测试项目")
        # confirmed_by 必填：State Manager 不允许在没有确认人的情况下建 Canon
        # （最高原则 12）。测试里也不放宽这条 —— 绕过守卫写进去的数据，
        # 跟生产里能存在的数据就不是一回事了。
        state.create_asset(
            project_id=project_id,
            asset_type="character",
            name="角色甲",
            payload={"identity": "主角"},
            status="canon",
            confirmed_by="user",
        )
        calls = _capture(service)

        service._handle_query(project_id, _intent(IntentType.QUERY_CHARACTER), "有哪些角色")

        assert "角色甲" in calls[0]["retrieved_data"]
        assert "逐条列出依据" in calls[0]["reply_task"]

    def test_empty_result_tells_model_not_to_invent(
        self, service: ChatService, db: Database
    ) -> None:
        """空结果要明确说「没拿到数据」，而不是只给一个空字符串。

        空字符串是有歧义的：可能是没查到，也可能是这一轮不需要数据。
        模型分不清时最容易的选择就是编一个像样的答案。
        """
        project_id = make_project(db, title="测试项目")
        calls = _capture(service)

        service._handle_query(project_id, _intent(IntentType.QUERY_FORESHADOW), "有哪些伏笔")

        assert "没有拿到数据" in calls[0]["reply_task"]
        assert "不要编造" in calls[0]["reply_task"]


# ============================================================================
# 章号定位（修 chapter_number=None 的老 bug）
# ============================================================================


class TestChapterQueryFindsTheRightChapter:
    """原先 `_handle_query` 把 `None` 当章号传给 `query_chapter_content`。

    那个形参的类型是 `chapter_number: int`，`None` 与任何章号都不相等，
    于是「第 3 章写了什么」永远回「第 None 章不存在」——项目里明明有那一章。
    """

    def test_explicit_chapter_number_in_the_question(
        self, service: ChatService, db: Database
    ) -> None:
        project_id = make_project(db, title="测试项目")
        volume_id = make_volume(db, project_id)
        make_chapter(
            db, project_id, volume_id,
            number=3, title="第三章", content="第三章的正文内容。", status="committed",
        )
        calls = _capture(service)

        service._handle_query(
            project_id, _intent(IntentType.QUERY_CHAPTER), "第 3 章写了什么"
        )

        data = calls[0]["retrieved_data"]
        assert "第三章的正文内容。" in data, (
            "用户明确说了第 3 章，却没把那一章的正文喂给模型。"
            "这是 chapter_number=None 那个老 bug 的症状。"
        )

    def test_falls_back_to_the_open_chapter(
        self, service: ChatService, db: Database
    ) -> None:
        """没写章号时用当前打开的那一章。

        用户说「这一章写了什么」不会带章号，但中栏正开着一章——那就是他指的。
        """
        project_id = make_project(db, title="测试项目")
        volume_id = make_volume(db, project_id)
        chapter_id = make_chapter(
            db, project_id, volume_id,
            number=5, title="第五章", content="第五章的正文内容。", status="committed",
        )
        calls = _capture(service)

        service._handle_query(
            project_id,
            _intent(IntentType.QUERY_CHAPTER),
            "这一章写了什么",
            chapter_id=chapter_id,
        )

        assert "第五章的正文内容。" in calls[0]["retrieved_data"]

    def test_no_chapter_at_all_asks_instead_of_erroring(
        self, service: ChatService, db: Database
    ) -> None:
        """既没写章号也没打开章节时，要说清缺什么（规格 23.1）。

        这不是故障，是缺一个信息。原先的表现是「第 None 章不存在」——
        用户看不懂那是什么意思，也不知道该做什么。
        """
        project_id = make_project(db, title="测试项目")
        calls = _capture(service)

        service._handle_query(
            project_id, _intent(IntentType.QUERY_CHAPTER), "那一章写了什么"
        )

        task = calls[0]["reply_task"]
        assert "没有拿到数据" in task
        assert "第 None 章" not in calls[0]["retrieved_data"]


# ============================================================================
# 讨论剧情不该被确认闸门挡住
# ============================================================================


class TestBrainstormIsDiscussedNotGated:
    def test_discussion_returns_substance_and_keeps_the_card(
        self, service: ChatService, db: Database
    ) -> None:
        """讨论是只读的，回复要有实质内容；卡片留着让用户存。

        规格 4.1 把「讨论剧情走向」列为对话模式用途，4.2 的只读能力里
        没有任何一条需要先确认才能讨论。而原先这里只回一句
        「要围绕这个话题生成几个剧情方向吗？」——用户问「怎么走」，
        得到的是一个反问。

        卡片不能一起去掉：它触发「存成 Candidate 提案」，那是写动作，
        必须过闸门（规格 4.3）。分工是「聊随便聊，要落成东西才点确认」。
        """
        project_id = make_project(db, title="测试项目")
        calls = _capture(service, reply="有三个方向：其一……")

        response = service._handle_write_action(
            project_id,
            _intent(IntentType.BRAINSTORM_PLOT),
            "帮我想这一章的冲突",
            context="",
        )

        assert len(calls) == 1, "讨论剧情没有过模型，还在返回反问"
        assert response["content"] == "有三个方向：其一……"
        assert response["content"] != "要围绕这个话题生成几个剧情方向吗？"

        assert len(response["cards"]) == 1
        assert response["cards"][0]["card_type"] == "generate_plot_options"
        assert response["cards"][0]["requires_confirmation"] is True

    def test_discussion_task_allows_using_context(
        self, service: ChatService, db: Database
    ) -> None:
        """讨论没有查询入口，依据来自上下文包——不能套用「没数据就别说」的口径。

        套用的后果是模型连讨论都不敢讨论：它会回「我没有查到相关数据」，
        而用户要的是意见。
        """
        project_id = make_project(db, title="测试项目")
        calls = _capture(service)

        service._handle_write_action(
            project_id,
            _intent(IntentType.BRAINSTORM_PLOT),
            "这样安排合理吗",
            context="已确认设定：角色甲是主角。",
        )

        task = calls[0]["reply_task"]
        assert "给出实质意见" in task
        assert "不要写成正文" in task
        assert calls[0]["context_packet"] == "已确认设定：角色甲是主角。"


# ============================================================================
# 界面档位真的到得了意图分发
# ============================================================================


class TestRequestedActionReachesTheDispatcher:
    """输入框旁边那个「回答 / 派活」下拉必须能影响判定。

    ## 它原先影响不了任何事

    前端把档位塞进 `tags` 发成 `intent:prose`，而 `tags` 的去向是
    `build_for_chat` → `LorebookRepository.find_by_tags` —— 按标签检索设定条目。
    档位到不了意图分发那一层，于是用户选了「派活」再说一句话，写不写
    仍然全凭措辞。**一个看起来能决定行为的控件其实决定不了行为**，
    这比没有这个控件更糟。
    """

    def test_prose_action_is_passed_to_intent_agent(
        self, service: ChatService, db: Database
    ) -> None:
        project_id = make_project(db, title="测试项目")
        session_id = service.create_session(project_id=project_id, mode="chat")
        calls = _capture_intent(service)
        _capture(service)

        service.handle_user_message(
            session_id=session_id,
            project_id=project_id,
            user_input="接着往下写",
            requested_action="prose",
        )

        # 「派活」是界面上那个档位的名字。断言它才能钉住渲染出来的是 prose
        # 那一档，而不只是「渲染了某个字符串」。改档位名时这里要跟着改。
        assert "派活" in calls[0]["requested_action"]

    def test_answer_action_tells_dispatcher_not_to_write(
        self, service: ChatService, db: Database
    ) -> None:
        project_id = make_project(db, title="测试项目")
        session_id = service.create_session(project_id=project_id, mode="chat")
        calls = _capture_intent(service)
        _capture(service)

        service.handle_user_message(
            session_id=session_id,
            project_id=project_id,
            user_input="接着往下写",
            requested_action="answer",
        )

        instruction = calls[0]["requested_action"]
        assert "只允许查询与讨论" in instruction
        assert "不允许生成操作卡或派发任务" in instruction

    def test_no_action_sends_empty_string(
        self, service: ChatService, db: Database
    ) -> None:
        """没选档位时不编一句先验出来。

        传一句「用户没有偏好」是多余的噪声，空串让 prompt 里那一条自然失效。
        """
        project_id = make_project(db, title="测试项目")
        session_id = service.create_session(project_id=project_id, mode="chat")
        calls = _capture_intent(service)
        _capture(service)

        service.handle_user_message(
            session_id=session_id,
            project_id=project_id,
            user_input="在不",
        )

        assert calls[0]["requested_action"] == ""

    def test_action_is_a_prior_not_a_verdict(self) -> None:
        """档位措辞必须说清它盖不过用户这句话。

        否则模型会把档位当成指令：用户选着「派活」问「第 3 章讲了什么」，
        它会去写正文。档位常常是上一轮留下的。
        """
        rendered = ChatService._render_requested_action("prose")
        assert "仍然按话本身判断" in rendered
        assert "unknown" in rendered


# ============================================================================
# 同一轮里历史只取一次
# ============================================================================


class TestRecentTurnsAreReadOnce:
    """意图分发与对话回复必须看到同一份历史。

    原先两处各调一次 `_render_recent_turns`，同一轮查两遍库拿一样的行。
    重复查库只是浪费，真正的问题是**两次之间历史可能已经变了**（同一会话
    的并发请求），那会让「判意图看到的上下文」与「组织回复看到的上下文」
    不是同一份 —— 出问题时无从复现。
    """

    def test_history_is_rendered_once_per_turn(
        self, service: ChatService, db: Database
    ) -> None:
        project_id = make_project(db, title="测试项目")
        session_id = service.create_session(project_id=project_id, mode="chat")
        _capture_intent(service)
        _capture(service)

        rendered: list[str] = []
        original = service._render_recent_turns

        def counting(session: str, **kwargs):
            result = original(session, **kwargs)
            rendered.append(result)
            return result

        service._render_recent_turns = counting

        service.handle_user_message(
            session_id=session_id,
            project_id=project_id,
            user_input="在不",
        )

        assert len(rendered) == 1

    def test_both_agents_receive_the_same_history(
        self, service: ChatService, db: Database
    ) -> None:
        project_id = make_project(db, title="测试项目")
        session_id = service.create_session(project_id=project_id, mode="chat")
        intent_calls = _capture_intent(service)
        reply_calls = _capture(service)

        service.handle_user_message(
            session_id=session_id,
            project_id=project_id,
            user_input="在不",
        )

        assert intent_calls[0]["recent_turns"] == reply_calls[0]["recent_turns"]
