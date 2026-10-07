"""文风诊断只给有原文依据的建议，不产生写入动作。"""
import asyncio
import hashlib
from types import SimpleNamespace
import pytest
from providers.base import CompletionResponse, TokenUsage
from services.style_diagnosis import diagnose_style


def test_report_binds_exact_draft_and_counts_usage():
    calls = []
    async def complete(request):
        calls.append(request)
        return CompletionResponse(text='{"observations":[{"quote":"他跑了。","problem":"动作单一","suggestion":"结合当前视角增加具体动作"}]}',
                                  model_name="test", usage=TokenUsage(input_tokens=12, output_tokens=23))
    result = asyncio.run(diagnose_style(SimpleNamespace(complete=complete), model_name="test", text="他跑了。"))
    assert result["draft_hash"] == hashlib.sha256("他跑了。".encode()).hexdigest()
    assert result["tokens_in"] == 12 and result["tokens_out"] == 23
    assert len(calls) == 1 and calls[0].tools is None
    assert set(result) == {"draft_hash", "observations", "tokens_in", "tokens_out"}


@pytest.mark.parametrize("response", ['{"observations":[{"quote":"虚构原文","problem":"问题","suggestion":"建议"}]}',
                                       '{"observations":[],"ai_probability":99}', '坏格式'])
def test_invalid_or_ungrounded_diagnosis_is_rejected(response):
    async def complete(request):
        return CompletionResponse(text=response, model_name="test")
    with pytest.raises(ValueError):
        asyncio.run(diagnose_style(SimpleNamespace(complete=complete), model_name="test", text="真实原文"))


def test_api_checks_model_consent_version_and_leaves_manuscript_unchanged(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.style_profile_router import build_style_profile_router
    from models.resolver import ModelResolver
    from schemas.model_config import ProviderType, OperationReadiness
    from tests.conftest_db import make_test_db, make_project, make_volume, make_chapter
    db = make_test_db(tmp_path)
    project = make_project(db)
    chapter = make_chapter(db, project, make_volume(db, project), content="他跑了。")
    app = FastAPI()
    app.state.db = db
    app.state.secret_store = None
    app.include_router(build_style_profile_router())
    client = TestClient(app)
    url = f"/api/chapters/{chapter}/style-diagnosis"
    body = {"project_id": project, "expected_text": "他跑了。"}
    assert not client.get('/api/style-diagnosis/readiness').json()['ready']
    assert client.post(url, json=body).status_code == 422
    monkeypatch.setattr(ModelResolver, 'operation_readiness', lambda *a, **k: OperationReadiness(
        ready=True, consumers=[], issues=[], requires_cloud_consent=True))
    calls = []
    async def complete(request):
        calls.append(request)
        return CompletionResponse(text='{"observations":[]}', model_name='test', usage=TokenUsage(input_tokens=12))
    model = SimpleNamespace(wire_model_id='test', max_output_tokens=3000, is_local=False, provider_type=ProviderType.OPENAI_COMPATIBLE,
                            model_config_id=None, price_input_per_1m=None, price_output_per_1m=None)
    monkeypatch.setattr(ModelResolver, 'resolve', lambda *a, **k: SimpleNamespace(resolved_model=model))
    monkeypatch.setattr('providers.registry.build_provider', lambda *a: SimpleNamespace(complete=complete))
    try:
        assert client.post(url, json=body).status_code == 409
        assert calls == []
        assert client.post(url, json={**body, 'expected_text': '旧稿', 'cloud_consented': True}).status_code == 409
        assert calls == []
        result = client.post(url, json={**body, 'cloud_consented': True})
        assert result.status_code == 200, result.text
        assert result.json()['stale'] is False
        assert len(calls) == 1
        assert db.query_scalar('SELECT content FROM chapters WHERE chapter_id = ?', (chapter,)) == '他跑了。'
        assert db.query_scalar('SELECT COUNT(*) FROM findings') == 0
        assert db.query_scalar('SELECT COUNT(*) FROM agent_runs WHERE node_name = ?', ('manual_style_diagnosis',)) == 1
        from providers.base import ProviderError, ProviderErrorType
        async def fail(request):
            raise ProviderError(ProviderErrorType.NETWORK, '不可回显的上游消息')
        monkeypatch.setattr('providers.registry.build_provider', lambda *a: SimpleNamespace(complete=fail))
        failed = client.post(url, json={**body, 'cloud_consented': True})
        assert failed.status_code == 502
        assert '不可回显' not in failed.text
        audit = db.query_one("SELECT * FROM agent_runs WHERE node_name = ? AND status = 'model_error'", ('manual_style_diagnosis',))
        assert audit is not None and audit['error_type'] == 'network'
        assert audit['input_tokens'] == 0 and audit['output_tokens'] == 0
        assert '不可回显' not in audit['error_detail']
        assert '不代表未产生费用' in audit['error_detail']
    finally:
        db.close()
