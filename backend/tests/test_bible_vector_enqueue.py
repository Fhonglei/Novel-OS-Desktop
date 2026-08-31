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

from database.connection import Database
from database.state_manager import StateManager
from tests.conftest_db import make_asset, make_project, make_test_db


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
