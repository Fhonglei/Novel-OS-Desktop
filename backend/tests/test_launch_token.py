"""启动令牌与本地绑定的测试。

规格依据：第 19.2 节、第 30.3 节「sidecar 只绑定 127.0.0.1 随机端口；
缺少或伪造启动令牌的请求被拒绝」。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token, pick_free_port
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def token() -> str:
    return generate_launch_token()


@pytest.fixture
def client(token: str, temp_data_dir: Path) -> TestClient:
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    return TestClient(app)


class TestLaunchTokenRejection:
    """缺少或伪造令牌必须被拒绝。"""

    def test_missing_token_rejected_401(self, client: TestClient) -> None:
        response = client.get("/health")
        assert response.status_code == 401
        body = response.json()
        assert body["error"] == "missing_launch_token"
        # 面向用户的错误信息必须是中文（规格 23.1）。
        assert "启动令牌" in body["message"]

    def test_forged_token_rejected_403(self, client: TestClient) -> None:
        response = client.get("/health", headers={TOKEN_HEADER: "forged-token-12345"})
        assert response.status_code == 403
        body = response.json()
        assert body["error"] == "invalid_launch_token"
        assert "令牌无效" in body["message"]

    def test_empty_token_rejected(self, client: TestClient) -> None:
        response = client.get("/health", headers={TOKEN_HEADER: ""})
        assert response.status_code == 403

    def test_correct_token_accepted(self, client: TestClient, token: str) -> None:
        response = client.get("/health", headers={TOKEN_HEADER: token})
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    def test_token_prefix_not_accepted(self, client: TestClient, token: str) -> None:
        """令牌前缀不能通过：必须是完整相等比较，不是 startswith。"""
        response = client.get("/health", headers={TOKEN_HEADER: token[:-4]})
        assert response.status_code == 403

    def test_unknown_path_also_requires_token(self, client: TestClient) -> None:
        """未注册的路径也必须先过令牌校验，再谈 404。

        如果先返回 404，就等于向未授权调用者暴露了「哪些路径不存在」。
        """
        response = client.get("/api/does-not-exist")
        assert response.status_code == 401


class TestLaunchTokenGeneration:
    """令牌本身必须够随机。"""

    def test_token_is_high_entropy(self) -> None:
        token = generate_launch_token()
        # secrets.token_urlsafe(32) 产出 43 个字符，约 256 位熵。
        assert len(token) >= 40

    def test_tokens_are_unique(self) -> None:
        tokens = {generate_launch_token() for _ in range(200)}
        assert len(tokens) == 200, "令牌出现重复，随机源有问题"


class TestPortBinding:
    """端口必须随机且只绑回环地址。"""

    def test_pick_free_port_in_valid_range(self) -> None:
        port = pick_free_port()
        # 系统分配的临时端口，不应落在 well-known 区间。
        assert 1024 < port <= 65535

    def test_ports_are_not_fixed(self) -> None:
        """连续申请多次不应总是同一个端口（规格 19.2 要求不使用固定端口）。"""
        ports = {pick_free_port() for _ in range(20)}
        assert len(ports) > 1, "端口看起来是固定的，违反规格 19.2"


class TestHealthPayload:
    """健康检查返回内容。"""

    def test_health_reports_version_and_uptime(self, client: TestClient, token: str) -> None:
        body = client.get("/health", headers={TOKEN_HEADER: token}).json()
        assert body["status"] == "ok"
        assert body["version"]
        assert "started_at" in body
        assert body["uptime_seconds"] >= 0

    def test_health_reports_telemetry_disabled(self, client: TestClient, token: str) -> None:
        """规格 9.8：遥测状态应可被外部确认。"""
        telemetry = client.get("/health", headers={TOKEN_HEADER: token}).json()["telemetry"]
        assert telemetry["crewai_disabled"] == "true"
        assert telemetry["otel_sdk_disabled"] == "true"
        assert telemetry["crewai_tracking_disabled"] == "true"

    def test_health_uses_given_data_dir(
        self, client: TestClient, token: str, temp_data_dir: Path
    ) -> None:
        """测试必须用临时目录，不能碰真实的 D:\\Novel-OS-Desktop-Data。"""
        body = client.get("/health", headers={TOKEN_HEADER: token}).json()
        assert Path(body["data_dir"]) == temp_data_dir.resolve()
