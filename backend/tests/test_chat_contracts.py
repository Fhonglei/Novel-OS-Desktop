"""对话模式契约层的测试（`schemas\\chat.py`）。

规格依据：4.5 节（16 意图、`unknown` 必须反问）、4.6 节（15 张卡片）、
4.3 节（10 类可触发操作）、5.2 节（SettingProposal）、10.1 节（分层）。

测试数据一律用中性占位符（角色A、势力甲、事件001、条目X）。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from schemas.bible import AssetType
from schemas.chat import (
    ACTIONS_WITHOUT_CARD,
    CARD_TO_ACTION,
    INTENT_LABELS,
    ActionCard,
    ActionRequestStatus,
    ActionType,
    CardType,
    ChatMode,
    IntentResult,
    IntentType,
    SelectionWorkflowCard,
    SettingProposal,
    SettingProposalItem,
    action_for_card,
    card_requires_confirmation,
)
from tests.conftest_db import make_test_db

_CARD_ADAPTER = TypeAdapter(ActionCard)


class TestIntentEnum:
    def test_sixteen_intents(self) -> None:
        """规格 4.5 列了 16 个意图。数量写死：规格改了这条会失败，
        提醒同步而不是让分发表悄悄缺一类。"""
        assert len(IntentType) == 16

    def test_unknown_is_a_member(self) -> None:
        assert IntentType.UNKNOWN in set(IntentType)

    def test_two_modes(self) -> None:
        assert {m.value for m in ChatMode} == {"chat", "create"}

    def test_four_gate_statuses(self) -> None:
        assert {s.value for s in ActionRequestStatus} == {
            "pending", "confirmed", "rejected", "executed",
        }


class TestIntentLabels:
    """`INTENT_LABELS` 是 `{{intent_catalog}}` 的唯一来源。

    prompt 里手抄一份清单就等于第三份（枚举、规格、prompt），三份会漂移。
    照 `test_bible_contracts.py` 的 `test_every_type_has_chinese_label` 同款。
    """

    def test_keys_match_enum(self) -> None:
        assert set(INTENT_LABELS) == set(IntentType)

    @pytest.mark.parametrize("intent", list(IntentType))
    def test_label_is_non_empty_chinese(self, intent: IntentType) -> None:
        label = INTENT_LABELS[intent]
        assert label.strip(), f"{intent.value} 的判定要点是空的"
        assert any("一" <= ch <= "鿿" for ch in label), (
            f"{intent.value} 的判定要点里没有中文"
        )

    def test_unknown_label_states_the_rule(self) -> None:
        """unknown 的要点必须写明「必须反问、不得挑最像的」。

        这条要点会进 prompt，是规格 4.5 在模型侧的表达。
        """
        label = INTENT_LABELS[IntentType.UNKNOWN]
        assert "反问" in label


class TestIntentResult:
    """`unknown` 必须反问、非 `unknown` 不得反问 —— 一对对称约束。"""

    def test_unknown_requires_clarifying_question(self) -> None:
        with pytest.raises(ValidationError, match="必须给出反问文案"):
            IntentResult(intent=IntentType.UNKNOWN, confidence=0.3)

    def test_unknown_with_blank_question_is_rejected(self) -> None:
        """空白字符串不算反问。"""
        with pytest.raises(ValidationError, match="必须给出反问文案"):
            IntentResult(
                intent=IntentType.UNKNOWN, confidence=0.3, clarifying_question="   "
            )

    def test_unknown_with_question_is_valid(self) -> None:
        result = IntentResult(
            intent=IntentType.UNKNOWN,
            confidence=0.3,
            clarifying_question="你指的是哪一条设定？可以说出名称或所在章节。",
        )
        assert result.needs_clarification is True

    def test_known_intent_must_not_carry_question(self) -> None:
        """否则「有反问文案」不再等价于「需要澄清」，UI 得二次判断。"""
        with pytest.raises(ValidationError, match="不得携带反问文案"):
            IntentResult(
                intent=IntentType.QUERY_CHARACTER,
                confidence=0.9,
                clarifying_question="你说的是角色A吗？",
            )

    def test_known_intent_without_question_is_valid(self) -> None:
        result = IntentResult(intent=IntentType.QUERY_CHARACTER, confidence=0.9)
        assert result.needs_clarification is False

    @pytest.mark.parametrize("confidence", [-0.1, 1.1])
    def test_confidence_range(self, confidence: float) -> None:
        with pytest.raises(ValidationError):
            IntentResult(intent=IntentType.CASUAL_CHAT, confidence=confidence)

    def test_chapter_number_rides_with_creation_intent(self) -> None:
        result = IntentResult(
            intent=IntentType.START_CHAPTER_CREATION,
            confidence=0.94,
            chapter_number=5,
        )
        assert result.chapter_number == 5

    def test_creation_intent_without_chapter_number_is_valid(self) -> None:
        """「继续写下一章」没有确定章号，留空由服务层回落到当前章。"""
        result = IntentResult(
            intent=IntentType.START_CHAPTER_CREATION, confidence=0.9
        )
        assert result.chapter_number is None

    def test_other_intents_must_not_carry_chapter_number(self) -> None:
        """「第 3 章讲了什么」里的 3 不是创作目标。"""
        with pytest.raises(ValidationError, match="不得携带章号"):
            IntentResult(
                intent=IntentType.QUERY_CHAPTER,
                confidence=0.9,
                chapter_number=3,
            )

    @pytest.mark.parametrize("bad", [0, -1])
    def test_chapter_number_starts_at_one(self, bad: int) -> None:
        """`ge=0` 会让「第 0 章」这种幻觉静默通过，再到向导变成查不到章节。"""
        with pytest.raises(ValidationError):
            IntentResult(
                intent=IntentType.START_CHAPTER_CREATION,
                confidence=0.9,
                chapter_number=bad,
            )

    def test_extra_fields_forbidden(self) -> None:
        with pytest.raises(ValidationError):
            IntentResult(
                intent=IntentType.CASUAL_CHAT, confidence=0.5, typo_field="x"
            )


class TestActionTypeMatchesDatabase:
    """契约层的 ActionType 与迁移 006 的 `chat_action_operation` 必须完全相等。

    两个方向都要测：
    - 契约漏一个 → 那类操作永远无法从代码里发起。
    - 契约多一个 → 插入时才炸（外键 + 触发器都会拒）。

    清单从库里读，**不在测试里另抄一份** —— 抄的那份迟早与迁移不一致，
    而那时测试会「通过」，掩盖真正的分歧。
    """

    @pytest.fixture
    def db_operations(self, tmp_path: Path) -> set[str]:
        database = make_test_db(tmp_path)
        try:
            return {
                row["action_type"]
                for row in database.query_all(
                    "SELECT action_type FROM chat_action_operation"
                )
            }
        finally:
            database.close()

    def test_enum_equals_table(self, db_operations: set[str]) -> None:
        assert {a.value for a in ActionType} == db_operations

    def test_ten_operations(self, db_operations: set[str]) -> None:
        assert len(db_operations) == 10
        assert len(ActionType) == 10


class TestCardToActionMapping:
    def test_fifteen_cards(self) -> None:
        assert len(CardType) == 15

    def test_every_card_is_mapped(self) -> None:
        """漏一张卡会在点击时 KeyError，而不是给出可懂的提示。"""
        assert set(CARD_TO_ACTION) == set(CardType)

    def test_mapping_values_are_valid_actions(self, tmp_path: Path) -> None:
        """值域必须是库里那 10 个操作的子集 + None。

        `CARD_TO_ACTION` 是纯 Python 常量，写错了不会被数据库拦到 ——
        直到运行时插入 `chat_action_requests` 才炸。这条测试提前抓它。
        """
        database = make_test_db(tmp_path)
        try:
            allowed = {
                row["action_type"]
                for row in database.query_all(
                    "SELECT action_type FROM chat_action_operation"
                )
            }
        finally:
            database.close()

        for card_type, action in CARD_TO_ACTION.items():
            if action is None:
                continue
            assert action.value in allowed, (
                f"卡片 {card_type.value} 映射到 {action.value}，"
                "但它不在 chat_action_operation 表里"
            )

    def test_read_only_cards(self) -> None:
        """两张纯只读卡：查看人物详情、打开相关章节。

        「进入章节生成向导」也是 None，但理由不同 —— 它会打开界面，
        只是确认动作发生在向导里（规格 18.3、第 6 章）。
        """
        assert action_for_card(CardType.VIEW_CHARACTER) is None
        assert action_for_card(CardType.OPEN_RELATED_CHAPTER) is None
        assert card_requires_confirmation(CardType.VIEW_CHARACTER) is False

    def test_chapter_wizard_does_not_trigger_creation(self) -> None:
        """规格 18.3 第 1100 行：不允许一键黑盒生成后直接入库。"""
        assert action_for_card(CardType.OPEN_CHAPTER_WIZARD) is None
        assert ActionType.START_CHAPTER_CREATION in ACTIONS_WITHOUT_CARD

    def test_four_structure_cards_share_one_action(self) -> None:
        structure_cards = [
            CardType.STRUCTURE_AS_CHARACTER,
            CardType.STRUCTURE_AS_WORLD_RULE,
            CardType.STRUCTURE_AS_FORESHADOW,
            CardType.STRUCTURE_AS_REDLINE,
        ]
        actions = {action_for_card(c) for c in structure_cards}
        assert actions == {ActionType.CREATE_CANDIDATE_PROPOSAL}

    def test_canon_change_proposal_maps_to_memory_patch(self) -> None:
        """规格 18.4 的界面内容是事实变更，属 MemoryPatch，不是设定 Candidate。"""
        assert action_for_card(CardType.CREATE_CANON_CHANGE_PROPOSAL) is (
            ActionType.EXTRACT_MEMORY_PATCH
        )

    def test_canon_confirm_ui_is_its_own_action(self) -> None:
        """规格 4.6 末两条是两个独立动作。"""
        assert action_for_card(CardType.OPEN_CANON_CONFIRM_UI) is (
            ActionType.OPEN_CANON_CONFIRM_UI
        )
        assert action_for_card(CardType.CREATE_CANON_CHANGE_PROPOSAL) is not (
            action_for_card(CardType.OPEN_CANON_CONFIRM_UI)
        )

    def test_actions_without_card_are_not_in_mapping(self) -> None:
        """这三类只由意图直接触发。"""
        mapped = {a for a in CARD_TO_ACTION.values() if a is not None}
        assert not (ACTIONS_WITHOUT_CARD & mapped)
        assert len(ACTIONS_WITHOUT_CARD) == 3

    def test_every_action_is_reachable(self) -> None:
        """10 类操作要么有卡片，要么在「只由意图触发」清单里。

        漏掉一类意味着它永远发不起来。
        """
        mapped = {a for a in CARD_TO_ACTION.values() if a is not None}
        assert mapped | ACTIONS_WITHOUT_CARD == set(ActionType)


class TestActionCardUnion:
    def test_discriminator_picks_the_right_model(self) -> None:
        card = _CARD_ADAPTER.validate_python(
            {
                "card_type": "polish_selection",
                "title": "润色选中段落",
                "chapter_id": "ch-1",
                "span_start": 10,
                "span_end": 40,
            }
        )
        assert isinstance(card, SelectionWorkflowCard)

    def test_wrong_payload_for_card_type_is_rejected(self) -> None:
        """判别联合的意义：card_type 决定 payload 该有什么字段。"""
        with pytest.raises(ValidationError):
            _CARD_ADAPTER.validate_python(
                {"card_type": "polish_selection", "title": "润色", "target_id": "x"}
            )

    def test_unknown_card_type_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            _CARD_ADAPTER.validate_python({"card_type": "no_such_card", "title": "x"})

    def test_every_card_type_has_a_union_member(self) -> None:
        """15 张卡都要能构造出来，不能有哪张卡在联合里没对应模型。"""
        samples: dict[CardType, dict] = {
            CardType.VIEW_CHARACTER: {"target_id": "asset-1"},
            CardType.OPEN_RELATED_CHAPTER: {"target_id": "ch-1"},
            CardType.SAVE_AS_PLAN: {"content": "把条目X定为主线转折"},
            CardType.SAVE_AS_CANDIDATE: {"content": "角色A与势力甲结盟"},
            CardType.GENERATE_PLOT_OPTIONS: {"topic": "事件001 之后的走向"},
            CardType.STRUCTURE_AS_CHARACTER: {
                "source_text": "角色A 出身势力甲", "target_asset_type": "character",
            },
            CardType.STRUCTURE_AS_WORLD_RULE: {
                "source_text": "势力甲的规矩", "target_asset_type": "world_rule",
            },
            CardType.STRUCTURE_AS_FORESHADOW: {
                "source_text": "条目X 在事件001 埋线", "target_asset_type": "foreshadow",
            },
            CardType.STRUCTURE_AS_REDLINE: {
                "source_text": "条目X 在第 50 章前不可暴露",
                "target_asset_type": "redline",
            },
            CardType.OPEN_CHAPTER_WIZARD: {},
            CardType.REVIEW_CHAPTER: {"chapter_id": "ch-1"},
            CardType.POLISH_SELECTION: {
                "chapter_id": "ch-1", "span_start": 0, "span_end": 10,
            },
            CardType.REWRITE_SELECTION: {
                "chapter_id": "ch-1", "span_start": 0, "span_end": 10,
            },
            CardType.CREATE_CANON_CHANGE_PROPOSAL: {"chapter_id": "ch-1"},
            CardType.OPEN_CANON_CONFIRM_UI: {"chapter_id": "ch-1"},
        }
        assert set(samples) == set(CardType), "样例覆盖不全"

        for card_type, extra in samples.items():
            card = _CARD_ADAPTER.validate_python(
                {"card_type": card_type.value, "title": "操作", **extra}
            )
            assert card.card_type is card_type

    def test_empty_title_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            _CARD_ADAPTER.validate_python(
                {"card_type": "view_character", "title": "", "target_id": "asset-1"}
            )

    def test_selection_span_must_be_ordered(self) -> None:
        with pytest.raises(ValidationError, match="必须大于起始位置"):
            _CARD_ADAPTER.validate_python(
                {
                    "card_type": "rewrite_selection", "title": "重写",
                    "chapter_id": "ch-1", "span_start": 40, "span_end": 40,
                }
            )

    def test_invalid_asset_type_is_rejected(self) -> None:
        """target_asset_type 是 AssetType 枚举，拼错不该静默通过。

        该枚举已与迁移 001 的 `bible_assets.asset_type` CHECK 对齐，
        所以这里接的是一条既有的约束链，不是新加一层。
        """
        with pytest.raises(ValidationError):
            _CARD_ADAPTER.validate_python(
                {
                    "card_type": "structure_as_character", "title": "整理为角色设定",
                    "source_text": "角色A 出身势力甲",
                    "target_asset_type": "not_an_asset_type",
                }
            )

    def test_structure_cards_accept_all_sixteen_asset_types(self) -> None:
        """四张整理卡的值域是全部 16 类，不按卡片种类收窄。

        它们在规格 4.6 里只是四个不同入口，「整理为角色设定」是最常见的
        用法而不是唯一允许的目标。从「整理为世界规则」入口进来却想产出
        一条术语条目是合理的。
        """
        assert len(AssetType) == 17
        for asset_type in AssetType:
            card = _CARD_ADAPTER.validate_python(
                {
                    "card_type": "structure_as_world_rule", "title": "整理为世界规则",
                    "source_text": "势力甲的规矩",
                    "target_asset_type": asset_type.value,
                }
            )
            assert card.target_asset_type is asset_type

    def test_plot_option_count_bounds(self) -> None:
        with pytest.raises(ValidationError):
            _CARD_ADAPTER.validate_python(
                {
                    "card_type": "generate_plot_options", "title": "生成方案",
                    "topic": "事件001", "option_count": 9,
                }
            )


class TestSettingProposal:
    def test_minimal_proposal(self) -> None:
        proposal = SettingProposal(
            source_text="角色A 是势力甲的前任首领，左眼有印记，真实身份在事件001 前不能暴露。",
            items=[
                SettingProposalItem(
                    asset_type="character", name="角色A",
                    payload={"identity": "势力甲前任首领"},
                    tags=["角色A", "势力甲"],
                ),
                SettingProposalItem(
                    asset_type="redline", name="条目X",
                    payload={"rule": "真实身份在事件001 前不能暴露"},
                ),
            ],
        )
        assert len(proposal.items) == 2
        assert all(item.target_status == "candidate" for item in proposal.items)

    def test_items_cannot_be_empty(self) -> None:
        """抽不出任何东西时应当报错或反问，不能返回一个空提案。"""
        with pytest.raises(ValidationError):
            SettingProposal(source_text="随便说两句", items=[])

    def test_plan_target_is_allowed(self) -> None:
        item = SettingProposalItem(
            asset_type="outline", name="条目X", target_status="plan"
        )
        assert item.target_status == "plan"

    def test_canon_target_is_rejected(self) -> None:
        """Agent 无法表达「直接写 Canon」（规格 10.1、最高原则 12）。"""
        with pytest.raises(ValidationError):
            SettingProposalItem(
                asset_type="character", name="角色A", target_status="canon"
            )

    def test_invalid_asset_type_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SettingProposalItem(asset_type="not_an_asset_type", name="条目X")

    def test_payload_may_be_incomplete_at_proposal_stage(self) -> None:
        """提案阶段刻意不按落库标准校验 payload。

        world_rule 落库要 description、redline 要 statement，但 Agent 从
        一段自然语言里可能抽不全。规格 5.2 是「抽出来给用户看、确认后才
        写入」——提案阶段拒收等于把「抽得不完整」变成「抽取失败」。
        缺什么进 open_questions 去问。
        """
        proposal = SettingProposal(
            source_text="势力甲有一条规矩，具体条文没说。",
            items=[SettingProposalItem(asset_type=AssetType.WORLD_RULE, name="条目X")],
            open_questions=["势力甲这条规矩的具体条文是什么？"],
        )
        assert proposal.items[0].payload == {}

    def test_open_questions_are_preserved(self) -> None:
        """有疑问要问，不要替用户填默认值。"""
        proposal = SettingProposal(
            source_text="条目X 在若干章之后解除。",
            items=[SettingProposalItem(asset_type="redline", name="条目X")],
            open_questions=["「若干章之后」具体是第几章？"],
        )
        assert proposal.open_questions == ["「若干章之后」具体是第几章？"]
