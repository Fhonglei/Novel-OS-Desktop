"""WRITES_IDX_MAP 四个负索引的覆盖测试（W23 任务 6）。

现有 tests/test_checkpointer.py 已覆盖 __interrupt__（idx=-3）。
本文件补齐 __error__（idx=-1）、__scheduled__（idx=-2）、__resume__（idx=-4），
并验证「若改用列表下标，__interrupt__ 会和普通 channel 第 0 条撞主键」
这一前提仍然成立。

WRITES_IDX_MAP 定义（langgraph/checkpoint/base/__init__.py:795）：
    __error__      : -1
    __scheduled__  : -2
    __interrupt__  : -3
    __resume__     : -4
"""

from __future__ import annotations

import operator
from pathlib import Path
from typing import Annotated, Any

import pytest
from langgraph.checkpoint.base import WRITES_IDX_MAP
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from database.connection import Database
from tests.conftest_db import make_test_db
from workflows.checkpointer import NovelOSCheckpointer


# ============================================================================
# 辅助：最小图与 fixture
# ============================================================================


class _MinimalState(BaseModel):
    """put_writes 测试用的最简状态——仅需在 DB 里建一条合法检查点。"""

    value: int = 0
    trace: Annotated[list[str], operator.add] = Field(default_factory=list)


def _build_minimal_graph(checkpointer: NovelOSCheckpointer):
    """单节点图，只用于建立合法检查点供 put_writes 调用。"""

    def step(state: _MinimalState) -> dict[str, Any]:
        return {"value": state.value + 1, "trace": ["step"]}

    graph = StateGraph(_MinimalState)
    graph.add_node("step", step)
    graph.add_edge(START, "step")
    graph.add_edge("step", END)
    return graph.compile(checkpointer=checkpointer)


def _establish_checkpoint(
    checkpointer: NovelOSCheckpointer, thread_id: str
) -> dict:
    """跑一次最小图，返回含 checkpoint_id 的 config，供 put_writes 使用。"""
    app = _build_minimal_graph(checkpointer)
    app.invoke({"value": 0}, {"configurable": {"thread_id": thread_id}})
    tup = checkpointer.get_tuple({"configurable": {"thread_id": thread_id}})
    assert tup is not None, f"检查点应存在：thread_id={thread_id}"
    return tup.config


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def checkpointer(db: Database) -> NovelOSCheckpointer:
    return NovelOSCheckpointer(db)


# ============================================================================
# 一、WRITES_IDX_MAP 常量完整性
# ============================================================================


class TestWritesIdxMapContract:
    """先验证常量定义，后续落地测试才有依据。"""

    def test_map_contains_all_four_special_channels(self) -> None:
        """WRITES_IDX_MAP 必须包含四个特殊 channel，缺一不可。"""
        assert "__error__" in WRITES_IDX_MAP, "__error__ 缺失"
        assert "__scheduled__" in WRITES_IDX_MAP, "__scheduled__ 缺失"
        assert "__interrupt__" in WRITES_IDX_MAP, "__interrupt__ 缺失"
        assert "__resume__" in WRITES_IDX_MAP, "__resume__ 缺失"

    def test_map_values_are_negative_and_distinct(self) -> None:
        """四个索引必须全为负数（与普通 0+ 区间不重叠），且互不相同。"""
        values = list(WRITES_IDX_MAP.values())
        assert all(v < 0 for v in values), f"应全为负数，实为 {values}"
        assert len(set(values)) == len(values), f"索引存在重复，实为 {values}"

    def test_exact_values_match_spec(self) -> None:
        """规格 9.5 与 base/__init__.py:795 的对应关系必须精确一致。"""
        assert WRITES_IDX_MAP["__error__"] == -1
        assert WRITES_IDX_MAP["__scheduled__"] == -2
        assert WRITES_IDX_MAP["__interrupt__"] == -3
        assert WRITES_IDX_MAP["__resume__"] == -4


# ============================================================================
# 二、各负索引在数据库里的落地验证
# ============================================================================


class TestNegativeIndexPersistence:
    """直接调 put_writes，查 workflow_checkpoint_writes.idx 列。"""

    def test_error_channel_stored_at_negative_one(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        """__error__（idx=-1）写入 DB 后，idx 列必须是 -1，不得是列表下标。"""
        cfg = _establish_checkpoint(checkpointer, "idx-error-1")

        checkpointer.put_writes(cfg, [("__error__", "节点运行时异常：测试用")], "task-err")

        rows = db.query_all(
            "SELECT channel, idx FROM workflow_checkpoint_writes WHERE channel = '__error__'"
        )
        assert rows, "__error__ 写入后 DB 里应有记录"
        assert all(r["idx"] == -1 for r in rows), (
            f"__error__ 的 idx 应为 -1，实为 {[r['idx'] for r in rows]}"
        )

    def test_scheduled_channel_stored_at_negative_two(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        """__scheduled__（idx=-2）写入 DB 后，idx 列必须是 -2。"""
        cfg = _establish_checkpoint(checkpointer, "idx-sched-1")

        checkpointer.put_writes(
            cfg, [("__scheduled__", {"node": "deferred_step", "after": "now"})], "task-sched"
        )

        rows = db.query_all(
            "SELECT channel, idx FROM workflow_checkpoint_writes WHERE channel = '__scheduled__'"
        )
        assert rows, "__scheduled__ 写入后 DB 里应有记录"
        assert all(r["idx"] == -2 for r in rows), (
            f"__scheduled__ 的 idx 应为 -2，实为 {[r['idx'] for r in rows]}"
        )

    def test_interrupt_channel_stored_at_negative_three(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        """__interrupt__（idx=-3）在本文件内的显式覆盖（test_checkpointer.py 已有，此处补充）。"""
        cfg = _establish_checkpoint(checkpointer, "idx-int-1")

        checkpointer.put_writes(
            cfg, [("__interrupt__", {"question": "需要人工审批吗？"})], "task-int"
        )

        rows = db.query_all(
            "SELECT channel, idx FROM workflow_checkpoint_writes WHERE channel = '__interrupt__'"
        )
        assert rows, "__interrupt__ 写入后 DB 里应有记录"
        assert all(r["idx"] == -3 for r in rows), (
            f"__interrupt__ 的 idx 应为 -3，实为 {[r['idx'] for r in rows]}"
        )

    def test_resume_channel_stored_at_negative_four(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        """__resume__（idx=-4）写入 DB 后，idx 列必须是 -4。"""
        cfg = _establish_checkpoint(checkpointer, "idx-res-1")

        checkpointer.put_writes(cfg, [("__resume__", "approved")], "task-res")

        rows = db.query_all(
            "SELECT channel, idx FROM workflow_checkpoint_writes WHERE channel = '__resume__'"
        )
        assert rows, "__resume__ 写入后 DB 里应有记录"
        assert all(r["idx"] == -4 for r in rows), (
            f"__resume__ 的 idx 应为 -4，实为 {[r['idx'] for r in rows]}"
        )

    def test_mixed_writes_preserve_all_idx_independently(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        """一次 put_writes 混写普通 channel 与特殊 channel，各自 idx 互不干扰。

        普通 channel 按列表位置取 0、1；特殊 channel 走 WRITES_IDX_MAP 取负值。
        """
        cfg = _establish_checkpoint(checkpointer, "idx-mixed-1")
        task_id = "task-mixed"

        checkpointer.put_writes(
            cfg,
            [
                ("output_text", "第一章草稿"),        # list index 0 → idx 0
                ("word_count", 1024),               # list index 1 → idx 1
                ("__error__", "非致命警告"),           # WRITES_IDX_MAP → idx -1
                ("__interrupt__", {"gate": "review"}),  # WRITES_IDX_MAP → idx -3
            ],
            task_id,
        )

        def get_idx(channel: str) -> int:
            row = db.query_one(
                "SELECT idx FROM workflow_checkpoint_writes WHERE channel = ? AND task_id = ?",
                (channel, task_id),
            )
            assert row is not None, f"channel={channel!r} 未找到写入记录"
            return row["idx"]

        assert get_idx("output_text") == 0, "普通 channel 第 0 条：idx 应为 0"
        assert get_idx("word_count") == 1, "普通 channel 第 1 条：idx 应为 1"
        assert get_idx("__error__") == -1, "__error__ 应走 WRITES_IDX_MAP → -1"
        assert get_idx("__interrupt__") == -3, "__interrupt__ 应走 WRITES_IDX_MAP → -3"


# ============================================================================
# 三、碰撞前提验证：证明负索引不是多余设计
# ============================================================================


class TestListIndexWouldCollide:
    """验证「若改用列表下标，__interrupt__ 会和普通 channel 第 0 条撞主键」
    这一前提在当前表结构下仍然成立。

    这是对设计前提的持续监控：若 LangGraph 或表结构发生变化导致
    前提不再成立，应重新评估 WRITES_IDX_MAP 方案的必要性。
    """

    def test_idx_column_participates_in_unique_constraint(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        """证明 idx 列参与唯一约束：同一 (thread_id, ns, checkpoint_id, task_id, idx=0)
        的两次 INSERT OR REPLACE，后者会覆盖前者。

        这是碰撞前提的基础——没有这个约束，碰撞就不存在。
        """
        cfg = _establish_checkpoint(checkpointer, "col-base-1")
        thread_id = cfg["configurable"]["thread_id"]
        checkpoint_ns = cfg["configurable"].get("checkpoint_ns", "")
        checkpoint_id = cfg["configurable"]["checkpoint_id"]
        task_id = "task-unique-check"
        now = "2024-01-01T00:00:00+00:00"

        # 写 ch_first 到 idx=0
        v_type, v_blob = checkpointer.serde.dumps_typed("first")
        db.execute(
            """
            INSERT OR REPLACE INTO workflow_checkpoint_writes
                (thread_id, checkpoint_ns, checkpoint_id, task_id, idx,
                 channel, value_type, value_blob, task_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (thread_id, checkpoint_ns, checkpoint_id, task_id, 0,
             "ch_first", v_type, v_blob, "", now),
        )

        # 再写 ch_second 到同一 idx=0 → INSERT OR REPLACE 覆盖
        v_type2, v_blob2 = checkpointer.serde.dumps_typed("second")
        db.execute(
            """
            INSERT OR REPLACE INTO workflow_checkpoint_writes
                (thread_id, checkpoint_ns, checkpoint_id, task_id, idx,
                 channel, value_type, value_blob, task_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (thread_id, checkpoint_ns, checkpoint_id, task_id, 0,
             "ch_second", v_type2, v_blob2, "", now),
        )

        # idx=0 处只剩 ch_second
        row = db.query_one(
            "SELECT channel FROM workflow_checkpoint_writes WHERE thread_id=? AND task_id=? AND idx=0",
            (thread_id, task_id),
        )
        assert row is not None
        assert row["channel"] == "ch_second", "第二次写入应替换第一次"

        # ch_first 已消失，证明 idx 列参与唯一约束
        lost = db.query_one(
            "SELECT * FROM workflow_checkpoint_writes WHERE thread_id=? AND task_id=? AND channel='ch_first'",
            (thread_id, task_id),
        )
        assert lost is None, "ch_first 应已被覆盖，唯一约束成立"

    def test_interrupt_at_list_index_zero_would_overwrite_normal_channel(
        self, db: Database, checkpointer: NovelOSCheckpointer
    ) -> None:
        """核心碰撞测试：若 __interrupt__ 不走 WRITES_IDX_MAP 而用列表下标 0，
        会静默覆盖同一 task 的第 0 条普通 channel，导致业务数据丢失。

        场景：LangGraph 先调 put_writes 写节点输出（ch_draft, idx=0），
        然后调 put_writes 写中断信号（__interrupt__，若用列表下标也是 idx=0）。
        结果：ch_draft 被 INSERT OR REPLACE 覆盖，中断前的节点输出消失。

        同一测试最后展示正确路径：用负索引（-3）不发生碰撞，两行共存。
        """
        cfg = _establish_checkpoint(checkpointer, "col-int-demo")
        thread_id = cfg["configurable"]["thread_id"]
        checkpoint_ns = cfg["configurable"].get("checkpoint_ns", "")
        checkpoint_id = cfg["configurable"]["checkpoint_id"]
        task_id = "task-collision-demo"
        now = "2024-01-01T00:00:00+00:00"

        # ── 步骤 1：节点输出写到 idx=0（正常 put_writes 行为） ──────────────
        checkpointer.put_writes(cfg, [("chapter_draft", "林烬走出了大门。")], task_id)

        row_before = db.query_one(
            "SELECT channel, idx FROM workflow_checkpoint_writes "
            "WHERE thread_id=? AND task_id=? AND channel='chapter_draft'",
            (thread_id, task_id),
        )
        assert row_before is not None, "chapter_draft 应已写入"
        assert row_before["idx"] == 0, "普通 channel 位于 idx=0"

        # ── 步骤 2：模拟「列表下标」把 __interrupt__ 写到 idx=0 ──────────────
        int_type, int_blob = checkpointer.serde.dumps_typed({"question": "是否提交？"})
        db.execute(
            """
            INSERT OR REPLACE INTO workflow_checkpoint_writes
                (thread_id, checkpoint_ns, checkpoint_id, task_id, idx,
                 channel, value_type, value_blob, task_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (thread_id, checkpoint_ns, checkpoint_id, task_id, 0,
             "__interrupt__", int_type, int_blob, "", now),
        )

        # ── 断言：chapter_draft 已被覆盖（碰撞前提成立）────────────────────
        overwritten = db.query_one(
            "SELECT channel FROM workflow_checkpoint_writes "
            "WHERE thread_id=? AND task_id=? AND idx=0",
            (thread_id, task_id),
        )
        assert overwritten is not None
        assert overwritten["channel"] == "__interrupt__", (
            "列表下标碰撞已发生：chapter_draft 被 __interrupt__ 覆盖，"
            "证明负索引不是多余设计"
        )

        lost = db.query_one(
            "SELECT * FROM workflow_checkpoint_writes "
            "WHERE thread_id=? AND task_id=? AND channel='chapter_draft'",
            (thread_id, task_id),
        )
        assert lost is None, "chapter_draft 应已消失，业务数据丢失场景确认"

        # ── 对比：真正的 put_writes 用负索引，两行共存，互不碰撞 ────────────
        cfg2 = _establish_checkpoint(checkpointer, "col-safe-demo")
        task_id2 = "task-safe-demo"

        checkpointer.put_writes(cfg2, [("chapter_draft", "林烬走出了大门。")], task_id2)
        checkpointer.put_writes(cfg2, [("__interrupt__", {"question": "是否提交？"})], task_id2)

        draft_row = db.query_one(
            "SELECT channel, idx FROM workflow_checkpoint_writes "
            "WHERE task_id=? AND channel='chapter_draft'",
            (task_id2,),
        )
        int_row = db.query_one(
            "SELECT channel, idx FROM workflow_checkpoint_writes "
            "WHERE task_id=? AND channel='__interrupt__'",
            (task_id2,),
        )
        assert draft_row is not None, "安全版本中 chapter_draft 应存在"
        assert int_row is not None, "安全版本中 __interrupt__ 应存在"
        assert draft_row["idx"] == 0, "chapter_draft 仍在 idx=0"
        assert int_row["idx"] == -3, "__interrupt__ 走负索引 -3，与 chapter_draft 互不冲突"
