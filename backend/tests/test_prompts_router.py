from pathlib import Path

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
