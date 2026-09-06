"""16 类资产契约测试。

规格依据：第 10 章（16 类资产）、第 23.1 节（错误信息用中文）。

## 最重要的两条测试

`test_registry_covers_every_asset_type` 与
`test_enum_matches_migration_check_constraint`：它们断言枚举、注册表、
数据库 CHECK 约束三处的类型清单完全一致。新增一类资产必须同时改三处，
只改一两处会在运行时才炸——而且是「用户建了资产但存不进去」这种
难以定位的形态。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from schemas.bible import (
    ALLOWED_TRANSITIONS,
    ASSET_TYPE_LABELS,
    CANON_FORBIDDEN_TYPES,
    GENERATION_VISIBLE_STATUSES,
    PAYLOAD_MODELS,
    AssetPayload,
    AssetPayloadError,
    AssetStatus,
    AssetType,
    describe_payload_fields,
    payload_model_for,
    validate_payload,
)

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "database" / "migrations"


# ============================================================================
# 三处清单必须一致
# ============================================================================


class TestRegistryConsistency:
    def test_registry_covers_every_asset_type(self) -> None:
        """每个 asset_type 都必须有 payload 模型。"""
        missing = set(AssetType) - set(PAYLOAD_MODELS)
        extra = set(PAYLOAD_MODELS) - set(AssetType)
        assert not missing, f"这些类型没有 payload 模型：{sorted(t.value for t in missing)}"
        assert not extra, f"注册表里有枚举中不存在的类型：{extra}"

    def test_every_type_has_chinese_label(self) -> None:
        """面向用户的所有文案用中文（规格 30.5）。"""
        missing = set(AssetType) - set(ASSET_TYPE_LABELS)
        assert not missing, f"这些类型缺中文标签：{sorted(t.value for t in missing)}"
        for kind, label in ASSET_TYPE_LABELS.items():
            assert label.strip(), f"{kind.value} 的标签为空"
            assert re.search(r"[一-鿿]", label), (
                f"{kind.value} 的标签「{label}」不含中文"
            )

    def test_seventeen_asset_types_include_craft_reference(self) -> None:
        """001 的历史清单保持不变，010 新增 E1 类型。"""
        assert len(AssetType) == 17
        assert AssetType.CRAFT_REFERENCE in AssetType

    def test_enum_matches_migration_check_constraint(self) -> None:
        """枚举取值必须与 `bible_assets.asset_type` 的 CHECK 约束逐项一致。

        这条测试防的是「只改了枚举没改迁移」——那样用户建新类型资产时
        会撞 CHECK 约束失败，错误信息是 SQLite 的英文原文，
        与「这个类型还没在数据库里注册」这个真实原因毫无关联。
        """
        sql = (MIGRATIONS_DIR / "010_craft_reference_asset.sql").read_text(encoding="utf-8")
        match = re.search(
            r"asset_type\s+TEXT NOT NULL CHECK \(asset_type IN \((.*?)\)\)",
            sql,
            re.DOTALL,
        )
        assert match is not None, "迁移 001 里找不到 bible_assets.asset_type 的 CHECK 约束"

        in_migration = set(re.findall(r"'([a-z_]+)'", match.group(1)))
        in_enum = {t.value for t in AssetType}

        assert in_migration == in_enum, (
            "枚举与迁移的 CHECK 约束不一致。\n"
            f"只在迁移里：{sorted(in_migration - in_enum)}\n"
            f"只在枚举里：{sorted(in_enum - in_migration)}"
        )

    def test_status_enum_matches_migration_check(self) -> None:
        """三层分层的取值也要与迁移一致（规格 10.1）。"""
        sql = (MIGRATIONS_DIR / "001_initial_schema.sql").read_text(encoding="utf-8")
        match = re.search(
            r"status\s+TEXT NOT NULL DEFAULT 'candidate'\s*\n?\s*CHECK \(status IN \((.*?)\)\)",
            sql,
            re.DOTALL,
        )
        assert match is not None, "迁移 001 里找不到 bible_assets.status 的 CHECK 约束"

        in_migration = set(re.findall(r"'([a-z_]+)'", match.group(1)))
        assert in_migration == {s.value for s in AssetStatus}

    def test_lifecycle_matches_migration_check(self) -> None:
        """生命周期取值与迁移 004 一致。

        枚举有 active，但侧表的 CHECK 只允许 rejected / deleted——
        没有行即 active（见迁移 004 的说明）。这条测试钉住这个区别，
        免得有人误以为漏了一个取值而去「修」CHECK。
        """
        sql = (MIGRATIONS_DIR / "004_bible_lifecycle.sql").read_text(encoding="utf-8")
        match = re.search(r"CHECK \(lifecycle IN \((.*?)\)\)", sql, re.DOTALL)
        assert match is not None
        assert set(re.findall(r"'([a-z_]+)'", match.group(1))) == {"rejected", "deleted"}


# ============================================================================
# payload 字段清单（喂给设定整理 Agent 的那一份）
# ============================================================================


class TestPayloadFieldDescription:
    """`describe_payload_fields()` 是 prompt 与 payload 契约之间的唯一桥。

    这组测试守的是同一件事：**prompt 里说的字段名必须落库时认。**
    两边不一致的表现与本函数要修的缺陷完全相同——模型照着 prompt 填，
    落库时 `extra="forbid"` 拒收，而错误信息只说「不认识这个字段」，
    看不出是 prompt 骗了模型。所以不能靠人核对。
    """

    @pytest.fixture(scope="class")
    def described(self) -> str:
        return describe_payload_fields()

    @pytest.mark.parametrize("asset_type", sorted(AssetType, key=lambda t: t.value))
    def test_every_type_appears(self, described: str, asset_type: AssetType) -> None:
        """17 类都要在清单里，缺一类那类就退回「凭空造字段名」。"""
        assert f"### {asset_type.value} — {ASSET_TYPE_LABELS[asset_type]}" in described

    @pytest.mark.parametrize("asset_type", sorted(AssetType, key=lambda t: t.value))
    def test_every_field_name_appears(
        self, described: str, asset_type: AssetType
    ) -> None:
        """每个真实字段名都要出现，漏掉的那个模型就不会填。"""
        section = self._section(described, asset_type)
        for name in PAYLOAD_MODELS[asset_type].model_fields:
            if name in {"custom_fields", "notes"}:
                continue  # 公共字段在 prompt 里单独说一次
            assert name in section, (
                f"{asset_type.value} 的字段 {name} 没进清单，"
                "模型不会知道它存在"
            )

    @pytest.mark.parametrize("asset_type", sorted(AssetType, key=lambda t: t.value))
    def test_required_fields_marked_required(
        self, described: str, asset_type: AssetType
    ) -> None:
        """必填字段必须落在「必填」那一行。

        标错的后果实测过：模型把主体描述写进自造的键、必填的
        `description` 空着，于是同一条同时报「不认识这个字段」和
        「缺少必填字段」两类错。
        """
        model = PAYLOAD_MODELS[asset_type]
        required = {
            name
            for name, field in model.model_fields.items()
            if field.is_required()
        }
        line = self._line(described, asset_type, "必填")
        for name in required:
            assert name in line, f"{asset_type.value} 的必填字段 {name} 没标成必填"
        if not required:
            assert line.strip() == "- 必填：无"

    def test_enum_values_are_listed(self, described: str) -> None:
        """枚举取值要全列出来，否则模型会往里写中文。

        实测：`scope` 只收 global/volume/character/plot 四个英文值，
        模型写进了「全书永久有效」，报错是「取值不在允许范围内」，
        而用户完全看不出该填什么。
        """
        redline = self._section(described, AssetType.REDLINE)
        assert "只能取 global|volume|character|plot" in redline

    def test_public_fields_are_not_repeated(self, described: str) -> None:
        """`custom_fields` 与 `notes` 不进每类的清单。

        17 类各重复一遍是纯粹的 token 浪费，prompt 里已经统一说了一次。
        """
        # 逐项拆开比对，不用子串：`notes（` 会撞上 `usage_notes（`
        # 与 `travel_notes（`，那两个是地点与术语的真实字段，不该被误判。
        entries = {
            entry.split("（", 1)[0]
            for line in described.splitlines()
            if line.startswith("- 必填：") or line.startswith("- 可选：")
            for entry in line.split("：", 1)[1].split("、")
        }
        assert "custom_fields" not in entries
        assert "notes" not in entries

    @staticmethod
    def _section(described: str, asset_type: AssetType) -> str:
        blocks = described.split("### ")
        for block in blocks:
            if block.startswith(f"{asset_type.value} "):
                return block
        raise AssertionError(f"清单里没有 {asset_type.value} 这一段")

    @classmethod
    def _line(cls, described: str, asset_type: AssetType, prefix: str) -> str:
        for line in cls._section(described, asset_type).splitlines():
            if line.startswith(f"- {prefix}："):
                return line
        raise AssertionError(f"{asset_type.value} 缺「{prefix}」那一行")


# ============================================================================
# 分层规则
# ============================================================================


class TestLayeringRules:
    def test_transition_table_covers_all_statuses(self) -> None:
        assert set(ALLOWED_TRANSITIONS) == set(AssetStatus)

    def test_canon_has_no_outgoing_transitions(self) -> None:
        """Canon 不可降级（phase-0-design 第 4.2 项、规格最高原则 13）。"""
        assert ALLOWED_TRANSITIONS[AssetStatus.CANON] == frozenset()

    def test_candidate_can_reach_canon_and_plan(self) -> None:
        assert ALLOWED_TRANSITIONS[AssetStatus.CANDIDATE] == frozenset(
            {AssetStatus.CANON, AssetStatus.PLAN}
        )

    def test_plan_can_reach_canon_and_return_to_candidate(self) -> None:
        assert ALLOWED_TRANSITIONS[AssetStatus.PLAN] == frozenset(
            {AssetStatus.CANON, AssetStatus.CANDIDATE}
        )

    def test_candidate_never_affects_generation(self) -> None:
        """规格最高原则 17：头脑风暴不能自动污染小说记忆。"""
        assert AssetStatus.CANDIDATE not in GENERATION_VISIBLE_STATUSES
        assert AssetStatus.CANON in GENERATION_VISIBLE_STATUSES
        assert AssetStatus.PLAN in GENERATION_VISIBLE_STATUSES

    def test_reference_cannot_become_canon(self) -> None:
        """参考素材是外部灵感，不是小说内的事实。"""
        assert AssetType.REFERENCE in CANON_FORBIDDEN_TYPES

    def test_canon_forbidden_types_are_valid_types(self) -> None:
        assert CANON_FORBIDDEN_TYPES <= set(AssetType)


# ============================================================================
# 共同契约行为
# ============================================================================

#: 每类资产的一份最小合法 payload。必填字段各不相同，
#: 因此不能用一份通用样本。
MINIMAL_PAYLOADS: dict[AssetType, dict] = {
    AssetType.CHARACTER: {},
    AssetType.CHARACTER_RELATION: {
        "from_asset_id": "a1",
        "to_asset_id": "a2",
        "relation_type": "master_disciple",
    },
    AssetType.CHARACTER_KNOWLEDGE: {"character_asset_id": "a1", "subject": "真实血脉"},
    AssetType.LOCATION: {},
    AssetType.FACTION: {},
    AssetType.WORLD_RULE: {"description": "灵力不可逆行"},
    AssetType.ITEM: {},
    AssetType.TERM: {"definition": "以灵力凝成的护体屏障"},
    AssetType.TIMELINE_EVENT: {"description": "青岚宗大比"},
    AssetType.FORESHADOW: {"hint_description": "左眼的黑焰印记偶尔发烫"},
    AssetType.NARRATIVE_LINE: {"line_type": "main"},
    AssetType.REDLINE: {"statement": "不得在第 50 章前暴露真实血脉"},
    AssetType.STYLE_PROFILE: {},
    AssetType.AUTHOR_PREFERENCE: {"observed_pattern": "偏好直接内心独白"},
    AssetType.OUTLINE: {"level": "near_term", "content": "第 5 到 10 章推进主线"},
    AssetType.REFERENCE: {"content": "某段环境描写"},
    AssetType.CRAFT_REFERENCE: {},
}


class TestEveryTypeValidates:
    def test_minimal_payloads_cover_all_types(self) -> None:
        """样本必须覆盖 16 类，否则下面的参数化测试会漏掉某些类型。"""
        assert set(MINIMAL_PAYLOADS) == set(AssetType)

    @pytest.mark.parametrize("asset_type", list(AssetType), ids=lambda t: t.value)
    def test_minimal_payload_is_valid(self, asset_type: AssetType) -> None:
        result = validate_payload(asset_type, MINIMAL_PAYLOADS[asset_type])
        assert isinstance(result, AssetPayload)

    @pytest.mark.parametrize("asset_type", list(AssetType), ids=lambda t: t.value)
    def test_unknown_field_is_rejected(self, asset_type: AssetType) -> None:
        """extra="forbid"：拼错字段名必须立刻报错。

        phase-2-report 第 7 节的纪律：不严格的话「单表 + JSON」会退化成
        什么都能塞的字典。
        """
        payload = {**MINIMAL_PAYLOADS[asset_type], "这个字段不存在": "x"}
        with pytest.raises(AssetPayloadError) as exc:
            validate_payload(asset_type, payload)
        assert "不认识这个字段" in str(exc.value)

    @pytest.mark.parametrize("asset_type", list(AssetType), ids=lambda t: t.value)
    def test_custom_fields_escape_hatch_works(self, asset_type: AssetType) -> None:
        """自定义字段有显式出口。

        设定库是创作工具，用户会有本模型没预料到的字段（「灵根纯度」）。
        只给严格契约会逼用户把内容硬塞进 notes，或干脆绕开设定库。
        """
        payload = {
            **MINIMAL_PAYLOADS[asset_type],
            "custom_fields": {"灵根纯度": "九成", "命格": "孤星"},
        }
        result = validate_payload(asset_type, payload)
        assert result.custom_fields["灵根纯度"] == "九成"

    @pytest.mark.parametrize("asset_type", list(AssetType), ids=lambda t: t.value)
    def test_notes_available_on_every_type(self, asset_type: AssetType) -> None:
        payload = {**MINIMAL_PAYLOADS[asset_type], "notes": "随手记一笔"}
        assert validate_payload(asset_type, payload).notes == "随手记一笔"

    @pytest.mark.parametrize("asset_type", list(AssetType), ids=lambda t: t.value)
    def test_strings_are_stripped(self, asset_type: AssetType) -> None:
        """从别处粘贴设定时常带首尾空白。"""
        payload = {**MINIMAL_PAYLOADS[asset_type], "notes": "  两边有空白  "}
        assert validate_payload(asset_type, payload).notes == "两边有空白"

    def test_payload_model_for_accepts_string(self) -> None:
        assert payload_model_for("character") is PAYLOAD_MODELS[AssetType.CHARACTER]

    def test_unknown_type_lists_valid_options(self) -> None:
        """错误信息要能直接照做（规格 23.1）。"""
        with pytest.raises(AssetPayloadError) as exc:
            validate_payload("角色", {})
        message = str(exc.value)
        assert "未知的资产类型" in message
        assert "character" in message


# ============================================================================
# 必填字段
# ============================================================================


class TestRequiredFields:
    @pytest.mark.parametrize(
        ("asset_type", "field"),
        [
            (AssetType.WORLD_RULE, "description"),
            (AssetType.TERM, "definition"),
            (AssetType.TIMELINE_EVENT, "description"),
            (AssetType.FORESHADOW, "hint_description"),
            (AssetType.NARRATIVE_LINE, "line_type"),
            (AssetType.REDLINE, "statement"),
            (AssetType.AUTHOR_PREFERENCE, "observed_pattern"),
            (AssetType.REFERENCE, "content"),
        ],
    )
    def test_missing_required_field_is_rejected(
        self, asset_type: AssetType, field: str
    ) -> None:
        payload = {k: v for k, v in MINIMAL_PAYLOADS[asset_type].items() if k != field}
        with pytest.raises(AssetPayloadError) as exc:
            validate_payload(asset_type, payload)
        assert field in str(exc.value)

    @pytest.mark.parametrize(
        ("asset_type", "field"),
        [
            (AssetType.WORLD_RULE, "description"),
            (AssetType.TERM, "definition"),
            (AssetType.REDLINE, "statement"),
            (AssetType.REFERENCE, "content"),
        ],
    )
    def test_empty_string_is_rejected(self, asset_type: AssetType, field: str) -> None:
        """空串不算填了。`min_length=1` + `str_strip_whitespace` 让纯空白也被拒。"""
        payload = {**MINIMAL_PAYLOADS[asset_type], field: "   "}
        with pytest.raises(AssetPayloadError):
            validate_payload(asset_type, payload)


# ============================================================================
# 跨字段一致性
# ============================================================================


class TestCrossFieldValidators:
    """这些校验存在的意义是拦下自相矛盾的设定。

    自相矛盾的设定不会立刻报错，会在几十章后表现为审校 Agent 反复报
    莫名其妙的矛盾——那时几乎无法追溯到「原来是当初这条设定就填错了」。
    """

    def test_character_exit_before_first_appearance(self) -> None:
        with pytest.raises(AssetPayloadError, match="退场章节"):
            validate_payload(
                AssetType.CHARACTER,
                {"first_appearance_chapter": 10, "exit_chapter": 3},
            )

    def test_relation_cannot_point_to_self(self) -> None:
        with pytest.raises(AssetPayloadError, match="不能是同一个角色"):
            validate_payload(
                AssetType.CHARACTER_RELATION,
                {"from_asset_id": "a1", "to_asset_id": "a1", "relation_type": "enemy"},
            )

    def test_unknown_knowledge_cannot_have_learned_chapter(self) -> None:
        with pytest.raises(AssetPayloadError, match="完全不知道"):
            validate_payload(
                AssetType.CHARACTER_KNOWLEDGE,
                {
                    "character_asset_id": "a1",
                    "subject": "真实血脉",
                    "knowledge_level": "unknown",
                    "learned_in_chapter": 12,
                },
            )

    def test_misbelieves_requires_believed_value(self) -> None:
        with pytest.raises(AssetPayloadError, match="believed_value"):
            validate_payload(
                AssetType.CHARACTER_KNOWLEDGE,
                {
                    "character_asset_id": "a1",
                    "subject": "真实血脉",
                    "knowledge_level": "misbelieves",
                },
            )

    def test_knowledge_learned_before_forbidden_boundary(self) -> None:
        """规格 14.3 第 4 项：角色不该知道的信息。

        「第 20 章获知」与「第 50 章前不得知晓」自相矛盾，
        建资产时就该拦下，而不是等审校时报冲突。
        """
        with pytest.raises(AssetPayloadError, match="自相矛盾"):
            validate_payload(
                AssetType.CHARACTER_KNOWLEDGE,
                {
                    "character_asset_id": "a1",
                    "subject": "真实血脉",
                    "knowledge_level": "knows",
                    "learned_in_chapter": 20,
                    "forbidden_before_chapter": 50,
                },
            )

    def test_knowledge_learned_after_boundary_is_fine(self) -> None:
        result = validate_payload(
            AssetType.CHARACTER_KNOWLEDGE,
            {
                "character_asset_id": "a1",
                "subject": "真实血脉",
                "knowledge_level": "knows",
                "learned_in_chapter": 52,
                "forbidden_before_chapter": 50,
            },
        )
        assert result.learned_in_chapter == 52

    def test_item_lost_chapter_requires_lost_state(self) -> None:
        """规格 14.3 第 2 项：物品既失去又使用。

        状态与章节不一致会让这项检查失效。
        """
        with pytest.raises(AssetPayloadError, match="物品状态"):
            validate_payload(AssetType.ITEM, {"lost_in_chapter": 5})

    def test_item_lost_before_acquired(self) -> None:
        with pytest.raises(AssetPayloadError, match="早于获得章节"):
            validate_payload(
                AssetType.ITEM,
                {"acquired_in_chapter": 10, "lost_in_chapter": 3, "item_state": "lost"},
            )

    def test_item_consistent_loss_is_accepted(self) -> None:
        result = validate_payload(
            AssetType.ITEM,
            {"acquired_in_chapter": 3, "lost_in_chapter": 10, "item_state": "destroyed"},
        )
        assert result.lost_in_chapter == 10

    def test_paid_off_foreshadow_requires_chapter(self) -> None:
        """规格 24.3：已回收伏笔不再被当作未回收。

        没有回收章节就无法校验回收是否发生在埋设之后。
        """
        with pytest.raises(AssetPayloadError, match="回收章节"):
            validate_payload(
                AssetType.FORESHADOW,
                {"hint_description": "黑焰印记", "state": "paid_off"},
            )

    def test_unpaid_foreshadow_cannot_have_payoff_chapter(self) -> None:
        with pytest.raises(AssetPayloadError, match="已回收"):
            validate_payload(
                AssetType.FORESHADOW,
                {
                    "hint_description": "黑焰印记",
                    "state": "planted",
                    "paid_off_in_chapter": 40,
                },
            )

    def test_foreshadow_paid_before_planted(self) -> None:
        with pytest.raises(AssetPayloadError, match="早于埋设章节"):
            validate_payload(
                AssetType.FORESHADOW,
                {
                    "hint_description": "黑焰印记",
                    "state": "paid_off",
                    "planted_in_chapter": 30,
                    "paid_off_in_chapter": 12,
                },
            )

    def test_valid_foreshadow_lifecycle(self) -> None:
        result = validate_payload(
            AssetType.FORESHADOW,
            {
                "hint_description": "左眼的黑焰印记偶尔发烫",
                "payoff_description": "第 48 章揭示是上古血脉",
                "state": "paid_off",
                "planted_in_chapter": 3,
                "expected_payoff_chapter": 50,
                "paid_off_in_chapter": 48,
            },
        )
        assert result.paid_off_in_chapter == 48

    @pytest.mark.parametrize("scope", ["volume", "character", "plot"])
    def test_scoped_redline_requires_ref(self, scope: str) -> None:
        with pytest.raises(AssetPayloadError, match="scope_ref_id"):
            validate_payload(
                AssetType.REDLINE, {"statement": "不得越级", "scope": scope}
            )

    def test_global_redline_needs_no_ref(self) -> None:
        result = validate_payload(
            AssetType.REDLINE, {"statement": "不得出现现代词汇", "scope": "global"}
        )
        assert result.scope_ref_id is None

    def test_chapter_outline_covers_single_chapter(self) -> None:
        with pytest.raises(AssetPayloadError, match="单章纲只能覆盖一章"):
            validate_payload(
                AssetType.OUTLINE,
                {"level": "chapter", "content": "x", "covers_from": 1, "covers_to": 3},
            )

    def test_near_term_outline_spans_range(self) -> None:
        result = validate_payload(
            AssetType.OUTLINE,
            {"level": "near_term", "content": "推进主线", "covers_from": 5, "covers_to": 10},
        )
        assert result.covers_to == 10

    def test_outline_reversed_range_is_rejected(self) -> None:
        with pytest.raises(AssetPayloadError, match="覆盖区间非法"):
            validate_payload(
                AssetType.OUTLINE,
                {"level": "near_term", "content": "x", "covers_from": 10, "covers_to": 5},
            )


# ============================================================================
# 数值范围
# ============================================================================


class TestNumericRanges:
    def test_chapter_number_starts_at_one(self) -> None:
        """章节号 1 起算，与 `chapters.chapter_number` 一致。"""
        with pytest.raises(AssetPayloadError):
            validate_payload(AssetType.CHARACTER, {"first_appearance_chapter": 0})

    def test_dialogue_ratio_is_a_proportion(self) -> None:
        """规格 15.1 的统计层要拿这个当基线，写成百分数会让偏离度全错。"""
        with pytest.raises(AssetPayloadError):
            validate_payload(AssetType.STYLE_PROFILE, {"dialogue_ratio": 40})

    def test_dialogue_ratio_accepts_fraction(self) -> None:
        result = validate_payload(AssetType.STYLE_PROFILE, {"dialogue_ratio": 0.4})
        assert result.dialogue_ratio == 0.4

    def test_confidence_is_bounded(self) -> None:
        with pytest.raises(AssetPayloadError):
            validate_payload(
                AssetType.AUTHOR_PREFERENCE,
                {"observed_pattern": "x", "confidence": 1.5},
            )

    def test_stall_threshold_must_be_positive(self) -> None:
        """规格 12.3：超过这个章数未推进就告警。0 会让每章都告警。"""
        with pytest.raises(AssetPayloadError):
            validate_payload(
                AssetType.NARRATIVE_LINE, {"line_type": "main", "stall_threshold": 0}
            )

    def test_author_preference_defaults_to_unconfirmed(self) -> None:
        """未确认的推断不该注入 prompt（规格第 20 章第 8 项）。"""
        result = validate_payload(
            AssetType.AUTHOR_PREFERENCE, {"observed_pattern": "偏好短句"}
        )
        assert result.confirmed_by_user is False
