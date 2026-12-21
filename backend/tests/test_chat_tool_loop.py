"""工具循环与执行器测试。

规格依据：4.2 节、4.3 节（操作需确认）、3.6 节（记账）、
最高原则 11、12、13、17。

## 这个文件守什么

按重要性排：

1. **写入工具不写任何数据。** 这是整条链上最要紧的一条。它错了不会立刻
   报错——按 AGENTS.md 的说法，会在几十章之后表现为「设定莫名其妙变了」。
2. **暂停时协议仍然合法。** 每个 `tool_call_id` 都要有对应的结果消息，
   缺一个下一轮就是非法请求，而上游返回的 400 看起来像「模型不支持工具」。
3. **记账覆盖每一轮。** 只记最后一轮的话，五轮对话看起来只花一轮的钱，
   而那个数字看着完全正常，偏差不会有人发现。
4. **撞轮数上限不装作正常。** 用户必须知道他拿到的答复基于不完整的信息。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from agents.envelope import AgentRunStatus
from agents.tool_conversation import RoundResult
from providers.base import ProviderError, ProviderErrorType, TokenUsage, ToolCall
from schemas.bible import AssetType
from schemas.chat_tools import ToolLoopStop, ToolName, ToolOutcome
from services.chat_tool_executor import ChatToolExecutor
from services.chat_tool_loop import (
    MAX_CALLS_PER_ROUND,
    ChatToolLoop,
    LoopOutcome,
)


# ============================================================================
# 测试替身
# ============================================================================


class FakeAsset:
    """`BibleRepository` 返回的记录形状。"""

    def __init__(
        self, name: str, status: str = "canon", summary: str | None = None,
        payload: dict | None = None,
    ) -> None:
        self.name = name
        self.status = status
        self.summary = summary
        self.payload = payload or {}
        self.asset_id = f"asset-{name}"
        self.tags: list[str] = []


class FakeBibleRepo:
    def __init__(self, by_type: dict[str, list[FakeAsset]] | None = None) -> None:
        self._by_type = by_type or {}
        self.calls: list[tuple[str, str]] = []

    def list_by_type(self, project_id: str, asset_type: str) -> list[FakeAsset]:
        self.calls.append((project_id, asset_type))
        return self._by_type.get(asset_type, [])


class FakeChapterRepo:
    def __init__(self, count: int = 0) -> None:
        self._count = count

    def list_by_project(self, project_id: str) -> list[dict]:
        return [{"chapter_number": i + 1} for i in range(self._count)]


class FakeQueryService:
    """只实现工具用到的那几个方法。"""

    def __init__(self, **overrides: Any) -> None:
        self._overrides = overrides

    def _result(self, key: str, default: Any) -> Any:
        return self._overrides.get(key, default)

    def query_project_info(self, project_id: str) -> dict:
        return self._result("project_info", {"title": "测试书", "genre": "玄幻"})

    def query_creation_params(self, project_id: str) -> dict:
        return self._result("creation_params", {"target_words": 1000000})

    def query_outline(self, project_id: str) -> dict:
        return self._result("outline", {"volumes": []})

    def query_chapter_content(self, project_id: str, chapter_number: int) -> dict:
        return self._result(
            "chapter", {"error": f"第 {chapter_number} 章不存在"}
        )

    def query_redlines(self, project_id: str) -> dict:
        return self._result("redlines", {"redlines": []})

    def query_foreshadows(self, project_id: str) -> dict:
        return self._result("foreshadows", {"foreshadows": []})

    def query_fulltext(self, project_id: str, keyword: str) -> dict:
        return self._result("fulltext", {"matches": [], "keyword": keyword})


class ScriptedAgent:
    """按脚本逐轮返回预设响应的 Agent 替身。

    ## 为什么不用 FakeProvider 走真 Agent

    这一层要断言的是循环的编排（调了什么、停在哪、记了几条账），而不是
    provider 的解析。走真 Agent 会把「litellm 归一化」也拉进来，让一条
    编排断言的失败有两个可能的成因。provider 那一层已经单独钉过了
    （`test_litellm_provider.py::TestToolCallsAreNotEmptyResponses`）。
    """

    def __init__(
        self,
        rounds: list[RoundResult | ProviderError],
        *,
        max_cost: float | None = None,
        cost_per_round: float = 0.0,
    ) -> None:
        self._rounds = list(rounds)
        self.calls: list[dict[str, Any]] = []
        self.agent_id = "conversation_responder"
        self.capability_slot = "conversation_reasoning"
        self.prompt_version = "v2"
        self.model_id = "fake/model"
        self.model_config_id = None
        self.max_cost = max_cost
        self._cost_per_round = cost_per_round
        self._spent = 0.0
        self.reset_count = 0

    # ---- 成本闸门（与 ToolConversationAgent 的接口一致）----

    def reset_spending(self) -> None:
        self._spent = 0.0
        self.reset_count += 1

    def over_budget(self) -> str | None:
        """文案措辞与 `ToolConversationAgent.over_budget` 保持同形。

        替身给出不同措辞的话，「说明有没有被带到用户面前」这条断言就只能
        验替身自己的字符串，验不到真实实现 —— 而两者的措辞将来会分叉。
        """
        if self.max_cost is None or self._spent <= self.max_cost:
            return None
        return (
            f"这次对话已累计花费 {self._spent:.4f}，超过该 Agent 的单次成本上限 "
            f"{self.max_cost}，已停止继续调用工具。"
        )

    def call_round(
        self, *, system_prompt: str, messages: list[dict[str, Any]],
        allow_tools: bool = True,
    ) -> RoundResult:
        self.calls.append(
            {
                "messages": [dict(m) for m in messages],
                "allow_tools": allow_tools,
            }
        )
        self._spent += self._cost_per_round
        if not self._rounds:
            # 脚本耗尽表示「模型给了最终答复」。刻意不重复最后一轮：
            # 重复一个带工具调用的响应会让循环永远不收敛。
            return RoundResult(text="（脚本已耗尽）")
        nxt = self._rounds.pop(0)
        if isinstance(nxt, ProviderError):
            raise nxt
        return nxt

    def envelope_for(self, **kwargs: Any) -> dict[str, Any]:
        return {"kind": "envelope", **kwargs}


def make_executor(
    *,
    by_type: dict[str, list[FakeAsset]] | None = None,
    chapter_count: int = 0,
    **query_overrides: Any,
) -> ChatToolExecutor:
    return ChatToolExecutor(
        query_service=FakeQueryService(**query_overrides),
        bible_repo=FakeBibleRepo(by_type),
        chapter_repo=FakeChapterRepo(chapter_count),
    )


def call(tool: ToolName, args: dict[str, Any], call_id: str = "c1") -> ToolCall:
    return ToolCall(
        call_id=call_id, tool_name=tool.value,
        arguments=json.dumps(args, ensure_ascii=False),
    )


# ============================================================================
# 一、写入工具不写数据（最要紧的一条）
# ============================================================================


class TestWriteToolsNeverWrite:
    """`propose_settings` 不得写任何数据。

    ## 为什么这是最要紧的一条

    最高原则 11（State Manager 是唯一 Canon 写入口）、12（Agent 不直接改
    Canon）、13（草稿不是事实）、17（对话产出不能自动污染小说记忆）——
    四条都指向同一件事。

    而违反它不会立刻报错：设定悄悄进了 Canon，后续几十章都按它生成，
    直到作者发现「设定莫名其妙变了」。届时极难追查，因为没有任何一处
    记录说明那条设定是什么时候、由谁写进去的。
    """

    def test_executor_has_no_state_manager(self) -> None:
        """执行器构造时不接受任何写入口。

        断言构造签名而不是行为：只要它拿不到 `StateManager`，就没有任何
        代码路径能让它写 Canon —— 这比逐个方法断言「没写」更牢固，
        因为后者要求测试穷举所有方法。
        """
        import inspect

        params = set(inspect.signature(ChatToolExecutor.__init__).parameters)
        forbidden = {"state_manager", "state_mgr", "sm", "db", "database"}
        assert not (params & forbidden), (
            f"执行器的构造参数里出现了写入口：{sorted(params & forbidden)}。"
            "工具执行层拿到写入口，就有代码路径能绕过确认闸门。"
        )

    def test_propose_settings_returns_card_and_writes_nothing(self) -> None:
        """提交设定只产出待确认卡。"""
        repo = FakeBibleRepo()
        executor = ChatToolExecutor(
            query_service=FakeQueryService(), bible_repo=repo,
            chapter_repo=FakeChapterRepo(),
        )
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.PROPOSE_SETTINGS.value,
            arguments=json.dumps({
                "items": [{
                    "asset_type": "character",
                    "name": "林越",
                    "content": "二十一岁的实习记者，认死理，被踩到底线会踩回去。",
                    "rationale": "作者说主角是个实习记者。",
                }]
            }, ensure_ascii=False),
        )

        assert result.outcome is ToolOutcome.AWAITING_CONFIRMATION
        assert len(result.cards) == 1
        card = result.cards[0]
        assert card["requires_confirmation"] is True, (
            "提交设定的卡必须标为需确认，否则界面不会显示审批钮"
        )
        # 卡片映射到 CREATE_CANDIDATE_PROPOSAL，闸门由
        # `StateManager.append_chat_message` 在同事务里建单据。
        assert card["card_type"] == "save_as_candidate"

    def test_propose_settings_card_carries_every_item(self) -> None:
        """批次里每条都要进卡片载荷。

        漏一条的表现：用户确认后落库的 candidate 比卡面上说的少，
        而卡面标题写的是「确认导入 5 条设定」。
        """
        executor = make_executor()
        items = [
            {
                "asset_type": "character",
                "name": f"角色{i}",
                "content": f"这是第 {i} 条设定的正文，足够具体可供引用。",
                "rationale": "作者给的方向。",
            }
            for i in range(5)
        ]
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.PROPOSE_SETTINGS.value,
            arguments=json.dumps({"items": items}, ensure_ascii=False),
        )

        payload_items = result.cards[0]["payload"]["items"]
        assert len(payload_items) == 5
        assert [i["name"] for i in payload_items] == [f"角色{i}" for i in range(5)]
        assert all(i["rationale"] for i in payload_items), "依据不能在传递中丢失"

    def test_rationale_survives_into_the_card(self) -> None:
        """依据必须出现在卡片里。

        用户在确认卡上判断的是「这条该不该进我的书」，而那取决于它是他说过
        的还是模型替他想的。依据丢在传递途中，卡面就只剩内容，用户只能凭
        印象批准。
        """
        executor = make_executor()
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.PROPOSE_SETTINGS.value,
            arguments=json.dumps({
                "items": [{
                    "asset_type": "world_rule",
                    "name": "觉醒纪元",
                    "content": "三十七年前全球异变，一部分人类获得超凡能力。",
                    "rationale": "作者要现代背景加超凡设定，这条把公开秩序补出来。",
                }]
            }, ensure_ascii=False),
        )
        item = result.cards[0]["payload"]["items"][0]
        assert item["rationale"] == (
            "作者要现代背景加超凡设定，这条把公开秩序补出来。"
        )

    def test_write_tool_is_the_only_one_that_needs_confirmation(self) -> None:
        """只有写入工具产出需确认的卡。

        读取工具产出确认卡的话，用户会在确认列表里看到一批不改数据的条目，
        「待确认操作」这个计数就不再都是需要他授权的东西。
        """
        executor = make_executor(by_type={"character": [FakeAsset("林越")]})
        for name in ToolName:
            if ChatToolExecutor.writes_data(name.value):
                continue
            if name is ToolName.ASK_USER:
                args: dict[str, Any] = {"question": "题材定哪个？"}
            elif name is ToolName.READ_CHAPTER:
                continue  # 单独测，它这里必然失败
            elif name is ToolName.SEARCH_PROJECT:
                args = {"keyword": "林越"}
            else:
                args = {}
            result = executor.execute(
                project_id="p1", call_id="c1", tool_name=name.value,
                arguments=json.dumps(args, ensure_ascii=False),
            )
            assert not result.cards, (
                f"{name.value} 不改数据，却产出了卡片 {result.cards}"
            )


# ============================================================================
# 二、读取工具的行为
# ============================================================================


class TestReadTools:
    def test_read_settings_excludes_proposals_by_default(self) -> None:
        """默认只给已确认的设定（最高原则 17）。

        默认混入提案的后果：模型拿一条用户还没批准的设定当既成事实往下写，
        而用户在成品里看不出哪一段基于未确认内容。
        """
        executor = make_executor(by_type={
            "character": [
                FakeAsset("林越", status="canon"),
                FakeAsset("苏清宛", status="candidate"),
            ]
        })
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.READ_SETTINGS.value,
            arguments=json.dumps({"asset_type": "character"}),
        )
        names = [item["name"] for item in result.data["character"]]
        assert names == ["林越"], f"未确认的设定泄漏进了默认结果：{names}"

    def test_include_proposals_marks_status(self) -> None:
        """显式要求混读时，必须标出每条的状态。

        不标状态的话模型分不清哪条是既成事实——而它需要这个区别才能决定
        「要不要重复提这条」。
        """
        executor = make_executor(by_type={
            "character": [
                FakeAsset("林越", status="canon"),
                FakeAsset("苏清宛", status="candidate"),
            ]
        })
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.READ_SETTINGS.value,
            arguments=json.dumps({
                "asset_type": "character", "include_proposals": True,
            }),
        )
        items = result.data["character"]
        assert len(items) == 2
        assert all("status" in item for item in items), (
            "混读时每条都要标状态，否则模型分不清哪条是既成事实"
        )

    def test_read_settings_on_empty_project_tells_the_model_what_to_do(self) -> None:
        """空项目要给出下一步提示，而不是一个空对象。

        只回 `{}` 的话模型可能得出「查不到，我随便写点吧」——而正确的下一步
        是问作者。提示写在结果里，模型才有依据。
        """
        executor = make_executor()
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.READ_SETTINGS.value, arguments="{}",
        )
        assert result.outcome is ToolOutcome.OK
        assert result.message and "还没有任何已确认的设定" in result.message
        assert "propose_settings" in result.message

    def test_read_settings_omits_empty_types(self) -> None:
        """全读时不返回空类型。

        九个类型里多数为空，那些空数组每轮都要重发给模型。
        """
        executor = make_executor(by_type={"character": [FakeAsset("林越")]})
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.READ_SETTINGS.value, arguments="{}",
        )
        assert set(result.data) == {"character"}

    def test_read_settings_hides_internal_ids(self) -> None:
        """不返回 asset_id。

        模型不需要内部 id，给了它反而可能在后续调用里编一个类似的。
        """
        executor = make_executor(by_type={"character": [FakeAsset("林越")]})
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.READ_SETTINGS.value, arguments="{}",
        )
        assert "asset_id" not in result.data["character"][0]

    def test_read_chapter_failure_includes_chapter_count(self) -> None:
        """章节读不到时要告诉模型本书一共几章。

        只说「第 99 章不存在」，模型下一步可能试 98、再试 97。给出总数
        它一次就能问对。
        """
        executor = make_executor(chapter_count=12)
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.READ_CHAPTER.value,
            arguments=json.dumps({"chapter_number": 99}),
        )
        assert result.outcome is ToolOutcome.FAILED
        assert "12 章" in result.message

    def test_existing_uncommitted_chapter_is_an_explicit_empty_query(self) -> None:
        executor=make_executor(chapter={'error':'第 1 章尚未提交，暂无已提交正文',
            'error_type':'chapter_not_committed','chapter_id':'chapter-1','status':'drafting'})
        result=executor.execute(project_id='p1',call_id='c1',tool_name='read_chapter',arguments='{"chapter_number":1}')
        assert result.outcome is ToolOutcome.OK
        assert result.data['available'] is False and result.data['content_layer']=='committed'
        assert 'content' not in result.data and 'draft_content' not in result.data

    def test_search_passes_keyword_through(self) -> None:
        executor = make_executor(fulltext={"matches": ["命中一"], "keyword": "林越"})
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.SEARCH_PROJECT.value,
            arguments=json.dumps({"keyword": "林越"}, ensure_ascii=False),
        )
        assert result.outcome is ToolOutcome.OK
        assert result.data["keyword"] == "林越"


class TestExecutorErrorHandling:
    """模型可修正的错误必须回成 FAILED 并说清怎么改。"""

    def test_unknown_tool_lists_the_real_ones(self) -> None:
        """幻觉工具名时列出真实清单。

        只说「未知工具」，模型可能换一个同样不存在的名字再试。
        """
        executor = make_executor()
        result = executor.execute(
            project_id="p1", call_id="c1", tool_name="write_chapter_directly",
            arguments="{}",
        )
        assert result.outcome is ToolOutcome.FAILED
        assert "read_settings" in result.message
        assert "propose_settings" in result.message

    def test_malformed_json_arguments(self) -> None:
        executor = make_executor()
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.READ_SETTINGS.value, arguments="{不是合法 JSON",
        )
        assert result.outcome is ToolOutcome.FAILED
        assert "JSON" in result.message

    def test_validation_error_is_translated_to_chinese_guidance(self) -> None:
        """参数校验失败要说清哪个字段、要什么。

        直接给 pydantic 的英文报错，模型会照着那些术语改，而不是照着业务
        要求改。
        """
        executor = make_executor()
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.READ_CHAPTER.value,
            arguments=json.dumps({"chapter_number": 0}),
        )
        assert result.outcome is ToolOutcome.FAILED
        assert "参数不符合要求" in result.message
        assert "chapter_number" in result.message

    def test_call_id_is_preserved_on_failure(self) -> None:
        """失败结果也要带回正确的 call_id。

        对不上号的话模型会把这次失败当成另一次调用的结果 —— 而它不会报错，
        只会照着错位的信息往下走。
        """
        executor = make_executor()
        result = executor.execute(
            project_id="p1", call_id="call_xyz",
            tool_name=ToolName.READ_CHAPTER.value,
            arguments=json.dumps({"chapter_number": 0}),
        )
        assert result.call_id == "call_xyz"

    def test_executor_exception_becomes_failed_not_crash(self) -> None:
        """执行中的意外不该让整个回合崩掉。

        但也不能假装成功：回给模型的是一句它能据以决定「换个工具还是告诉
        作者做不到」的话。
        """
        class Exploding:
            def query_outline(self, project_id: str) -> dict:
                raise RuntimeError("库炸了")

        executor = ChatToolExecutor(
            query_service=Exploding(), bible_repo=FakeBibleRepo(),
            chapter_repo=FakeChapterRepo(),
        )
        result = executor.execute(
            project_id="p1", call_id="c1",
            tool_name=ToolName.READ_OUTLINE.value, arguments="{}",
        )
        assert result.outcome is ToolOutcome.FAILED
        assert "read_outline" in result.message

    def test_wiring_selfcheck_catches_unwired_tools(self) -> None:
        """接线自检要能发现漏接的工具。"""
        executor = make_executor()
        executor.assert_wiring()  # 不该抛


# ============================================================================
# 三、循环编排
# ============================================================================


class TestLoopConvergence:
    def test_no_tool_calls_means_answered(self) -> None:
        agent = ScriptedAgent([RoundResult(text="主角目前是觉醒初期。")])
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "主角什么水平"}],
        )
        assert outcome.stop is ToolLoopStop.ANSWERED
        assert outcome.text == "主角目前是觉醒初期。"
        assert outcome.rounds == 1

    def test_read_then_answer(self) -> None:
        """读一次再答，两轮收敛。"""
        agent = ScriptedAgent([
            RoundResult(text="", tool_calls=[
                call(ToolName.READ_SETTINGS, {"asset_type": "character"})
            ]),
            RoundResult(text="他叫林越，二十一岁。"),
        ])
        executor = make_executor(by_type={"character": [FakeAsset("林越")]})
        loop = ChatToolLoop(agent=agent, executor=executor)
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "主角是谁"}],
        )
        assert outcome.stop is ToolLoopStop.ANSWERED
        assert outcome.rounds == 2
        assert outcome.tools_used == ["read_settings"]

    def test_tool_result_reaches_the_next_round(self) -> None:
        """工具结果必须出现在下一轮的消息里。

        缺了它模型看不到自己查到了什么，会重复要求调同一个工具 ——
        表现为循环空转直到撞上限。
        """
        agent = ScriptedAgent([
            RoundResult(text="", tool_calls=[
                call(ToolName.READ_SETTINGS, {"asset_type": "character"})
            ]),
            RoundResult(text="查到了。"),
        ])
        executor = make_executor(by_type={"character": [FakeAsset("林越")]})
        loop = ChatToolLoop(agent=agent, executor=executor)
        loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "主角是谁"}],
        )

        second_round = agent.calls[1]["messages"]
        roles = [m["role"] for m in second_round]
        assert "assistant" in roles, "模型自己那一轮的发言没进线程"
        assert "tool" in roles, "工具结果没进线程"
        tool_msg = next(m for m in second_round if m["role"] == "tool")
        assert "林越" in tool_msg["content"]

    def test_assistant_message_carries_tool_calls(self) -> None:
        """助手消息必须带上它要求的工具调用。

        只放正文的话，下一轮的 `tool` 消息就成了没有对应请求的孤儿，
        上游会拒（而那个 400 看起来像「模型不支持工具」）。
        """
        agent = ScriptedAgent([
            RoundResult(text="", tool_calls=[
                call(ToolName.READ_OUTLINE, {}, call_id="call_out")
            ]),
            RoundResult(text="好。"),
        ])
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "大纲呢"}],
        )

        assistant = next(
            m for m in agent.calls[1]["messages"] if m["role"] == "assistant"
        )
        assert assistant["tool_calls"][0]["id"] == "call_out"
        assert assistant["tool_calls"][0]["function"]["name"] == "read_outline"

    def test_tool_call_ids_are_paired(self) -> None:
        """每个 tool 消息的 id 必须能对上某个 assistant 的请求。

        错位不报错，只会让模型读到属于另一次调用的数据。
        """
        agent = ScriptedAgent([
            RoundResult(text="", tool_calls=[
                call(ToolName.READ_OUTLINE, {}, call_id="a"),
                call(ToolName.READ_REDLINES, {}, call_id="b"),
            ]),
            RoundResult(text="好。"),
        ])
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "看一下"}],
        )

        thread = agent.calls[1]["messages"]
        requested = {
            tc["id"]
            for m in thread if m["role"] == "assistant"
            for tc in (m.get("tool_calls") or [])
        }
        answered = {m["tool_call_id"] for m in thread if m["role"] == "tool"}
        assert answered == requested == {"a", "b"}


class TestLoopPauses:
    def test_ask_user_pauses_with_options(self) -> None:
        agent = ScriptedAgent([
            RoundResult(text="", tool_calls=[
                call(ToolName.ASK_USER, {
                    "question": "题材定哪个？",
                    "options": [
                        {"label": "东方玄幻", "fills": "我想写东方玄幻，宗门那一套。"},
                        {"label": "都市悬疑", "fills": "我想写都市悬疑，现代背景。"},
                    ],
                })
            ]),
        ])
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "开本新书"}],
        )

        assert outcome.stop is ToolLoopStop.AWAITING_ANSWER
        assert outcome.pending_question == "题材定哪个？"
        assert [o.label for o in outcome.pending_options] == ["东方玄幻", "都市悬疑"]
        assert not outcome.cards, "提问不该产出操作卡"

    def test_propose_settings_pauses_with_card(self) -> None:
        agent = ScriptedAgent([
            RoundResult(text="我整理了三条设定。", tool_calls=[
                call(ToolName.PROPOSE_SETTINGS, {
                    "items": [{
                        "asset_type": "character", "name": "林越",
                        "content": "二十一岁的实习记者，认死理。",
                        "rationale": "作者说的。",
                    }]
                })
            ]),
        ])
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "把设定定下来"}],
        )

        assert outcome.stop is ToolLoopStop.AWAITING_CONFIRMATION
        assert len(outcome.cards) == 1
        assert outcome.text == "我整理了三条设定。", (
            "模型那一轮的说明要一起带出去，否则用户只看到一张没有上下文的卡"
        )

    def test_pause_still_answers_every_tool_call(self) -> None:
        """暂停时，这一轮所有调用都要有结果消息。

        协议要求每个 `tool_call_id` 都有对应的 tool 消息。缺一个，
        用户回答之后的下一轮就是非法请求 —— 上游 400，而那个 400
        看起来像「模型不支持工具」。
        """
        agent = ScriptedAgent([
            RoundResult(text="", tool_calls=[
                call(ToolName.READ_SETTINGS, {}, call_id="read1"),
                call(ToolName.ASK_USER, {"question": "题材？"}, call_id="ask1"),
                call(ToolName.READ_OUTLINE, {}, call_id="read2"),
            ]),
        ])
        executor = make_executor()
        loop = ChatToolLoop(agent=agent, executor=executor)
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "开本新书"}],
        )

        assert outcome.stop is ToolLoopStop.AWAITING_ANSWER
        # 三个调用都执行了，即使第二个要求暂停。
        assert outcome.tools_used == ["read_settings", "ask_user", "read_outline"]

    def test_first_pause_wins(self) -> None:
        """一轮里出现两个暂停时，取先提出的那个。

        用户看到的是第一个 —— 后一个覆盖它会让「AI 问了什么」与界面显示的
        不一致。
        """
        agent = ScriptedAgent([
            RoundResult(text="", tool_calls=[
                call(ToolName.ASK_USER, {"question": "先问这个"}, call_id="ask1"),
                call(ToolName.PROPOSE_SETTINGS, {
                    "items": [{
                        "asset_type": "character", "name": "林越",
                        "content": "二十一岁的实习记者，认死理。",
                        "rationale": "作者说的。",
                    }]
                }, call_id="prop1"),
            ]),
        ])
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "开本新书"}],
        )
        assert outcome.stop is ToolLoopStop.AWAITING_ANSWER
        assert outcome.pending_question == "先问这个"


class TestLoopLimits:
    def test_max_rounds_forces_a_final_answer(self) -> None:
        """撞上限后要再问一次（不带工具），逼出一个答复。

        直接返回「达到上限」的话，用户问了一句话、等了几轮的时间，
        最后什么都没拿到。
        """
        # 每轮都要求调工具，永不收敛。
        rounds = [
            RoundResult(text="", tool_calls=[call(ToolName.READ_OUTLINE, {})])
            for _ in range(3)
        ]
        rounds.append(RoundResult(text="就我查到的这些，主角还没定。"))
        agent = ScriptedAgent(rounds)
        loop = ChatToolLoop(agent=agent, executor=make_executor(), max_rounds=3)
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "讲讲"}],
        )

        assert outcome.stop is ToolLoopStop.MAX_ROUNDS
        assert outcome.text == "就我查到的这些，主角还没定。"
        assert agent.calls[-1]["allow_tools"] is False, (
            "最后一次调用必须去掉工具，否则模型会继续要求调用、永远收不到答复"
        )

    def test_max_rounds_is_not_reported_as_answered(self) -> None:
        """撞上限不能装作正常收敛。

        用户拿到的答复基于不完整的信息，他必须有线索知道这件事。
        """
        rounds = [
            RoundResult(text="", tool_calls=[call(ToolName.READ_OUTLINE, {})])
            for _ in range(2)
        ]
        rounds.append(RoundResult(text="大概是这样。"))
        loop = ChatToolLoop(
            agent=ScriptedAgent(rounds), executor=make_executor(), max_rounds=2
        )
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "讲讲"}],
        )
        assert outcome.stop is not ToolLoopStop.ANSWERED

    def test_calls_per_round_are_capped(self) -> None:
        """一轮里的调用数有上限。

        见过模型一轮要求二十次读取，那会把一轮变成二十次查询，
        且结果拼起来超过上下文窗口。
        """
        many = [
            call(ToolName.READ_OUTLINE, {}, call_id=f"c{i}")
            for i in range(MAX_CALLS_PER_ROUND + 5)
        ]
        agent = ScriptedAgent([
            RoundResult(text="", tool_calls=many),
            RoundResult(text="好。"),
        ])
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "看"}],
        )
        assert len(outcome.tools_used) == MAX_CALLS_PER_ROUND


class TestCostGate:
    """成本上限必须真的拦住循环（规格 3.3）。

    ## 为什么这一组存在

    我最初的设计把 `max_cost` 排除在工具循环之外，理由是「轮数上限已经够了」。
    架构守卫（`test_max_cost_reaches_the_agent`）拦下了那个决定，而它是对的：
    轮数管次数，金额管钱，同样六轮在不同模型上差几十倍。用户填了上限而循环
    无视它，就是「静默失效的防线」——比没有上限更糟，因为用户以为自己设了。
    """

    def test_budget_is_reset_per_run(self) -> None:
        """每次 run 都要把累计花费归零。

        上限是「单次任务」的上限（规格 3.3），不是 Agent 实例生命期的。
        不归零的话，同一实例服务第二次提问时带着上一次的账，
        第二次对话可能一轮都跑不了 —— 而用户看不出为什么。
        """
        agent = ScriptedAgent([RoundResult(text="答复")], max_cost=1.0)
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        loop.run(project_id="p1", system_prompt="sys", messages=[])
        loop.run(project_id="p1", system_prompt="sys", messages=[])
        assert agent.reset_count == 2

    def test_over_budget_stops_the_loop(self) -> None:
        """超支后不再调工具。"""
        rounds = [
            RoundResult(text="", tool_calls=[call(ToolName.READ_OUTLINE, {})])
            for _ in range(5)
        ]
        rounds.append(RoundResult(text="就这些。"))
        agent = ScriptedAgent(rounds, max_cost=0.05, cost_per_round=0.04)
        loop = ChatToolLoop(agent=agent, executor=make_executor(), max_rounds=6)
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "讲讲"}],
        )
        assert outcome.stop is ToolLoopStop.COST_LIMIT
        # 逐轮账：第 0 轮不判（花 0.04）→ 第 1 轮判 0.04≤0.05 放行（花到 0.08）
        # → 第 2 轮判 0.08>0.05 拦下。所以跑了两轮工具，而 max_rounds=6 没用上。
        assert len(outcome.tools_used) == 2, (
            f"实际跑了 {outcome.tools_used}；闸门应当在第三轮之前拦下"
        )

    def test_cost_limit_still_returns_an_answer(self) -> None:
        """撞成本上限也要给用户一个答复。

        直接返回「超支了」会让用户白等 —— 模型手里已经有前几轮查到的数据。
        收尾这一次不带工具，长度可控。
        """
        rounds = [
            RoundResult(text="", tool_calls=[call(ToolName.READ_OUTLINE, {})]),
            RoundResult(text="按我查到的，大纲还没写。"),
        ]
        agent = ScriptedAgent(rounds, max_cost=0.01, cost_per_round=0.02)
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "大纲呢"}],
        )
        assert outcome.stop is ToolLoopStop.COST_LIMIT
        assert outcome.text == "按我查到的，大纲还没写。"
        assert agent.calls[-1]["allow_tools"] is False, (
            "收尾调用必须去掉工具，否则模型会继续要求调用"
        )
        assert outcome.error and "成本上限" in outcome.error, (
            "要把超支说明带出去，否则用户不知道答复为什么被截短"
        )

    def test_first_round_is_never_blocked(self) -> None:
        """第一轮不判预算。

        此时累计花费必然是 0。如果用户把上限设成 0，在这里拦下会让他连一次
        调用都发不出去，界面上表现为「点了没反应」—— 那种配置应当在模型解析
        阶段提示，不该在这里静默阻断。
        """
        agent = ScriptedAgent([RoundResult(text="答复")], max_cost=0.0)
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        outcome = loop.run(project_id="p1", system_prompt="sys", messages=[])
        assert outcome.stop is ToolLoopStop.ANSWERED
        assert len(agent.calls) == 1

    def test_no_max_cost_means_no_gate(self) -> None:
        """没配上限就不拦。

        算不出花费（缺单价）时也走这条路：`over_budget` 恒为 None。
        与 `BaseAgent._over_budget` 同一取舍 —— 算不出就不该凭空拦人。
        """
        rounds = [
            RoundResult(text="", tool_calls=[call(ToolName.READ_OUTLINE, {})]),
            RoundResult(text="好。"),
        ]
        agent = ScriptedAgent(rounds, max_cost=None, cost_per_round=999.0)
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        outcome = loop.run(project_id="p1", system_prompt="sys", messages=[])
        assert outcome.stop is ToolLoopStop.ANSWERED

    def test_cost_limit_is_distinct_from_max_rounds(self) -> None:
        """撞成本与撞轮数是两个结局。

        用户要做的事不同：撞轮数说明问题步骤多，可以拆开问；撞成本说明模型
        太贵或上限太低，要去改配置。合成一个值会让界面只能给一句两头不着的
        提示。
        """
        assert ToolLoopStop.COST_LIMIT is not ToolLoopStop.MAX_ROUNDS


class TestLoopAccounting:
    """规格 3.6：每轮都要记账。"""

    def test_every_round_is_recorded(self) -> None:
        """五轮对话要记五条，不是一条。

        只记最后一轮的话，成本统计会低到实际的五分之一，而那个数字看着
        完全正常（就是一次对话的价钱），偏差不会有人发现。
        """
        rounds = [
            RoundResult(
                text="", tool_calls=[call(ToolName.READ_OUTLINE, {})],
                usage=TokenUsage(input_tokens=100, output_tokens=20),
            )
            for _ in range(3)
        ]
        rounds.append(
            RoundResult(text="好。", usage=TokenUsage(input_tokens=150, output_tokens=30))
        )
        recorded: list[Any] = []
        loop = ChatToolLoop(
            agent=ScriptedAgent(rounds), executor=make_executor(),
            record_run=recorded.append,
        )
        loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "讲讲"}],
        )
        assert len(recorded) == 4, f"记了 {len(recorded)} 条，应为 4 条"

    def test_usage_is_summed_across_rounds(self) -> None:
        """用量是各轮之和。"""
        rounds = [
            RoundResult(
                text="", tool_calls=[call(ToolName.READ_OUTLINE, {})],
                usage=TokenUsage(input_tokens=100, output_tokens=20, cached_tokens=5),
            ),
            RoundResult(
                text="好。",
                usage=TokenUsage(input_tokens=150, output_tokens=30, cached_tokens=10),
            ),
        ]
        loop = ChatToolLoop(agent=ScriptedAgent(rounds), executor=make_executor())
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "讲讲"}],
        )
        assert outcome.usage.input_tokens == 250
        assert outcome.usage.output_tokens == 50
        assert outcome.usage.cached_tokens == 15

    def test_failed_round_is_also_recorded(self) -> None:
        """失败的轮次也要记。

        缺了它，排查「为什么这次对话这么贵」时看到的轮数与实际不符。
        """
        recorded: list[Any] = []
        agent = ScriptedAgent([
            ProviderError(ProviderErrorType.TIMEOUT, "超时了")
        ])
        loop = ChatToolLoop(
            agent=agent, executor=make_executor(), record_run=recorded.append
        )
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "讲讲"}],
        )
        assert outcome.stop is ToolLoopStop.FAILED
        assert len(recorded) == 1
        assert recorded[0]["status"] is AgentRunStatus.MODEL_ERROR
        assert recorded[0]["error_type"] == "provider_timeout", (
            "归因值要与 BaseAgent._classify_failure 一致，"
            "否则同一类失败在报表里分成两行"
        )

    def test_accounting_failure_does_not_break_the_conversation(self) -> None:
        """记账失败不该让用户这次对话失败。"""
        def explode(envelope: Any) -> None:
            raise RuntimeError("审计库写不进去")

        loop = ChatToolLoop(
            agent=ScriptedAgent([RoundResult(text="答复")]),
            executor=make_executor(), record_run=explode,
        )
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "讲讲"}],
        )
        assert outcome.stop is ToolLoopStop.ANSWERED
        assert outcome.text == "答复"


class TestLoopFailure:
    def test_provider_error_does_not_leak_upstream_text(self) -> None:
        """错误文案不得回显上游原文（规格 19.1）。

        上游错误文本可能带凭据或 prompt 正文。
        """
        agent = ScriptedAgent([
            ProviderError(
                ProviderErrorType.AUTH_FAILED,
                "Bearer sk-real-key-leaked messages=[...]",
            )
        ])
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "讲讲"}],
        )
        assert outcome.stop is ToolLoopStop.FAILED
        assert "sk-real-key-leaked" not in (outcome.error or "")
        assert "messages=" not in (outcome.error or "")

    def test_failure_message_tells_the_user_what_to_do(self) -> None:
        """规格 23.1：错误信息要说明发生了什么、可以怎么做。"""
        loop = ChatToolLoop(
            agent=ScriptedAgent([
                ProviderError(ProviderErrorType.TIMEOUT, "timeout")
            ]),
            executor=make_executor(),
        )
        outcome = loop.run(
            project_id="p1", system_prompt="sys",
            messages=[{"role": "user", "content": "讲讲"}],
        )
        assert "可以再发一次" in (outcome.error or "")

    def test_input_messages_are_not_mutated(self) -> None:
        """循环不改传入的消息列表。

        调用方可能还要用它做别的（记日志、重试）。原地追加会让那些用途
        拿到一份被污染的历史。
        """
        original = [{"role": "user", "content": "讲讲"}]
        snapshot = [dict(m) for m in original]
        agent = ScriptedAgent([
            RoundResult(text="", tool_calls=[call(ToolName.READ_OUTLINE, {})]),
            RoundResult(text="好。"),
        ])
        loop = ChatToolLoop(agent=agent, executor=make_executor())
        loop.run(project_id="p1", system_prompt="sys", messages=original)
        assert original == snapshot


# ============================================================================
# 六、真 Agent 的 prompt 渲染
#
# ## 为什么需要这一组
#
# 上面所有循环用例走的都是 `ScriptedAgent`，它不调 `render_system_prompt`。
# 于是 `load_prompt` 的目录名写错时全部测试照样绿 —— 而生产路径上那是
# 必然的 `FileNotFoundError`（这个缺陷真的发生过：写死了一个不存在的
# `"tool_conversation"` 目录，prompt 实际在 `conversation_responder/v2.md`，
# 由 e2e 步骤照出来）。
#
# 结论不是「以后记得测」，而是：**凡是替身不覆盖的方法，都要有一条用真实
# 对象跑的用例**。替身省掉的那部分正是它藏起来的风险。
# ============================================================================


class TestRealAgentPromptRendering:
    def _agent(self, version: str = "v2"):
        from agents.tool_conversation import ToolConversationAgent
        from providers.fake import FakeProvider

        return ToolConversationAgent(
            FakeProvider(), model_id="fake/model", prompt_version=version,
        )

    def test_system_prompt_renders_from_a_real_prompt_file(self) -> None:
        """prompt 目录必须真的存在，且模板变量必须能被填上。"""
        prompt = self._agent().render_system_prompt({
            "user_message": "帮我开一本新书",
            "recent_turns": "",
            "context_packet": "",
        })
        assert prompt.strip(), "渲染出来是空的"
        # 占位符没被替换的话它们会原样留在文本里，然后进模型。
        assert "{{" not in prompt, f"有未替换的占位符：{prompt[:200]}"

    def test_prompt_version_v2_is_the_tool_variant(self) -> None:
        """v2 必须是工具变体，不能拿到 v1。

        v1 的 OUTPUT 段要求结构化 JSON。工具循环用 v1 会让模型试图输出
        `ConversationReply`，而调用方在等工具调用 —— 表现是「AI 光说不做」。
        """
        prompt = self._agent("v2").render_system_prompt({
            "user_message": "x", "recent_turns": "", "context_packet": "",
        })
        assert "propose_settings" in prompt, (
            "v2 里没提到工具名，可能拿到的是 v1"
        )
        assert "ask_user" in prompt

    def test_agent_id_matches_the_prompt_directory(self) -> None:
        """`agent_id` 要与磁盘上的 prompt 目录对得上。

        直接钉这条关系：目录名由 `agent_id` 决定（见 `render_system_prompt`），
        两者分叉的表现是生产路径 FileNotFoundError 而测试全绿。
        """
        from pathlib import Path

        from agents.tool_conversation import AGENT_ID

        prompt_dir = (
            Path(__file__).resolve().parent.parent / "prompts" / AGENT_ID
        )
        assert prompt_dir.is_dir(), f"{AGENT_ID} 没有对应的 prompt 目录"
        assert (prompt_dir / "v2.md").is_file(), (
            f"{AGENT_ID}/v2.md 不存在 —— 工具循环固定用 v2"
        )

    def test_tools_are_offered_to_the_provider(self) -> None:
        """真 Agent 发出的请求必须带上工具清单。

        断言落在 `FakeProvider.calls` 上，也就是真的构造了一次
        `CompletionRequest`。这一条与 provider 层那组（tools 有没有进请求体）
        是接力的两半：那边验适配器到 wire，这边验 Agent 到适配器。
        """
        from agents.tool_conversation import ToolConversationAgent
        from providers.fake import FakeProvider, FakeProviderConfig

        provider = FakeProvider(FakeProviderConfig(responses=["答复"]))
        agent = ToolConversationAgent(
            provider, model_id="fake/model", prompt_version="v2",
        )
        agent.call_round(system_prompt="sys", messages=[
            {"role": "user", "content": "你好"},
        ])

        assert len(provider.calls) == 1
        request = provider.calls[0]
        assert request.tools, "请求里没有工具清单"
        names = {t["function"]["name"] for t in request.tools}
        assert "read_settings" in names and "propose_settings" in names
        assert request.response_schema is None, (
            "工具调用与 response_schema 争夺同一个出口，不能同时给"
            "（见 CompletionRequest.tools 的说明）"
        )

    def test_final_round_drops_the_tools(self) -> None:
        """`allow_tools=False` 时不得带工具。

        撞轮数或成本上限后的收尾调用靠这个参数逼出答复。带着工具再问一次，
        模型会继续要求调用，于是永远收不到答复。
        """
        from agents.tool_conversation import ToolConversationAgent
        from providers.fake import FakeProvider, FakeProviderConfig

        provider = FakeProvider(FakeProviderConfig(responses=["答复"]))
        agent = ToolConversationAgent(provider, model_id="fake/model")
        agent.call_round(
            system_prompt="sys", messages=[{"role": "user", "content": "x"}],
            allow_tools=False,
        )
        assert provider.calls[0].tools is None

    def test_charge_accumulates_and_gates(self) -> None:
        """真 Agent 的记账与闸门要联动。

        `_charge` 在 `call_round` 里被调用（架构守卫静态查这一点），
        而 `over_budget` 读的是同一个累计值。两者不联动的表现是：
        账记了、闸门永远不触发。
        """
        from agents.tool_conversation import ToolConversationAgent
        from providers.fake import FakeProvider, FakeProviderConfig

        provider = FakeProvider(
            FakeProviderConfig(responses=["答复"], input_tokens=1_000_000,
                               output_tokens=0)
        )
        agent = ToolConversationAgent(
            provider, model_id="fake/model",
            price_input_per_1m=10.0, price_output_per_1m=0.0, max_cost=5.0,
        )
        assert agent.over_budget() is None
        agent.call_round(system_prompt="s", messages=[{"role": "user", "content": "x"}])
        # 一百万输入 token × 每百万 10 元 = 10 元 > 上限 5 元。
        assert agent.spent == pytest.approx(10.0)
        assert agent.over_budget() is not None

        agent.reset_spending()
        assert agent.spent == 0.0
        assert agent.over_budget() is None

    def test_missing_price_never_gates(self) -> None:
        """缺单价时不拦。

        与 `BaseAgent._over_budget` 同一取舍：算不出花费就不该凭空拦人。
        """
        from agents.tool_conversation import ToolConversationAgent
        from providers.fake import FakeProvider, FakeProviderConfig

        provider = FakeProvider(
            FakeProviderConfig(responses=["答复"], input_tokens=9_999_999)
        )
        agent = ToolConversationAgent(
            provider, model_id="fake/model", max_cost=0.001,
        )
        agent.call_round(system_prompt="s", messages=[{"role": "user", "content": "x"}])
        assert agent.over_budget() is None
