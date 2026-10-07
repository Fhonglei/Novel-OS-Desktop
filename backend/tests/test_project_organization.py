"""目录整理必须可撤回，不能改正文、章号或跨作品关联。"""

from tests.test_projects_api import client, token, project_id, volume_id  # noqa: F401
from pathlib import Path


def test_hidden_project_can_be_restored_without_losing_chapters(client, project_id, volume_id):
    chapter = client.post(f"/api/volumes/{volume_id}/chapters", json={"title": "旧稿"}).json()
    assert client.put(f"/api/projects/{project_id}/visibility", json={"is_hidden": True}).status_code == 200
    assert not client.get("/api/projects").json()
    assert client.get("/api/projects?include_hidden=true").json()[0]["is_hidden"] is True
    assert client.get(f"/api/chapters/{chapter['chapter_id']}").status_code == 200
    assert client.put(f"/api/projects/{project_id}/visibility", json={"is_hidden": False}).status_code == 200
    assert client.get("/api/projects").json()[0]["chapter_count"] == 1


def test_visibility_migration_replay_preserves_hidden_state(client, project_id, volume_id):
    """模拟 SQL 成功但版本记录失败后的重放，不能重置作者的隐藏选择。"""
    client.put(f"/api/projects/{project_id}/visibility", json={"is_hidden": True})
    migration = Path(__file__).parents[1] / "database" / "migrations" / "062_project_visibility.sql"
    db = client.app.state.db
    db.execute_script(migration.read_text(encoding="utf-8"))
    db.execute_script(migration.read_text(encoding="utf-8"))
    assert client.get(f"/api/projects/{project_id}").json()["is_hidden"] is True
    assert not client.get("/api/projects").json()
    assert db.query_scalar("SELECT COUNT(*) FROM project_visibility WHERE project_id = ?", (project_id,)) == 1
    assert client.get(f"/api/volumes/{volume_id}").status_code == 200


def test_move_round_trip_preserves_text_number_and_version_lock(client, project_id, volume_id):
    other = client.post(f"/api/projects/{project_id}/volumes", json={"title": "另一卷"}).json()["volume_id"]
    chapter = client.post(f"/api/volumes/{volume_id}/chapters", json={"title": "正文"}).json()
    cid = chapter["chapter_id"]
    saved = client.put(f"/api/chapters/{cid}", json={"draft_content": "正文不能丢。"}).json()
    moved = client.post(f"/api/chapters/{cid}/move", json={"volume_id": other, "expected_volume_id": volume_id})
    assert moved.status_code == 200
    for key in ("draft_content", "content", "chapter_number", "updated_at"):
        assert moved.json()[key] == saved[key]
    assert moved.json()["volume_id"] == other
    assert client.post(f"/api/chapters/{cid}/move", json={"volume_id": volume_id, "expected_volume_id": volume_id}).status_code == 409
    assert client.post(f"/api/chapters/{cid}/move", json={"volume_id": volume_id, "expected_volume_id": other}).status_code == 200


def test_move_rejects_other_project_and_committed_chapter(client, project_id, volume_id):
    other_project = client.post("/api/projects", json={"title": "另一作品"}).json()["project_id"]
    foreign = client.post(f"/api/projects/{other_project}/volumes", json={"title": "外部卷"}).json()["volume_id"]
    target = client.post(f"/api/projects/{project_id}/volumes", json={"title": "目标卷"}).json()["volume_id"]
    cid = client.post(f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}).json()["chapter_id"]
    assert client.post(f"/api/chapters/{cid}/move", json={"volume_id": foreign, "expected_volume_id": volume_id}).status_code == 409
    db = client.app.state.db
    with db.transaction():
        db.execute("UPDATE chapters SET status = 'committed' WHERE chapter_id = ?", (cid,))
    assert client.post(f"/api/chapters/{cid}/move", json={"volume_id": target, "expected_volume_id": volume_id}).status_code == 409
    assert client.get(f"/api/chapters/{cid}").json()["volume_id"] == volume_id
