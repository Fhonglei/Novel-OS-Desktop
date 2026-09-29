"""`GET /api/jobs/{job_id}/context-packet` 必须带 `sections`（规格 26.5）。

## 这个文件在守什么

这个接口的唯一不可替代用途是回答「哪些设定被注入了 prompt」。一段正文写得
不好时，要先分清是**设定压根没进 prompt** 还是**进了但模型不行**——两者的
下一步完全不同（前者查 ContextBuilder，后者换模型或改提示词）。拿不到分档
就分不清，只能对着烂正文猜。

原实现只 SELECT `context_packets` 一行，响应里没有 `sections` 键。这个缺口
已经真实误导过一次：`scripts/e2e/write_chapter.py` 据此断言「第 2 章的包里
没有前面章节的内容、记忆链断了」，而库里那一档在。**诊断工具谎报病因比它
不工作更糟**，所以用测试钉住。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from database.repositories import ContextPacketRepository
from database.state_manager import new_id, utcnow_iso
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume


@pytest.fixture
def repo_and_db(tmp_path: Path):
    db = make_test_db(tmp_path)
    yield ContextPacketRepository(db), db
    db.close()


def _insert_packet(
    db: Any, *, job_id: str | None, chapter_id: str,
    sections: list[tuple[str, str | None, str]],
) -> str:
    """插一个 packet 与它的分档。直接写库是刻意的。

    走 ContextBuilder 建包会把这条测试变成「组装逻辑对不对」的测试，而这里
    要验的只是**读取**：库里有分档时接口给不给。两者混在一起时，组装那侧的
    任何变化都会让这条读取断言跟着红，指向错误的方向。
    """
    packet_id = new_id()
    db.execute(
        """
        INSERT INTO context_packets
            (packet_id, job_id, chapter_id, total_tokens, budget_limit,
             content_hash, builder_version, built_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (packet_id, job_id, chapter_id, 100, 8000, "0" * 64, "1.0", utcnow_iso()),
    )
    for idx, (source_type, source_id, content) in enumerate(sections):
        db.execute(
            """
            INSERT INTO context_packet_sections
                (packet_id, section_idx, source_type, source_id, content, token_count)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (packet_id, idx, source_type, source_id, content, 10),
        )
    return packet_id


@pytest.fixture
def seeded(repo_and_db):
    repo, db = repo_and_db
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=2)
    job_id = new_id()
    db.execute(
        """
        INSERT INTO jobs (job_id, project_id, chapter_id, job_type, status,
                          thread_id, created_at, updated_at)
        VALUES (?, ?, ?, 'chapter_generate', 'completed', ?, ?, ?)
        """,
        (job_id, project_id, chapter_id, new_id(), utcnow_iso(), utcnow_iso()),
    )
    return repo, db, project_id, chapter_id, job_id


class TestSectionsAreReturned:
    def test_get_by_job_includes_sections(self, seeded) -> None:
        repo, db, project_id, chapter_id, job_id = seeded
        _insert_packet(
            db, job_id=job_id, chapter_id=chapter_id,
            sections=[
                ("rolling_summary", "chapter:1", "### 第 1 章 …… 本章摘要：……"),
                ("character_canon", "asset-1", "### 沈砚 身份：摆渡人"),
            ],
        )

        packet = repo.get_by_job(job_id)
        assert packet is not None
        assert "sections" in packet, (
            "响应里没有 sections 键——这个接口就退化成「组装过一个包、多少 "
            "token」，回答不了「哪些设定被注入了」。"
        )
        assert len(packet["sections"]) == 2

    def test_each_section_carries_source_type_and_id(self, seeded) -> None:
        """`source_type` 与 `source_id` 是溯源的全部依据。

        少了 `source_type` 就分不清这段是人物设定还是上一章摘要；少了
        `source_id` 就说不出「是哪一章、哪个资产」——而
        `rolling_summary` / `chapter:1` 这一组恰恰是判断记忆链通不通的关键。
        """
        repo, db, project_id, chapter_id, job_id = seeded
        _insert_packet(
            db, job_id=job_id, chapter_id=chapter_id,
            sections=[("rolling_summary", "chapter:1", "第 1 章的摘要")],
        )

        section = repo.get_by_job(job_id)["sections"][0]
        assert section["source_type"] == "rolling_summary"
        assert section["source_id"] == "chapter:1"
        assert section["content"]
        assert section["token_count"] >= 0
        assert "section_idx" in section

    def test_sections_are_ordered_by_index(self, seeded) -> None:
        """顺序即注入顺序。乱序会让「预算裁掉了哪几段」看不出来。"""
        repo, db, project_id, chapter_id, job_id = seeded
        _insert_packet(
            db, job_id=job_id, chapter_id=chapter_id,
            sections=[
                ("redline", "r1", "第 0 段"),
                ("character_canon", "a1", "第 1 段"),
                ("rolling_summary", "chapter:1", "第 2 段"),
            ],
        )
        indexes = [s["section_idx"] for s in repo.get_by_job(job_id)["sections"]]
        assert indexes == sorted(indexes) == [0, 1, 2]

    def test_latest_packet_wins_and_brings_its_own_sections(self, seeded) -> None:
        """同一个 job 组装过多次时，取最新那一个的分档，不能混。

        续跑与修订会让一个 job 反复组装。把两次的分档混在一起会让用户看到
        「注入了两份人物设定」，进而以为组装逻辑重复注入。
        """
        repo, db, project_id, chapter_id, job_id = seeded
        _insert_packet(
            db, job_id=job_id, chapter_id=chapter_id,
            sections=[("character_canon", "a1", "第一次组装")],
        )
        _insert_packet(
            db, job_id=job_id, chapter_id=chapter_id,
            sections=[
                ("character_canon", "a1", "第二次组装"),
                ("rolling_summary", "chapter:1", "第二次才有的上一章摘要"),
            ],
        )

        sections = repo.get_by_job(job_id)["sections"]
        assert len(sections) == 2, f"分档来自不止一个包：{len(sections)} 段"
        assert all("第一次组装" not in s["content"] for s in sections)


class TestNegativeControls:
    """反向对照。正向命中必须配一个本该为空的组，否则断言站不住。"""

    def test_no_rolling_summary_before_any_chapter_is_committed(self, seeded) -> None:
        """没有已提交章节时，`rolling_summary` 这一档不存在。

        这是 `test_get_by_job_includes_sections` 的对照组。缺了它，一个
        「无条件返回一段假 rolling_summary」的实现也能让上面全绿——而那种
        实现会让记忆链断了也显示为通。

        对应第 1 章的真实情形：它生成时前面没有任何已提交章节，所以包里
        只有设定档，没有「前面章节讲了什么」。
        """
        repo, db, project_id, chapter_id, job_id = seeded
        _insert_packet(
            db, job_id=job_id, chapter_id=chapter_id,
            sections=[
                ("character_canon", "a1", "### 沈砚"),
                ("world_rule", "w1", "### 听风术"),
            ],
        )

        sections = repo.get_by_job(job_id)["sections"]
        assert sections, "对照组本身要有内容，否则证明不了「只是缺 rolling_summary」"
        kinds = {s["source_type"] for s in sections}
        assert "rolling_summary" not in kinds, (
            f"没有已提交章节却出现了 rolling_summary：{kinds}。"
            "这一档若无条件出现，它就不能用来判断记忆链通不通。"
        )

    def test_packet_without_sections_returns_an_empty_list(self, seeded) -> None:
        """一段分档都没有时给空列表，不是缺键、也不是 None。

        缺键会让调用方 `packet["sections"]` 抛 KeyError；None 会让
        `len()` 抛 TypeError。两者都会把「这个包是空的」这个正常状态
        变成一次崩溃。
        """
        repo, db, project_id, chapter_id, job_id = seeded
        _insert_packet(
            db, job_id=job_id, chapter_id=chapter_id,
            sections=[],
        )
        assert repo.get_by_job(job_id)["sections"] == []

    def test_unknown_job_still_returns_none(self, repo_and_db) -> None:
        """查不到包时仍然返回 None，不是带空 sections 的空壳。

        「没有组装过包」与「组装了但没有分档」是两件不同的事，调用方要能分开。
        """
        repo, _ = repo_and_db
        assert repo.get_by_job(new_id()) is None

    def test_sections_do_not_leak_across_jobs(self, seeded) -> None:
        """另一个 job 的分档不能出现在本 job 的响应里。

        `list_sections` 按 packet_id 取，所以这条本该成立；写下来是因为
        一旦有人把它改成按 job_id 或 chapter_id 取，跨 job 泄漏不会报错，
        只会让审计看到别的任务注入了什么。
        """
        repo, db, project_id, chapter_id, job_id = seeded
        other_job = new_id()
        db.execute(
            """
            INSERT INTO jobs (job_id, project_id, chapter_id, job_type, status,
                              thread_id, created_at, updated_at)
            VALUES (?, ?, ?, 'chapter_generate', 'completed', ?, ?, ?)
            """,
            (other_job, project_id, chapter_id, new_id(), utcnow_iso(), utcnow_iso()),
        )
        _insert_packet(
            db, job_id=job_id, chapter_id=chapter_id,
            sections=[("character_canon", "a1", "本任务的设定")],
        )
        _insert_packet(
            db, job_id=other_job, chapter_id=chapter_id,
            sections=[("character_canon", "a2", "别的任务的设定")],
        )

        sections = repo.get_by_job(job_id)["sections"]
        assert [s["content"] for s in sections] == ["本任务的设定"]


class TestQueryCount:
    """一个包只该查两次库：包一次、分档一次。"""

    def test_reading_one_packet_does_not_scale_with_section_count(
        self, seeded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """分档从 1 段涨到 30 段，查询次数不变。

        钉的是「别在循环里查库」。用「两个规模跑出同样次数」而不是断言
        「次数 == 2」：后者会因为实现细节（比如多一次 PRAGMA）而脆断，
        而 N+1 的特征是**随数量增长**，那才是要防的。
        """
        repo, db, project_id, chapter_id, job_id = seeded

        counts: list[int] = []
        for section_count in (1, 30):
            other_job = new_id()
            db.execute(
                """
                INSERT INTO jobs (job_id, project_id, chapter_id, job_type, status,
                                  thread_id, created_at, updated_at)
                VALUES (?, ?, ?, 'chapter_generate', 'completed', ?, ?, ?)
                """,
                (other_job, project_id, chapter_id, new_id(),
                 utcnow_iso(), utcnow_iso()),
            )
            _insert_packet(
                db, job_id=other_job, chapter_id=chapter_id,
                sections=[
                    ("character_canon", f"a{i}", f"第 {i} 段")
                    for i in range(section_count)
                ],
            )

            calls = {"n": 0}
            original_all = type(db).query_all
            original_one = type(db).query_one

            def counting_all(self, sql, params=(), _o=original_all):  # noqa: ANN001
                calls["n"] += 1
                return _o(self, sql, params)

            def counting_one(self, sql, params=(), _o=original_one):  # noqa: ANN001
                calls["n"] += 1
                return _o(self, sql, params)

            monkeypatch.setattr(type(db), "query_all", counting_all)
            monkeypatch.setattr(type(db), "query_one", counting_one)
            try:
                packet = repo.get_by_job(other_job)
            finally:
                monkeypatch.setattr(type(db), "query_all", original_all)
                monkeypatch.setattr(type(db), "query_one", original_one)

            assert len(packet["sections"]) == section_count
            counts.append(calls["n"])

        assert counts[0] == counts[1], (
            f"分档从 1 段到 30 段，查询次数从 {counts[0]} 变成 {counts[1]}——"
            "说明在按分档循环查库（N+1）。"
        )


class TestJsonColumnsAreParsed:
    def test_truncated_sources_and_manifest_are_lists_not_strings(self, seeded) -> None:
        """库里是 JSON 文本，接口要给列表。

        原先原样返回字符串 "[]"：`.length` 是 2，界面会谎称「2 条来源被裁掉」、
        `.filter` 直接报错；而 `/api/context-packets/{id}` 给的是解析好的列表，
        同一个包两种形状。
        """
        repo, db, _, chapter_id, job_id = seeded
        packet_id = _insert_packet(db, job_id=job_id, chapter_id=chapter_id, sections=[])
        db.execute(
            "UPDATE context_packets SET truncated_sources = ? WHERE packet_id = ?",
            ('[{"source_type": "semantic_search", "label": "旧章", "reason": "budget"}]', packet_id),
        )

        packet = repo.get_by_job(job_id)

        assert packet["truncated_sources"] == [
            {"source_type": "semantic_search", "label": "旧章", "reason": "budget"}
        ]
        assert packet["source_manifest"] == []
