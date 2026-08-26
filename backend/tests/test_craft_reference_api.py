from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


def _client(tmp_path: Path) -> TestClient:
    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(tmp_path)))
    client = TestClient(app)
    client.headers.update({TOKEN_HEADER: token})
    return client


def test_craft_reference_create_read_update_and_single_routes(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = client.post("/api/projects", json={"title": "测试"}).json()["project_id"]
        first = client.put(f"/api/projects/{project}/craft-reference", json={"craft_reference": {"hook": {"max_same_type_streak": 2}}})
        assert first.status_code == 200
        assert first.json()["craft_reference"]["version"] == 1
        loaded = client.get(f"/api/projects/{project}/craft-reference")
        assert loaded.status_code == 200 and loaded.json()["asset_id"] == first.json()["asset_id"]
        second = client.put(f"/api/projects/{project}/craft-reference", json={"craft_reference": {"genre": "悬疑"}, "reason": "调整基线"})
        assert second.status_code == 200
        assert second.json()["craft_reference"]["version"] == 2
        assert client.app.state.db.query_scalar(
            "SELECT COUNT(*) FROM bible_asset_history WHERE asset_id = ? AND change_type = 'update'",
            (second.json()["asset_id"],),
        ) == 1
        assert client.app.state.db.query_scalar(
            "SELECT old_payload FROM bible_asset_history WHERE asset_id = ? AND change_type = 'update'",
            (second.json()["asset_id"],),
        ) is not None

        def matching_routes(router):
            found = []
            original = getattr(router, "original_router", router)
            for route in getattr(original, "routes", []):
                if getattr(route, "path", None) == "/api/projects/{project_id}/craft-reference":
                    found.append(route)
                found.extend(matching_routes(route))
            return found

        routes = matching_routes(client.app.router)
        assert len(routes) == 2
        assert {next(iter(route.methods - {"HEAD", "OPTIONS"})) for route in routes} == {"GET", "PUT"}


def test_craft_reference_rejects_invalid_payload_and_unknown_project(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        invalid = client.put("/api/projects/missing/craft-reference", json={"craft_reference": {"hook": {"max_same_type_streak": 0}}})
        assert invalid.status_code == 422
        missing = client.put("/api/projects/missing/craft-reference", json={"craft_reference": {}})
        assert missing.status_code == 404
