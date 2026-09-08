"""State Manager 测试。

规格依据：
- 最高原则 11、12、13：唯一 Canon 写入口；Agent 不能直接改 Canon；草稿不是事实。
- 第 8.1 节第 16 步：用户确认后 State Manager 原子提交。
- 第 16 章：同一事务内写入 Canon，然后异步执行后处理。
- 第 23.1 节：数据库写入必须用事务，失败回滚并保留草稿。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from database.connection import Database
from database.repositories import BibleRepository, ChapterRepository, FactRepository
from database.state_manager import (
    AssetChange,
    CanonWriteError,
    FactAssertionInput,
    StateManager,
    TruthEventInput,
    count_chinese_words,
)
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_project,
    make_test_db,
    make_volume,
)


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def sm(db: Database) -> StateManager:
    return StateManager(db)


@pytest.fixture
def project(db: Database) -> tuple[str, str, str]:
    """返回 (project_id, volume_id, chapter_id)。"""
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1, status="drafting")
    return project_id, volume_id, chapter_id


#: 与前端守卫读同一份。别在这一侧再抄一遍样本——两份会各自漂，漂了之后两边都是绿的。
_SAMPLES_PATH = Path(__file__).resolve().parents[2] / "shared" / "word-count-samples.json"
_SAMPLES = json.loads(_SAMPLES_PATH.read_text(encoding="utf-8"))["samples"]


class TestWordCount:
    """规格 29.3：字数用代码统计，中文按字符数计，排除空白与常见标点。"""

    def test_counts_chinese_characters(self) -> None:
        assert count_chinese_words("林烬睁开眼") == 5

    def test_excludes_punctuation(self) -> None:
        assert count_chinese_words("林烬，睁开眼。") == 5

    def test_excludes_whitespace(self) -> None:
        assert count_chinese_words("林烬 睁开眼\n再一次") == 8

    def test_excludes_fullwidth_space(self) -> None:
        assert count_chinese_words("　林烬　") == 2

    def test_empty_string(self) -> None:
        assert count_chinese_words("") == 0

    def test_shared_samples_file_is_there(self) -> None:
        # 表驱动的固有风险：文件空了或路径写错，下面整组静默不跑，套件照绿。
        assert len(_SAMPLES) > 8

    @pytest.mark.parametrize(
        "text,words",
        [(item["text"], item["words"]) for item in _SAMPLES],
        ids=[item["why"][:40] for item in _SAMPLES],
    )
    def test_shared_samples(self, text: str, words: int) -> None:
        assert count_chinese_words(text) == words


class TestDraftIsNotFact:
    """规格最高原则 13：草稿不是事实。"""

    def test_draft_does_not_touch_content(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        _, _, chapter_id = project
        sm.save_chapter_draft(chapter_id, "这是草稿内容。")

        row = db.query_one(
            "SELECT content, draft_content, status FROM chapters WHERE chapter_id = ?",
            (chapter_id,),
        )
        assert row["content"] == ""
        assert row["draft_content"] == "这是草稿内容。"
        assert row["status"] == "drafting"

    def test_draft_creates_no_version(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        _, _, chapter_id = project
        sm.save_chapter_draft(chapter_id, "草稿不产生正式版本。")
        count = db.query_scalar(
            "SELECT COUNT(*) FROM chapter_versions WHERE chapter_id = ?", (chapter_id,)
        )
        assert count == 0

    def test_draft_on_missing_chapter_raises(self, sm: StateManager) -> None:
        with pytest.raises(CanonWriteError, match="不存在"):
            sm.save_chapter_draft("no-such-chapter", "内容")


class TestCanonRequiresConfirmation:
    """规格最高原则 12：Agent 不能直接修改 Canon。"""

    def test_creating_canon_asset_without_confirmation_is_rejected(
        self, sm: StateManager, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        with pytest.raises(CanonWriteError, match="必须提供 confirmed_by"):
            sm.create_asset(
                project_id=project_id,
                asset_type="character",
                name="林烬",
                payload={"身份": "前任少主"},
                status="canon",
            )

    def test_agent_can_create_candidate(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """Agent 提案走 candidate，这是允许的。"""
        project_id, _, _ = project
        asset_id = sm.create_asset(
            project_id=project_id,
            asset_type="character",
            name="林烬",
            payload={"身份": "前任少主"},
            proposed_by_agent="setting_structurer",
            proposed_in_run="run-123",
        )
        row = db.query_one("SELECT status, proposed_by_agent FROM bible_assets WHERE asset_id = ?",
                           (asset_id,))
        assert row["status"] == "candidate"
        assert row["proposed_by_agent"] == "setting_structurer"

    def test_user_can_create_canon_directly(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """用户手动表单录入可以直接建 Canon（规格 5.1）。"""
        project_id, _, _ = project
        asset_id = sm.create_asset(
            project_id=project_id,
            asset_type="character",
            name="林烬",
            payload={"身份": "前任少主"},
            status="canon",
            confirmed_by="user",
        )
        assert db.query_scalar(
            "SELECT status FROM bible_assets WHERE asset_id = ?", (asset_id,)
        ) == "canon"


class TestHistoryAlwaysWritten:
    """Canon 变更不留痕视为 bug。"""

    def test_create_writes_history(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = sm.create_asset(
            project_id=project_id, asset_type="character", name="林烬", payload={}
        )
        rows = db.query_all(
            "SELECT change_type, new_status FROM bible_asset_history WHERE asset_id = ?",
            (asset_id,),
        )
        assert len(rows) == 1
        assert rows[0]["change_type"] == "create"

    def test_promote_writes_history_with_user_attribution(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, chapter_id = project
        asset_id = make_asset(db, project_id, status="candidate")

        sm.promote_asset_to_canon(
            asset_id, confirmed_by="user", chapter_id=chapter_id,
            canon_since_chapter=1, reason="用户在确认界面勾选",
        )

        row = db.query_one(
            """
            SELECT change_type, old_status, new_status, changed_by, reason, chapter_id
            FROM bible_asset_history WHERE asset_id = ? ORDER BY changed_at DESC LIMIT 1
            """,
            (asset_id,),
        )
        assert row["old_status"] == "candidate"
        assert row["new_status"] == "canon"
        assert row["changed_by"] == "user"
        assert row["reason"] == "用户在确认界面勾选"
        assert row["chapter_id"] == chapter_id

    def test_promote_sets_canon_since_chapter(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate")
        sm.promote_asset_to_canon(asset_id, confirmed_by="user", canon_since_chapter=12)
        assert db.query_scalar(
            "SELECT canon_since_chapter FROM bible_assets WHERE asset_id = ?", (asset_id,)
        ) == 12

    def test_promote_missing_asset_raises(self, sm: StateManager) -> None:
        with pytest.raises(CanonWriteError, match="不存在"):
            sm.promote_asset_to_canon("no-such-asset", confirmed_by="user")

    def test_reject_keeps_record(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """拒绝提案不物理删除，保留记录便于回溯。"""
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate")

        sm.reject_asset(asset_id, reason="设定与现有世界规则冲突")

        assert db.query_one("SELECT 1 FROM bible_assets WHERE asset_id = ?", (asset_id,)) is not None
        history = db.query_one(
            "SELECT reason FROM bible_asset_history WHERE asset_id = ? ORDER BY changed_at DESC LIMIT 1",
            (asset_id,),
        )
        assert history["reason"] == "设定与现有世界规则冲突"


class TestChapterContentVersioning:
    def test_version_numbers_increment(
        self, sm: StateManager, project: tuple[str, str, str]
    ) -> None:
        _, _, chapter_id = project
        assert sm.save_chapter_content(chapter_id, "第一版内容。", source="user") == 1
        assert sm.save_chapter_content(chapter_id, "第二版内容。", source="user") == 2
        assert sm.save_chapter_content(chapter_id, "第三版内容。", source="agent") == 3

    def test_word_count_updated(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        _, _, chapter_id = project
        sm.save_chapter_content(chapter_id, "林烬睁开眼，左眼发烫。", source="user")
        assert db.query_scalar(
            "SELECT word_count FROM chapters WHERE chapter_id = ?", (chapter_id,)
        ) == count_chinese_words("林烬睁开眼，左眼发烫。")

    def test_versions_listed_newest_first(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        _, _, chapter_id = project
        sm.save_chapter_content(chapter_id, "甲", source="user")
        sm.save_chapter_content(chapter_id, "乙", source="agent")

        versions = ChapterRepository(db).list_versions(chapter_id)
        assert [v["version_number"] for v in versions] == [2, 1]
        assert versions[0]["source"] == "agent"


class TestAtomicCommit:
    """规格 8.1 第 16 步、第 16 章：原子提交。"""

    def test_commit_writes_content_and_marks_committed(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        _, _, chapter_id = project
        sm.save_chapter_draft(chapter_id, "草稿内容")

        result = sm.commit_chapter(chapter_id, content="林烬走出了青岚宗的大门。")

        row = db.query_one(
            "SELECT content, draft_content, status, committed_at FROM chapters WHERE chapter_id = ?",
            (chapter_id,),
        )
        assert row["content"] == "林烬走出了青岚宗的大门。"
        assert row["status"] == "committed"
        assert row["committed_at"] is not None
        # 提交后草稿清空：已经成为正文，不再是草稿。
        assert row["draft_content"] is None
        assert result.version_number == 1

    def test_commit_promotes_selected_assets(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """只提交用户勾选的项（规格 18.4）。"""
        project_id, _, chapter_id = project
        selected = make_asset(db, project_id, name="林烬", status="candidate")
        unselected = make_asset(db, project_id, name="苏挽", status="candidate")

        sm.commit_chapter(
            chapter_id,
            content="正文内容。",
            asset_changes=[AssetChange(asset_id=selected, reason="用户勾选")],
        )

        assert db.query_scalar(
            "SELECT status FROM bible_assets WHERE asset_id = ?", (selected,)
        ) == "canon"
        # 未勾选的保持 candidate，不受影响。
        assert db.query_scalar(
            "SELECT status FROM bible_assets WHERE asset_id = ?", (unselected,)
        ) == "candidate"

    def test_commit_writes_truth_events_as_canon(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, chapter_id = project
        subject = make_asset(db, project_id, name="林烬", status="canon")

        sm.commit_chapter(
            chapter_id,
            content="正文。",
            truth_events=[
                TruthEventInput(
                    chapter_id=chapter_id,
                    event_type="location_move",
                    subject_id=subject,
                    predicate="所在位置",
                    value_before="青岚城",
                    value_after="黑风谷",
                    scene_index=3,
                )
            ],
        )

        row = db.query_one("SELECT * FROM truth_events WHERE chapter_id = ?", (chapter_id,))
        assert row["status"] == "canon"
        assert row["event_type"] == "location_move"
        assert row["value_after"] == "黑风谷"

    def test_commit_records_causal_chain(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """规格 14.1 的 caused_by 构成因果链。"""
        project_id, _, chapter_id = project
        subject = make_asset(db, project_id, status="canon")

        # 先提交一个事件作为上游因
        sm.commit_chapter(
            chapter_id, content="第一次提交。",
            truth_events=[TruthEventInput(chapter_id=chapter_id, event_type="oath",
                                          subject_id=subject, predicate="立誓")],
        )
        cause_id = db.query_scalar("SELECT event_id FROM truth_events LIMIT 1")

        # 再提交一个引用它的事件
        sm.commit_chapter(
            chapter_id, content="第二次提交。",
            truth_events=[TruthEventInput(chapter_id=chapter_id, event_type="betrayal",
                                          subject_id=subject, predicate="背叛",
                                          caused_by=[cause_id])],
        )

        links = db.query_all("SELECT caused_by_id FROM truth_event_causes")
        assert len(links) == 1
        assert links[0]["caused_by_id"] == cause_id

    def test_commit_closes_superseded_assertion(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """同一实体同一属性的旧断言必须在新章节失效。

        这是时间旅行查询能正确工作的前提：任一时刻每个
        (entity, attribute) 只有一条有效断言。
        """
        project_id, volume_id, chapter_1 = project
        entity = make_asset(db, project_id, name="林烬", status="canon")

        sm.commit_chapter(
            chapter_1, content="第一章。",
            fact_assertions=[FactAssertionInput(entity_id=entity, attribute="所在位置",
                                                value="青岚城", valid_from_chapter=1)],
        )

        chapter_5 = make_chapter(db, project_id, volume_id, number=5)
        result = sm.commit_chapter(
            chapter_5, content="第五章。",
            fact_assertions=[FactAssertionInput(entity_id=entity, attribute="所在位置",
                                                value="黑风谷", valid_from_chapter=5)],
        )

        assert result.assertions_closed == 1

        rows = db.query_all(
            """
            SELECT value, valid_from_chapter, valid_to_chapter
            FROM fact_assertions WHERE entity_id = ? AND attribute = '所在位置'
            ORDER BY valid_from_chapter
            """,
            (entity,),
        )
        assert len(rows) == 2
        assert rows[0]["value"] == "青岚城"
        assert rows[0]["valid_to_chapter"] == 5   # 旧断言在第 5 章失效
        assert rows[1]["value"] == "黑风谷"
        assert rows[1]["valid_to_chapter"] is None  # 新断言仍然有效

    def test_commit_schedules_ten_postcommit_tasks(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """规格第 16 章的 10 项后处理。"""
        _, _, chapter_id = project
        result = sm.commit_chapter(chapter_id, content="正文。")

        assert result.postcommit_tasks_scheduled == 10
        types = {
            row["task_type"]
            for row in db.query_all(
                "SELECT task_type FROM postcommit_tasks WHERE chapter_id = ?", (chapter_id,)
            )
        }
        assert types == set(StateManager.POSTCOMMIT_TASK_TYPES)
        assert len(types) == 10

    def test_commit_enqueues_vector_outbox(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """规格 16 章第 7 项：写入 vector_outbox，由后台任务异步更新。"""
        _, _, chapter_id = project
        sm.commit_chapter(chapter_id, content="正文。")

        row = db.query_one(
            "SELECT source_type, source_id, operation, status FROM vector_outbox"
        )
        assert row["source_type"] == "chapter"
        assert row["source_id"] == chapter_id
        assert row["operation"] == "upsert"
        assert row["status"] == "pending"

    def test_recommit_does_not_duplicate_postcommit_tasks(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """重复提交同一章不产生重复任务（UNIQUE + INSERT OR IGNORE）。"""
        _, _, chapter_id = project
        sm.commit_chapter(chapter_id, content="第一次。")
        sm.commit_chapter(chapter_id, content="第二次。")

        count = db.query_scalar(
            "SELECT COUNT(*) FROM postcommit_tasks WHERE chapter_id = ?", (chapter_id,)
        )
        assert count == 10

    def test_commit_missing_chapter_raises(self, sm: StateManager) -> None:
        with pytest.raises(CanonWriteError, match="不存在"):
            sm.commit_chapter("no-such-chapter", content="正文。")


class TestTransactionRollback:
    """规格 23.1：数据库写入必须用事务，失败回滚并保留草稿。"""

    def test_failed_commit_rolls_back_everything(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """提交中途失败时，正文、事件、任务队列都不应留下痕迹。

        用一个引用不存在实体的 FactAssertion 触发外键失败。
        """
        project_id, _, chapter_id = project
        sm.save_chapter_draft(chapter_id, "这份草稿必须在失败后仍然存在。")

        with pytest.raises(Exception):
            sm.commit_chapter(
                chapter_id,
                content="不该被写入的正文。",
                fact_assertions=[
                    FactAssertionInput(
                        entity_id="nonexistent-entity",   # 外键违规
                        attribute="所在位置",
                        value="黑风谷",
                        valid_from_chapter=1,
                    )
                ],
            )

        row = db.query_one(
            "SELECT content, draft_content, status FROM chapters WHERE chapter_id = ?",
            (chapter_id,),
        )
        # 正文未被写入
        assert row["content"] == ""
        assert row["status"] == "drafting"
        # 草稿必须保留（规格 23.1）
        assert row["draft_content"] == "这份草稿必须在失败后仍然存在。"
        # 版本、事件、任务队列都没有残留
        assert db.query_scalar("SELECT COUNT(*) FROM chapter_versions") == 0
        assert db.query_scalar("SELECT COUNT(*) FROM fact_assertions") == 0
        assert db.query_scalar("SELECT COUNT(*) FROM postcommit_tasks") == 0
        assert db.query_scalar("SELECT COUNT(*) FROM vector_outbox") == 0

    def test_nested_transaction_commits_once(self, db: Database) -> None:
        """嵌套事务：内层不真正提交，只有最外层退出时才 COMMIT。

        这是 State Manager 能调用多个内部方法而整体保持原子的基础。
        """
        project_id = make_project(db)
        with db.transaction():
            assert db.in_transaction
            with db.transaction():
                db.execute("UPDATE projects SET title = ? WHERE project_id = ?",
                           ("改后的标题", project_id))
                assert db.in_transaction
            # 内层退出后仍在事务中
            assert db.in_transaction
        assert not db.in_transaction
        assert db.query_scalar(
            "SELECT title FROM projects WHERE project_id = ?", (project_id,)
        ) == "改后的标题"

    def test_nested_rollback_discards_all(self, db: Database) -> None:
        project_id = make_project(db, title="原始标题")
        with pytest.raises(RuntimeError):
            with db.transaction():
                db.execute("UPDATE projects SET title = ? WHERE project_id = ?",
                           ("外层改动", project_id))
                with db.transaction():
                    db.execute("UPDATE projects SET genre = ? WHERE project_id = ?",
                               ("xuanhuan", project_id))
                    raise RuntimeError("内层失败")

        row = db.query_one(
            "SELECT title, genre FROM projects WHERE project_id = ?", (project_id,)
        )
        assert row["title"] == "原始标题"
        assert row["genre"] == "default"


class TestConflictHandling:
    """规格 14.4、26.6：用户可标记冲突为有意为之。"""

    def _make_conflict(self, db: Database, project_id: str, chapter_id: str) -> str:
        from database.state_manager import new_id, utcnow_iso

        conflict_id = new_id()
        db.execute(
            """
            INSERT INTO fact_conflicts
                (conflict_id, project_id, chapter_id, conflict_type, severity,
                 description, created_at)
            VALUES (?, ?, ?, 'character_in_two_places', 'blocker', ?, ?)
            """,
            (conflict_id, project_id, chapter_id, "苏挽同时出现在两地", utcnow_iso()),
        )
        return conflict_id

    def test_mark_intentional_requires_reason(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, chapter_id = project
        conflict_id = self._make_conflict(db, project_id, chapter_id)
        with pytest.raises(CanonWriteError, match="必须填写原因"):
            sm.mark_conflict_intentional(conflict_id, reason="   ")

    def test_mark_intentional_records_reason(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, chapter_id = project
        conflict_id = self._make_conflict(db, project_id, chapter_id)

        sm.mark_conflict_intentional(conflict_id, reason="这是分身术的伏笔")

        row = db.query_one(
            "SELECT resolution, resolution_reason, resolved_at FROM fact_conflicts WHERE conflict_id = ?",
            (conflict_id,),
        )
        assert row["resolution"] == "intentional"
        assert row["resolution_reason"] == "这是分身术的伏笔"
        assert row["resolved_at"] is not None

    def test_intentional_conflicts_excluded_from_open_list(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """标记后不再重复告警。"""
        project_id, _, chapter_id = project
        conflict_id = self._make_conflict(db, project_id, chapter_id)
        repo = FactRepository(db)

        assert len(repo.list_open_conflicts(project_id)) == 1
        sm.mark_conflict_intentional(conflict_id, reason="有意为之")
        assert repo.list_open_conflicts(project_id) == []


class TestRepositories:
    """只读 Repository。"""

    def test_bible_repo_parses_payload_and_tags(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = sm.create_asset(
            project_id=project_id, asset_type="character", name="林烬",
            payload={"身份": "前任少主", "外貌": "左眼有黑焰印记"},
            tags=["林烬", "青岚宗", "黑焰"],
        )
        record = BibleRepository(db).get(asset_id)
        assert record is not None
        assert record.payload["身份"] == "前任少主"
        assert set(record.tags) == {"林烬", "青岚宗", "黑焰"}

    def test_list_canon_excludes_candidates(
        self, db: Database, project: tuple[str, str, str]
    ) -> None:
        """规格最高原则 17：candidate 不能自动进上下文。"""
        project_id, _, _ = project
        make_asset(db, project_id, name="已确认角色", status="canon")
        make_asset(db, project_id, name="待确认角色", status="candidate")

        canon = BibleRepository(db).list_canon(project_id, "character")
        assert [a.name for a in canon] == ["已确认角色"]

    def test_find_by_tags(self, db: Database, project: tuple[str, str, str]) -> None:
        """规格 11.2：标签命中优先于语义检索。"""
        project_id, _, _ = project
        make_asset(db, project_id, name="林烬", status="canon", tags=["林烬", "黑焰"])
        make_asset(db, project_id, name="苏挽", status="canon", tags=["苏挽"])

        hits = BibleRepository(db).find_by_tags(project_id, ["黑焰"])
        assert [a.name for a in hits] == ["林烬"]

    def test_fact_repo_time_travel_query(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """「第 N 章时这个角色在哪」。"""
        project_id, volume_id, chapter_1 = project
        entity = make_asset(db, project_id, name="林烬", status="canon")

        sm.commit_chapter(
            chapter_1, content="第一章。",
            fact_assertions=[FactAssertionInput(entity_id=entity, attribute="所在位置",
                                                value="青岚城", valid_from_chapter=1)],
        )
        chapter_5 = make_chapter(db, project_id, volume_id, number=5)
        sm.commit_chapter(
            chapter_5, content="第五章。",
            fact_assertions=[FactAssertionInput(entity_id=entity, attribute="所在位置",
                                                value="黑风谷", valid_from_chapter=5)],
        )

        repo = FactRepository(db)
        assert repo.get_fact_value(project_id, entity, "所在位置", as_of_chapter=3) == "青岚城"
        assert repo.get_fact_value(project_id, entity, "所在位置", as_of_chapter=7) == "黑风谷"
        # 不指定章节则取当前最新
        assert repo.get_fact_value(project_id, entity, "所在位置") == "黑风谷"

    def test_chapter_repo_excludes_drafts_from_recent(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """上下文组装不能把草稿当前文用。"""
        project_id, volume_id, chapter_1 = project
        sm.commit_chapter(chapter_1, content="第一章已提交内容。")
        make_chapter(db, project_id, volume_id, number=2, content="", status="drafting")

        recent = ChapterRepository(db).get_recent_committed(project_id, before_chapter=3)
        assert [c["chapter_number"] for c in recent] == [1]

    def test_agent_repo_lists_unbound_slots(self, db: Database) -> None:
        """规格 18.5：未绑定必需槽位时功能置灰。"""
        from database.repositories import AgentRepository

        unbound = AgentRepository(db).list_unbound_slots()
        # 迁移只插槽位行，不绑模型（系统不得指定默认模型）。
        assert len(unbound) == 9

    def test_agent_repo_lists_every_seeded_agent(self, db: Database) -> None:
        """31 = 迁移 003 的 30 个 + 迁移 019 的 conversation_responder。"""
        from database.repositories import AgentRepository

        agents = AgentRepository(db).list_all()
        assert len(agents) == 31
