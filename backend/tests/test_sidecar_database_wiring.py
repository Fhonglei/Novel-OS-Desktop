"""sidecar 启动时的数据库接线测试。

验证 Phase 1 把数据库挂进应用生命周期这件事真的生效：
启动即建库并迁移到最新，退出时合并 WAL 并关闭连接。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def token() -> str:
    return generate_launch_token()


class TestDatabaseLifecycle:
    def test_startup_creates_and_migrates_database(
        self, token: str, temp_data_dir: Path
    ) -> None:
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=token, paths=paths)

        assert not paths.db_path.exists(), "建 app 时还不该建库，应在 lifespan 里建"

        with TestClient(app) as client:
            body = client.get("/health", headers={TOKEN_HEADER: token}).json()
            db_info = body["database"]

            assert db_info["ready"] is True
            assert db_info["schema_version"] >= 3
            # 规格第 25 章：启用 WAL 模式。
            assert db_info["journal_mode"] == "wal"
            # 外键必须实际开启，否则级联删除会静默失效。
            assert db_info["foreign_keys"] is True

        assert paths.db_path.exists()

    def test_database_lands_in_data_dir_not_c_drive(
        self, token: str, temp_data_dir: Path
    ) -> None:
        """规格 25.2 规则 6：运行数据不得写入 %APPDATA% 等位置。"""
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=token, paths=paths)

        with TestClient(app) as client:
            reported = client.get("/health", headers={TOKEN_HEADER: token}).json()["database"]["path"]

        assert Path(reported) == paths.db_path
        assert Path(reported).parent == temp_data_dir.resolve()

    def test_wal_merged_on_shutdown(self, token: str, temp_data_dir: Path) -> None:
        """退出前合并 WAL，保证备份拿到的是完整文件（规格 19.4）。"""
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=token, paths=paths)

        with TestClient(app) as client:
            client.get("/health", headers={TOKEN_HEADER: token})

        # TRUNCATE 模式的 checkpoint 会把 -wal 清空或删除。
        wal = Path(str(paths.db_path) + "-wal")
        assert not wal.exists() or wal.stat().st_size == 0

    def test_restart_reuses_existing_database(
        self, token: str, temp_data_dir: Path
    ) -> None:
        """第二次启动不重跑迁移，也不丢数据。"""
        paths = RuntimePaths.resolve(str(temp_data_dir))

        first = create_app(launch_token=token, paths=paths)
        with TestClient(first) as client:
            client.get("/health", headers={TOKEN_HEADER: token})
            db = first.state.db
            db.execute(
                """
                INSERT INTO projects (project_id, title, created_at, updated_at)
                VALUES ('p-restart', '重启前建的项目', '2026-01-01', '2026-01-01')
                """
            )

        second = create_app(launch_token=token, paths=paths)
        with TestClient(second) as client:
            client.get("/health", headers={TOKEN_HEADER: token})
            title = second.state.db.query_scalar(
                "SELECT title FROM projects WHERE project_id = 'p-restart'"
            )

        assert title == "重启前建的项目"

    def test_health_still_requires_token(self, token: str, temp_data_dir: Path) -> None:
        """加了数据库信息后，令牌校验不能被绕过。

        /health 现在会暴露数据库路径与 schema 版本，更需要保护。
        """
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=token, paths=paths)

        with TestClient(app) as client:
            assert client.get("/health").status_code == 401
            assert client.get("/health", headers={TOKEN_HEADER: "forged"}).status_code == 403

    def test_thirty_agents_seeded_on_first_start(
        self, token: str, temp_data_dir: Path
    ) -> None:
        """Agent 注册表由迁移预置：规格第 27 章的 30 个 + 迁移 019 的第 31 个。

        数字写死是故意的：这条测试验的是「首次启动就把种子插进去了」，
        换成 COUNT 对 COUNT 会在种子一个都没插的情况下也通过。
        """
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=token, paths=paths)

        with TestClient(app) as client:
            client.get("/health", headers={TOKEN_HEADER: token})
            db = app.state.db
            assert db.query_scalar("SELECT COUNT(*) FROM agents") == 31
            # 系统不得指定默认模型：9 个槽位全部未绑定（规格第 3 章）。
            assert db.query_scalar(
                "SELECT COUNT(*) FROM capability_bindings WHERE model_config_id IS NULL"
            ) == 9
