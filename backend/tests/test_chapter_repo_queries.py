"""ChapterRepository 的窄查询。

存在的理由是量级：`list_by_project()` 会把每章的 `summary` 一起读出来
（一章几百字，百万字规模几百章），而这几个调用点只需要章号、状态或
「有没有」。逐条断言它们与全取的口径一致，并且**不含 summary**
——口径一致才敢替换，不含 summary 才有意义。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.repositories import ChapterRepository
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume


@pytest.fixture
def env(tmp_path: Path):
    db = make_test_db(tmp_path, "chapter_queries.db")
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    try:
        yield db, project_id, volume_id
    finally:
        db.close()


def _chapter(db, project_id, volume_id, number, *, status, words=0, summary=None) -> str:
    chapter_id = make_chapter(db, project_id, volume_id, number=number, status=status)
    db.execute(
        "UPDATE chapters SET word_count = ?, summary = ? WHERE chapter_id = ?",
        (words, summary, chapter_id),
    )
    return chapter_id


class TestListNumbersByStatus:
    def test_returns_only_that_status_ascending(self, env) -> None:
        db, project_id, volume_id = env
        _chapter(db, project_id, volume_id, 3, status="committed")
        _chapter(db, project_id, volume_id, 1, status="committed")
        _chapter(db, project_id, volume_id, 2, status="planned")

        repo = ChapterRepository(db)
        assert repo.list_numbers_by_status(project_id, "committed") == [1, 3]
        assert repo.list_numbers_by_status(project_id, "planned") == [2]

    def test_matches_the_full_listing(self, env) -> None:
        """与「全取再筛」结果相同——替换才安全。"""
        db, project_id, volume_id = env
        for number, status in ((1, "committed"), (2, "planned"), (3, "committed")):
            _chapter(db, project_id, volume_id, number, status=status)

        repo = ChapterRepository(db)
        expected = sorted(
            int(row["chapter_number"])
            for row in repo.list_by_project(project_id)
            if row["status"] == "committed"
        )
        assert repo.list_numbers_by_status(project_id, "committed") == expected

    def test_other_projects_excluded(self, env) -> None:
        db, project_id, volume_id = env
        other = make_project(db, title="另一本")
        other_volume = make_volume(db, other)
        _chapter(db, other, other_volume, 1, status="committed")
        _chapter(db, project_id, volume_id, 7, status="committed")

        assert ChapterRepository(db).list_numbers_by_status(project_id, "committed") == [7]

    def test_empty_project_returns_empty(self, env) -> None:
        db, project_id, _volume_id = env
        assert ChapterRepository(db).list_numbers_by_status(project_id, "committed") == []


class TestMaxChapterNumber:
    def test_returns_largest(self, env) -> None:
        db, project_id, volume_id = env
        for number in (1, 12, 5):
            _chapter(db, project_id, volume_id, number, status="planned")

        assert ChapterRepository(db).max_chapter_number(project_id) == 12

    def test_zero_without_chapters(self, env) -> None:
        """0 而不是 None：调用点要拿它做减法算停滞章数。"""
        db, project_id, _volume_id = env
        assert ChapterRepository(db).max_chapter_number(project_id) == 0

    def test_counts_any_status(self, env) -> None:
        """规划中的章也算：叙事线停滞是按「写到第几章」算的。"""
        db, project_id, volume_id = env
        _chapter(db, project_id, volume_id, 3, status="committed")
        _chapter(db, project_id, volume_id, 9, status="planned")

        assert ChapterRepository(db).max_chapter_number(project_id) == 9


class TestHasWrittenChapter:
    def test_false_for_empty_shells(self, env) -> None:
        """空壳章节不算：那是排了个章节号，不是已有旧文。"""
        db, project_id, volume_id = env
        _chapter(db, project_id, volume_id, 1, status="planned", words=0)

        assert ChapterRepository(db).has_written_chapter(project_id) is False

    def test_true_when_committed(self, env) -> None:
        db, project_id, volume_id = env
        _chapter(db, project_id, volume_id, 1, status="committed", words=0)

        assert ChapterRepository(db).has_written_chapter(project_id) is True

    def test_true_when_word_count_positive(self, env) -> None:
        db, project_id, volume_id = env
        _chapter(db, project_id, volume_id, 1, status="planned", words=2_400)

        assert ChapterRepository(db).has_written_chapter(project_id) is True

    def test_false_without_chapters(self, env) -> None:
        db, project_id, _volume_id = env
        assert ChapterRepository(db).has_written_chapter(project_id) is False


class TestGetMetaByNumber:
    def test_returns_that_chapter(self, env) -> None:
        db, project_id, volume_id = env
        chapter_id = _chapter(
            db, project_id, volume_id, 12, status="committed", words=3_100, summary="本章摘要"
        )

        row = ChapterRepository(db).get_meta_by_number(project_id, 12)
        assert row is not None
        assert row["chapter_id"] == chapter_id
        assert row["status"] == "committed"
        assert row["word_count"] == 3_100
        assert row["summary"] == "本章摘要"

    def test_no_content_column(self, env) -> None:
        """不返回正文：调用点要正文时走 `get_committed_content()`。"""
        db, project_id, volume_id = env
        _chapter(db, project_id, volume_id, 1, status="committed")

        row = ChapterRepository(db).get_meta_by_number(project_id, 1)
        assert row is not None
        assert "content" not in row
        assert "draft_content" not in row

    def test_none_for_missing_number(self, env) -> None:
        db, project_id, _volume_id = env
        assert ChapterRepository(db).get_meta_by_number(project_id, 99) is None

    def test_scoped_to_project(self, env) -> None:
        db, project_id, _volume_id = env
        other = make_project(db, title="另一本")
        other_volume = make_volume(db, other)
        _chapter(db, other, other_volume, 1, status="committed")

        assert ChapterRepository(db).get_meta_by_number(project_id, 1) is None
