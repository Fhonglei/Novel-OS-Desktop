"""项目调查的真实引用，以及常用写操作的独立回读证据。"""

import hashlib
import json

import pytest

from database.state_manager import StateManager
from schemas.workspace_operations import WorkspaceOperation
from services.workspace_operation_catalog import WorkspaceOperationCatalog
from services.workspace_operation_records import RECORDS
from services.workspace_operation_scope import validate_scope
from services.workspace_operation_verification import verify_operation
from tests.test_chat_router import client, db, project_id, token  # noqa: F401


def book(client, project_id):
    volume = client.post(f"/api/projects/{project_id}/volumes", json={"title": "第一卷"}).json()
    chapter = client.post(f"/api/volumes/{volume['volume_id']}/chapters", json={"title": "第一章"}).json()
    return volume, chapter


def test_cross_chapter_search_returns_exact_canon_and_draft_citations(client, db, project_id):
    volume, chapter = book(client, project_id)
    committed = "林舟从未离开北港。" * 20
    draft = "林舟去年独自去过南港。" * 20
    db.execute("UPDATE chapters SET content=?,draft_content=?,status='committed' WHERE chapter_id=?", (committed, draft, chapter["chapter_id"]))
    path = f"/api/projects/{project_id}/evidence"
    for source, text, phrase in (("canon", committed, "从未离开"), ("draft", draft, "独自去过")):
        result = client.get(path, params={"kind": "chapter", "volume_id": volume["volume_id"], "source": source, "search_content": True, "query": phrase})
        assert result.status_code == 200, result.text
        row = result.json()["objects"][0]
        citation = row["citation"]
        assert row["source_layer"] == source
        assert row["excerpt"] == text[citation["start"]:citation["end"]]
        assert citation["content_hash"] == hashlib.sha256(text.encode()).hexdigest()
        read = client.get(path, params={"kind": "chapter", "object_id": row["chapter_id"], "source": source,
            "expected_hash": citation["content_hash"], "offset": citation["start"], "limit": citation["end"] - citation["start"]})
        assert read.json()["text"] == row["excerpt"]
    assert db.query_scalar("SELECT content FROM chapters WHERE chapter_id=?", (chapter["chapter_id"],)) == committed
    assert not client.get(path, params={"kind": "chapter", "source": "canon", "query": "独自去过", "search_content": True}).json()["objects"]


def test_evidence_scope_version_and_literal_query_are_checked(client, db, project_id):
    _, chapter = book(client, project_id)
    db.execute("UPDATE chapters SET draft_content='进度 50% 与标记 a_b' WHERE chapter_id=?", (chapter["chapter_id"],))
    path = f"/api/projects/{project_id}/evidence"
    index = client.get(path, params={"kind": "chapter", "query": "%", "search_content": True}).json()
    assert len(index["objects"]) == 1
    content_hash = index["objects"][0]["citation"]["content_hash"]
    db.execute("UPDATE chapters SET draft_content='后来修改的正文' WHERE chapter_id=?", (chapter["chapter_id"],))
    assert client.get(path, params={"kind": "chapter", "object_id": chapter["chapter_id"], "expected_hash": content_hash}).status_code == 409
    assert client.get(path, params={"kind": "chapter", "object_id": chapter["chapter_id"], "offset": 5000}).status_code == 400
    other = client.post("/api/projects", json={"title": "其他作品"}).json()["project_id"]
    other_volume, _ = book(client, other)
    assert client.get(path, params={"kind": "chapter", "volume_id": other_volume["volume_id"]}).status_code == 404


def test_record_policies_point_to_real_schema(client, db):
    for table, key in RECORDS.values():
        columns = {row["name"] for row in db.query_all(f"PRAGMA table_info({table})")}
        assert key in columns, (table, key)


def test_write_verifier_rejects_existing_object_with_wrong_fields(client, db, project_id):
    _, chapter = book(client, project_id)
    operation = WorkspaceOperationCatalog(client.app.openapi()).resolve("chapters.update_chapter")
    proof = verify_operation(db, operation, {"status_code": 200, "data": chapter}, project_id=project_id,
        path={"chapter_id": chapter["chapter_id"]}, body={"title": "未写入的标题"})
    assert proof["outcome"] == "verification_failed"
    assert not proof["business_complete"]
    assert proof["error"]["side_effects"] == "applied"


def test_recycle_restore_and_delete_are_verified_against_real_lifecycle(client, db, project_id):
    _, chapter = book(client, project_id)
    chapter_id = chapter["chapter_id"]
    catalog = WorkspaceOperationCatalog(client.app.openapi())
    for name, suffix in (("chapters.recycle_chapter", "/recycle"), ("chapters.restore_chapter", "/restore")):
        response = client.post(f"/api/chapters/{chapter_id}" + suffix, json={})
        assert response.status_code < 300, response.text
        proof = verify_operation(db, catalog.resolve(name), {"status_code": response.status_code, "data": response.json() if response.content else None},
            project_id=project_id, path={"chapter_id": chapter_id})
        assert proof["business_complete"], proof
    response = client.delete(f"/api/chapters/{chapter_id}")
    assert response.status_code < 300, response.text
    proof = verify_operation(db, catalog.resolve("chapters.delete_chapter"), {"status_code": response.status_code, "data": None},
        project_id=project_id, path={"chapter_id": chapter_id})
    assert proof["business_complete"], proof


def test_model_create_and_binding_readback_detect_actual_differences(client, db, project_id):
    provider = client.post("/api/providers", json={"display_name": "隔离服务", "provider_type": "openai_compatible", "base_url": "http://127.0.0.1:19999"}).json()
    body = {"provider_id": provider["provider_id"], "wire_model_id": "fake-verifier", "display_name": "核验模型", "context_window": 64000, "supports_structured": True}
    response = client.post("/api/models", json=body)
    assert response.status_code < 300, response.text
    catalog = WorkspaceOperationCatalog(client.app.openapi())
    result = {"status_code": response.status_code, "data": response.json()}
    assert verify_operation(db, catalog.resolve("models.create_model"), result, project_id=project_id, body=body)["business_complete"]
    changed = {**body, "wire_model_id": "fake-other-model"}
    assert not verify_operation(db, catalog.resolve("models.create_model"), result, project_id=project_id, body=changed)["business_complete"]
    model_id = response.json()["model_config_id"]
    bound = client.put("/api/capability-bindings/planning_reasoning", json={"model_config_id": model_id})
    assert bound.status_code < 300, bound.text
    proof = verify_operation(db, catalog.resolve("capability_bindings.bind_capability"), {"status_code": bound.status_code, "data": bound.json()},
        project_id=project_id, path={"slot": "planning_reasoning"}, body={"model_config_id": model_id})
    assert proof["business_complete"], proof


def test_foreign_library_and_import_session_are_rejected_but_shared_builtin_names_work(client, db, project_id):
    other = client.post("/api/projects", json={"title": "另一部隔离作品"}).json()["project_id"]
    for project in (project_id, other):
        client.get(f"/api/knowledge/{project}/libraries")
    validate_scope(db, {"library_id": "novel"}, project_id=project_id)
    library = client.post(f"/api/knowledge/{other}/libraries", json={"name": "别处的资料"}).json()
    with pytest.raises(ValueError, match="资料库不属于"):
        validate_scope(db, {"nested": {"library_id": library["library_id"]}}, project_id=project_id)
    session = client.post("/api/chat/sessions", json={"project_id": other, "mode": "chat"}).json()["session_id"]
    with pytest.raises(ValueError, match="批次不属于"):
        validate_scope(db, {"session_id": session}, project_id=project_id)
