"""前几章的章末钩子类型，从已提交章节的生成检查点里确定性地读出来。

## 补的是什么

蓝图网关 B1.e（钩子类型连续 N 章重复则拒绝）按 `state.recent_hook_types` 判断，
但此前**没有任何地方给这个字段赋值**，它永远是空列表，B1.e 从没生效过。真正拦下
章节的是 B5.b：节奏 Agent **自己报的** `same_type_streak`。可节奏 Agent 看不到前几章
用了什么钩子，那个数只能是猜的——真实模型长跑第 3 章就被一个「连续 3 章」的自评
一票否决。长篇里这会反复发生，重新生成也照样看不到历史。

## 为什么读检查点

没有任何表存钩子类型，蓝图只活在各章生成任务的检查点里（提交闸门也是这样读的，
见 `commit_service.CheckpointGateReader`）。

## 为什么遇到断档就停

从本章往前逐章读，某一章读不到钩子类型（手写后经「审校本章」提交、没有蓝图；或
检查点已清理）就停。跳过它往更早的章接着数，会把「第 5、3 章同类」算成「连续」，
而中间那章可能恰好换了钩子——那是把不知道当成知道。
"""

from __future__ import annotations

import logging
from typing import Any

from database.connection import Database

logger = logging.getLogger("novel_os.services.hook_history")

#: 往前最多看几章。阈值默认 3（看前 2 章即可），CraftReference 可调高。
MAX_LOOKBACK = 10


def recent_hook_types(db: Database, chapter_id: str | None, *, limit: int) -> list[str]:
    """本章之前、已提交章节的 hook_type，从近到远；遇到读不到的章即停。"""
    if not chapter_id or limit <= 0:
        return []
    current = db.query_one(
        "SELECT project_id, chapter_number FROM chapters WHERE chapter_id = ?", (chapter_id,)
    )
    if current is None:
        return []
    previous = db.query_all(
        """
        SELECT chapter_id, chapter_number FROM active_chapters
        WHERE project_id = ? AND status = 'committed' AND chapter_number < ?
        ORDER BY chapter_number DESC LIMIT ?
        """,
        (current["project_id"], current["chapter_number"], min(limit, MAX_LOOKBACK)),
    )
    hooks: list[str] = []
    expected = current["chapter_number"] - 1
    for row in previous:
        # 章号不连续（中间有章没提交或被删）也算断档：它们之间发生了什么不知道。
        if row["chapter_number"] != expected:
            break
        hook = _hook_type_of(db, row["chapter_id"])
        if not hook:
            break
        hooks.append(hook)
        expected -= 1
    return hooks


def _hook_type_of(db: Database, chapter_id: str) -> str | None:
    """这一章最近一次生成任务的蓝图里的 hook_type。"""
    job = db.query_one(
        """
        SELECT job_id, thread_id FROM jobs
        WHERE chapter_id = ? AND job_type = 'chapter_generate' AND thread_id IS NOT NULL
        ORDER BY created_at DESC LIMIT 1
        """,
        (chapter_id,),
    )
    if job is None:
        return None
    try:
        from workflows.checkpointer import NovelOSCheckpointer

        tuple_ = NovelOSCheckpointer(db, job_id=job["job_id"]).get_tuple(
            {"configurable": {"thread_id": job["thread_id"]}}
        )
    except Exception:  # noqa: BLE001 - 读不到历史只是少一条约束，不能让生成失败
        logger.warning("读取第 %s 章的检查点失败，钩子历史在此断开", chapter_id, exc_info=True)
        return None
    if tuple_ is None:
        return None
    values: dict[str, Any] = dict(tuple_.checkpoint.get("channel_values") or {})
    blueprint = values.get("chapter_blueprint") or {}
    hook = str(((blueprint.get("reader_pull") or {}).get("hook_type")) or "").strip()
    return hook or None
