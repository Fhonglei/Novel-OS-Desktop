"""自定义 Checkpointer 测试。

规格依据：第 9.6 节（硬性要求：自己实现 Checkpointer，读写本项目
workflow_checkpoints 表）、第 22 章 Phase 1 完成标准（「自定义 Checkpointer
通过 LangGraph 接口测试」）、第 24.3 节验收清单第 15 项。

关键：这些测试用**真实的 LangGraph StateGraph**，不 mock。
只有跑通真实图，才能证明 Checkpointer 实现了 LangGraph 期望的语义。
"""

from __future__ import annotations

import operator
from pathlib import Path
from typing import Annotated, Any

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from database.connection import Database
from tests.conftest_db import make_chapter, make_job, make_project, make_test_db, make_volume
from workflows.checkpointer import NovelOSCheckpointer


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def checkpointer(db: Database) -> NovelOSCheckpointer:
    return NovelOSCheckpointer(db)


# ============================================================================
# 测试用的最小状态图
# ============================================================================


class CounterState(BaseModel):
    """最小状态。用 Pydantic 模型，与规格 9.5 要求一致（不用裸 dict）。"""

    value: int = 0
    trace: Annotated[list[str], operator.add] = Field(default_factory=list)


def build_linear_graph(checkpointer: NovelOSCheckpointer):
    """三节点线性图，用于验证检查点的基本读写与恢复。"""

    def step_one(state: CounterState) -> dict[str, Any]:
        return {"value": state.value + 1, "trace": ["one"]}

    def step_two(state: CounterState) -> dict[str, Any]:
        return {"value": state.value + 10, "trace": ["two"]}

    def step_three(state: CounterState) -> dict[str, Any]:
        return {"value": state.value + 100, "trace": ["three"]}

    graph = StateGraph(CounterState)
    graph.add_node("one", step_one)
    graph.add_node("two", step_two)
    graph.add_node("three", step_three)
    graph.add_edge(START, "one")
    graph.add_edge("one", "two")
    graph.add_edge("two", "three")
    graph.add_edge("three", END)
    return graph.compile(checkpointer=checkpointer)


class ReviewState(BaseModel):
    """带人审网关的状态（规格 9.1 第四类网关）。"""

    draft: str = ""
    decision: str = ""
    committed: bool = False


def build_interrupt_graph(checkpointer: NovelOSCheckpointer):
    """含 interrupt 的图，验证人审网关的暂停与恢复（规格 9.5）。"""

    def write_draft(state: ReviewState) -> dict[str, Any]:
        return {"draft": "林烬走出了青岚宗的大门。"}

    def human_review(state: ReviewState) -> dict[str, Any]:
        # interrupt() 暂停执行，等用户决定。
        # vendor 源码位置：langgraph/types.py:851
        decision = interrupt({"draft": state.draft, "question": "是否提交这一章？"})
        return {"decision": decision}

    def commit(state: ReviewState) -> dict[str, Any]:
        return {"committed": state.decision == "approved"}

    graph = StateGraph(ReviewState)
    graph.add_node("write", write_draft)
    graph.add_node("review", human_review)
    graph.add_node("commit", commit)
    graph.add_edge(START, "write")
    graph.add_edge("write", "review")
    graph.add_edge("review", "commit")
    graph.add_edge("commit", END)
    return graph.compile(checkpointer=checkpointer)


# ============================================================================
# 表落地：规格 9.6 与 24.3 第 15 项
# ============================================================================


class TestWritesToProjectTables:
    """验收清单第 15 项：自定义 Checkpointer 读写的是本项目的
    workflow_checkpoints 表。"""

    def test_checkpoints_land_in_project_table(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        app = build_linear_graph(checkpointer)
        app.invoke({"value": 0}, {"configurable": {"thread_id": "t-1"}})

        count = db.query_scalar(
            "SELECT COUNT(*) FROM workflow_checkpoints WHERE thread_id = ?", ("t-1",)
        )
        assert count > 0, "检查点没有写进本项目的 workflow_checkpoints 表"

    def test_does_not_create_langgraph_default_tables(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        """不得使用 langgraph-checkpoint-sqlite 的默认表结构（规格 9.6）。

        它的默认表名是 checkpoints / writes（无 workflow_ 前缀）。
        """
        app = build_linear_graph(checkpointer)
        app.invoke({"value": 0}, {"configurable": {"thread_id": "t-2"}})

        tables = {
            row["name"]
            for row in db.query_all("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "checkpoints" not in tables
        assert "writes" not in tables
        assert "workflow_checkpoints" in tables

    def test_writes_land_in_project_writes_table(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        app = build_linear_graph(checkpointer)
        app.invoke({"value": 0}, {"configurable": {"thread_id": "t-3"}})

        count = db.query_scalar(
            "SELECT COUNT(*) FROM workflow_checkpoint_writes WHERE thread_id = ?", ("t-3",)
        )
        assert count > 0

    def test_job_id_links_checkpoint_to_business_data(self, db: Database) -> None:
        """规格 9.6 的核心理由：检查点必须和章节、任务绑在一起。"""
        project_id = make_project(db)
        volume_id = make_volume(db, project_id)
        chapter_id = make_chapter(db, project_id, volume_id)
        job_id, thread_id = make_job(db, project_id, chapter_id=chapter_id)

        checkpointer = NovelOSCheckpointer(db, job_id=job_id)
        app = build_linear_graph(checkpointer)
        app.invoke({"value": 0}, {"configurable": {"thread_id": thread_id}})

        # 能从检查点一路 JOIN 回章节
        row = db.query_one(
            """
            SELECT c.chapter_id, j.job_type
            FROM workflow_checkpoints AS wc
            JOIN jobs AS j ON j.job_id = wc.job_id
            JOIN chapters AS c ON c.chapter_id = j.chapter_id
            WHERE wc.thread_id = ?
            LIMIT 1
            """,
            (thread_id,),
        )
        assert row is not None
        assert row["chapter_id"] == chapter_id


# ============================================================================
# LangGraph 接口语义
# ============================================================================


class TestGraphExecution:
    def test_graph_runs_to_completion(self, checkpointer: NovelOSCheckpointer) -> None:
        app = build_linear_graph(checkpointer)
        result = app.invoke({"value": 0}, {"configurable": {"thread_id": "run-1"}})
        assert result["value"] == 111
        assert result["trace"] == ["one", "two", "three"]

    def test_get_tuple_returns_latest(self, checkpointer: NovelOSCheckpointer) -> None:
        app = build_linear_graph(checkpointer)
        config = {"configurable": {"thread_id": "run-2"}}
        app.invoke({"value": 0}, config)

        tup = checkpointer.get_tuple(config)
        assert tup is not None
        assert tup.checkpoint["channel_values"]["value"] == 111

    def test_get_tuple_by_specific_id(self, checkpointer: NovelOSCheckpointer) -> None:
        app = build_linear_graph(checkpointer)
        config = {"configurable": {"thread_id": "run-3"}}
        app.invoke({"value": 0}, config)

        all_checkpoints = list(checkpointer.list(config))
        assert len(all_checkpoints) > 1

        target = all_checkpoints[-1]
        fetched = checkpointer.get_tuple(target.config)
        assert fetched is not None
        assert fetched.checkpoint["id"] == target.checkpoint["id"]

    def test_get_tuple_missing_thread_returns_none(
        self, checkpointer: NovelOSCheckpointer
    ) -> None:
        assert checkpointer.get_tuple({"configurable": {"thread_id": "never-ran"}}) is None

    def test_missing_thread_id_raises_clear_error(
        self, checkpointer: NovelOSCheckpointer
    ) -> None:
        with pytest.raises(ValueError, match="thread_id"):
            checkpointer.get_tuple({"configurable": {}})

    def test_list_returns_newest_first(self, checkpointer: NovelOSCheckpointer) -> None:
        app = build_linear_graph(checkpointer)
        config = {"configurable": {"thread_id": "run-4"}}
        app.invoke({"value": 0}, config)

        checkpoints = list(checkpointer.list(config))
        ids = [c.checkpoint["id"] for c in checkpoints]
        assert ids == sorted(ids, reverse=True), "checkpoint_id 是 uuid6，应可直接倒序排"

    def test_list_respects_limit(self, checkpointer: NovelOSCheckpointer) -> None:
        app = build_linear_graph(checkpointer)
        config = {"configurable": {"thread_id": "run-5"}}
        app.invoke({"value": 0}, config)

        assert len(list(checkpointer.list(config, limit=2))) == 2

    def test_parent_config_forms_chain(self, checkpointer: NovelOSCheckpointer) -> None:
        """检查点必须构成父子链，续跑靠它回溯。"""
        app = build_linear_graph(checkpointer)
        config = {"configurable": {"thread_id": "run-6"}}
        app.invoke({"value": 0}, config)

        checkpoints = list(checkpointer.list(config))
        # 最新的有父，最早的没有
        assert checkpoints[0].parent_config is not None
        assert checkpoints[-1].parent_config is None

    def test_threads_are_isolated(self, checkpointer: NovelOSCheckpointer) -> None:
        app = build_linear_graph(checkpointer)
        app.invoke({"value": 0}, {"configurable": {"thread_id": "iso-a"}})
        app.invoke({"value": 1000}, {"configurable": {"thread_id": "iso-b"}})

        a = checkpointer.get_tuple({"configurable": {"thread_id": "iso-a"}})
        b = checkpointer.get_tuple({"configurable": {"thread_id": "iso-b"}})
        assert a is not None and b is not None
        assert a.checkpoint["channel_values"]["value"] == 111
        assert b.checkpoint["channel_values"]["value"] == 1111


class TestStateHistoryAndResume:
    """规格 9.2：续跑必须从最后一个成功节点开始，不得重跑整章。"""

    def test_get_state_history_via_langgraph(self, checkpointer: NovelOSCheckpointer) -> None:
        """LangGraph 的 get_state_history 依赖 Checkpointer 的 list 实现。"""
        app = build_linear_graph(checkpointer)
        config = {"configurable": {"thread_id": "hist-1"}}
        app.invoke({"value": 0}, config)

        history = list(app.get_state_history(config))
        assert len(history) >= 3
        traces = [snapshot.values.get("trace", []) for snapshot in history]
        # 最新快照含全部三步
        assert traces[0] == ["one", "two", "three"]

    def test_resume_from_checkpoint_does_not_rerun_all(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        """从检查点恢复时传 None，不重新输入初始状态。"""
        app = build_linear_graph(checkpointer)
        config = {"configurable": {"thread_id": "resume-1"}}
        app.invoke({"value": 0}, config)

        # 再用同一 thread 恢复：图已跑完，不应重复累加。
        result = app.invoke(None, config)
        assert result["value"] == 111
        assert result["trace"] == ["one", "two", "three"]

    def test_state_survives_new_checkpointer_instance(self, db: Database) -> None:
        """模拟应用重启：新建 Checkpointer 实例仍能读到旧检查点。

        这是崩溃恢复能工作的前提（规格 9.2）。
        """
        first = NovelOSCheckpointer(db)
        app_before = build_linear_graph(first)
        config = {"configurable": {"thread_id": "restart-1"}}
        app_before.invoke({"value": 0}, config)

        # 「重启」：全新实例，只共享同一个数据库文件
        second = NovelOSCheckpointer(db)
        tup = second.get_tuple(config)
        assert tup is not None
        assert tup.checkpoint["channel_values"]["value"] == 111


class TestInterruptAndResume:
    """规格 9.5：interrupt / 中断恢复，用于人审网关暂停等待用户。"""

    def test_interrupt_pauses_execution(self, checkpointer: NovelOSCheckpointer) -> None:
        app = build_interrupt_graph(checkpointer)
        config = {"configurable": {"thread_id": "int-1"}}

        result = app.invoke({}, config)

        # 图在人审网关暂停，尚未提交
        assert "__interrupt__" in result
        assert result.get("committed") is not True

    def test_interrupt_write_uses_negative_index(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        """WRITES_IDX_MAP 的负数索引必须被正确使用。

        若用列表下标，__interrupt__ 会和普通 channel 的第 0 条撞主键，
        中断状态被覆盖，人审网关就无法恢复。
        """
        app = build_interrupt_graph(checkpointer)
        app.invoke({}, {"configurable": {"thread_id": "int-2"}})

        rows = db.query_all(
            """
            SELECT channel, idx FROM workflow_checkpoint_writes
            WHERE thread_id = ? AND channel = '__interrupt__'
            """,
            ("int-2",),
        )
        assert rows, "没有找到 __interrupt__ 写入记录"
        assert all(row["idx"] == -3 for row in rows), "__interrupt__ 的 idx 必须是 -3"

    def test_resume_after_approval_commits(self, checkpointer: NovelOSCheckpointer) -> None:
        """用户确认后从中断点恢复（规格 9.5）。"""
        app = build_interrupt_graph(checkpointer)
        config = {"configurable": {"thread_id": "int-3"}}

        app.invoke({}, config)
        final = app.invoke(Command(resume="approved"), config)

        assert final["decision"] == "approved"
        assert final["committed"] is True

    def test_resume_after_rejection_does_not_commit(
        self, checkpointer: NovelOSCheckpointer
    ) -> None:
        app = build_interrupt_graph(checkpointer)
        config = {"configurable": {"thread_id": "int-4"}}

        app.invoke({}, config)
        final = app.invoke(Command(resume="rejected"), config)

        assert final["decision"] == "rejected"
        assert final["committed"] is False

    def test_interrupt_survives_restart(self, db: Database) -> None:
        """中断状态必须能跨应用重启恢复。

        这是最接近真实崩溃恢复场景的测试：用户在人审网关关掉应用，
        重启后应该能继续那次生成。
        """
        first = NovelOSCheckpointer(db)
        app_before = build_interrupt_graph(first)
        config = {"configurable": {"thread_id": "int-restart"}}
        app_before.invoke({}, config)

        # 「重启」
        second = NovelOSCheckpointer(db)
        app_after = build_interrupt_graph(second)
        final = app_after.invoke(Command(resume="approved"), config)

        assert final["committed"] is True


class TestDeleteThread:
    def test_delete_removes_checkpoints_and_writes(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        app = build_linear_graph(checkpointer)
        app.invoke({"value": 0}, {"configurable": {"thread_id": "del-1"}})
        app.invoke({"value": 0}, {"configurable": {"thread_id": "del-2"}})

        checkpointer.delete_thread("del-1")

        assert db.query_scalar(
            "SELECT COUNT(*) FROM workflow_checkpoints WHERE thread_id = ?", ("del-1",)
        ) == 0
        assert db.query_scalar(
            "SELECT COUNT(*) FROM workflow_checkpoint_writes WHERE thread_id = ?", ("del-1",)
        ) == 0
        # 另一个 thread 不受影响
        assert db.query_scalar(
            "SELECT COUNT(*) FROM workflow_checkpoints WHERE thread_id = ?", ("del-2",)
        ) > 0


class TestAsyncInterface:
    """异步接口：LangGraph 的 ainvoke 走这条路径。"""

    @pytest.mark.asyncio
    async def test_async_graph_execution(self, checkpointer: NovelOSCheckpointer) -> None:
        app = build_linear_graph(checkpointer)
        result = await app.ainvoke({"value": 0}, {"configurable": {"thread_id": "async-1"}})
        assert result["value"] == 111

    @pytest.mark.asyncio
    async def test_aget_tuple(self, checkpointer: NovelOSCheckpointer) -> None:
        app = build_linear_graph(checkpointer)
        config = {"configurable": {"thread_id": "async-2"}}
        await app.ainvoke({"value": 0}, config)

        tup = await checkpointer.aget_tuple(config)
        assert tup is not None
        assert tup.checkpoint["channel_values"]["value"] == 111

    @pytest.mark.asyncio
    async def test_alist(self, checkpointer: NovelOSCheckpointer) -> None:
        app = build_linear_graph(checkpointer)
        config = {"configurable": {"thread_id": "async-3"}}
        await app.ainvoke({"value": 0}, config)

        collected = [item async for item in checkpointer.alist(config)]
        assert len(collected) >= 3

    @pytest.mark.asyncio
    async def test_async_interrupt_resume(self, checkpointer: NovelOSCheckpointer) -> None:
        app = build_interrupt_graph(checkpointer)
        config = {"configurable": {"thread_id": "async-int"}}

        await app.ainvoke({}, config)
        final = await app.ainvoke(Command(resume="approved"), config)
        assert final["committed"] is True

    @pytest.mark.asyncio
    async def test_adelete_thread(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        app = build_linear_graph(checkpointer)
        config = {"configurable": {"thread_id": "async-del"}}
        await app.ainvoke({"value": 0}, config)

        await checkpointer.adelete_thread("async-del")
        assert db.query_scalar(
            "SELECT COUNT(*) FROM workflow_checkpoints WHERE thread_id = ?", ("async-del",)
        ) == 0


class TestSerialization:
    def test_chinese_content_roundtrips(self, checkpointer: NovelOSCheckpointer) -> None:
        """中文正文必须能无损往返。"""

        class TextState(BaseModel):
            content: str = ""

        def write(state: TextState) -> dict[str, Any]:
            return {"content": "林烬睁开眼，左眼的黑焰印记正在发烫。"}

        graph = StateGraph(TextState)
        graph.add_node("write", write)
        graph.add_edge(START, "write")
        graph.add_edge("write", END)
        app = graph.compile(checkpointer=checkpointer)

        config = {"configurable": {"thread_id": "zh-1"}}
        app.invoke({}, config)

        tup = checkpointer.get_tuple(config)
        assert tup is not None
        assert tup.checkpoint["channel_values"]["content"] == "林烬睁开眼，左眼的黑焰印记正在发烫。"

    def test_blob_columns_hold_binary(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        """serde 的 msgpack 分支产出二进制，列类型必须是 BLOB。"""
        app = build_linear_graph(checkpointer)
        app.invoke({"value": 0}, {"configurable": {"thread_id": "blob-1"}})

        row = db.query_one(
            "SELECT checkpoint_type, checkpoint_blob FROM workflow_checkpoints WHERE thread_id = ?",
            ("blob-1",),
        )
        assert row["checkpoint_type"] == "msgpack"
        assert isinstance(row["checkpoint_blob"], bytes)
