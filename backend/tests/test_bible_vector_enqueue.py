"""设定库（Story Bible 资产 + Lorebook）的向量索引入队。

## 为什么需要这一组测试

`PostcommitService._vector_source_text()` 早就认识三种来源类型
（`chapter` / `bible_asset` / `lorebook`），消费侧写好了也测过了。但生产侧
原先只有两个入口：`commit_chapter()` 排 `chapter`，`rebuild_project_index()`
排 `chapter` + `bible_asset`。结果是：

- **Lorebook 从来没有任何一处排过队** —— 消费者存在，生产者不存在。
- **资产只有手动整库重建才进索引**，新增或改一条设定不触发任何排队。

两者都不会报错。用户把 embedding 模型绑上、界面显示「已绑定」，然后发现
「刚写的设定 AI 不知道」，而唯一的补救是去按一个没人会想到按的「重建索引」。
这正是 `services/embedding_provider.py` 文件头点名禁止的静默失败。

所以这一组测的是**生产侧真的排了队**，按来源类型与操作分别断言。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from database.connection import Database
from database.postcommit_store import PostcommitStore
from database.state_manager import CanonWriteError, StateManager, utcnow_iso
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_project,
    make_test_db,
    make_volume,
)


def _ops(db: Database, *, source_type: str | None = None) -> list[dict[str, Any]]:
    """读出未消费的队列项，按写入顺序。"""
    sql = "SELECT source_type, source_id, operation, status FROM vector_outbox"
    params: tuple[Any, ...] = ()
    if source_type is not None:
        sql += " WHERE source_type = ?"
        params = (source_type,)
    sql += " ORDER BY created_at, rowid"
    return [dict(row) for row in db.query_all(sql, params)]


def _sm(tmp_path: Path) -> tuple[Database, StateManager, str]:
    db = make_test_db(tmp_path)
    return db, StateManager(db), make_project(db)


class TestLorebookEnqueue:
    """Lorebook 三条写入路径都要排队。"""

    def test_create_enqueues_upsert(self, tmp_path: Path) -> None:
        db, sm, project_id = _sm(tmp_path)
        try:
            entry_id = sm.create_lorebook_entry(
                project_id=project_id, title="青岚宗", content="东境第一宗门。"
            )

            assert _ops(db, source_type="lorebook") == [
                {"source_type": "lorebook", "source_id": entry_id,
                 "operation": "upsert", "status": "pending"},
            ]
        finally:
            db.close()

    def test_disabled_on_create_is_not_indexed(self, tmp_path: Path) -> None:
        """停用的条目不注入上下文，检索到它等于绕过用户的停用动作。"""
        db, sm, project_id = _sm(tmp_path)
        try:
            sm.create_lorebook_entry(
                project_id=project_id, title="废弃设定", content="先不用。", enabled=False
            )

            assert _ops(db, source_type="lorebook") == []
        finally:
            db.close()

    def test_update_enqueues_upsert(self, tmp_path: Path) -> None:
        db, sm, project_id = _sm(tmp_path)
        try:
            entry_id = sm.create_lorebook_entry(
                project_id=project_id, title="青岚宗", content="东境第一宗门。"
            )
            sm.update_lorebook_entry(entry_id, content="东境第一宗门，掌门姓陆。")

            ops = _ops(db, source_type="lorebook")
            # 队列对同一来源的未消费意图只保留最后一次，所以这里仍是一条。
            assert len(ops) == 1
            assert ops[0]["operation"] == "upsert"
        finally:
            db.close()

    def test_disabling_enqueues_delete(self, tmp_path: Path) -> None:
        """停用一条**已索引**的条目必须排 delete，不能只是不再更新。"""
        db, sm, project_id = _sm(tmp_path)
        try:
            entry_id = sm.create_lorebook_entry(
                project_id=project_id, title="青岚宗", content="东境第一宗门。"
            )
            db.execute(
                "UPDATE vector_outbox SET status = 'done' WHERE source_id = ?", (entry_id,)
            )

            sm.update_lorebook_entry(entry_id, enabled=False)

            pending = [op for op in _ops(db, source_type="lorebook")
                       if op["status"] == "pending"]
            assert pending == [
                {"source_type": "lorebook", "source_id": entry_id,
                 "operation": "delete", "status": "pending"},
            ]
        finally:
            db.close()

    def test_delete_enqueues_delete(self, tmp_path: Path) -> None:
        db, sm, project_id = _sm(tmp_path)
        try:
            entry_id = sm.create_lorebook_entry(
                project_id=project_id, title="青岚宗", content="东境第一宗门。"
            )
            db.execute(
                "UPDATE vector_outbox SET status = 'done' WHERE source_id = ?", (entry_id,)
            )

            sm.delete_lorebook_entry(entry_id)

            pending = [op for op in _ops(db, source_type="lorebook")
                       if op["status"] == "pending"]
            assert pending == [
                {"source_type": "lorebook", "source_id": entry_id,
                 "operation": "delete", "status": "pending"},
            ]
        finally:
            db.close()


class TestAssetEnqueue:
    """资产按分层决定索不索引：只有 canon 进。"""

    def test_promote_to_canon_enqueues_upsert(self, tmp_path: Path) -> None:
        db, sm, project_id = _sm(tmp_path)
        try:
            asset_id = make_asset(db, project_id, status="candidate")

            sm.promote_asset_to_canon(
                asset_id, confirmed_by="user", reason="用户确认"
            )

            assert _ops(db, source_type="bible_asset") == [
                {"source_type": "bible_asset", "source_id": asset_id,
                 "operation": "upsert", "status": "pending"},
            ]
        finally:
            db.close()

    def test_non_canon_status_enqueues_delete(self, tmp_path: Path) -> None:
        """candidate/plan 不该进索引：未确认的内容不能以「查到的设定」身份
        影响正文（最高原则 13）。排 delete 而不是跳过 —— 资产可能刚从 canon
        改过来，跳过会把陈旧项留在索引里。"""
        db, sm, project_id = _sm(tmp_path)
        try:
            asset_id = make_asset(db, project_id, status="candidate")

            sm.change_asset_status(
                asset_id, "plan", confirmed_by="user", reason="先放计划层"
            )

            assert _ops(db, source_type="bible_asset") == [
                {"source_type": "bible_asset", "source_id": asset_id,
                 "operation": "delete", "status": "pending"},
            ]
        finally:
            db.close()

    def test_content_update_enqueues_upsert(self, tmp_path: Path) -> None:
        """改内容不动分层，但索引里那份文本已经过时。"""
        db, sm, project_id = _sm(tmp_path)
        try:
            asset_id = make_asset(db, project_id, status="canon")
            db.execute("DELETE FROM vector_outbox")

            sm.update_asset(
                asset_id, summary="改了简介",
                confirmed_by="user", reason="更正",
            )

            assert _ops(db, source_type="bible_asset") == [
                {"source_type": "bible_asset", "source_id": asset_id,
                 "operation": "upsert", "status": "pending"},
            ]
        finally:
            db.close()

    def test_soft_delete_enqueues_delete(self, tmp_path: Path) -> None:
        """软删除对索引是硬删除：资产从正常查询里消失了，检索还能命中
        就是把用户删掉的设定继续喂给 AI。"""
        db, sm, project_id = _sm(tmp_path)
        try:
            asset_id = make_asset(db, project_id, status="canon")
            db.execute("DELETE FROM vector_outbox")

            sm.delete_asset(asset_id, confirmed_by="user", reason="写错了")

            assert _ops(db, source_type="bible_asset") == [
                {"source_type": "bible_asset", "source_id": asset_id,
                 "operation": "delete", "status": "pending"},
            ]
        finally:
            db.close()

    def test_restore_respects_original_status(self, tmp_path: Path) -> None:
        """恢复的是生命周期，分层没动 —— 恢复一条 candidate 不该让它进索引。"""
        db, sm, project_id = _sm(tmp_path)
        try:
            asset_id = make_asset(db, project_id, status="candidate")
            sm.delete_asset(asset_id, confirmed_by="user", reason="删了")
            db.execute("DELETE FROM vector_outbox")

            sm.restore_asset(asset_id, confirmed_by="user")

            assert _ops(db, source_type="bible_asset") == [
                {"source_type": "bible_asset", "source_id": asset_id,
                 "operation": "delete", "status": "pending"},
            ]
        finally:
            db.close()

    def test_create_as_canon_enqueues_upsert(self, tmp_path: Path) -> None:
        """直接建成 canon 也要进索引。

        这条盯的是一个真实漏过的口子：接入队时只改了「改分层 / 改内容 /
        删 / 恢复」四条路径，漏了**新建**。用户手工录入表单或导入旧文时
        `create_asset(status='canon')` 一次到位，不经过 `change_asset_status`，
        于是那条设定从写下起就不在索引里 —— 而它在数据库里是好的，
        UI 上看得见，只有 AI 检索不到，最难查的那类。
        """
        db, sm, project_id = _sm(tmp_path)
        try:
            asset_id = sm.create_asset(
                project_id=project_id,
                asset_type="character",
                name="林越",
                payload={"desc": "剑术教习"},
                status="canon",
                confirmed_by="user",
                reason="用户手工录入",
            )

            assert _ops(db, source_type="bible_asset") == [
                {"source_type": "bible_asset", "source_id": asset_id,
                 "operation": "upsert", "status": "pending"},
            ]
        finally:
            db.close()

    def test_create_as_candidate_enqueues_nothing(self, tmp_path: Path) -> None:
        """新建 candidate 一条都不排。

        与 `change_asset_status` 刻意不同：那里非 canon 要排 delete，因为资产
        可能已经在索引里；新建的 asset_id 从未进过索引，给每条 Agent 提案都排
        一次 delete 只会让 outbox 堆满对不存在 id 的删除。
        """
        db, sm, project_id = _sm(tmp_path)
        try:
            sm.create_asset(
                project_id=project_id,
                asset_type="character",
                name="无名",
                payload={"desc": "提案"},
            )

            assert _ops(db, source_type="bible_asset") == []
        finally:
            db.close()


class TestSummaryEnqueue:
    """章节摘要也要排队。

    `summary` 这一档在迁移 002 的 CHECK 里、在 `_vector_source_text()` 里都
    一直存在，但**生产侧从来没有人排过它**，所以那一档是死代码。

    它值得接上的理由不是「补齐四种类型」这种对称性，而是检索粒度：
    `ChromaVectorIndex.upsert()` 一个来源存一条文档、不切块，所以一章三千字
    被压成一个向量，语义被摊平；而整章原文发给 embedding 端点时截不截、
    截在哪由上游决定，本项目这边没有任何截断处理。摘要短、信息密度高，
    两个问题都不吃。
    """

    def _chapter(self, db: Database, project_id: str) -> str:
        volume_id = make_volume(db, project_id)
        return make_chapter(db, project_id, volume_id, content="正文若干。")

    def test_save_summary_enqueues_upsert(self, tmp_path: Path) -> None:
        db, sm, project_id = _sm(tmp_path)
        try:
            chapter_id = self._chapter(db, project_id)

            sm.save_chapter_summary(chapter_id, "林烬在书院里第一次拔剑。")

            assert _ops(db, source_type="summary") == [
                {"source_type": "summary", "source_id": chapter_id,
                 "operation": "upsert", "status": "pending"},
            ]
        finally:
            db.close()

    def test_summary_and_content_are_separate_entries(self, tmp_path: Path) -> None:
        """摘要那条不顶掉正文那条。

        队列的去重键是 `(project_id, source_type, source_id)`，两者 source_type
        不同所以互不相干。这一条锁住的是「写摘要不会把正文从索引里挤掉」——
        真挤掉了的话，检索还能命中摘要，看起来一切正常。
        """
        db, sm, project_id = _sm(tmp_path)
        try:
            chapter_id = self._chapter(db, project_id)
            # 直接排一条正文的，模拟这一章已经提交过。
            PostcommitStore(db).enqueue_vector_op(
                project_id=project_id, source_type="chapter",
                source_id=chapter_id, operation="upsert", now=utcnow_iso(),
            )

            sm.save_chapter_summary(chapter_id, "那一章讲了什么。")

            assert sorted(op["source_type"] for op in _ops(db)) == ["chapter", "summary"]
        finally:
            db.close()

    def test_rewriting_summary_keeps_one_pending_op(self, tmp_path: Path) -> None:
        """改两次摘要只留最后一次。

        去重规则在 `enqueue_vector_op` 里，这里验的是摘要这条路径真的走了
        那个入口、而不是自己拼了一条 INSERT。
        """
        db, sm, project_id = _sm(tmp_path)
        try:
            chapter_id = self._chapter(db, project_id)

            sm.save_chapter_summary(chapter_id, "第一版摘要。")
            sm.save_chapter_summary(chapter_id, "改过的摘要。")

            assert _ops(db, source_type="summary") == [
                {"source_type": "summary", "source_id": chapter_id,
                 "operation": "upsert", "status": "pending"},
            ]
        finally:
            db.close()

    def test_empty_summary_is_rejected_and_enqueues_nothing(self, tmp_path: Path) -> None:
        """空摘要被 State Manager 拒掉，也不该留下队列行。

        `save_chapter_summary` 在事务之前就抛，所以排队根本不会发生。写成测试
        是因为反过来（先排队后校验）会留下一条指向空摘要的 upsert，消费时
        `upsert()` 把它转成 delete —— 一次「写失败」却真的动了索引。
        """
        db, sm, project_id = _sm(tmp_path)
        try:
            chapter_id = self._chapter(db, project_id)

            with pytest.raises(CanonWriteError):
                sm.save_chapter_summary(chapter_id, "   ")

            assert _ops(db, source_type="summary") == []
        finally:
            db.close()

    def test_failed_write_leaves_no_op(self, tmp_path: Path) -> None:
        """章节不存在时不留队列行。

        排队与业务写入在同一事务里，所以 Canon 回滚时 outbox 一并回滚。
        """
        db, sm, _project_id = _sm(tmp_path)
        try:
            with pytest.raises(CanonWriteError):
                sm.save_chapter_summary("不存在的章节", "摘要。")

            assert _ops(db) == []
        finally:
            db.close()
