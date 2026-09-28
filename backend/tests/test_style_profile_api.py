"""文风预览必须只读，保存与历史版本必须沿用本人样本约束。"""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

SAMPLE = "沈砚走进庭院，雪光落在青石台阶上。他看见门边的旧铜印，伸手拾起，听见院外有人唤他的名字。"


def _client(tmp_path: Path) -> TestClient:
    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(tmp_path)))
    client = TestClient(app)
    client.headers.update({TOKEN_HEADER: token})
    return client


def test_style_preview_save_and_version_history_without_model_configuration(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project_id = client.post("/api/projects", json={"title": "雪夜"}).json()["project_id"]
        url = f"/api/projects/{project_id}/style-profile"
        payload = {"source_type": "self_written", "sample_text": SAMPLE, "source_note": "第三章本人手稿"}
        preview = client.post(f"{url}/preview", json=payload)
        assert preview.status_code == 200
        assert preview.json()["profile"]["source_note"] == "第三章本人手稿"
        assert client.get(url).json()["profile"] is None
        assert client.get(f"{url}/versions").json() == {"items": [], "current_asset_id": None}

        first = client.post(f"{url}/distill", json=payload)
        assert first.status_code == 201
        second = client.post(f"{url}/distill", json={**payload, "source_note": "第五章本人手稿"})
        assert second.status_code == 201
        assert second.json()["profile"]["version"] == 2
        assert client.get(url).json()["profile"]["version"] == 2
        history = client.get(f"{url}/versions").json()
        assert [item["profile"]["version"] for item in history["items"]] == [2, 1]
        assert history["current_asset_id"] == history["items"][0]["asset_id"]
        assert history["items"][1]["profile"]["source_note"] == "第三章本人手稿"


def test_style_preview_rejects_wrong_source_short_sample_and_missing_project(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project_id = client.post("/api/projects", json={"title": "雪夜"}).json()["project_id"]
        url = f"/api/projects/{project_id}/style-profile/preview"
        payload = {"source_type": "self_written", "sample_text": SAMPLE}
        assert client.post(url, json={**payload, "source_type": "revised_from_ai"}).status_code == 422
        assert client.post(url, json={**payload, "sample_text": "太短"}).status_code == 422
        assert client.post("/api/projects/missing/style-profile/preview", json=payload).status_code == 404
        assert client.get("/api/projects/missing/style-profile/versions").status_code == 404
