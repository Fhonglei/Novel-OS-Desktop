"""就绪清单复查存量绑定，以及项目级索引重建入口。

## 这个文件盯的是两个「不报错的坏」

1. `bind_capability_slot()` 会拦住不合规的绑定，但比校验更早写进库的绑定
   从不被复查 —— readiness 报 `ready: true`，检索永远命不中。
2. `status()` 一直会报 `rebuild_required`，但在此之前没有任何 HTTP 路由能真的
   重建（`rebuild_project_index()` 生产代码零调用者）。界面说「需要重建」，
   用户点不到东西。

两条都不会抛异常、日志里也看不出来，所以只能用测试钉住。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.connection import Database
from database.model_config_store import ModelConfigStore
from database.postcommit_store import PostcommitStore
from database.state_manager import StateManager
from main import create_app, generate_launch_token
from models.resolver import ModelResolver
from schemas.model_config import CapabilitySlot, ProviderType
from services.postcommit_service import InMemoryVectorIndex, PostcommitService
from tests.conftest_db import make_test_db
from tests.test_phase9_postcommit import committed  # noqa: F401  (fixture)
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def token() -> str:
    return generate_launch_token()


@pytest.fixture
def client(token: str, temp_data_dir: Path):
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


def _bind_embedding_bypassing_validation(
    db: Database, *, supports_embedding: bool
) -> str:
    """直接写 `capability_bindings`，绕过 `bind_capability_slot()` 的校验。

    这不是在测试里作弊，而是**复现真实的历史状态**：那条坏绑定是 2026-08-19
    写进去的，而校验 2026-08-26 才加。只有绕过写入口才能造出「校验存在之前
    就已经在库里」的数据，否则这条复查逻辑根本无从测起。
    """
    store = ModelConfigStore(db)
    provider = store.create_provider(
        display_name="测试网关",
        provider_type=ProviderType.OPENAI_COMPATIBLE,
        base_url="https://gateway.example.com",
        api_key_ref="ref-x",
    )
    config = store.create_model_config(
        provider_id=provider.provider_id,
        model_name="some-chat-model",
        wire_model_id="some-chat-model",
        context_window=8192,
        supports_embedding=supports_embedding,
    )
    db.execute(
        """
        INSERT INTO capability_bindings (capability_slot, model_config_id, updated_at)
        VALUES (?, ?, datetime('now'))
        ON CONFLICT(capability_slot) DO UPDATE SET model_config_id = excluded.model_config_id
        """,
        (CapabilitySlot.EMBEDDING.value, config.model_config_id),
    )
    return config.model_config_id


class TestBindingIssues:
    """复查已经在库里的绑定。"""

    def test_embedding_slot_bound_to_non_embedding_model_is_reported(
        self, tmp_path: Path
    ) -> None:
        """这就是真实踩到的那条：绑定早于校验，于是永久躲过就绪检查。"""
        db = make_test_db(tmp_path)
        try:
            _bind_embedding_bypassing_validation(db, supports_embedding=False)

            report = ModelResolver(db).get_readiness()

            assert len(report.binding_issues) == 1
            issue = report.binding_issues[0]
            assert "embedding" in issue
            # 报 wire ID 而不是显示名：用户要去改的那条配置是按 wire ID 认的。
            assert "some-chat-model" in issue
            assert "支持 embedding" in issue
        finally:
            db.close()

    def test_valid_embedding_binding_reports_nothing(self, tmp_path: Path) -> None:
        db = make_test_db(tmp_path)
        try:
            _bind_embedding_bypassing_validation(db, supports_embedding=True)

            assert ModelResolver(db).get_readiness().binding_issues == []
        finally:
            db.close()

    def test_binding_to_disabled_config_is_reported(self, tmp_path: Path) -> None:
        """绑到停用的配置会让解析失败，而 readiness 原先看不见这件事。"""
        db = make_test_db(tmp_path)
        try:
            config_id = _bind_embedding_bypassing_validation(
                db, supports_embedding=True
            )
            ModelConfigStore(db).update_model_config(config_id, enabled=False)

            issues = ModelResolver(db).get_readiness().binding_issues

            assert len(issues) == 1
            assert "已停用" in issues[0]
        finally:
            db.close()

    def test_binding_to_disabled_provider_is_reported(self, tmp_path: Path) -> None:
        db = make_test_db(tmp_path)
        try:
            _bind_embedding_bypassing_validation(db, supports_embedding=True)
            db.execute("UPDATE model_providers SET enabled = 0")

            issues = ModelResolver(db).get_readiness().binding_issues

            assert len(issues) == 1
            assert "Provider" in issues[0]
        finally:
            db.close()

    def test_binding_issues_are_separate_from_provider_issues(
        self, tmp_path: Path
    ) -> None:
        """两者要去的页面不同，混成一个列表用户不知道该点哪里。"""
        db = make_test_db(tmp_path)
        try:
            _bind_embedding_bypassing_validation(db, supports_embedding=False)

            report = ModelResolver(db).get_readiness()

            assert report.binding_issues
            assert not any(
                "支持 embedding" in issue for issue in report.provider_issues
            )
        finally:
            db.close()


class TestRebuildEndpoint:
    """项目级重建入口。"""

    def test_requires_launch_token(self, token: str, temp_data_dir: Path) -> None:
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=token, paths=paths)
        with TestClient(app) as bare:
            assert bare.post("/api/memory/projects/p1/rebuild").status_code == 401

    def test_unbound_embedding_is_refused_with_actionable_message(
        self, client: TestClient
    ) -> None:
        """未绑定就不开工：给一句能照着做的话，而不是底层报错。

        规格 3.2：不静默降级。这里既不能假装成功，也不能抛一个
        LazyVectorIndex 的内部错误。
        """
        response = client.post("/api/memory/projects/does-not-matter/rebuild")

        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["error"] == "embedding_not_bound"
        assert "记忆系统" in detail["message"]


class TestOutboxBacklogIsDrained:
    """章节提交要顺带清掉本项目积压的向量队列。

    设定与 Lorebook 会入队，但**它们没有别的消费者**：
    `rebuild_project_index()` 生产代码零调用者，也没有后台 drain 线程。
    原先 `_handle_vector_outbox` 按 `source_id == chapter_id` 过滤，
    于是设定排进队之后一直躺在 pending —— 写入侧看着通了，检索侧命不中。
    """

    def test_asset_backlog_is_indexed_on_next_commit(self, committed) -> None:  # noqa: F811
        db, project_id, chapter_id = committed
        # 写一条 canon 设定：它会入队，但在本轮改动之前没人消费。
        asset_id = StateManager(db).create_asset(
            project_id=project_id,
            asset_type="character",
            name="沈玄舟",
            payload={"描述": "剑术教习"},
            status="canon",
            confirmed_by="user",
            reason="用户录入",
        )
        index = InMemoryVectorIndex()
        service = PostcommitService(db, vector_index=index)
        task = next(
            item for item in PostcommitStore(db).list_tasks(chapter_id=chapter_id)
            if item["task_type"] == "vector_outbox"
        )

        service.run_task(task["task_id"])

        assert (project_id, "bible_asset", asset_id) in index.records
        assert (project_id, "chapter", chapter_id) in index.records

    def test_stale_backlog_failure_does_not_fail_the_commit(self, committed) -> None:  # noqa: F811
        """一条陈旧设定索引失败，不该把今天这次章节提交拖成失败。

        本章那条失败照旧抛出（那是本次提交的直接产物），顺带清的只记进
        outbox。失败原因已由 `consume_vector_op` 落库，status 停在 failed
        可重试，不是静默丢数据。
        """
        db, project_id, chapter_id = committed
        asset_id = StateManager(db).create_asset(
            project_id=project_id,
            asset_type="character",
            name="会失败的设定",
            payload={},
            status="canon",
            confirmed_by="user",
            reason="用户录入",
        )
        # 把资产从事实源里抹掉：消费时取不到文本，必然抛错。
        # 这模拟的是「队列里排着的来源已经不在了」这类陈旧项。
        db.execute("DELETE FROM bible_assets WHERE asset_id = ?", (asset_id,))

        service = PostcommitService(db, vector_index=InMemoryVectorIndex())
        task = next(
            item for item in PostcommitStore(db).list_tasks(chapter_id=chapter_id)
            if item["task_type"] == "vector_outbox"
        )

        result = service.run_task(task["task_id"])

        assert result.status == "completed"
        stale = next(
            op for op in PostcommitStore(db).list_vector_ops(project_id=project_id)
            if op["source_id"] == asset_id
        )
        assert stale["status"] == "failed"
        assert stale["last_error"]
