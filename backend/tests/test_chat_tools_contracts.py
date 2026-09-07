"""对话工具契约测试。

规格依据：4.2 节（只读能力）、4.3 节（10 类操作全部需确认）、
4.5 节（不得猜测执行）、最高原则 13、17。

## 这个文件守什么

四件错了不会立刻报错的事：

1. **闸门分类的完整性。** 加了工具却没在 `TOOL_KINDS` 里表态，等于让它
   落到某个默认待遇上 —— 而如果那个默认是「不需确认」，一个写操作就绕过了
   规格 4.3 的闸门。
2. **发给模型的 schema 不夹带维护者文字。** 本仓库的 docstring 写的是规格
   章节号与历史缺陷成因，整段进 prompt 既烧 token 又误导模型。
3. **工具名对上游合法。** 部分服务商对函数名有 `^[a-zA-Z0-9_-]{1,64}$` 硬
   校验，中文名或超长名会 400，而那个 400 会被误诊成「模型不支持工具」。
4. **参数模型的构造期约束。** 选项数量、同名设定这些约束必须在构造时就拦住，
   而不是等执行到一半。
"""

from __future__ import annotations

import json
import re

import pytest
from pydantic import ValidationError

from schemas.bible import AssetType
from schemas.chat import ClarifyingOption
from schemas.chat_tools import (
    TOOL_ARGS,
    TOOL_DESCRIPTIONS,
    TOOL_KINDS,
    AskUserArgs,
    ProposedSettingItem,
    ProposeSettingsArgs,
    ReadChapterArgs,
    ToolKind,
    ToolLoopStop,
    ToolName,
    ToolOutcome,
    ToolResult,
    all_tool_schemas,
    tool_json_schema,
    tool_kind,
    write_tools,
)


class TestGateClassificationIsComplete:
    """每个工具都必须显式声明闸门类别。"""

    def test_every_tool_has_a_kind(self) -> None:
        """`TOOL_KINDS` 的键集合必须与 `ToolName` 完全相等，不是子集。

        漏一个的后果取决于循环层的默认分支：如果默认「不需确认」，
        那个工具就绕过了规格 4.3 的闸门；如果默认「需确认」，它则永远
        执行不了。两种都不该靠默认值决定。
        """
        assert set(TOOL_KINDS) == set(ToolName), (
            f"缺少闸门声明的工具：{sorted(n.value for n in set(ToolName) - set(TOOL_KINDS))}"
        )

    def test_every_tool_has_a_description(self) -> None:
        """每个工具都要有给模型看的说明。

        缺说明的工具模型不会不调，而是**在错误的时机调**——例如把
        `propose_settings` 当成保存草稿的地方。
        """
        assert set(TOOL_DESCRIPTIONS) == set(ToolName), (
            f"缺说明的工具：{sorted(n.value for n in set(ToolName) - set(TOOL_DESCRIPTIONS))}"
        )
        for name, text in TOOL_DESCRIPTIONS.items():
            assert text.strip(), f"{name.value} 的说明是空的"

    def test_every_tool_has_an_args_model(self) -> None:
        assert set(TOOL_ARGS) == set(ToolName), (
            f"缺参数模型的工具：{sorted(n.value for n in set(ToolName) - set(TOOL_ARGS))}"
        )

    def test_write_tools_are_explicitly_enumerated(self) -> None:
        """写入工具的集合是可枚举的，守卫测试要靠它。

        当前只有 `propose_settings` 一个。这条断言不是钉住「只能有一个」，
        而是钉住「这个集合非空且可枚举」——如果 `write_tools()` 因为某次重构
        返回空集，所有针对写操作的守卫都会静默变成空转。
        """
        writes = write_tools()
        assert writes, "写入工具集合为空，针对写操作的守卫会全部空转"
        assert ToolName.PROPOSE_SETTINGS in writes

    def test_read_tools_are_not_marked_write(self) -> None:
        """所有 `read_` 前缀的工具必须是 READ 类。

        这条与 `TOOL_KINDS` 是显式常量并不矛盾：常量防的是「加工具忘了表态」，
        这条防的是「表态表错了」。一个叫 `read_x` 却被标成 WRITE 的工具会
        让维护者读代码时得出错误结论。
        """
        for name in ToolName:
            if name.value.startswith("read_"):
                assert tool_kind(name) is ToolKind.READ, (
                    f"{name.value} 名字像只读，却被标成 {tool_kind(name).value}"
                )


class TestWireCompatibility:
    """工具定义必须能被上游接受。"""

    def test_tool_names_are_ascii_safe(self) -> None:
        """函数名只能是 ASCII 小写、数字、下划线、连字符，且不超 64 字符。

        部分服务商有这条硬校验。违反会得到一个 400，而 400 在本项目里
        很容易被误诊成「模型不支持工具调用」——真因其实在我们自己的命名。
        """
        pattern = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
        for name in ToolName:
            assert pattern.match(name.value), (
                f"工具名 {name.value!r} 不符合服务商的函数名校验规则"
            )

    def test_schemas_carry_no_maintainer_prose(self) -> None:
        """发给模型的 schema 不得含维护者用语。

        Pydantic 会把类 docstring 塞进 `description`。本仓库的 docstring 讲的是
        规格章节、历史缺陷、「为什么不那样做」——模型没有这些上下文，读到的是
        一堆指向不明的约束，而它会试图遵守。这同时也是每轮都重发的 token。
        """
        raw = json.dumps(all_tool_schemas(), ensure_ascii=False)
        leaked = [
            marker
            for marker in ("最高原则", "规格 4", "为什么", "IntentResult", "pydantic", "candidate")
            if marker in raw
        ]
        assert not leaked, (
            f"工具 schema 里夹带了维护者用语：{leaked}。"
            "类 docstring 给人看，字段 description 给模型看，两者不能混。"
        )

    def test_every_schema_is_a_valid_function_definition(self) -> None:
        """每个定义都要有 function-calling 要求的三件套。"""
        for schema in all_tool_schemas():
            assert schema["type"] == "function"
            function = schema["function"]
            assert function["name"] in {n.value for n in ToolName}
            assert function["description"].strip()
            params = function["parameters"]
            assert params["type"] == "object"

    def test_schema_count_matches_tool_count(self) -> None:
        assert len(all_tool_schemas()) == len(ToolName)

    def test_no_arg_tools_declare_empty_properties(self) -> None:
        """无参工具的 schema 也要是合法的 object。

        部分上游对 `parameters` 缺 `properties` 的定义会报错。无参不等于
        没有 schema。
        """
        schema = tool_json_schema(ToolName.READ_PROJECT_INFO)
        params = schema["function"]["parameters"]
        assert params["type"] == "object"
        assert params.get("properties", {}) == {}


class TestAskUserArgs:
    """提问工具的选项约束。"""

    def _option(self, label: str) -> ClarifyingOption:
        return ClarifyingOption(label=label, fills=f"我选{label}，按这个方向来。")

    def test_zero_options_is_an_open_question(self) -> None:
        """不给选项是合法的：有些问题确实列不出分支。"""
        args = AskUserArgs(question="这本书你想写多长？")
        assert args.options == []

    def test_two_to_four_options_are_accepted(self) -> None:
        for count in (2, 3, 4):
            args = AskUserArgs(
                question="题材定哪个？",
                options=[self._option(f"选项{i}") for i in range(count)],
            )
            assert len(args.options) == count

    def test_exactly_one_option_is_rejected(self) -> None:
        """1 个选项不是选择题，是把猜测包装成选择。

        规格 4.5 禁止猜测执行。给用户唯一一条路点，他点下去就认领了模型的
        独家猜测——而界面上那看起来是他自己的决定。
        """
        with pytest.raises(ValidationError, match="不是选择题"):
            AskUserArgs(question="要不要这样？", options=[self._option("好")])

    def test_more_than_four_options_are_rejected(self) -> None:
        with pytest.raises(ValidationError, match="最多 4 个"):
            AskUserArgs(
                question="选哪个？",
                options=[self._option(f"选项{i}") for i in range(5)],
            )

    def test_duplicate_labels_are_rejected(self) -> None:
        """字样相同的两个按钮，用户没有依据选哪个。"""
        with pytest.raises(ValidationError, match="重复"):
            AskUserArgs(
                question="选哪个？",
                options=[self._option("东方玄幻"), self._option("东方玄幻")],
            )

    def test_fills_must_be_more_than_a_label_copy(self) -> None:
        """回填话术有下界，拦住「把 label 复制过来」这种最典型的无效选项。

        一两个字的回填话术回到分发器还是判不出来，那种选项点了等于没点。
        """
        with pytest.raises(ValidationError):
            ClarifyingOption(label="改", fills="改")


class TestProposeSettingsArgs:
    """写入工具的参数约束。"""

    def _item(self, name: str, asset_type: AssetType = AssetType.CHARACTER) -> ProposedSettingItem:
        return ProposedSettingItem(
            asset_type=asset_type,
            name=name,
            content="这条设定的正文足够长，能被后续写作直接引用。",
            rationale="作者在上一轮明确说过这一点。",
        )

    def test_accepts_a_batch(self) -> None:
        args = ProposeSettingsArgs(items=[self._item(f"角色{i}") for i in range(5)])
        assert len(args.items) == 5

    def test_empty_batch_is_rejected(self) -> None:
        """空批次会产出一张没有内容的确认卡。"""
        with pytest.raises(ValidationError):
            ProposeSettingsArgs(items=[])

    def test_batch_over_twenty_is_rejected(self) -> None:
        """一张卡上二十条已经到了用户不逐条看的边界，再多不是效率是橡皮章。"""
        with pytest.raises(ValidationError):
            ProposeSettingsArgs(items=[self._item(f"角色{i}") for i in range(21)])

    def test_duplicate_name_in_same_type_is_rejected(self) -> None:
        """同类型同名会在设定库里变成两行一样的名字，无法判断该批哪条。"""
        with pytest.raises(ValidationError, match="同名"):
            ProposeSettingsArgs(items=[self._item("林越"), self._item("林越")])

    def test_same_name_different_type_is_allowed(self) -> None:
        """不同类型可以同名：一个地点和一个物品叫同一个名字是常见的。"""
        args = ProposeSettingsArgs(
            items=[
                self._item("天穹", AssetType.LOCATION),
                self._item("天穹", AssetType.ITEM),
            ]
        )
        assert len(args.items) == 2

    def test_rationale_is_required(self) -> None:
        """缺依据的设定，用户只能凭印象批准。"""
        with pytest.raises(ValidationError):
            ProposedSettingItem(
                asset_type=AssetType.CHARACTER,
                name="林越",
                content="这条设定的正文足够长，能被后续写作直接引用。",
                rationale="",
            )

    def test_too_short_content_is_rejected(self) -> None:
        """「他很强」这类设定进了 Canon 也推不出任何具体内容。"""
        with pytest.raises(ValidationError):
            ProposedSettingItem(
                asset_type=AssetType.CHARACTER,
                name="林越",
                content="他很强",
                rationale="作者说的。",
            )


class TestReadChapterArgs:
    def test_chapter_number_starts_at_one(self) -> None:
        """章号从 1 起。允许 0 会让「第 0 章」这种幻觉静默通过。"""
        assert ReadChapterArgs(chapter_number=1).chapter_number == 1
        with pytest.raises(ValidationError):
            ReadChapterArgs(chapter_number=0)


class TestToolResult:
    """结果的形状必须与结局一致。"""

    def test_ok_result_carries_data(self) -> None:
        result = ToolResult(
            call_id="c1", tool_name="read_settings",
            outcome=ToolOutcome.OK, data={"characters": []},
        )
        assert json.loads(result.for_model()) == {"result": {"characters": []}}

    def test_failed_result_requires_a_message(self) -> None:
        """失败必须说清怎么改——那是模型修正参数的唯一信息。

        缺了它模型只会用同样的参数再试一次，把一次可恢复的参数错误变成
        一轮空转。
        """
        with pytest.raises(ValidationError, match="必须给出 message"):
            ToolResult(
                call_id="c1", tool_name="read_chapter", outcome=ToolOutcome.FAILED,
            )

    def test_failed_result_reaches_the_model_as_error(self) -> None:
        result = ToolResult(
            call_id="c1", tool_name="read_chapter",
            outcome=ToolOutcome.FAILED,
            message="第 99 章不存在，本书目前有 12 章。",
        )
        assert json.loads(result.for_model()) == {
            "error": "第 99 章不存在，本书目前有 12 章。"
        }

    def test_awaiting_confirmation_requires_cards(self) -> None:
        """说是等用户确认却没有卡片，用户没有可点的东西，这一轮永久停住。"""
        with pytest.raises(ValidationError, match="没有任何操作卡"):
            ToolResult(
                call_id="c1", tool_name="propose_settings",
                outcome=ToolOutcome.AWAITING_CONFIRMATION,
                message="等待确认",
            )

    def test_awaiting_confirmation_with_cards_is_valid(self) -> None:
        result = ToolResult(
            call_id="c1", tool_name="propose_settings",
            outcome=ToolOutcome.AWAITING_CONFIRMATION,
            message="已提交 3 条设定等待确认。",
            cards=[{"card_type": "save_as_candidate", "title": "确认导入 3 条设定"}],
        )
        assert result.cards

    def test_awaiting_answer_requires_a_question(self) -> None:
        """等回答却没有问题正文，界面无从显示要问什么。"""
        with pytest.raises(ValidationError, match="没有问题正文"):
            ToolResult(
                call_id="c1", tool_name="ask_user",
                outcome=ToolOutcome.AWAITING_ANSWER,
            )

    def test_awaiting_answer_may_have_no_options(self) -> None:
        """开放问题合法：有些问题确实列不出候选答案。"""
        result = ToolResult(
            call_id="c1", tool_name="ask_user",
            outcome=ToolOutcome.AWAITING_ANSWER,
            pending_question="这本书你想写多长？",
        )
        assert result.pending_options == []

    def test_options_only_allowed_on_awaiting_answer(self) -> None:
        """别的结局带选项，界面会渲染出一组点了不知道会发生什么的按钮。"""
        with pytest.raises(ValidationError, match="只有「等用户回答」"):
            ToolResult(
                call_id="c1", tool_name="read_settings",
                outcome=ToolOutcome.OK, data={},
                pending_options=[
                    ClarifyingOption(label="甲", fills="我选甲这个方向。"),
                    ClarifyingOption(label="乙", fills="我选乙这个方向。"),
                ],
            )

    def test_confirmation_and_answer_are_distinct_outcomes(self) -> None:
        """两种暂停的持久化要求不同，不能合成一个值。

        操作卡必须落库（丢了会出现死钮或凭空消失的提案）；提问选项不必
        （问题正文已在消息里，刷新后用户照样能打字回答）。合成一个值会让
        这个差别在代码里消失，然后被人按错误的一侧处理。
        """
        assert ToolOutcome.AWAITING_CONFIRMATION is not ToolOutcome.AWAITING_ANSWER

    def test_for_model_is_valid_json_with_chinese(self) -> None:
        """回喂的文本必须是合法 JSON，且中文不转义。

        `ensure_ascii=True` 会让中文变成 `\\uXXXX`，体积涨三倍——而这段文本
        每一轮都要重发。
        """
        result = ToolResult(
            call_id="c1", tool_name="read_settings",
            outcome=ToolOutcome.OK, data={"名字": "林越"},
        )
        text = result.for_model()
        assert "林越" in text, "中文被转义了，token 体积会涨三倍"
        assert json.loads(text)["result"]["名字"] == "林越"


class TestToolLoopStop:
    def test_max_rounds_is_distinguishable_from_answered(self) -> None:
        """撞上限与正常收敛必须是两个值。

        合成一个「已结束」会让界面无法区分「AI 说完了」与「它卡住了」，
        而后者用户需要知道——他的问题没被回答完。
        """
        assert ToolLoopStop.MAX_ROUNDS is not ToolLoopStop.ANSWERED
        assert len({s.value for s in ToolLoopStop}) == len(list(ToolLoopStop))

    def test_stop_reasons_cover_every_pause_outcome(self) -> None:
        """两种「等用户」的暂停各有对应的停止原因。

        少一个的后果：循环停在等确认，但界面收到的原因是「等回答」，
        于是它显示一个输入提示而不是那张确认卡 —— 用户看得到 AI 提了建议，
        却找不到批准它的地方。
        """
        stop_values = {s.value for s in ToolLoopStop}
        assert ToolOutcome.AWAITING_CONFIRMATION.value in stop_values
        assert ToolOutcome.AWAITING_ANSWER.value in stop_values
