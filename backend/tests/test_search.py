"""FTS5 中文全文检索测试。

规格依据：第 21.1 节第 4 项、第 26.2 节 `POST /api/search`。

重点验证 trigram 的 2 字限制已被正确处理：中文人名多为 2 字，
`MATCH` 对它们必然 0 命中，必须走 LIKE 路径。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from database.search import (
    TRIGRAM_MIN_LENGTH,
    choose_strategy,
    normalize_query,
    rebuild_fts_index,
    search_chapters,
)
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume

CHAPTER_1 = (
    "林烬睁开眼，左眼的黑焰印记正在发烫。"
    "青岚宗的钟声从远处传来，他知道自己已经不是这里的少主了。"
)
CHAPTER_2 = (
    "苏挽站在黑风谷口，手里握着那枚断裂的玉简。"
    "她想起林烬说过的话，眉头微微皱起。"
)
CHAPTER_3 = "第三章的正文提到了炼气五层，以及一段关于真实血脉的对话。"


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def seeded(db: Database) -> tuple[Database, str]:
    """建三章已提交内容。"""
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    make_chapter(db, project_id, volume_id, number=1, title="第一章 出宗",
                 content=CHAPTER_1, status="committed")
    make_chapter(db, project_id, volume_id, number=2, title="第二章 黑风谷",
                 content=CHAPTER_2, status="committed")
    make_chapter(db, project_id, volume_id, number=3, title="第三章 血脉",
                 content=CHAPTER_3, status="committed")
    return db, project_id


class TestStrategyDispatch:
    """按查询长度分派检索策略。"""

    @pytest.mark.parametrize("query,expected", [
        ("林烬", "like"),        # 2 字人名，trigram MATCH 不可用
        ("苏挽", "like"),
        ("黑焰", "like"),
        ("林", "like"),          # 1 字
        ("林烬睁", "match"),     # 3 字，可以 MATCH
        ("黑焰印记", "match"),   # 4 字
        ("青岚宗的钟声", "match"),
    ])
    def test_strategy_chosen_by_length(self, query: str, expected: str) -> None:
        assert choose_strategy(query) == expected

    def test_threshold_is_three(self) -> None:
        """SQLite trigram 分词器固定索引 3 字符片段。"""
        assert TRIGRAM_MIN_LENGTH == 3

    def test_normalize_collapses_whitespace(self) -> None:
        assert normalize_query("  林烬   睁开眼  ") == "林烬 睁开眼"


class TestTwoCharacterChineseSearch:
    """2 字中文检索必须能命中。这是 trigram 的已知短板，也是最常见的搜索。"""

    def test_two_char_name_found(self, seeded: tuple[Database, str]) -> None:
        db, project_id = seeded
        hits = search_chapters(db, "林烬", project_id=project_id)
        assert len(hits) >= 1
        assert all(hit.strategy == "like" for hit in hits)
        # 林烬在第 1 章与第 2 章都出现。
        assert {hit.chapter_number for hit in hits} == {1, 2}

    def test_two_char_term_in_middle_found(self, seeded: tuple[Database, str]) -> None:
        """「黑焰」在正文中间，不是开头。"""
        db, project_id = seeded
        hits = search_chapters(db, "黑焰", project_id=project_id)
        assert [hit.chapter_number for hit in hits] == [1]

    def test_two_char_second_name_found(self, seeded: tuple[Database, str]) -> None:
        db, project_id = seeded
        hits = search_chapters(db, "苏挽", project_id=project_id)
        assert [hit.chapter_number for hit in hits] == [2]

    def test_like_path_produces_snippet(self, seeded: tuple[Database, str]) -> None:
        db, project_id = seeded
        hits = search_chapters(db, "黑焰", project_id=project_id)
        assert "黑焰" in hits[0].snippet

    def test_like_path_has_no_rank(self, seeded: tuple[Database, str]) -> None:
        db, project_id = seeded
        hits = search_chapters(db, "林烬", project_id=project_id)
        assert all(hit.rank is None for hit in hits)


class TestThreeCharacterAndLongerSearch:
    """>= 3 字走 MATCH，有 rank 与 snippet。"""

    def test_three_char_substring_found(self, seeded: tuple[Database, str]) -> None:
        db, project_id = seeded
        hits = search_chapters(db, "林烬睁", project_id=project_id)
        assert len(hits) == 1
        assert hits[0].chapter_number == 1
        assert hits[0].strategy == "match"

    def test_match_path_has_rank(self, seeded: tuple[Database, str]) -> None:
        db, project_id = seeded
        hits = search_chapters(db, "黑焰印记", project_id=project_id)
        assert all(hit.rank is not None for hit in hits)

    def test_longer_phrase_found(self, seeded: tuple[Database, str]) -> None:
        db, project_id = seeded
        hits = search_chapters(db, "青岚宗的钟声", project_id=project_id)
        assert [hit.chapter_number for hit in hits] == [1]

    def test_title_is_searchable(self, seeded: tuple[Database, str]) -> None:
        db, project_id = seeded
        hits = search_chapters(db, "第二章 黑风谷", project_id=project_id)
        assert any(hit.chapter_number == 2 for hit in hits)

    def test_no_hit_for_absent_term(self, seeded: tuple[Database, str]) -> None:
        db, project_id = seeded
        assert search_chapters(db, "完全不存在的词组", project_id=project_id) == []


class TestSearchSafety:
    """用户输入不该让检索崩掉。"""

    @pytest.mark.parametrize("query", [
        '带"双引号"的查询',
        "带 * 星号",
        "带 (括号) 的",
        "带 - 减号",
        "带 : 冒号",
        "NEAR(林烬 苏挽)",   # FTS5 关键字，应被当字面量
        "OR AND NOT",
    ])
    def test_special_characters_do_not_crash(
        self, seeded: tuple[Database, str], query: str
    ) -> None:
        db, project_id = seeded
        # 不断言命中数，只要求不抛异常。
        search_chapters(db, query, project_id=project_id)

    def test_like_wildcards_are_escaped(self, db: Database) -> None:
        """用户搜「50%」不该匹配任意内容。"""
        project_id = make_project(db)
        volume_id = make_volume(db, project_id)
        make_chapter(db, project_id, volume_id, number=1,
                     content="进度达到 50% 之后停止。", status="committed")
        make_chapter(db, project_id, volume_id, number=2,
                     content="这一章完全没有百分号。", status="committed")

        hits = search_chapters(db, "0%", project_id=project_id)
        assert [hit.chapter_number for hit in hits] == [1]

    def test_empty_query_returns_empty(self, seeded: tuple[Database, str]) -> None:
        db, project_id = seeded
        assert search_chapters(db, "", project_id=project_id) == []
        assert search_chapters(db, "   ", project_id=project_id) == []


class TestSearchScoping:
    def test_project_scope_respected(self, db: Database) -> None:
        project_a = make_project(db, title="小说甲")
        volume_a = make_volume(db, project_a)
        make_chapter(db, project_a, volume_a, number=1,
                     content="甲书里提到林烬。", status="committed")

        project_b = make_project(db, title="小说乙")
        volume_b = make_volume(db, project_b)
        make_chapter(db, project_b, volume_b, number=1,
                     content="乙书里也提到林烬。", status="committed")

        hits_a = search_chapters(db, "林烬", project_id=project_a)
        assert len(hits_a) == 1
        assert hits_a[0].project_id == project_a

        hits_all = search_chapters(db, "林烬")
        assert len(hits_all) == 2

    def test_drafts_excluded_by_default(self, db: Database) -> None:
        """草稿不是事实（规格最高原则 13），默认不进搜索结果。"""
        project_id = make_project(db)
        volume_id = make_volume(db, project_id)
        # content 为空、只有草稿的章节
        chapter_id = make_chapter(db, project_id, volume_id, number=1,
                                  content="", status="drafting")
        db.execute(
            "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?",
            ("草稿里提到林烬。", chapter_id),
        )
        assert search_chapters(db, "林烬", project_id=project_id) == []

    def test_limit_respected(self, db: Database) -> None:
        project_id = make_project(db)
        volume_id = make_volume(db, project_id)
        for number in range(1, 11):
            make_chapter(db, project_id, volume_id, number=number,
                         content=f"第 {number} 章都提到林烬。", status="committed")

        hits = search_chapters(db, "林烬", project_id=project_id, limit=3)
        assert len(hits) == 3


class TestFtsSync:
    """FTS 索引与 chapters 表的同步。"""

    def test_insert_trigger_indexes_new_chapter(self, db: Database) -> None:
        project_id = make_project(db)
        volume_id = make_volume(db, project_id)
        make_chapter(db, project_id, volume_id, number=1,
                     content="新插入的章节提到青岚宗的钟声。", status="committed")
        assert len(search_chapters(db, "青岚宗的钟声", project_id=project_id)) == 1

    def test_update_trigger_reindexes(self, db: Database) -> None:
        project_id = make_project(db)
        volume_id = make_volume(db, project_id)
        chapter_id = make_chapter(db, project_id, volume_id, number=1,
                                  content="原始内容提到旧的词组内容。", status="committed")

        assert len(search_chapters(db, "旧的词组", project_id=project_id)) == 1

        db.execute(
            "UPDATE chapters SET content = ? WHERE chapter_id = ?",
            ("改写后的内容提到全新的词组内容。", chapter_id),
        )

        assert search_chapters(db, "旧的词组", project_id=project_id) == []
        assert len(search_chapters(db, "全新的词组", project_id=project_id)) == 1

    def test_delete_trigger_removes_from_index(self, db: Database) -> None:
        project_id = make_project(db)
        volume_id = make_volume(db, project_id)
        chapter_id = make_chapter(db, project_id, volume_id, number=1,
                                  content="将被删除的章节提到特定词组内容。", status="committed")

        assert len(search_chapters(db, "特定词组", project_id=project_id)) == 1
        db.execute("DELETE FROM chapters WHERE chapter_id = ?", (chapter_id,))
        assert search_chapters(db, "特定词组", project_id=project_id) == []

    def test_rebuild_index_restores_search(self, db: Database) -> None:
        """规格最高原则 14：派生索引可删除、可重建。"""
        project_id = make_project(db)
        volume_id = make_volume(db, project_id)
        make_chapter(db, project_id, volume_id, number=1,
                     content="重建索引后仍应能搜到青岚宗的钟声。", status="committed")

        # 清空 FTS 索引，模拟索引损坏
        db.execute("INSERT INTO chapters_fts(chapters_fts) VALUES ('delete-all')")
        assert search_chapters(db, "青岚宗的钟声", project_id=project_id) == []

        rebuild_fts_index(db)
        assert len(search_chapters(db, "青岚宗的钟声", project_id=project_id)) == 1
