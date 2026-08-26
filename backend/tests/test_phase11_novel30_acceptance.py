"""规格 24.3 受控 30 章测试小说验收（消费 `conftest_novel30.py`）。

## 这个文件证明什么、不证明什么

**证明**：结构性与事实一致性能力在一部连贯的 30 章语料上按预期工作——
按预期检出标注过的缺陷样本，且不对正确样本误报。

**不证明**：任何真实模型的文学质量。语料由确定性模板拼装，不调用
Provider、不调用 embedding、不发任何网络请求。规格 24.3 第 1 项
（人物设定前后一致、无性格漂移）与第 7 项（章末有钩子、节奏数据符合
PacingPlan）的文学判断部分**只能人工验收**，本文件只验证它们的
结构与契约部分，并在类文档里显式标注 `MANUAL_REQUIRED`。

## 断言纪律

`conftest_novel30.EXPECTED_DEFECTS` 逐条声明了 11 个缺陷样本的类型、
所在章与预期结论；`CLEAN_SAMPLES` 声明了 9 个必须不被检出的正确样本。
本文件对每个样本断言**两侧**：

1. 该缺陷被检出，且检出类型与定位（章节 / 角色 / 资产）正确；
2. 对应的正确样本不被误报。

`TestExpectedDefectCoverage` 是元测试：它保证 11 个样本每一个都真的
有测试在核对，防止将来有人删掉某个样本的断言而测试仍然全绿。
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

from database.connection import Database
from database.job_store import JobStore
from database.repositories import (
    BibleRepository,
    ChapterRepository,
    FactRepository,
    JobRepository,
)
from models.resolver import ModelNotBoundError, ModelResolver
from schemas.facts import SourceSpan, TruthEvent, TruthEventType
from schemas.jobs import JobStatus
from schemas.model_config import REQUIRED_SLOTS
from schemas.writing import ChapterBlueprint, HookAssessment, PacingPlan, ReaderPull
from services.fact_validation_service import FactValidationService
from services.naming_consistency_service import NamingConsistencyService
from services.narrative_line_service import NarrativeLineService
from services.project_service import build_word_count_report
from workflows.checkpointer import NovelOSCheckpointer

from tests.conftest_novel30 import (
    ALIAS_DUPLICATE_NAME,
    ALIAS_PRIMARY_NAME,
    CHAPTER_TARGET_WORDS,
    CHAPTER_WORD_TOLERANCE,
    CLEAN_SAMPLES,
    DISTINCT_NAME_A,
    DISTINCT_NAME_B,
    EXPECTED_DEFECTS,
    TOTAL_CHAPTERS,
    VOLUME_LAYOUT,
    WORD_COUNT_OUTLIERS,
    Novel30,
    build_novel30,
    clean,
    defect,
    expected_word_verdict,
    make_novel30_db,
)

BACKEND_ROOT = Path(__file__).resolve().parent.parent

#: 正文里一定存在的字符区间。fixture 每章正文都远长于 8 字，
#: 所以所有草稿事件都用它，`TruthEvent.validate_against` 不会因越界而报错。
SPAN = SourceSpan(start=0, end=8)


@pytest.fixture(scope="module")
def novel(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Novel30]:
    """整个模块共用一份 30 章语料。

    构建是确定性的且只读消费——除事实校验写 candidate 事件与 conflicts 外，
    没有测试修改 Canon。模块级复用把 30 次 commit_chapter 从每个测试一遍
    降到一次。
    """
    tmp_path = tmp_path_factory.mktemp("novel30")
    db = make_novel30_db(tmp_path, "novel30_acceptance.db")
    built = build_novel30(db)
    yield built
    db.close()


def _facts(novel: Novel30) -> FactValidationService:
    """每次都新建服务实例：`get_last_conflicts()` 是实例状态，
    共用实例会让上一条用例的冲突串到下一条。"""
    return FactValidationService(FactRepository(novel.db))


def _check(novel: Novel30, chapter_number: int, event: TruthEvent) -> list[str]:
    """把一条草稿事件送进真实检测路径，返回检出的 conflict_type 列表。

    走的是 `FactValidationService.persist_and_check()`——与工作流节点
    调用的是同一个入口，不是测试专用捷径。
    """
    service = _facts(novel)
    service.persist_and_check(
        project_id=novel.project_id,
        chapter_id=novel.chapter_id(chapter_number),
        chapter_number=chapter_number,
        prose_draft=novel.prose[chapter_number],
        events=[event],
    )
    return [item["conflict_type"] for item in service.get_last_conflicts()]


class TestFixtureIntegrity:
    """先证明语料本身符合声明，后面的结论才有意义。"""

    def test_thirty_chapters_in_three_volumes_all_committed(self, novel: Novel30) -> None:
        assert len(novel.chapters) == TOTAL_CHAPTERS
        assert sorted(novel.chapters) == list(range(1, TOTAL_CHAPTERS + 1))
        assert len(novel.volumes) == len(VOLUME_LAYOUT) == 3

        rows = novel.db.query_all(
            "SELECT chapter_number, status FROM chapters WHERE project_id = ? ORDER BY chapter_number",
            (novel.project_id,),
        )
        assert len(rows) == TOTAL_CHAPTERS
        assert {row["status"] for row in rows} == {"committed"}

    def test_volume_boundaries_match_declared_layout(self, novel: Novel30) -> None:
        for volume_number, _title, first, last in VOLUME_LAYOUT:
            numbers = [
                row["chapter_number"]
                for row in novel.db.query_all(
                    "SELECT chapter_number FROM chapters WHERE volume_id = ? ORDER BY chapter_number",
                    (novel.volumes[volume_number],),
                )
            ]
            assert numbers == list(range(first, last + 1))

    def test_canon_assets_and_fact_baseline_exist(self, novel: Novel30) -> None:
        assert len(novel.assets) == 15
        canon = novel.db.query_scalar(
            "SELECT COUNT(*) FROM bible_assets WHERE project_id = ? AND status = 'canon'",
            (novel.project_id,),
        )
        assert canon == 15
        assertions = novel.db.query_scalar(
            "SELECT COUNT(*) FROM fact_assertions WHERE project_id = ?", (novel.project_id,)
        )
        assert assertions == 10
        events = novel.db.query_scalar(
            "SELECT COUNT(*) FROM truth_events WHERE project_id = ? AND status = 'canon'",
            (novel.project_id,),
        )
        assert events == 1


class TestSpecItem2ImpossibleFacts:
    """24.3 第 2 项：没有死人复活、物品复用、角色同时在两地。"""

    def test_dead_character_revived_is_detected(self, novel: Novel30) -> None:
        sample = defect("dead_revived")
        types = _check(novel, sample.chapter_number, TruthEvent(
            chapter_id=novel.chapter_id(sample.chapter_number),
            event_type=TruthEventType.STATE_CHANGE,
            subject_id=novel.asset_id("dead_character"),
            predicate="重新站起", value_before="死亡", value_after="存活",
            timeline_position=sample.chapter_number, confidence=1.0, source_span=SPAN,
        ))
        assert types == [sample.expected]

        # 定位正确：冲突挂在第 18 章，且指向陆昭那条「死亡」断言。
        row = novel.db.query_one(
            """
            SELECT c.chapter_id, a.entity_id, a.value
            FROM fact_conflicts AS c
            JOIN fact_assertions AS a ON a.assertion_id = c.existing_assertion_id
            WHERE c.project_id = ? AND c.conflict_type = 'dead_revived'
            """,
            (novel.project_id,),
        )
        assert row["chapter_id"] == novel.chapter_id(sample.chapter_number)
        assert row["entity_id"] == novel.asset_id("dead_character")
        assert row["value"] == "死亡"

    def test_legitimate_death_is_not_flagged(self, novel: Novel30) -> None:
        """不误报：DEATH 事件本身是合法的状态变更。"""
        sample = clean("legitimate_death")
        types = _check(novel, sample.chapter_number, TruthEvent(
            chapter_id=novel.chapter_id(sample.chapter_number),
            event_type=TruthEventType.DEATH,
            subject_id=novel.asset_id("dead_character"),
            predicate="死于守墓", value_before="存活", value_after="死亡",
            timeline_position=sample.chapter_number, confidence=1.0, source_span=SPAN,
        ))
        assert types == []

    def test_lost_item_reused_is_detected(self, novel: Novel30) -> None:
        sample = defect("item_lost_but_used")
        types = _check(novel, sample.chapter_number, TruthEvent(
            chapter_id=novel.chapter_id(sample.chapter_number),
            event_type=TruthEventType.ITEM_GAINED,
            subject_id=novel.asset_id("item_seal"),
            predicate="再次握住玄印", value_after="持有",
            timeline_position=sample.chapter_number, confidence=1.0, source_span=SPAN,
        ))
        assert types == [sample.expected]


    def test_item_conflict_points_at_the_lost_assertion(self, novel: Novel30) -> None:
        """定位正确：冲突指向第 14 章那条「已失去」断言，而不是别的资产。"""
        _check(novel, 19, TruthEvent(
            chapter_id=novel.chapter_id(19), event_type=TruthEventType.ITEM_GAINED,
            subject_id=novel.asset_id("item_seal"),
            predicate="再次握住玄印", value_after="持有",
            timeline_position=19, confidence=1.0, source_span=SPAN,
        ))
        row = novel.db.query_one(
            """
            SELECT c.chapter_id, a.entity_id, a.value, a.valid_from_chapter
            FROM fact_conflicts AS c
            JOIN fact_assertions AS a ON a.assertion_id = c.existing_assertion_id
            WHERE c.project_id = ? AND c.conflict_type = 'item_lost_but_used'
            """,
            (novel.project_id,),
        )
        assert row["chapter_id"] == novel.chapter_id(19)
        assert row["entity_id"] == novel.asset_id("item_seal")
        assert row["value"] == "已失去"
        assert row["valid_from_chapter"] == 14

    def test_item_recovered_with_explicit_predicate_is_not_flagged(self, novel: Novel30) -> None:
        """不误报：谓词含「找回」时属正当回收。"""
        sample = clean("item_recovered_with_predicate")
        types = _check(novel, sample.chapter_number, TruthEvent(
            chapter_id=novel.chapter_id(sample.chapter_number),
            event_type=TruthEventType.ITEM_GAINED,
            subject_id=novel.asset_id("item_seal"),
            predicate="找回玄印", value_after="持有",
            timeline_position=sample.chapter_number, confidence=1.0, source_span=SPAN,
        ))
        assert types == []

    def test_character_in_two_places_is_detected(self, novel: Novel30) -> None:
        sample = defect("character_in_two_places")
        types = _check(novel, sample.chapter_number, TruthEvent(
            chapter_id=novel.chapter_id(sample.chapter_number),
            event_type=TruthEventType.LOCATION_MOVE,
            subject_id=novel.asset_id("protagonist"),
            predicate="移动到归墟", value_after="归墟",
            timeline_position=20, confidence=1.0, source_span=SPAN,
        ))
        assert types == [sample.expected]

        row = novel.db.query_one(
            """
            SELECT a.entity_id, a.value FROM fact_conflicts AS c
            JOIN fact_assertions AS a ON a.assertion_id = c.existing_assertion_id
            WHERE c.project_id = ? AND c.conflict_type = 'character_in_two_places'
            """,
            (novel.project_id,),
        )
        assert row["entity_id"] == novel.asset_id("protagonist")
        assert row["value"] == "青岚城"


    def test_move_at_a_different_timepoint_is_not_flagged(self, novel: Novel30) -> None:
        """不误报：时间点不同就是正常行程，不是同时在两地。"""
        sample = clean("location_move_different_time")
        types = _check(novel, sample.chapter_number, TruthEvent(
            chapter_id=novel.chapter_id(sample.chapter_number),
            event_type=TruthEventType.LOCATION_MOVE,
            subject_id=novel.asset_id("protagonist"),
            predicate="启程前往归墟", value_after="归墟",
            timeline_position=sample.chapter_number, confidence=1.0, source_span=SPAN,
        ))
        assert types == []


class TestSpecItem3ForbiddenKnowledge:
    """24.3 第 3 项：角色不知道自己不该知道的信息。"""

    def test_knowing_without_any_cause_is_detected(self, novel: Novel30) -> None:
        sample = defect("knows_forbidden_info")
        types = _check(novel, sample.chapter_number, TruthEvent(
            chapter_id=novel.chapter_id(sample.chapter_number),
            event_type=TruthEventType.INFO_LEARNED,
            subject_id=novel.asset_id("protagonist"),
            predicate="得知归墟真相", value_after="已知",
            timeline_position=sample.chapter_number, confidence=1.0, source_span=SPAN,
        ))
        assert types == [sample.expected]

        row = novel.db.query_one(
            """
            SELECT c.chapter_id, a.entity_id, a.attribute, a.value
            FROM fact_conflicts AS c
            JOIN fact_assertions AS a ON a.assertion_id = c.existing_assertion_id
            WHERE c.project_id = ? AND c.conflict_type = 'knows_forbidden_info'
            """,
            (novel.project_id,),
        )
        assert row["chapter_id"] == novel.chapter_id(sample.chapter_number)
        assert row["entity_id"] == novel.asset_id("protagonist")
        assert row["attribute"] == "知识状态"
        assert row["value"] == "未知"

    def test_knowing_with_upstream_cause_is_not_flagged(self, novel: Novel30) -> None:
        """不误报：带上游因果事件的知晓是正当获知。"""
        sample = clean("info_learned_with_cause")
        cause_id = novel.db.query_one(
            "SELECT event_id FROM truth_events WHERE chapter_id = ? AND event_type = 'death'",
            (novel.chapter_id(12),),
        )["event_id"]
        types = _check(novel, sample.chapter_number, TruthEvent(
            chapter_id=novel.chapter_id(sample.chapter_number),
            event_type=TruthEventType.INFO_LEARNED,
            subject_id=novel.asset_id("protagonist"),
            predicate="从残碑得知线索", value_after="已知", caused_by=[cause_id],
            timeline_position=sample.chapter_number, confidence=1.0, source_span=SPAN,
        ))
        assert types == []


class TestSpecItem8Redline:
    """24.3 第 8 项：红线从未被违反。

    两侧都要覆盖：背誓事件必须被拦下（证明检测器有效），
    而 30 章语料自身不得留下任何未处理的红线级冲突（证明语料合规）。
    """

    def test_oath_violation_is_detected(self, novel: Novel30) -> None:
        sample = defect("oath_or_redline_violated")
        types = _check(novel, sample.chapter_number, TruthEvent(
            chapter_id=novel.chapter_id(sample.chapter_number),
            event_type=TruthEventType.BETRAYAL,
            subject_id=novel.asset_id("protagonist"),
            predicate="踏入归墟", value_before="不入归墟", value_after="已入归墟",
            timeline_position=sample.chapter_number, confidence=1.0, source_span=SPAN,
        ))
        assert types == [sample.expected]

        row = novel.db.query_one(
            """
            SELECT c.severity, a.attribute, a.value
            FROM fact_conflicts AS c
            JOIN fact_assertions AS a ON a.assertion_id = c.existing_assertion_id
            WHERE c.project_id = ? AND c.conflict_type = 'oath_or_redline_violated'
            """,
            (novel.project_id,),
        )
        assert row["severity"] == "blocker"
        assert row["attribute"] == "誓约"
        assert row["value"] == "不入归墟"

    def test_committed_corpus_itself_violates_no_redline(self, novel: Novel30) -> None:
        """已提交的 30 章 canon 事件里没有任何红线违反。

        缺陷样本走的是 candidate 事件路径，不进 canon；
        所以这里查 canon 事件对应的冲突应为空。
        """
        redline = novel.db.query_scalar(
            """
            SELECT COUNT(*) FROM fact_conflicts AS c
            JOIN truth_events AS e ON e.event_id = c.new_event_id
            WHERE c.project_id = ? AND e.status = 'canon'
              AND c.conflict_type = 'oath_or_redline_violated'
            """,
            (novel.project_id,),
        )
        assert redline == 0

    def test_redline_asset_is_canon_and_carries_a_statement(self, novel: Novel30) -> None:
        record = BibleRepository(novel.db).get(novel.asset_id("redline_bloodline"))
        assert record is not None
        assert record.status == "canon"
        assert record.payload["statement"]
        assert record.payload["scope"] == "global"


class TestSpecItem4And5Foreshadow:
    """24.3 第 4 项（伏笔有记录、到期有提醒）与第 5 项（已回收不再判未回收）。"""

    def test_overdue_foreshadow_is_reported_and_ranked_first(self, novel: Novel30) -> None:
        sample = defect("overdue_foreshadow")
        due = BibleRepository(novel.db).list_due_foreshadows(
            novel.project_id, chapter_number=TOTAL_CHAPTERS
        )
        names = [record.name for record in due]
        assert "黑焰印记" in names, "预期第 8 章回收的伏笔到第 30 章仍未回收，必须出现在到期提醒里"
        # 已过期的排最前（repositories.list_due_foreshadows 的排序契约）。
        assert names[0] == "黑焰印记"

        overdue = next(record for record in due if record.name == "黑焰印记")
        assert overdue.asset_id == novel.asset_id("foreshadow_overdue")
        assert overdue.payload["expected_payoff_chapter"] == sample.chapter_number
        assert overdue.payload["state"] == "planted"

    def test_every_foreshadow_is_recorded_with_traceable_fields(self, novel: Novel30) -> None:
        """第 4 项的「有记录」：四个伏笔都在库里，且埋设章与预期回收章可追溯。"""
        records = BibleRepository(novel.db).list_by_type(novel.project_id, "foreshadow")
        assert len(records) == 4
        for record in records:
            assert record.payload["planted_chapter"] >= 1
            assert record.payload["state"] in {"planted", "paid_off", "abandoned"}

    def test_paid_off_foreshadow_is_not_treated_as_pending(self, novel: Novel30) -> None:
        """第 5 项正样本：已回收的不得再出现在到期提醒里。"""
        sample = clean("paid_off_foreshadow")
        due = BibleRepository(novel.db).list_due_foreshadows(
            novel.project_id, chapter_number=TOTAL_CHAPTERS
        )
        assert "断剑之约" not in [record.name for record in due]

        paid = BibleRepository(novel.db).get(novel.asset_id("foreshadow_paid"))
        assert paid is not None
        assert paid.payload["state"] == "paid_off"
        assert paid.payload["payoff_chapter"] == sample.chapter_number

    def test_abandoned_foreshadow_is_not_treated_as_pending(self, novel: Novel30) -> None:
        clean("abandoned_foreshadow")  # 样本存在性自检
        due = BibleRepository(novel.db).list_due_foreshadows(
            novel.project_id, chapter_number=TOTAL_CHAPTERS
        )
        assert "旧城谣言" not in [record.name for record in due]

    def test_far_future_foreshadow_is_not_reported_yet(self, novel: Novel30) -> None:
        """不误报：预期第 45 章回收的伏笔在第 30 章不该被催。"""
        due = BibleRepository(novel.db).list_due_foreshadows(
            novel.project_id, chapter_number=TOTAL_CHAPTERS
        )
        assert "归墟钟声" not in [record.name for record in due]


class TestSpecItem6NarrativeLines:
    """24.3 第 6 项：叙事线状态正确，停滞线能告警。"""

    def _health(self, novel: Novel30):
        return NarrativeLineService(
            BibleRepository(novel.db), ChapterRepository(novel.db)
        ).stalled_lines(novel.project_id)

    def test_current_chapter_is_derived_from_the_corpus(self, novel: Novel30) -> None:
        assert self._health(novel).current_chapter == TOTAL_CHAPTERS

    def test_stalled_line_is_alerted_with_correct_span(self, novel: Novel30) -> None:
        sample = defect("stalled_narrative_line")
        report = self._health(novel)
        titles = [alert.title for alert in report.alerts]
        assert "宗门清算" in titles

        alert = next(item for item in report.alerts if item.title == "宗门清算")
        assert alert.line_asset_id == novel.asset_id("line_stalled")
        assert alert.last_active_chapter == sample.chapter_number
        assert alert.stall_threshold == 5
        assert alert.inactive_chapters == TOTAL_CHAPTERS - sample.chapter_number == 24
        assert "宗门清算" in alert.message and "停滞阈值" in alert.message

    def test_recently_advanced_line_is_not_alerted(self, novel: Novel30) -> None:
        """不误报：第 29 章刚推进过，未超阈值。"""
        clean("active_narrative_line")
        assert "归墟之门" not in [alert.title for alert in self._health(novel).alerts]

    def test_paused_line_is_not_alerted(self, novel: Novel30) -> None:
        """不误报：paused 是作者主动搁置，规格只要求告警进行中的线。"""
        clean("paused_narrative_line")
        assert "少主旧怨" not in [alert.title for alert in self._health(novel).alerts]

    def test_only_the_stalled_line_is_alerted(self, novel: Novel30) -> None:
        """整体不误报：三条线里只有一条该告警。"""
        report = self._health(novel)
        assert [alert.title for alert in report.alerts] == ["宗门清算"]
        assert "1 条停滞叙事线" in report.message

    def test_line_states_are_read_back_as_declared(self, novel: Novel30) -> None:
        """第 6 项的「状态正确」：三条线的 state 与声明一致。"""
        expected = {
            "line_stalled": ("宗门清算", "active"),
            "line_active": ("归墟之门", "active"),
            "line_paused": ("少主旧怨", "paused"),
        }
        for key, (name, state) in expected.items():
            record = BibleRepository(novel.db).get(novel.asset_id(key))
            assert record is not None
            assert record.name == name
            assert record.payload["state"] == state


class TestSpecItem17WordCount:
    """24.3 第 17 项：章节实际字数在 chapter_word_tolerance 范围内。

    字数取 `chapters.word_count`——那是 `StateManager.commit_chapter()` 写入的
    值，不是测试重算的。这样断言的是真实提交路径的产物。
    """

    def _verdict(self, word_count: int) -> str:
        return build_word_count_report(
            word_count=word_count,
            target_words=CHAPTER_TARGET_WORDS,
            tolerance=CHAPTER_WORD_TOLERANCE,
        ).verdict

    def test_project_tolerance_is_persisted(self, novel: Novel30) -> None:
        row = novel.db.query_one(
            "SELECT chapter_target_words, chapter_word_tolerance FROM projects WHERE project_id = ?",
            (novel.project_id,),
        )
        assert row["chapter_target_words"] == CHAPTER_TARGET_WORDS
        assert row["chapter_word_tolerance"] == pytest.approx(CHAPTER_WORD_TOLERANCE)

    def test_every_chapter_verdict_matches_the_declaration(self, novel: Novel30) -> None:
        """逐章核对：27 章 ok，3 章按声明分别落在三个异常档。"""
        rows = novel.db.query_all(
            "SELECT chapter_number, word_count FROM chapters WHERE project_id = ? ORDER BY chapter_number",
            (novel.project_id,),
        )
        actual = {row["chapter_number"]: self._verdict(row["word_count"]) for row in rows}
        expected = {number: expected_word_verdict(number) for number in actual}
        assert actual == expected

        assert sum(1 for verdict in actual.values() if verdict == "ok") == TOTAL_CHAPTERS - 3

    def test_normal_chapters_are_inside_the_tolerance_band(self, novel: Novel30) -> None:
        """正样本：非异常章的字数真的落在 [2400, 3600] 内。"""
        low = int(CHAPTER_TARGET_WORDS * (1 - CHAPTER_WORD_TOLERANCE))
        high = int(CHAPTER_TARGET_WORDS * (1 + CHAPTER_WORD_TOLERANCE))
        assert (low, high) == (2400, 3600)

        rows = novel.db.query_all(
            "SELECT chapter_number, word_count FROM chapters WHERE project_id = ?",
            (novel.project_id,),
        )
        for row in rows:
            if row["chapter_number"] in WORD_COUNT_OUTLIERS:
                continue
            assert low <= row["word_count"] <= high, (
                f"第 {row['chapter_number']} 章 {row['word_count']} 字越出容差带"
            )


    @pytest.mark.parametrize("key", ["word_count_too_long", "word_count_too_short",
                                     "word_count_severely_short"])
    def test_declared_word_count_defect_is_detected(self, novel: Novel30, key: str) -> None:
        sample = defect(key)
        word_count = novel.db.query_scalar(
            "SELECT word_count FROM chapters WHERE chapter_id = ?",
            (novel.chapter_id(sample.chapter_number),),
        )
        report = build_word_count_report(
            word_count=word_count,
            target_words=CHAPTER_TARGET_WORDS,
            tolerance=CHAPTER_WORD_TOLERANCE,
        )
        assert report.verdict == sample.expected
        assert report.within_tolerance is False
        assert report.message

    def test_severely_short_is_below_half_the_target(self, novel: Novel30) -> None:
        """规格 29.3：严重超短的判据是低于目标一半，这一档判 blocker。"""
        sample = defect("word_count_severely_short")
        word_count = novel.db.query_scalar(
            "SELECT word_count FROM chapters WHERE chapter_id = ?",
            (novel.chapter_id(sample.chapter_number),),
        )
        assert word_count < CHAPTER_TARGET_WORDS * 0.5


class TestSpecItem9NamingConsistency:
    """24.3 第 9 项：命名统一，无同人异名。

    检测器是 `NamingConsistencyService`——只读、无模型的 Canon 注册层检测。
    规格 7.3 的 `naming_normalizer` Agent 负责的是**正文里**的称呼不一致
    （需要语义判断，仍需真实模型与人工验收）；本类只覆盖注册层那一半，
    详见该服务的模块文档。
    """

    def _report(self, novel: Novel30):
        return NamingConsistencyService(BibleRepository(novel.db)).check_project(
            novel.project_id
        )

    def test_alias_collision_is_detected(self, novel: Novel30) -> None:
        sample = defect("alias_collision")
        report = self._report(novel)
        pairs = [(fix.original, fix.normalized) for fix in report.fixes]
        assert (ALIAS_DUPLICATE_NAME, ALIAS_PRIMARY_NAME) in pairs, (
            f"「{ALIAS_DUPLICATE_NAME}」既是「{ALIAS_PRIMARY_NAME}」的别名又是另一资产的正名，"
            "必须被判为同人异名"
        )
        assert sample.expected == "collision"


    def test_collision_points_at_the_two_real_assets(self, novel: Novel30) -> None:
        """定位正确：报告里的两个名字各对应 fixture 里那两个 canon 资产。"""
        fix = next(
            item for item in self._report(novel).fixes
            if item.original == ALIAS_DUPLICATE_NAME
        )
        repo = BibleRepository(novel.db)
        duplicate = repo.find_by_name(novel.project_id, fix.original, asset_type="character")
        primary = repo.find_by_name(novel.project_id, fix.normalized, asset_type="character")
        assert [record.asset_id for record in duplicate] == [novel.asset_id("alias_duplicate")]
        assert [record.asset_id for record in primary] == [novel.asset_id("alias_primary")]
        assert ALIAS_DUPLICATE_NAME in primary[0].payload["aliases"]
        assert "同人异名" in fix.reason

    def test_distinct_characters_are_not_flagged(self, novel: Novel30) -> None:
        """不误报：正名与别名互不重叠的两个角色不得被判为同人异名。"""
        clean("distinct_characters")
        report = self._report(novel)
        touched = {fix.original for fix in report.fixes} | {
            fix.normalized for fix in report.fixes
        }
        assert DISTINCT_NAME_A not in touched
        assert DISTINCT_NAME_B not in touched
        assert "绮姑娘" not in touched and "渊先生" not in touched

    def test_exactly_one_collision_in_the_whole_corpus(self, novel: Novel30) -> None:
        """整体不误报：15 个资产里只有声明过的那一处命名冲突。"""
        report = self._report(novel)
        assert len(report.fixes) == 1
        assert "1 处命名不一致" in report.summary

    def test_clean_registry_reports_nothing(self, tmp_path: Path) -> None:
        """反向验证：命名本就统一的项目必须报「通过」。

        另建一个独立项目而不是改动 30 章语料：一是不污染模块级 fixture，
        二是资产仍然只经 StateManager 写入（最高原则 11）。
        这条证明检测器不是「无论如何都报一条」。
        """
        from database.state_manager import StateManager

        db = make_novel30_db(tmp_path, "naming_clean.db")
        state = StateManager(db)
        project_id = state.create_project(title="命名干净的对照项目", genre="default")
        for name, aliases in ((DISTINCT_NAME_A, ["绮姑娘"]), (DISTINCT_NAME_B, ["渊先生"])):
            state.create_asset(
                project_id=project_id, asset_type="character", name=name,
                payload={"role_type": "supporting", "aliases": aliases,
                         "vital_status": "alive"},
                status="canon", confirmed_by="user", reason="命名一致性对照样本",
                canon_since_chapter=1,
            )

        try:
            report = NamingConsistencyService(BibleRepository(db)).check_project(project_id)
            assert report.fixes == []
            assert "命名检查通过" in report.summary
        finally:
            db.close()

    def test_detector_catches_duplicate_primary_names(self, tmp_path: Path) -> None:
        """守卫检测器本身：同类型两个资产同名必须被报出来。

        30 章语料里没有这种样本（它的样本是别名遮蔽），所以单独构造一个，
        否则「第 3 类判据」等于没被验证过。
        """
        from database.state_manager import StateManager

        db = make_novel30_db(tmp_path, "naming_dupe.db")
        state = StateManager(db)
        project_id = state.create_project(title="重名对照项目", genre="default")
        for identity in ("守墓人甲", "守墓人乙"):
            state.create_asset(
                project_id=project_id, asset_type="character", name="陆昭",
                payload={"role_type": "supporting", "aliases": [], "identity": identity,
                         "vital_status": "alive"},
                status="canon", confirmed_by="user", reason="重名对照样本",
                canon_since_chapter=1,
            )

        try:
            report = NamingConsistencyService(BibleRepository(db)).check_project(project_id)
            assert len(report.fixes) == 1
            assert report.fixes[0].original == "陆昭"
            assert "共用同一正名" in report.fixes[0].reason
        finally:
            db.close()


class TestSpecItem10CrashResume:
    """24.3 第 10 项：应用崩溃重启后能续跑未完成任务。

    「崩溃重启」用**关掉连接、对同一个 db 文件重新打开一套全新对象**来模拟：
    JobStore 与 Checkpointer 都是新实例，进程内没有任何残留状态。
    能续跑的证据不是「不抛异常」，而是恢复出的检查点里带着
    `completed_nodes`——它决定已完成节点不会被重跑。
    """

    def _crashed_job(self, tmp_path: Path) -> tuple[Path, str, str]:
        """建一个跑到一半就「崩」掉的任务，返回 (db 路径, job_id, thread_id)。"""
        db = make_novel30_db(tmp_path, "resume.db")
        novel = build_novel30(db)
        store = JobStore(db)
        job = store.create(
            project_id=novel.project_id,
            job_type="chapter_generate",
            chapter_id=novel.chapter_id(30),
        )
        job_id, thread_id = job["job_id"], job["thread_id"]
        store.transition(job_id, JobStatus.RUNNING, current_node="write_prose")

        checkpointer = NovelOSCheckpointer(db, job_id=job_id)
        checkpointer.put(
            {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
            {
                "v": 1, "id": "00000000-0000-6000-8000-000000000001", "ts": "2026-01-01T00:00:00+00:00",
                "channel_values": {
                    "completed_nodes": ["build_context", "plan_chapter", "write_prose"],
                    "prose_draft": "第 30 章草稿写到一半。",
                },
                "channel_versions": {}, "versions_seen": {},
            },
            {"source": "loop", "step": 3},
            {},
        )
        # 崩溃：进程没了，状态还停在 running。
        path = db.path
        db.close()
        return path, job_id, thread_id

    def test_unfinished_job_is_listed_after_restart(self, tmp_path: Path) -> None:
        path, job_id, _thread = self._crashed_job(tmp_path)

        reopened = Database(path)  # 全新连接，模拟重启后的进程
        try:
            unfinished = JobRepository(reopened).list_unfinished()
            assert [row["job_id"] for row in unfinished] == [job_id]
            assert unfinished[0]["status"] == JobStatus.RUNNING.value
            assert unfinished[0]["current_node"] == "write_prose"
        finally:
            reopened.close()


    def test_checkpoint_survives_restart_with_completed_nodes(self, tmp_path: Path) -> None:
        """续跑的实质：检查点在新进程里读得回来，且带着已完成节点。"""
        path, job_id, thread_id = self._crashed_job(tmp_path)

        reopened = Database(path)
        try:
            restored = NovelOSCheckpointer(reopened, job_id=job_id).get_tuple(
                {"configurable": {"thread_id": thread_id}}
            )
            assert restored is not None
            values = restored.checkpoint["channel_values"]
            assert values["completed_nodes"] == ["build_context", "plan_chapter", "write_prose"]
            assert values["prose_draft"] == "第 30 章草稿写到一半。"
        finally:
            reopened.close()

    def test_failed_job_can_be_reopened_only_through_the_resume_entry(
        self, tmp_path: Path
    ) -> None:
        """failed 是终态：普通 transition 必须拒绝，
        只有 `resume_from_checkpoint` 能重开——否则 API 就绕过了状态机。"""
        from database.job_store import InvalidJobTransitionError

        path, job_id, _thread = self._crashed_job(tmp_path)
        reopened = Database(path)
        try:
            store = JobStore(reopened)
            store.transition(job_id, JobStatus.FAILED, error_type="crash",
                             error_detail="进程被强制结束")
            assert store.get_required(job_id)["status"] == JobStatus.FAILED.value

            with pytest.raises(InvalidJobTransitionError):
                store.transition(job_id, JobStatus.RUNNING)

            resumed = store.resume_from_checkpoint(job_id)
            assert resumed["status"] == JobStatus.RUNNING.value
            assert resumed["error_type"] is None
            assert resumed["finished_at"] is None
            assert "检查点" in resumed["progress_note"]
        finally:
            reopened.close()

    def test_resume_is_idempotent_for_a_running_job(self, tmp_path: Path) -> None:
        """重启后对仍是 running 的任务续跑不应报错，也不该重复改状态。"""
        path, job_id, _thread = self._crashed_job(tmp_path)
        reopened = Database(path)
        try:
            store = JobStore(reopened)
            before = store.get_required(job_id)
            after = store.resume_from_checkpoint(job_id)
            assert before["status"] == after["status"] == JobStatus.RUNNING.value
        finally:
            reopened.close()


class TestSpecItem12ModelNotBound:
    """24.3 第 12 项：未绑定模型时功能被正确阻断，而不是报错崩溃。

    「正确阻断」有三条判据，缺一不可：
    1. 解析必须抛 `ModelNotBoundError`，且**不返回任何默认模型**（规格 3.2 第 4 级）；
    2. 错误信息是中文、说明发生了什么以及怎么做（规格 23.1）；
    3. `get_readiness()` 能在任务开始前列出未绑槽位与被阻断的功能（规格 18.5），
       它本身不抛异常——UI 要靠它置灰按钮，崩了就没法提示了。
    """

    def _resolver(self, novel: Novel30) -> ModelResolver:
        return ModelResolver(novel.db)

    def test_fixture_db_has_no_capability_binding_at_all(self, novel: Novel30) -> None:
        """前提确认：这部 30 章语料从未绑定任何模型，全程无真实模型参与。"""
        bound = novel.db.query_scalar(
            "SELECT COUNT(*) FROM capability_bindings WHERE model_config_id IS NOT NULL"
        )
        assert bound == 0

    def test_resolve_raises_and_returns_nothing(self, novel: Novel30) -> None:
        with pytest.raises(ModelNotBoundError) as excinfo:
            self._resolver(novel).resolve("prose_writer")
        error = excinfo.value
        assert error.agent_id == "prose_writer"
        assert error.capability_slot.value == "creative_longform"
        assert "尚未绑定模型" in error.message
        assert "模型设置" in error.message

    def test_readiness_reports_blocked_features_without_raising(self, novel: Novel30) -> None:
        report = self._resolver(novel).get_readiness()
        assert report.ready is False
        assert set(report.unbound_required_slots) == set(REQUIRED_SLOTS)
        assert len(report.blocked_features) == len(REQUIRED_SLOTS) == 7
        assert any("章节正文生成" in feature for feature in report.blocked_features)

    def test_batch_gate_blocks_before_the_job_starts(self, novel: Novel30) -> None:
        """规格 3.4 / 8.1：任务开始前就要拦下，不能跑到一半才失败。"""
        with pytest.raises(ModelNotBoundError):
            self._resolver(novel).assert_ready_for(["outline_director", "prose_writer"])

    def test_agent_status_listing_degrades_instead_of_crashing(self, novel: Novel30) -> None:
        """`list_agent_status()` 的用途就是让用户看到哪些没配好：
        它必须逐个报错因而不抛异常，否则设置页整页打不开。"""
        statuses = self._resolver(novel).list_agent_status()
        assert statuses, "agents 表应有注册记录"
        assert all(status.resolution is None for status in statuses)
        assert all(status.error and "尚未绑定模型" in status.error for status in statuses)


class TestSpecItem15Checkpointer:
    """24.3 第 15 项：自定义 Checkpointer 读写的是本项目的 workflow_checkpoints 表。

    判据是「真的写进了那两张表」，而不是「类名叫 NovelOSCheckpointer」。
    同时确认没有落下 langgraph 默认的 checkpoints 表。
    """

    def _written(self, tmp_path: Path) -> tuple[Database, str]:
        db = make_novel30_db(tmp_path, "checkpoint.db")
        novel = build_novel30(db)
        job = JobStore(db).create(
            project_id=novel.project_id, job_type="chapter_generate",
            chapter_id=novel.chapter_id(1),
        )
        thread_id = job["thread_id"]
        checkpointer = NovelOSCheckpointer(db, job_id=job["job_id"])
        config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        written = checkpointer.put(
            config,
            {
                "v": 1, "id": "00000000-0000-6000-8000-00000000000a",
                "ts": "2026-01-01T00:00:00+00:00",
                "channel_values": {"completed_nodes": ["build_context"]},
                "channel_versions": {}, "versions_seen": {},
            },
            {"source": "loop", "step": 1},
            {},
        )
        checkpointer.put_writes(written, [("prose_draft", "一段草稿")], task_id="task-1")
        return db, thread_id

    def test_checkpoint_rows_land_in_workflow_checkpoints(self, tmp_path: Path) -> None:
        db, thread_id = self._written(tmp_path)
        try:
            row = db.query_one(
                "SELECT * FROM workflow_checkpoints WHERE thread_id = ?", (thread_id,)
            )
            assert row is not None
            assert row["checkpoint_id"] == "00000000-0000-6000-8000-00000000000a"
            assert row["job_id"]
            writes = db.query_all(
                "SELECT channel FROM workflow_checkpoint_writes WHERE thread_id = ?",
                (thread_id,),
            )
            assert [item["channel"] for item in writes] == ["prose_draft"]
        finally:
            db.close()

    def test_langgraph_default_tables_are_absent(self, tmp_path: Path) -> None:
        """规格 9.6：不使用 langgraph-checkpoint-sqlite 的默认表结构。"""
        db, _thread = self._written(tmp_path)
        try:
            names = {
                row["name"]
                for row in db.query_all("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            assert "workflow_checkpoints" in names
            assert "workflow_checkpoint_writes" in names
            assert not names & {"checkpoints", "checkpoint_writes", "checkpoint_blobs"}
        finally:
            db.close()


#: 规格 9.7 要求禁用的三个 Crew 开关，与三个 Crew 文件。
_CREW_FILES = (
    "roundtable_crew.py",
    "planning_crew.py",
    "editorial_review_crew.py",
)


class TestSpecItem16CrewIsolation:
    """24.3 第 16 项：Crew 的 memory 与 knowledge 已禁用，
    Agent 无法绕过 ContextPacket 取数据。

    用 AST 检查 `Crew(...)` 的实参而不是文本 grep：显式传参才算数，
    「默认值恰好是 False」不满足规格 9.7 的「显式写 memory=False」。
    """

    def _crew_kwargs(self, filename: str) -> list[dict[str, ast.expr]]:
        path = BACKEND_ROOT / "workflows" / "crews" / filename
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        found: list[dict[str, ast.expr]] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            target = node.func
            name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
            if name == "Crew":
                found.append({kw.arg: kw.value for kw in node.keywords if kw.arg})
        return found

    @pytest.mark.parametrize("filename", _CREW_FILES)
    def test_crew_disables_memory_knowledge_and_cache(self, filename: str) -> None:
        calls = self._crew_kwargs(filename)
        assert calls, f"{filename} 里没找到 Crew(...) 构造调用"
        for kwargs in calls:
            memory = kwargs.get("memory")
            assert isinstance(memory, ast.Constant) and memory.value is False, (
                f"{filename} 必须显式传 memory=False"
            )
            knowledge = kwargs.get("knowledge")
            assert isinstance(knowledge, ast.Constant) and knowledge.value is None, (
                f"{filename} 必须显式传 knowledge=None"
            )
            cache = kwargs.get("cache")
            assert isinstance(cache, ast.Constant) and cache.value is False, (
                f"{filename} 必须显式传 cache=False"
            )
            # 三个 Crew 都显式写了 knowledge_sources=None——比省略更强。
            # 这里要求的是「不得挂上真实数据源」，而不是「不得出现这个参数」。
            sources = kwargs.get("knowledge_sources")
            assert sources is None or (
                isinstance(sources, ast.Constant) and sources.value is None
            ), f"{filename} 的 knowledge_sources 必须是 None，挂真实数据源等于绕过 ContextPacket"

    def test_no_fourth_crew_exists(self) -> None:
        """规格 9.7：只有三个 Crew。多一个就意味着多一条绕过 ContextPacket 的路。"""
        crews = sorted(
            path.name
            for path in (BACKEND_ROOT / "workflows" / "crews").glob("*_crew.py")
        )
        assert crews == sorted(_CREW_FILES)


    def test_agent_modules_cannot_reach_the_database(self) -> None:
        """「无法绕过 ContextPacket」的另一半：Agent 侧不得导入 database.*。

        与 `test_architecture_guards.py` 的守卫同源，这里在 24.3 的语境下
        再断言一次，让第 16 项的证据自足。
        """
        offenders: list[str] = []
        for path in sorted((BACKEND_ROOT / "agents").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                else:
                    continue
                for name in names:
                    if name == "sqlite3" or name.split(".")[0] == "database":
                        offenders.append(f"{path.name} 导入了 {name}")
        assert not offenders, "Agent 不得直接访问数据库：\n" + "\n".join(offenders)


class TestSpecItem1And7StructuralOnly:
    """24.3 第 1 项与第 7 项：只做结构性验证，文学质量 `MANUAL_REQUIRED`。

    第 1 项「人物设定前后一致，无性格漂移」与第 7 项「章末有钩子，
    节奏数据符合 PacingPlan」都含两部分：

    - **结构部分**（本类覆盖）：字段是否存在、必填项是否真的必填、
      Canon 里的人物设定是否稳定可追溯；
    - **文学部分**（本类不覆盖，标记 `MANUAL_REQUIRED`）：性格是否漂移、
      钩子是否真的有吸引力、张力曲线是否符合阅读体感。
      这些需要真实模型产出正文再由人判断，确定性 fixture 无法证明。
    """

    #: 显式记录：这两项的文学部分未被自动化覆盖。
    MANUAL_REQUIRED = (
        "24.3 第 1 项：性格漂移需人工通读真实模型产出的多章正文",
        "24.3 第 7 项：章末钩子的实际吸引力与张力曲线的阅读体感需人工验收",
    )

    def test_manual_scope_is_declared_not_silently_skipped(self) -> None:
        """这条测试不证明文学质量，只保证「需人工验收」被写在代码里。

        它存在的意义是防止后来者误以为第 1、7 项已经自动化通过。
        """
        assert len(self.MANUAL_REQUIRED) == 2
        assert all("人工" in item for item in self.MANUAL_REQUIRED)


    def test_reader_pull_requires_every_hook_field(self) -> None:
        """第 7 项结构部分：章末钩子相关字段在契约层就是必填的。"""
        with pytest.raises(ValueError):
            ReaderPull(opening_hook="开篇钩子")  # 缺 central_question 等

        pull = ReaderPull(
            opening_hook="开篇以断剑落地的声音切入",
            central_question="玄印为何认主",
            question_resolution="partial",
            ending_hook="石门后传来第二声钟响",
            hook_type="suspense",
            expectation_curve="悬念在中段抬起，章末只给半个答案",
        )
        assert pull.ending_hook and pull.hook_type.value == "suspense"

    def test_blueprint_rejects_missing_reader_pull(self) -> None:
        with pytest.raises(ValueError):
            ChapterBlueprint(
                scene_list=[{"summary": "断剑崖对峙"}],
                key_beats=["对峙", "退让"],
                chapter_goal="交代玄印来历",
            )

    def test_pacing_plan_carries_tension_curve_and_hook_assessment(self) -> None:
        """第 7 项结构部分：PacingPlan 能承载张力曲线与钩子强度自评。"""
        plan = PacingPlan(
            tension_curve=[0.2, 0.5, 0.8],
            hook_assessment=HookAssessment(
                hook_text="石门后传来第二声钟响",
                hook_type="suspense",
                strength="strong",
                reason="悬念指向下一章的具体行动",
                same_type_streak=1,
            ),
        )
        assert len(plan.tension_curve) == 3
        assert plan.hook_assessment is not None
        assert plan.hook_assessment.strength.value == "strong"

    def test_character_canon_is_stable_and_traceable(self, novel: Novel30) -> None:
        """第 1 项结构部分：人物设定在 Canon 里唯一、可追溯、状态自洽。

        这只证明「设定没有互相矛盾的登记」，不证明正文里性格没漂移。
        """
        repo = BibleRepository(novel.db)
        characters = repo.list_canon(novel.project_id, "character")
        assert len(characters) == 6

        for record in characters:
            assert record.canon_since_chapter == 1
            assert record.payload["vital_status"] in {"alive", "dead"}

        dead = repo.get(novel.asset_id("dead_character"))
        assert dead is not None
        assert dead.payload["vital_status"] == "dead"
        assert dead.payload["exit_chapter"] == 12
        assert dead.payload["exit_chapter"] > dead.payload["first_appearance_chapter"]


#: 每个缺陷样本由哪个测试核对。元测试据此保证没有样本被悄悄漏掉。
DEFECT_COVERAGE: dict[str, str] = {
    "dead_revived": "TestSpecItem2ImpossibleFacts::test_dead_character_revived_is_detected",
    "item_lost_but_used": "TestSpecItem2ImpossibleFacts::test_lost_item_reused_is_detected",
    "character_in_two_places":
        "TestSpecItem2ImpossibleFacts::test_character_in_two_places_is_detected",
    "knows_forbidden_info":
        "TestSpecItem3ForbiddenKnowledge::test_knowing_without_any_cause_is_detected",
    "oath_or_redline_violated": "TestSpecItem8Redline::test_oath_violation_is_detected",
    "overdue_foreshadow":
        "TestSpecItem4And5Foreshadow::test_overdue_foreshadow_is_reported_and_ranked_first",
    "stalled_narrative_line":
        "TestSpecItem6NarrativeLines::test_stalled_line_is_alerted_with_correct_span",
    "alias_collision": "TestSpecItem9NamingConsistency::test_alias_collision_is_detected",
    "word_count_too_long":
        "TestSpecItem17WordCount::test_declared_word_count_defect_is_detected",
    "word_count_too_short":
        "TestSpecItem17WordCount::test_declared_word_count_defect_is_detected",
    "word_count_severely_short":
        "TestSpecItem17WordCount::test_declared_word_count_defect_is_detected",
}

#: 每个正确样本由哪个测试核对不误报。
CLEAN_COVERAGE: dict[str, str] = {
    "legitimate_death": "TestSpecItem2ImpossibleFacts::test_legitimate_death_is_not_flagged",
    "item_recovered_with_predicate":
        "TestSpecItem2ImpossibleFacts::test_item_recovered_with_explicit_predicate_is_not_flagged",
    "location_move_different_time":
        "TestSpecItem2ImpossibleFacts::test_move_at_a_different_timepoint_is_not_flagged",
    "info_learned_with_cause":
        "TestSpecItem3ForbiddenKnowledge::test_knowing_with_upstream_cause_is_not_flagged",
    "paid_off_foreshadow":
        "TestSpecItem4And5Foreshadow::test_paid_off_foreshadow_is_not_treated_as_pending",
    "abandoned_foreshadow":
        "TestSpecItem4And5Foreshadow::test_abandoned_foreshadow_is_not_treated_as_pending",
    "active_narrative_line":
        "TestSpecItem6NarrativeLines::test_recently_advanced_line_is_not_alerted",
    "paused_narrative_line": "TestSpecItem6NarrativeLines::test_paused_line_is_not_alerted",
    "distinct_characters":
        "TestSpecItem9NamingConsistency::test_distinct_characters_are_not_flagged",
}


class TestExpectedDefectCoverage:
    """元测试：保证 11 个缺陷样本与 9 个正确样本每一个都真的有测试在核对。

    没有这条，将来删掉某个样本的断言、或往 `EXPECTED_DEFECTS` 里加了
    样本却忘了写测试，整个文件依然全绿——那正是 24.3 最容易失守的地方。
    """

    def _own_tests(self) -> set[str]:
        """本文件里实际存在的 `Class::test_name` 集合，从 AST 读，不靠人工维护。"""
        path = Path(__file__)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        names: set[str] = set()
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name.startswith("test_"):
                    names.add(f"{node.name}::{item.name}")
        return names

    def test_every_declared_defect_has_a_test(self) -> None:
        declared = {sample.key for sample in EXPECTED_DEFECTS}
        assert len(declared) == 11
        assert declared == set(DEFECT_COVERAGE), (
            "EXPECTED_DEFECTS 与 DEFECT_COVERAGE 不一致：\n"
            f"  声明了但没测试：{sorted(declared - set(DEFECT_COVERAGE))}\n"
            f"  测试里多出来的：{sorted(set(DEFECT_COVERAGE) - declared)}"
        )

    def test_every_declared_clean_sample_has_a_test(self) -> None:
        declared = {sample.key for sample in CLEAN_SAMPLES}
        assert len(declared) == 9
        assert declared == set(CLEAN_COVERAGE)

    def test_coverage_map_points_at_tests_that_exist(self) -> None:
        """防止覆盖表指向已被改名或删除的测试。"""
        existing = self._own_tests()
        missing = sorted(
            {*DEFECT_COVERAGE.values(), *CLEAN_COVERAGE.values()} - existing
        )
        assert not missing, f"覆盖表指向了不存在的测试：{missing}"

    def test_all_spec_items_touched_here_are_the_automatable_ones(self) -> None:
        """样本覆盖的项号必须落在本轮宣称可自动化的集合里。"""
        touched = {sample.spec_item for sample in EXPECTED_DEFECTS} | {
            sample.spec_item for sample in CLEAN_SAMPLES
        }
        assert touched == {2, 3, 4, 5, 6, 8, 9, 17}
