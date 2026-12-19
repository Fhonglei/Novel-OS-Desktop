from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import shutil
import yaml

import pytest
from fastapi.testclient import TestClient

import api.prompts_router as prompts_router
from main import create_app, generate_launch_token
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


def valid_prompt() -> str:
    return "\n".join(["## ROLE", "角色", "## INPUT", "输入", "## RULES", "规则", "## OUTPUT", "输出 {\"ok\": true}", "## EXAMPLES", "示例 {\"value\": 1}"])


@pytest.fixture
def prompt_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    prompts_root = tmp_path / "prompts"
    prompts = prompts_root / "demo_agent"
    prompts.mkdir(parents=True)
    (prompts / "meta.yaml").write_text("agent_id: demo_agent\ncurrent_version: v1\nversions: []\n", encoding="utf-8")
    (prompts / "v1.md").write_text(valid_prompt(), encoding="utf-8")
    (prompts_root / "shared").mkdir()
    monkeypatch.setattr(prompts_router, "_PROMPTS_DIR", prompts_root)
    token = generate_launch_token()
    app = create_app(token, RuntimePaths.resolve(str(tmp_path / "data")))
    with TestClient(app) as client:
        client.headers[TOKEN_HEADER] = token
        yield client


def test_prompt_version_rejects_overwrite(prompt_client: TestClient) -> None:
    response = prompt_client.post("/api/prompts/demo_agent/versions", json={"version": "v1", "content": valid_prompt()})
    assert response.status_code == 409


def test_prompt_version_requires_sections(prompt_client: TestClient) -> None:
    response = prompt_client.post("/api/prompts/demo_agent/versions", json={"version": "v2", "content": "## ROLE\nonly"})
    assert response.status_code == 400
    assert "必需小节" in response.json()["detail"]


def test_prompt_version_rejects_provider_identifier(prompt_client: TestClient) -> None:
    content = valid_prompt().replace("规则", "使用 anthropic provider")
    response = prompt_client.post("/api/prompts/demo_agent/versions", json={"version": "v2", "content": content})
    assert response.status_code == 400


@pytest.mark.parametrize("identifier", ["gemini-2.5-pro", "qwen-max", "glm-4.6", "llama3", "kimi-k2", "doubao-1.5", "ernie-4.5"])
def test_prompt_version_rejects_common_model_identifiers(prompt_client: TestClient, identifier: str) -> None:
    response = prompt_client.post("/api/prompts/demo_agent/versions", json={"version": "v2", "content": valid_prompt().replace("规则", identifier)})
    assert response.status_code == 400


@pytest.mark.parametrize("ordinary_text", ["模型", "provider", "普通文本"])
def test_prompt_version_allows_ordinary_words(prompt_client: TestClient, ordinary_text: str) -> None:
    response = prompt_client.post("/api/prompts/demo_agent/versions", json={"version": "v2", "content": valid_prompt().replace("规则", ordinary_text)})
    assert response.status_code == 201


def test_json_braces_are_allowed(prompt_client: TestClient) -> None:
    response = prompt_client.post("/api/prompts/demo_agent/versions", json={"version": "v2", "content": valid_prompt()})
    assert response.status_code == 201


def test_real_prompt_files_pass_validation() -> None:
    root = Path(__file__).resolve().parent.parent / "prompts"
    files = list(root.glob("**/v*.md"))
    assert files
    for path in files:
        prompts_router._validate_content(path.read_text(encoding="utf-8"))


def test_list_skips_directory_without_meta(prompt_client: TestClient, tmp_path: Path) -> None:
    (tmp_path / "prompts" / "no_meta_agent").mkdir()
    response = prompt_client.get("/api/prompts")
    assert response.status_code == 200
    assert all(item["agent_id"] != "no_meta_agent" for item in response.json())


def test_prompt_agent_path_traversal_is_rejected(prompt_client: TestClient) -> None:
    response = prompt_client.get("/api/prompts/..%2Fdemo_agent")
    assert response.status_code in {400, 404}


@pytest.mark.parametrize(('agent', 'source', 'usage'), [
    ('conversation_responder', 'v2', 'tool'),
    ('prose_writer', 'v1_continue', 'continue'),
    ('character_keeper', 'v2', 'planning'),
    ('reviewer_reader', 'v2', 'editorial'),
])
def test_versions_inherit_usage_and_activation_preserves_default(prompt_client, agent, source, usage):
    from prompt_versions import current_prompt_version
    root = prompts_router._PROMPTS_DIR
    shutil.copytree(Path(__file__).parents[1] / 'prompts' / agent, root / agent)
    old = prompt_client.get(f'/api/prompts/{agent}/versions/{source}').json()['content']
    response = prompt_client.post(f'/api/prompts/{agent}/versions', json={
        'version': 'v99', 'content': old + '\nQA_PROMPT_USAGE', 'based_on': source,
    })
    assert response.status_code == 201, response.text
    assert current_prompt_version(agent, usage, root=root) == source
    # 默认用途各 Agent 不同（prose_writer 自 2026-10-26 起是 v2），断言的是「不被改动」。
    default = current_prompt_version(agent, root=root)
    result = prompt_client.put(f'/api/prompts/{agent}/current-version', json={'version': 'v99'})
    assert result.status_code == 200
    assert result.json()['current_version'] == default
    assert current_prompt_version(agent, usage, root=root) == 'v99'
    assert current_prompt_version(agent, root=root) == default
    meta = prompt_client.get(f'/api/prompts/{agent}').json()
    assert meta['version_usages']['v99'] == usage
    assert prompt_client.get(f'/api/prompts/{agent}/versions/{source}').json()['content'] == old


@pytest.mark.parametrize(('source', 'output'), [('v1', 'json'), ('v2', 'plain_text')])
def test_new_writer_version_inherits_output_mode(prompt_client, source, output):
    """基于哪份建，就沿用哪份的输出形式；否则新版本会退回按内容猜的路径。"""
    root = prompts_router._PROMPTS_DIR
    shutil.copytree(Path(__file__).parents[1] / 'prompts' / 'prose_writer', root / 'prose_writer')
    old = prompt_client.get(f'/api/prompts/prose_writer/versions/{source}').json()['content']
    response = prompt_client.post('/api/prompts/prose_writer/versions', json={
        'version': 'v98', 'content': old, 'based_on': source})
    assert response.status_code == 201, response.text
    meta = yaml.safe_load((root / 'prose_writer' / 'meta.yaml').read_text(encoding='utf-8'))
    entry = next(item for item in meta['versions'] if item['version'] == 'v98')
    assert entry['output'] == output


def test_metadata_replace_failure_removes_only_new_version(prompt_client, monkeypatch):
    directory = prompts_router._PROMPTS_DIR / 'demo_agent'
    original = (directory / 'meta.yaml').read_bytes()
    def fail(*args):
        raise OSError('模拟磁盘写入失败')
    monkeypatch.setattr(prompts_router.os, 'replace', fail)
    result = prompt_client.post('/api/prompts/demo_agent/versions', json={'version': 'v2', 'content': valid_prompt()})
    assert result.status_code == 500
    assert not (directory / 'v2.md').exists()
    assert (directory / 'meta.yaml').read_bytes() == original
    assert (directory / 'v1.md').read_text(encoding='utf-8') == valid_prompt()
    assert list(directory.glob('.meta-*.tmp')) == []


def test_concurrent_versions_do_not_lose_metadata(prompt_client):
    def create(version):
        return prompt_client.post('/api/prompts/demo_agent/versions', json={'version': version, 'content': valid_prompt()})
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(create, ['v2', 'v3']))
    assert [r.status_code for r in responses] == [201, 201]
    meta = yaml.safe_load((prompts_router._PROMPTS_DIR / 'demo_agent/meta.yaml').read_text(encoding='utf-8'))
    assert {v['version'] for v in meta['versions']} == {'v2', 'v3'}


@pytest.mark.parametrize('extra', ['api_key: value', 'sk-' + 'x' * 20, 'endpoint: https://example.invalid', '{{unknown_variable}}'])
def test_invalid_template_is_not_persisted(prompt_client, extra):
    result = prompt_client.post('/api/prompts/demo_agent/versions', json={'version': 'v2', 'content': valid_prompt() + '\n' + extra})
    assert result.status_code == 400
    assert not (prompts_router._PROMPTS_DIR / 'demo_agent/v2.md').exists()
