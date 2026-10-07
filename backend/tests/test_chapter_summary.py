"""章节摘要接线（规格第 16 章第 1 项、7.4、11.2）。

## 这套用例在防什么

`chapters.summary` 有消费端：`ContextBuilder` 第 9b 档把它渲染成
「### 第 N 章 标题（摘要）」直接喂给后续章节。

接线之前这一项写进去的是**正文前 500 字**，审计里标着
`is_model_generated=False`——可审计行不进 prompt。于是模型读到的每一条
「第 N 章摘要」都是那一章的开头，它永远不知道任何一章是怎么收尾的。
写到几十章之后表现为「设定莫名其妙变了」，而原因在这里。

所以这里钉三件事：

1. 摘要要能覆盖到这一章**结尾**发生的事——那正是「前 500 字」做不到的；
2. 未注入摘要器时失败且不写任何顶替内容（缺失会被 ContextBuilder 记成
   `no_data`，用户看得见；顶替会被当成有内容注入，那个洞就此不可见）；
3. 产出空摘要同样失败，不写占位。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agents.envelope import AgentRunStatus
from database.connection import Database
from schemas.writing import ChapterSummary
from services.postcommit_service import PostcommitExecutionError, PostcommitService
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume
from workflows.adapters import ChapterSummarizerAdapter, WorkflowDomainError

#: 一章的正文。开头与结尾刻意写成不同的事，用来验证「节选只有开头」。
CHAPTER_TEXT = (
    "林烬在北境雪原上醒来，身边只剩半截断剑。\n"
    + "他沿着河谷走了整整一天。" * 60
    + "\n最后他在驿站的火塘边坐下，把玉牌交给了那个陌生剑修。"
)

#: 一段像样的摘要：交代了这一章**结束时**的状态。
GOOD_SUMMARY = (
    "林烬自北境雪原醒来后沿河谷南行，最终抵达驿站，"
    "并把师门玉牌交给了一名来处不明的陌生剑修。"
)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    yield database
    database.close()


class TestChapterSummarizerAdapter:
    def test_passes_full_text_and_asks_for_the_ending(self, db: Database) -> None:
        """整章正文要完整交给 Agent，且 scope_note 要求交代结尾状态。

        这句要求是这一项的关键：不写明「必须交代结束时的状态」，模型很容易
        只概括开场，产出和原来那个节选没有区别。
        """
        captured: dict[str, Any] = {}
        adapter = ChapterSummarizerAdapter(_factory(captured))

        result = adapter({"content": CHAPTER_TEXT, "chapter_number": 7})

        assert captured["source_text"] == CHAPTER_TEXT
        assert "结束时" in captured["scope_note"]
        assert captured["node_name"] == "postcommit_summary"
        assert result["summary"] == GOOD_SUMMARY

    def test_empty_chapter_does_not_call_the_model(self, db: Database) -> None:
        """正文为空时不调模型：调了只会得到一段凭空编的摘要。"""
        def factory(job_id: Any) -> Any:
            raise AssertionError("正文为空时不应该构造 Agent")

        with pytest.raises(WorkflowDomainError, match="正文为空"):
            ChapterSummarizerAdapter(factory)({"content": "   "})

    def test_agent_failure_surfaces_the_reason(self, db: Database) -> None:
        """Agent 失败要带出原因，不能返回空摘要让上层以为成功。"""
        class _Envelope:
            status = AgentRunStatus.MODEL_ERROR
            output = None
            error_detail = "上游返回 429。"

        def factory(job_id: Any) -> Any:
            class _Agent:
                def summarize(self, **kwargs: Any) -> Any:
                    return _Envelope()

            return _Agent()

        with pytest.raises(WorkflowDomainError, match="429"):
            ChapterSummarizerAdapter(factory)({"content": CHAPTER_TEXT})


class TestPostcommitSummary:
    def test_injected_summarizer_writes_a_real_summary(self, db: Database) -> None:
        """接了摘要器就写真摘要，审计标 is_model_generated=True。"""
        chapter_id, task_id = _committed_with_task(db)
        service = PostcommitService(
            db, summarizer=ChapterSummarizerAdapter(_factory({}))
        )

        result = service.run_task(task_id)

        assert result.status == "completed", result.error
        stored = db.query_scalar(
            "SELECT summary FROM chapters WHERE chapter_id = ?", (chapter_id,)
        )
        assert stored == GOOD_SUMMARY
        audit = service.list_audits(task_id=task_id)[0]
        assert audit["summary"]["is_model_generated"] is True
        assert audit["summary"]["computed_by"] == "summarizer_agent"

    def test_real_summary_covers_the_ending_not_just_the_opening(
        self, db: Database
    ) -> None:
        """摘要要能提到结尾的事——原先那个「前 500 字」做不到。

        断言的是「结尾那件事出现在摘要里」，而不是只断言「写了点什么」：
        后者在退回节选时同样成立，等于测不出这一项有没有真的接上。
        """
        chapter_id, task_id = _committed_with_task(db)
        PostcommitService(
            db, summarizer=ChapterSummarizerAdapter(_factory({}))
        ).run_task(task_id)

        stored = db.query_scalar(
            "SELECT summary FROM chapters WHERE chapter_id = ?", (chapter_id,)
        )
        assert "驿站" in stored
        #: 正文前 500 字停在开头，够不到结尾那句「在驿站的火塘边坐下」——
        #: 这条断言就是原实现与现实现的分界。
        assert "驿站" not in " ".join(CHAPTER_TEXT.split())[:500]

    def test_without_summarizer_the_task_fails_and_writes_nothing(
        self, db: Database
    ) -> None:
        """未注入摘要器时失败，且**不写任何顶替内容**。

        缺失比顶替好：`ContextBuilder` 对缺失的摘要会记一条
        `excluded_reason="no_data"` 进 manifest，用户看得见自己的记忆链上有个洞
        （test_context_rolling_summary.py 钉住这条）。写一段节选进去会被当成有
        内容注入，那个洞就此不可见。
        """
        chapter_id, task_id = _committed_with_task(db)

        result = PostcommitService(db).run_task(task_id)

        assert result.status == "failed"
        assert "extraction_structured" in (result.error or "")
        assert db.query_scalar(
            "SELECT summary FROM chapters WHERE chapter_id = ?", (chapter_id,)
        ) is None

    def test_empty_model_summary_fails_instead_of_writing_a_placeholder(
        self, db: Database
    ) -> None:
        """产出空摘要要失败，不写任何顶替内容。"""
        _, task_id = _committed_with_task(db)

        def summarizer(chapter: dict[str, Any]) -> dict[str, Any]:
            return {"summary": "   "}

        result = PostcommitService(db, summarizer=summarizer).run_task(task_id)

        assert result.status == "failed"
        assert "没有给出摘要内容" in (result.error or "")

    def test_non_dict_summary_is_rejected(self, db: Database) -> None:
        _, task_id = _committed_with_task(db)
        result = PostcommitService(
            db, summarizer=lambda chapter: "一段自由文本"  # type: ignore[arg-type,return-value]
        ).run_task(task_id)
        assert result.status == "failed"
        assert "不是对象" in (result.error or "")

    def test_volume_summary_concatenates_chapter_summaries(
        self, db: Database
    ) -> None:
        """卷摘要仍是各章摘要的顺序拼接，接了摘要器之后也一样。

        这一层刻意不做跨章归纳（`context_builder._render_volume_summary` 的
        文案据此写成「非整卷综述」），所以拼接语义不能因为单章变成真摘要而改。
        每段带章号前缀，模型才能把内容定位到具体章节。
        """
        chapter_id, task_id = _committed_with_task(db)
        PostcommitService(
            db, summarizer=ChapterSummarizerAdapter(_factory({}))
        ).run_task(task_id)

        volume_summary = db.query_scalar(
            """SELECT v.summary FROM volumes AS v
               JOIN chapters AS c ON c.volume_id = v.volume_id
               WHERE c.chapter_id = ?""",
            (chapter_id,),
        )
        from database.repositories.summary_evidence import SummaryEvidenceRepository
        assert volume_summary == f"【第 1 章】{SummaryEvidenceRepository(db).get(chapter_id).text}"
        assert GOOD_SUMMARY not in volume_summary


class TestVolumeSummaryBudget:
    """卷摘要超预算时按章边界裁，不从某一章中间切开。

    原先是 `"\\n".join(parts)[-4000:]`。切口落在某一章摘要中间，于是卷摘要第一行
    是个残句——而它进的是 ContextBuilder 第 9a 档，模型读到一段没有开头的叙述，
    却没有任何迹象表明它是残的。这组测试钉住「裁在边界上」与「裁掉多少可见」。
    """

    @staticmethod
    def _compose(pairs: list[tuple[int, str]]) -> str:
        return PostcommitService._compose_volume_summary(pairs)

    def test_within_budget_keeps_every_chapter_in_order(self) -> None:
        result = self._compose([(1, "第一章发生的事"), (2, "第二章发生的事")])
        assert result == "【第 1 章】第一章发生的事\n【第 2 章】第二章发生的事"

    def test_over_budget_drops_whole_chapters_from_the_front(self) -> None:
        # 每段约 1500 字，四段放不下 4000：最早的那些整章丢掉。
        pairs = [(number, "甲" * 1500) for number in range(1, 5)]
        result = self._compose(pairs)

        assert len(result) <= PostcommitService.VOLUME_SUMMARY_BUDGET
        # 保留的是靠后的章节——越近的对续写越要紧。
        assert "【第 4 章】" in result
        assert "【第 3 章】" in result
        assert "【第 1 章】" not in result

    def test_no_chapter_is_cut_in_the_middle(self) -> None:
        """裁掉的是整章，保留的每一章都完整。

        这条是这组的核心：残段读起来和完整摘要一样，只有它自己知道少了开头。
        """
        pairs = [(number, f"第{number}章：" + "乙" * 1200) for number in range(1, 6)]
        result = self._compose(pairs)

        for block in result.split("\n"):
            number = int(block.split("】")[0].removeprefix("【第 ").removesuffix(" 章"))
            assert block == f"【第 {number} 章】第{number}章：" + "乙" * 1200

    def test_single_oversized_summary_is_cut_but_marked(self) -> None:
        """一章都放不下时才硬切，且必须标出来。

        宁可标出来也不能静默：一段不知道自己是残的文本会被当成完整前情使用。
        """
        result = self._compose([(7, "丙" * 9000)])

        assert result.startswith("…（前略）")
        assert len(result) <= PostcommitService.VOLUME_SUMMARY_BUDGET + len("…（前略）")

    def test_empty_input_yields_empty_string(self) -> None:
        # 缺失比顶替好：ContextBuilder 对空摘要有专门的 no_data 处理。
        assert self._compose([]) == ""

    def test_audit_exposes_how_many_chapters_survived(self, db: Database) -> None:
        """审计里同时有「有几章有摘要」与「卷摘要保留了几章」。

        两者不等就是被裁了。只记后者的话，用户看不出卷摘要少了东西。
        """
        chapter_id, task_id = _committed_with_task(db)
        service = PostcommitService(
            db, summarizer=ChapterSummarizerAdapter(_factory({}))
        )
        service.run_task(task_id)

        note = json.loads(
            str(
                db.query_scalar(
                    """SELECT summary_json FROM postcommit_task_audits
                       WHERE task_id = ? ORDER BY started_at DESC LIMIT 1""",
                    (task_id,),
                )
            )
        )
        assert note["volume_chapters_with_summary"] == 1
        assert note["volume_summary_chapter_count"] == 1
        assert chapter_id  # 章节确实存在，避免上面查的是空表


# ============================================================================
# 辅助
# ============================================================================


def _factory(captured: dict[str, Any]) -> Any:
    """摘要 Agent 工厂替身。把调用参数记进 `captured`。

    产出用真的 `ChapterSummary` 而不是裸字典：`summary` 有 min_length=1、
    max_length=2000 的约束，用替身就绕过了契约。
    """
    class _Envelope:
        status = AgentRunStatus.OK
        error_detail = None

        def __init__(self) -> None:
            self.output = ChapterSummary(
                summary=GOOD_SUMMARY,
                key_points=["林烬南行至驿站", "玉牌易主"],
                covered_chars=len(CHAPTER_TEXT),
                evidence=[{"quote": CHAPTER_TEXT.splitlines()[0]}, {"quote": CHAPTER_TEXT.splitlines()[-1]}],
            )

    def factory(job_id: Any) -> Any:
        class _Agent:
            def summarize(self, **kwargs: Any) -> Any:
                captured.update(kwargs)
                return _Envelope()

        return _Agent()

    return factory


def _committed_with_task(db: Database) -> tuple[str, str]:
    """建一个已提交章节并入队它的后处理任务。

    返回 `(chapter_id, summary_task_id)`。每次调用建**新项目**：卷摘要是
    同卷已提交章节摘要的拼接，共用一卷会让两次调用互相看见对方的摘要。
    """
    from database.state_manager import StateManager, utcnow_iso

    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(
        db, project_id, volume_id, number=1,
        title="北境", content=CHAPTER_TEXT, status="committed",
    )
    StateManager(db)._schedule_postcommit_tasks(chapter_id, utcnow_iso())
    task_id = db.query_scalar(
        """
        SELECT task_id FROM postcommit_tasks
        WHERE chapter_id = ? AND task_type = 'summary'
        """,
        (chapter_id,),
    )
    return chapter_id, str(task_id)
