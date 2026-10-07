"""人审批准后的整章草稿必须落到 `chapters.draft_content`。

## 这条链为什么需要单独一个测试文件

实测跑通一整条整章生成链之后（真起 uvicorn、真发 HTTP、真调上游桩），任务
`status=completed`、9 个节点全 ok，但章节仍然是「planned，草稿 0 字」：那份
正文全程只待在 LangGraph 检查点的 `prose_draft` 字段里。

既有测试全绿，因为它们断言的是节点返回的 **state 更新**——而 state 更新一直
是对的。缺的是「state 之外的世界有没有变」这一层断言。所以这里的每条断言都
查库或查服务，不查 state。

三个后果各自对应下面一个测试：
  1. 手稿区读 `draft_content ?? content`，两个都空 → 纸面全白；
  2. `CommitService` 读 `draft_content or content` → 提交被「本章还没有草稿
     正文，无法提交。」挡住，一章明明写完了却提交不了；
  3. 章节状态留在 `planned` → 仪表盘「等你确认提交」那一档永远是空的。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from langgraph.types import Command

from database.state_manager import StateManager
from schemas.workflow import ChapterWorkflowState
from services.job_execution import CancellationRegistry
from tests.conftest_db import make_chapter, make_job, make_project, make_test_db, make_volume
from workflows.adapters import DraftWriterAdapter
from workflows.checkpointer import NovelOSCheckpointer
from workflows.graph import WorkflowDependencies, build_chapter_workflow_graph

DRAFT = "城门在身后合上，风声一下子断了。"


class _Context:
    def build(self, **kwargs):
        return {"packet_id": "packet", "total_tokens": 1, "truncated_sources": []}


class _Outline:
    def update_outline(self, **kwargs):
        return {"updated": False, "summary": None}


class _Planning:
    def plan_chapter(self, **kwargs):
        return {
            "scene_list": [{"scene": 1}],
            "key_beats": ["冲突"],
            "chapter_goal": "推进剧情",
            "reader_pull": {
                "opening_hook": "门外传来急促脚步声。",
                "central_question": "来者是谁？",
                "question_resolution": "partial",
                "ending_hook": "门锁自己转动起来。",
                "hook_type": "suspense",
                "expectation_curve": "疑问逐步升级。",
            },
        }


class _Pacing:
    def plan_pacing(self, **kwargs):
        return {
            "tension_curve": [0.2, 0.8],
            "hook_assessment": {"strength": "strong", "same_type_streak": 1},
        }


class _Foreshadow:
    def plan_foreshadow(self, **kwargs):
        return {"plant": ["钥匙"], "payoff": []}


class _Keeper:
    def collect(self, **kwargs):
        return [{"kind": "rule", "rule": "不得越过已知事实"}]


class _Writer:
    def write(self, **kwargs):
        return [DRAFT]


class _Reviewer:
    def review(self, **kwargs):
        return []


class _Checker:
    def check(self, **kwargs):
        return []


class _Detector:
    def detect(self, **kwargs):
        return {"rule_hits": []}


class _Revisor:
    def revise(self, **kwargs):
        return {"edits": []}


def _deps(draft_writer) -> WorkflowDependencies:
    return WorkflowDependencies(
        context_builder=_Context(),
        outline_director=_Outline(),
        planning_crew=_Planning(),
        pacing_controller=_Pacing(),
        foreshadow_tracker=_Foreshadow(),
        character_keeper=_Keeper(),
        worldbuilding_keeper=_Keeper(),
        cancellation=CancellationRegistry(),
        prose_writer=_Writer(),
        reviewer_reader=_Reviewer(),
        reviewer_professional=_Reviewer(),
        reviewer_editor=_Reviewer(),
        continuity_checker=_Checker(),
        redline_checker=_Checker(),
        ai_style_detector=_Detector(),
        draft_revisor=_Revisor(),
        draft_writer=draft_writer,
    )


def _run_to_approved(db, chapter_id: str, project_id: str, draft_writer):
    """跑完整章链并在人审网关回「批准」。返回最终 state。"""
    # chapter_id 必须写进 jobs 行：`CommitService._latest_job()` 按
    # (chapter_id, project_id) 找任务，找不到就读不到人审网关状态。
    job_id, thread_id = make_job(db, project_id, chapter_id=chapter_id)
    graph = build_chapter_workflow_graph(
        _deps(draft_writer), checkpointer=NovelOSCheckpointer(db, job_id=job_id)
    )
    config = {"configurable": {"thread_id": thread_id}}
    initial = ChapterWorkflowState(
        job_id=job_id, project_id=project_id, thread_id=thread_id,
        chapter_id=chapter_id, intent_request={"candidate_count": 1},
    ).model_dump()
    graph.invoke(initial, config=config)
    return graph.invoke(Command(resume="approved"), config=config)


@pytest.fixture()
def scratch(tmp_path: Path):
    db = make_test_db(tmp_path, "draft_lands.db")
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id)
    try:
        yield db, project_id, chapter_id
    finally:
        db.close()


def test_approved_draft_is_readable_from_the_chapter_row(scratch) -> None:
    """跑完之后从库里读得到正文——不经检查点。

    手稿区、字数统计、搜索、上下文构建都只看这一行，检查点对它们不存在。
    """
    db, project_id, chapter_id = scratch
    _run_to_approved(db, chapter_id, project_id, DraftWriterAdapter(StateManager(db)))

    row = db.query_one(
        "SELECT content, draft_content, status FROM chapters WHERE chapter_id = ?",
        (chapter_id,),
    )
    assert row["draft_content"] == DRAFT
    # 正文列必须仍是空的：草稿不是事实（最高原则 13），只有显式提交才写 content。
    assert row["content"] == ""


def test_status_moves_to_awaiting_confirm(scratch) -> None:
    """状态推到 `awaiting_confirm`，首页「等你确认提交」才看得见这一章。"""
    db, project_id, chapter_id = scratch
    _run_to_approved(db, chapter_id, project_id, DraftWriterAdapter(StateManager(db)))

    row = db.query_one("SELECT status FROM chapters WHERE chapter_id = ?", (chapter_id,))
    assert row["status"] == "awaiting_confirm"


def test_prepare_commit_no_longer_reports_missing_draft(scratch) -> None:
    """提交前置检查不再以「没有草稿正文」拒绝。

    这条是缺陷的真实症状：生成一切正常，用户点提交却被告知本章没有正文。
    """
    db, project_id, chapter_id = scratch
    _run_to_approved(db, chapter_id, project_id, DraftWriterAdapter(StateManager(db)))

    from services.commit_service import CommitService

    prepared = CommitService(db).prepare_commit(chapter_id)
    assert prepared.message != "本章还没有草稿正文，无法提交。请先生成或手工填写正文。"
    assert prepared.draft_hash == CommitService(db).draft_hash(DRAFT)
    assert prepared.awaiting_explicit_commit is True


def test_without_the_writer_the_draft_is_stranded(scratch) -> None:
    """不接 `draft_writer` 时确认缺陷形态：图跑完了，库里什么都没有。

    这条不是「允许不接线」的背书，是把缺陷钉成可读的事实：一旦有人在装配处
    漏掉这个依赖，症状就是这样——任务绿、章节空，没有任何报错。
    """
    db, project_id, chapter_id = scratch
    result = _run_to_approved(db, chapter_id, project_id, None)

    assert result["awaiting_explicit_commit"] is True
    assert result["prose_draft"] == DRAFT
    row = db.query_one(
        "SELECT draft_content, status FROM chapters WHERE chapter_id = ?", (chapter_id,)
    )
    assert row["draft_content"] is None
    assert row["status"] == "planned"


def test_production_assembly_wires_the_draft_writer() -> None:
    """生产装配必须真的传了 `draft_writer`。

    上面那条测试说明漏接不会报错，所以这里直接扫 `runtime/services.py`：图能跑通不等于
    接线完整，而这条缺陷唯一的表现就是「跑通了但没写」。
    """
    import ast

    source = (Path(__file__).resolve().parents[1] / "runtime/services.py").read_text(encoding="utf-8")
    tree = ast.parse(source, filename="runtime/services.py")
    wired = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.keyword) and node.arg == "draft_writer"
    ]
    assert wired, "runtime/services.py 组装 WorkflowDependencies 时没传 draft_writer"
    assert any("DraftWriterAdapter" in ast.unparse(node.value) for node in wired)
