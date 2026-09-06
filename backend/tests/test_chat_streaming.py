"""对话流式路径（`ChatService.stream_user_message`）。

## 为什么要有这一组

原先 `GET /api/chat/sessions/{id}/stream` 是**重播**：取已经落库的最后一条
assistant 消息，按空格切片推出去。中文没有空格，`content.split()` 只得到
一整块 —— 它连「假装分段」都没做到。而那个重播正是审计 P0-1 的根因：
前端先 `listMessages()` 拿到那条回复，再订阅重播把同样的内容累加一遍，
于是每条回复在界面上显示两次。

现在流是真的：模型的增量输出直接推给前端。真流式带来四个新的失败面，
这一组每个都钉一条：

1. **落库时机**：只有流完并通过契约校验才写 assistant 消息。半截回复
   不进历史，否则下一轮会被当上下文喂回给模型。
2. **审计**：`usage` 只在最后一个 chunk 上，顺手只取文本就会丢掉它，
   于是流式调用的成本恒为 0（规格 3.6）。失败的流也要留一条记录。
3. **不支持流式的模型**：`resolver` 对此只给警告，警告原文承诺的是
   「禁用流式显示，需等全文生成完毕」—— 那就必须真的退回同步，
   而不是照发流式请求让上游 400。
4. **没有可流的东西**：unknown 的反问与写操作的卡片文案是确定性文本。
   推一个整段的 delta，**不**按字切片假装流式。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from agents.conversation_responder import ConversationResponderAgent
from database.connection import Database
from database.state_manager import StateManager
from providers.base import ProviderError, ProviderErrorType
from providers.fake import FakeBehavior, FakeProvider, FakeProviderConfig
from schemas.chat import IntentType
from services.chat_agent_factory import ResponderBuild
from services.chat_service import ChatService
from tests.conftest_db import (
    make_chapter,
    make_project,
    make_test_db,
    make_volume,
)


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


@pytest.fixture
def project(db: Database) -> str:
    return make_project(db)


@pytest.fixture
def session(service: ChatService, project: str) -> str:
    return service.create_session(project_id=project, mode="chat")


@pytest.fixture
def chapter(db: Database, project: str) -> str:
    """一章真实存在的章节。

    写操作那几条用例需要它：造卡要 `chapter_id`，而服务层现在拿不到目标章节
    时**刻意不发卡**（`_open_wizard_card` 的说明：向导不能建章，
    发一张没有目标的卡等于让用户点进去停在别处）。
    """
    return make_chapter(db, project, make_volume(db, project))


class _Intent:
    """意图判定结果的替身。

    **不用 `Mock`**：分发靠 `intent == IntentType.X` 比较，而 `Mock` 与任何
    枚举都不相等，于是每个分支都会掉进 else，测试失败得看不出根因。
    """

    def __init__(
        self,
        intent: IntentType = IntentType.CASUAL_CHAT,
        *,
        needs_clarification: bool = False,
        clarifying_question: str | None = None,
        chapter_number: int | None = None,
    ) -> None:
        self.intent = intent
        self.confidence = 0.9
        self.needs_clarification = needs_clarification
        self.clarifying_question = clarifying_question
        #: 与 `IntentResult.chapter_number` 对齐。手写替身不会随契约自动长出
        #: 新字段，漏了会报 `AttributeError`——一个指向服务层的错误，而根因
        #: 是这个桩没跟上。加字段到 IntentResult 时记得同时改这里与
        #: `test_chat_service._mock_intent`。
        self.chapter_number = chapter_number


def _stub_intent(service: ChatService, intent: _Intent) -> None:
    """把意图分发钉成固定结果，让用例只关心流式那一段。"""

    def fake_run(**_: Any) -> Any:
        envelope = Mock()
        envelope.output = intent
        return envelope

    service._intent_agent.run = fake_run


class _RecordingFactory:
    """替身工厂：造 Agent、收审计。

    真工厂要解析模型、造 Provider、读密钥，这些都不是本组测试的对象。
    但**审计必须真收下来**：流式路径的审计是自己造信封再交给工厂的，
    这条路径上任何一环断了，`agent_runs` 里就会整批缺掉流式调用。
    """

    def __init__(
        self,
        *,
        provider: FakeProvider,
        supports_streaming: bool = True,
    ) -> None:
        self._provider = provider
        self._supports_streaming = supports_streaming
        self.recorded: list[Any] = []
        self.built: list[ConversationResponderAgent] = []

    def build_responder(self) -> ResponderBuild:
        agent = ConversationResponderAgent(
            self._provider,
            model_id="fake/test-model",
            price_input_per_1m=1.0,
            price_output_per_1m=2.0,
        )
        self.built.append(agent)
        return ResponderBuild(
            agent=agent, supports_streaming=self._supports_streaming
        )

    def record(self, envelope: Any) -> None:
        self.recorded.append(envelope)


def _install_factory(
    service: ChatService,
    provider: FakeProvider,
    *,
    supports_streaming: bool = True,
) -> _RecordingFactory:
    factory = _RecordingFactory(
        provider=provider, supports_streaming=supports_streaming
    )
    service._agent_factory = factory
    return factory


def _reply_provider(
    reply: str = "这是一段流式回复。",
    *,
    chunk_size: int = 4,
    **extra: Any,
) -> FakeProvider:
    """造一个会按块吐出合法 `ConversationReply` JSON 的 Provider。"""
    payload: dict[str, Any] = {
        "reply": reply,
        "grounded_in": [],
        "answered_from_data": False,
    }
    payload.update(extra)
    return FakeProvider(
        FakeProviderConfig(
            structured_response=payload, stream_chunk_size=chunk_size
        )
    )


def _drain(service: ChatService, session_id: str, project_id: str, **kwargs: Any):
    """把异步生成器跑完，返回事件列表。

    用 `asyncio.run` 而不是 `pytest.mark.asyncio`：这一组不需要自己的事件
    循环做别的事，跑完就好，少一层 fixture 更容易看出测的是什么。
    """

    async def collect() -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        async for event in service.stream_user_message(
            session_id=session_id,
            project_id=project_id,
            user_input=kwargs.pop("user_input", "你好"),
            **kwargs,
        ):
            events.append(event)
        return events

    return asyncio.run(collect())


def _deltas(events: list[dict[str, Any]]) -> list[str]:
    return [e["text"] for e in events if e["type"] == "delta"]


def _messages(db: Database, session_id: str) -> list[dict[str, Any]]:
    from database.repositories import ChatRepository

    return ChatRepository(db).list_messages(session_id)


# ============================================================================
# 真流式
# ============================================================================


class TestRealStreaming:
    """回复必须是逐段推出去的，且推的是模型的真实增量。"""

    def test_reply_arrives_in_multiple_pieces(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """多于一段，且拼起来正好是回复原文。

        「多于一段」是真流式的判据。只有一段无法与「整段生成完再推一次」
        区分开 —— 而那正是退化后的样子。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        _install_factory(service, _reply_provider("春风又绿江南岸。", chunk_size=3))

        events = _drain(service, session, project)

        assert [e["type"] for e in events][-1] == "done"
        pieces = _deltas(events)
        assert len(pieces) > 1, f"没有真正分段：{pieces}"
        assert "".join(pieces) == "春风又绿江南岸。"

    def test_pieces_never_contain_the_json_envelope(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """推给用户的只能是 `reply` 字段的内容，不能漏出 JSON 结构。

        流式与结构化输出的冲突就在这里：模型吐的是完整 JSON，而用户该看到
        的只有其中一个字段。漏出来的表现是界面上出现 `{"reply": "` 这种字样。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        _install_factory(service, _reply_provider("你好呀。", chunk_size=2))

        events = _drain(service, session, project)

        joined = "".join(_deltas(events))
        assert joined == "你好呀。"
        for token in ('{"', "reply", "grounded_in", "answered_from_data", "}"):
            assert token not in joined, f"JSON 结构漏进了回复：{joined!r}"

    def test_reply_is_persisted_only_after_the_stream_completes(
        self, service: ChatService, session: str, project: str, db: Database
    ) -> None:
        """落库发生在流的末尾，且只落一条 assistant 消息。

        「只落一条」这一半同样重要：流式路径若在推的过程中也写库，历史里
        会出现一串半截回复，而前端按持久化历史渲染，那些半截会全部显示出来。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        _install_factory(service, _reply_provider("已经记下了。"))

        events = _drain(service, session, project)

        rows = _messages(db, session)
        assert [row["role"] for row in rows] == ["user", "assistant"]
        assert rows[-1]["content"] == "已经记下了。"
        assert rows[-1]["message_id"] == events[-1]["message_id"]

    def test_done_event_is_shaped_like_the_sync_response(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """done 与 `handle_user_message` 的返回同构。

        同构是为了让前端两条路共用一套处理。字段少一个，流式那条路上的
        「意图标签」「反问」这类展示就会静默变空。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        _install_factory(service, _reply_provider())

        done = _drain(service, session, project)[-1]

        sync_keys = {
            "message_id",
            "intent",
            "confidence",
            "content",
            "cards",
            "needs_clarification",
            "clarifying_question",
        }
        assert sync_keys <= set(done)
        assert done["intent"] == IntentType.CASUAL_CHAT.value


# ============================================================================
# 审计（规格 3.6）
# ============================================================================


class TestStreamingAudit:
    """流式调用也要如实写 `agent_runs`。"""

    def test_usage_from_the_last_chunk_is_recorded(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """tokens 与成本不能是 0。

        usage 只在最后一个 chunk 上，而那个 chunk 通常没有文本。原先流式
        分支只取文本、把它整个丢掉 —— 于是流式调用往 `agent_runs` 写的
        tokens 恒为 0：用得越多，账面越便宜。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        provider = _reply_provider()
        provider.config.input_tokens = 120
        provider.config.output_tokens = 34
        factory = _install_factory(service, provider)

        _drain(service, session, project)

        assert len(factory.recorded) == 1
        envelope = factory.recorded[0]
        assert envelope.tokens_in == 120
        assert envelope.tokens_out == 34
        assert envelope.cost > 0
        assert envelope.status.value == "ok"

    def test_latency_is_recorded(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """耗时要记。流式路径不记会让审计里出现一批零耗时的调用。"""
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        factory = _install_factory(service, _reply_provider())

        _drain(service, session, project)

        assert factory.recorded[0].latency_ms >= 0
        #: `latency_ms` 是 int 而不是 None —— None 会让统计里的求和直接抛。
        assert isinstance(factory.recorded[0].latency_ms, int)

    def test_broken_stream_is_also_recorded(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """流断了也要留一条失败记录。

        只记成功的那些，会让「这个模型到底稳不稳」永远看不出来 ——
        失败的调用在审计里查无此事。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.TIMEOUT))
        factory = _install_factory(service, provider)

        events = _drain(service, session, project)

        assert events[-1]["type"] == "error"
        assert len(factory.recorded) == 1
        assert factory.recorded[0].status.value != "ok"


# ============================================================================
# 失败面
# ============================================================================


class TestFailuresDoNotPersist:
    """失败的一轮不能在历史里留下 assistant 消息。"""

    def test_broken_stream_leaves_no_assistant_message(
        self, service: ChatService, session: str, project: str, db: Database
    ) -> None:
        """流中断：屏幕上有半截字，但历史里没有。

        留下来会更糟：下一轮它会被当上下文喂回给模型，于是模型开始就着
        一段被截断的话往下聊。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))

        class _BreaksMidway(FakeProvider):
            async def stream_complete(self, request, usage_sink=None):
                yield '{"reply": "刚说到一半'
                raise ProviderError(
                    ProviderErrorType.UPSTREAM_5XX, "上游断了", http_status=502
                )

        _install_factory(service, _BreaksMidway(FakeProviderConfig()))

        events = _drain(service, session, project)

        assert events[-1]["type"] == "error"
        assert [row["role"] for row in _messages(db, session)] == ["user"]

    def test_contract_violation_is_discarded(
        self, service: ChatService, session: str, project: str, db: Database
    ) -> None:
        """流完了但内容不合契约：丢弃，不落库，如实报错。

        `ConversationReply` 要求「声称依据了项目数据就必须列出依据」。
        这里造一个 `answered_from_data=True` 但 `grounded_in=[]` 的输出 ——
        它能流完，但构造不出来。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        provider = _reply_provider(
            "我查过了。", grounded_in=[], answered_from_data=True
        )
        factory = _install_factory(service, provider)

        events = _drain(service, session, project)

        assert events[-1]["type"] == "error"
        #: 用户能看懂发生了什么、能做什么（规格 23.1）。
        assert "没有存入历史" in events[-1]["message"]
        assert [row["role"] for row in _messages(db, session)] == ["user"]
        #: 校验失败同样要记审计，归因是格式问题而不是「成功」。
        assert factory.recorded[0].status.value != "ok"
        assert factory.recorded[0].error_type == "output_format_error"

    def test_missing_factory_reports_instead_of_falling_back(
        self, service: ChatService, session: str, project: str, db: Database
    ) -> None:
        """槽位没配好时明确报错，不静默回退到模板文案（规格 18.5、3.2）。

        回退到「收到，我在听。」这类固定字符串最糟：用户以为模型在工作，
        实际上一次调用都没发生，而这件事没有任何地方提示。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        service._agent_factory = None

        events = _drain(service, session, project)

        assert events[-1]["type"] == "error"
        assert "conversation_reasoning" in events[-1]["message"]
        assert [row["role"] for row in _messages(db, session)] == ["user"]

    def test_error_message_does_not_leak_upstream_text(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """上游原文不能原样进用户可见文案。

        上游错误体可能回显请求正文甚至凭据（`_redact_error_detail` 就是
        为此存在的）。所以这一层只按类型给固定文案，细节留在日志里。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))

        secret = "Bearer sk-should-never-be-shown"

        class _LeaksSecret(FakeProvider):
            async def stream_complete(self, request, usage_sink=None):
                raise ProviderError(
                    ProviderErrorType.UPSTREAM_5XX, secret, http_status=500
                )
                yield ""  # pragma: no cover - 让它成为异步生成器

        _install_factory(service, _LeaksSecret(FakeProviderConfig()))

        events = _drain(service, session, project)

        assert events[-1]["type"] == "error"
        assert "sk-should-never-be-shown" not in events[-1]["message"]


# ============================================================================
# 退回非流式
# ============================================================================


class TestNonStreamingModel:
    """模型没勾「支持流式」时必须真的退回同步。"""

    def test_falls_back_to_a_single_delta(
        self, service: ChatService, session: str, project: str, db: Database
    ) -> None:
        """整段生成完当成一个 delta 推出去，回复照样落库。

        `resolver` 对「未标记支持流式」只给警告，警告原文承诺的是
        「禁用流式显示，需等全文生成完毕」。照发流式请求会让上游 400，
        而用户看到的会是「模型不可用」这种与真因无关的说法。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        provider = _reply_provider("一次给完的回复。")
        factory = _install_factory(service, provider, supports_streaming=False)

        events = _drain(service, session, project)

        #: 整段只推一次，且确实经过了模型（Provider 收到过请求）。
        assert _deltas(events) == ["一次给完的回复。"]
        assert len(provider.calls) == 1
        assert events[-1]["type"] == "done"
        assert _messages(db, session)[-1]["content"] == "一次给完的回复。"
        #: 退回路径的调用同样要进 `agent_runs`，否则这批调用的成本无处可查。
        assert len(factory.recorded) == 1
        assert factory.recorded[0].tokens_out > 0

    def test_model_is_resolved_only_once(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """退回时不能再解析一遍模型。

        白做一遍之外还有个更隐蔽的问题：两次解析之间配置可能已经改了，
        于是「判断支持不支持流式」看的是一个模型，「实际生成」用的是另一个，
        出问题时两边对不上。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        factory = _install_factory(
            service, _reply_provider("同步回复。"), supports_streaming=False
        )

        _drain(service, session, project)

        assert len(factory.built) == 1, f"造了 {len(factory.built)} 次 Agent"

    def test_does_not_call_stream_complete(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """不能对不支持流式的模型发流式请求。"""
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))

        class _RefusesStreaming(FakeProvider):
            async def stream_complete(self, request, usage_sink=None):
                raise AssertionError("对不支持流式的模型发起了流式请求")
                yield ""  # pragma: no cover

        #: 只覆盖 `stream_complete`，`complete` 仍然正常工作 —— 于是
        #: 「走了流式」会失败，「走了同步」会通过。
        provider = _RefusesStreaming(
            FakeProviderConfig(structured_response={
                "reply": "同步回复。",
                "grounded_in": [],
                "answered_from_data": False,
            })
        )
        _install_factory(service, provider, supports_streaming=False)

        events = _drain(service, session, project)

        assert events[-1]["type"] == "done"
        assert _deltas(events) == ["同步回复。"]


# ============================================================================
# 没有可流的东西
# ============================================================================


class TestNothingToStream:
    """反问与写操作的文案是确定性的，不假装流式。"""

    def test_clarification_is_one_delta_not_fake_chunks(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """unknown 的反问推一整段（规格 4.5）。

        按字切片假装流式是原先 SSE 的做法（按空格切，中文根本切不开）。
        那既骗不到人，又让「这条流是真的吗」这个问题无法回答。
        """
        _stub_intent(
            service,
            _Intent(
                IntentType.UNKNOWN,
                needs_clarification=True,
                clarifying_question="您是想改设定，还是想让我写这一段？",
            ),
        )
        #: 刻意**不装**工厂：反问这条路一次模型调用都不该发。
        service._agent_factory = None

        events = _drain(service, session, project)

        assert _deltas(events) == ["您是想改设定，还是想让我写这一段？"]
        assert events[-1]["type"] == "done"
        assert events[-1]["needs_clarification"] is True

    def test_write_action_streams_nothing_and_keeps_the_card(
        self,
        service: ChatService,
        session: str,
        project: str,
        chapter: str,
        db: Database,
    ) -> None:
        """写操作的产物是一张待批准的卡，不是一段正文（规格 4.3）。

        这一轮没有可流的文本，但卡片必须照旧装配并落库 —— 少了它，
        确认闸门就没有可点的东西。

        要传 `chapter_id`：这张卡的目标章节由服务层解析，拿不到目标时刻意
        不发卡。原先这条用例不传也能过，因为那时 payload 恒为 `{}`。
        """
        _stub_intent(service, _Intent(IntentType.START_CHAPTER_CREATION))
        service._agent_factory = None

        events = _drain(service, session, project, chapter_id=chapter)

        assert events[-1]["type"] == "done"
        assert events[-1]["cards"], "写操作没有产出操作卡"
        rows = _messages(db, session)
        assert [row["role"] for row in rows] == ["user", "assistant"]

    def test_write_action_without_chapter_target_explains_instead(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """拿不到目标章节时不发卡，改在回复里说清缺什么。

        与上一条成对：上一条守「有目标就发卡」，这条守「没目标就别发」。
        少了这条，把「不发卡」改回「发空卡」不会有任何测试变红。
        """
        _stub_intent(service, _Intent(IntentType.START_CHAPTER_CREATION))
        service._agent_factory = None

        events = _drain(service, session, project)

        assert events[-1]["type"] == "done"
        assert events[-1]["cards"] == []
        # 规格 23.1：要说清下一步怎么做。这段话走 delta 推出去（写操作没有
        # 模型调用，但这一句仍然是要给用户看的正文），所以两处都该有它。
        assert "哪一章" in _deltas(events)[0]
        assert "哪一章" in events[-1]["content"]


# ============================================================================
# 与同步路径的一致性
# ============================================================================


class TestSharedWithSyncPath:
    """两条路必须走同一批判断，否则会慢慢分叉。"""

    def test_history_is_rendered_once(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """一轮只读一次对话历史。

        同步路径已经修过这一条：意图分发与组织回复要的是**同一份**历史，
        分两次读不仅多查一遍库，两次之间历史还可能变了（同一会话的并发
        请求），那会让出问题时无从复现。流式路径不能把它丢掉。
        """
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        _install_factory(service, _reply_provider())

        calls: list[str] = []
        original = service._render_recent_turns

        def counting(session_id: str, **kwargs: Any) -> str:
            calls.append(session_id)
            return original(session_id, **kwargs)

        service._render_recent_turns = counting

        _drain(service, session, project)

        assert len(calls) == 1, f"历史被读了 {len(calls)} 次"

    def test_requested_action_reaches_the_dispatcher(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """界面档位在流式路径上同样是先验。

        档位原先只是个装饰：它被当成 tag 发出去，唯一去向是 Lorebook
        检索，从未到达意图分发。流式路径要接住它，否则「派活」档位在
        流式下又变回装饰。
        """
        seen: list[dict[str, Any]] = []

        def fake_run(**kwargs: Any) -> Any:
            seen.append(kwargs)
            envelope = Mock()
            envelope.output = _Intent(IntentType.CASUAL_CHAT)
            return envelope

        service._intent_agent.run = fake_run
        _install_factory(service, _reply_provider())

        _drain(service, session, project, requested_action="prose")

        assert len(seen) == 1
        rendered = seen[0]["requested_action"]
        # 「派活」是界面上那个档位的名字。断言它是为了确认渲染出来的确实是
        # prose 那一档的文案——档位名改了这里要跟着改，否则这条断言会变成
        # 「渲染了某个字符串」，不再钉住是哪一档。
        assert "派活" in rendered
        #: 是先验不是结论：仍然要按话本身判断，仍然可能反问。
        assert "仍然按话本身判断" in rendered
        assert "unknown" in rendered

    def test_action_tag_is_not_used_for_retrieval(
        self, service: ChatService, session: str, project: str
    ) -> None:
        """档位不参与 Lorebook 检索。"""
        _stub_intent(service, _Intent(IntentType.CASUAL_CHAT))
        _install_factory(service, _reply_provider())

        seen: list[list[str]] = []
        original = service._context_builder.build_for_chat

        def spy(*, project_id: str, tags: list[str], persist: bool):
            seen.append(list(tags))
            return original(project_id=project_id, tags=tags, persist=persist)

        service._context_builder.build_for_chat = spy

        _drain(service, session, project, tags=["势力甲"])

        assert seen == [["势力甲"]]
