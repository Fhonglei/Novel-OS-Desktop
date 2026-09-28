"""设定页全作品搜索、手工候选确认与导入批次定位的真实接口检查。"""
from fastapi.testclient import TestClient

from tests.test_bible_api import client, create_character, project_id, token  # noqa: F401


def test_search_matches_name_summary_tags_without_crossing_projects(client: TestClient, project_id: str):
    named = create_character(client, project_id, name="旧城守卫", tags=[])
    summarized = create_character(client, project_id, name="旅人", summary="来自旧城", tags=[])
    tagged = create_character(client, project_id, name="书记", tags=["旧城"])
    foreign_id = client.post("/api/projects", json={"title": "别的作品"}).json()["project_id"]
    create_character(client, foreign_id, name="旧城外乡人")
    rejected = create_character(client, project_id, name="旧城废案")
    assert client.post(f"/api/proposals/{rejected['asset_id']}/reject", json={"reason": "不采用"}).status_code == 200
    response = client.get(f"/api/projects/{project_id}/bible-search", params={"query": "旧城"})
    assert response.status_code == 200, response.text
    assert {item["asset_id"] for item in response.json()} == {
        named["asset_id"], summarized["asset_id"], tagged["asset_id"]
    }
    assert all(item["status"] == "candidate" for item in response.json())


def test_manual_candidate_confirmation_does_not_require_a_chapter(client: TestClient, project_id: str):
    proposal = create_character(client, project_id, name="手工设定")
    response = client.post(f"/api/proposals/{proposal['asset_id']}/accept", json={
        "target_status": "canon", "reason": "作者核对原设定后确认",
    })
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "canon"
    assert response.json()["affects_generation"] is True
    pending = client.get(f"/api/projects/{project_id}/proposals").json()
    assert all(item["asset_id"] != proposal["asset_id"] for item in pending)
    history = client.get(f"/api/bible/character/{proposal['asset_id']}/history").json()
    assert any(item["new_status"] == "canon" and item["changed_by"] == "user" and item["chapter_id"] is None for item in history)
