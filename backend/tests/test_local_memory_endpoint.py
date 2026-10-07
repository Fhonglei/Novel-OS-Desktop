"""本机小模型与 Key 模型共用整理槽位，失败不得转发到云端。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from agents.summarizer import SummarizerAgent
from main import create_app, generate_launch_token
from models.resolver import ModelResolver
from providers.base import LOCAL_PLACEHOLDER_KEY
from providers.registry import MissingApiKeyError, build_provider
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def client(temp_data_dir: Path):
    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(temp_data_dir)))
    with TestClient(app) as client:
        client.headers.update({TOKEN_HEADER: token})
        yield client


def add_model(client: TestClient, base_url: str, *, api_key: str | None = None) -> str:
    provider = client.post('/api/providers', json={
        'display_name': '整理测试服务', 'provider_type': 'openai_compatible',
        'base_url': base_url, 'api_key': api_key,
    })
    assert provider.status_code == 201, provider.text
    model = client.post('/api/models', json={
        'provider_id': provider.json()['provider_id'],
        'wire_model_id': 'fake-memory-model', 'display_name': '仅供展示的名称',
        'context_window': 8192, 'supports_structured': True,
        'supports_streaming': False,
    })
    assert model.status_code == 201, model.text
    return model.json()['model_config_id']


def bind(client: TestClient, slot: str, model_id: str) -> None:
    result = client.put(f'/api/capability-bindings/{slot}', json={'model_config_id': model_id})
    assert result.status_code == 200, result.text


def summarizer(client: TestClient, transport: httpx.MockTransport) -> SummarizerAgent:
    resolved = ModelResolver(client.app.state.db).resolve('summarizer').resolved_model
    return SummarizerAgent(
        provider=build_provider(resolved, client.app.state.secret_store, transport=transport),
        model_id=f'{resolved.provider_type.value}/{resolved.wire_model_id}',
        model_config_id=resolved.model_config_id,
        max_attempts=1,
    )


def summary_response() -> httpx.Response:
    return httpx.Response(200, json={
        'id': 'fake-summary', 'object': 'chat.completion',
        'model': 'fake-memory-model',
        'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {
            'role': 'assistant',
            'content': json.dumps({'summary': '林舟到达北门。', 'key_points': ['抵达北门']}),
        }}],
        'usage': {'prompt_tokens': 30, 'completion_tokens': 12, 'total_tokens': 42},
    })


@pytest.mark.parametrize('base_url', [
    'http://127.0.0.1:11434', 'http://localhost:1234', 'http://[::1]:1234',
])
def test_本机无_key_可以解析整理槽位并产出结构化摘要(client: TestClient, base_url: str):
    model_id = add_model(client, base_url)
    bind(client, 'extraction_structured', model_id)
    bind(client, 'setting_structuring', model_id)
    resolver = ModelResolver(client.app.state.db)
    for agent_id in ('summarizer', 'memory_extractor', 'setting_structurer'):
        assert resolver.resolve(agent_id).resolved_model.model_config_id == model_id

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request):
        requests.append(request)
        return summary_response()

    result = summarizer(client, httpx.MockTransport(handler)).summarize(
        source_text='林舟到达北门。', scope_note='已提交章节',
    )
    assert result.output is not None, result.error_detail
    assert result.output.summary == '林舟到达北门。'
    assert len(requests) == 1
    assert str(requests[0].url) == f'{base_url}/v1/chat/completions'
    assert requests[0].headers['authorization'] == f'Bearer {LOCAL_PLACEHOLDER_KEY}'
    body = json.loads(requests[0].content)
    assert body['model'] == 'fake-memory-model'
    assert body['response_format']['type'] == 'json_schema'
    assert result.tokens_in == 30


def test_远程整理模型仍要求_key(client: TestClient):
    model_id = add_model(client, 'https://memory.example.invalid')
    bind(client, 'extraction_structured', model_id)
    with pytest.raises(MissingApiKeyError, match='API Key'):
        summarizer(client, httpx.MockTransport(lambda request: summary_response()))


def test_远程_key_整理方式继续可用(client: TestClient):
    model_id = add_model(client, 'https://memory.example.invalid', api_key='fake-memory-key')
    bind(client, 'extraction_structured', model_id)

    def handler(request: httpx.Request):
        assert str(request.url) == 'https://memory.example.invalid/v1/chat/completions'
        assert request.headers['authorization'] == 'Bearer fake-memory-key'
        return summary_response()

    result = summarizer(client, httpx.MockTransport(handler)).summarize(
        source_text='林舟到达北门。', scope_note='已提交章节',
    )
    assert result.output is not None, result.error_detail


def test_本机整理失败不会调用已配置云端模型(client: TestClient):
    local_id = add_model(client, 'http://127.0.0.1:11434')
    cloud_id = add_model(client, 'https://memory.example.invalid', api_key='fake-cloud-key')
    bind(client, 'extraction_structured', local_id)
    bind(client, 'creative_longform', cloud_id)
    urls: list[str] = []

    def handler(request: httpx.Request):
        urls.append(str(request.url))
        raise httpx.ConnectError('本机模型服务未启动', request=request)

    result = summarizer(client, httpx.MockTransport(handler)).summarize(
        source_text='林舟到达北门。', scope_note='已提交章节',
    )
    assert result.output is None
    assert result.error_type == 'provider_network'
    assert result.error_detail
    assert urls == ['http://127.0.0.1:11434/v1/chat/completions']
    assert ModelResolver(client.app.state.db).resolve('summarizer').resolved_model.model_config_id == local_id
