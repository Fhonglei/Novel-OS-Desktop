"""生效版本要进入真实 Agent 请求，不能只更新元数据。"""
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
import pytest
import yaml
import agents.prompt_loader as loader
from agents.intent_dispatcher import IntentDispatcherAgent
from agents.prose_continuer import ProseContinuerAgent
from agents.tool_conversation import ToolConversationAgent
from providers.base import CompletionResponse, TokenUsage


@pytest.fixture
def templates(tmp_path, monkeypatch):
    root = tmp_path / 'prompts'
    shutil.copytree(Path(__file__).parents[1] / 'prompts', root)
    monkeypatch.setattr(loader, '_PROMPTS_DIR', root)
    monkeypatch.setattr(loader, '_SHARED_DIR', root / 'shared')
    return root


def activate(root, agent, source, usage):
    directory = root / agent
    (directory / 'v99.md').write_text((directory / f'{source}.md').read_text(encoding='utf-8') + '\nQA_PROMPT_ACTUAL', encoding='utf-8')
    meta = yaml.safe_load((directory / 'meta.yaml').read_text(encoding='utf-8'))
    meta['versions'].append({'version': 'v99', 'usage': usage})
    if usage == 'default':
        meta['current_version'] = 'v99'
    else:
        meta['current_versions'] = {usage: 'v99'}
    (directory / 'meta.yaml').write_text(yaml.safe_dump(meta, allow_unicode=True), encoding='utf-8')


def test_structured_agent_uses_selected_template_and_records_it(templates):
    activate(templates, 'intent_dispatcher', 'v1', 'default')
    requests = []
    async def complete(request):
        requests.append(request)
        return CompletionResponse(model_name='test-wire', text=json.dumps({'intent': 'casual_chat', 'confidence': 1}), usage=TokenUsage(30, 5))
    agent = IntentDispatcherAgent(SimpleNamespace(complete=complete), model_id='fake/test-wire')
    result = agent.run('你好')
    assert result.status.value == 'ok', result.error_detail
    assert result.prompt_version == 'v99'
    assert 'QA_PROMPT_ACTUAL' in requests[0].messages[0]['content']
    pinned = IntentDispatcherAgent(SimpleNamespace(complete=complete), model_id='fake/test-wire', prompt_version='v1')
    assert pinned.prompt_version == 'v1'


def test_tool_and_continuation_select_their_own_usage(templates):
    activate(templates, 'conversation_responder', 'v2', 'tool')
    activate(templates, 'prose_writer', 'v1_continue', 'continue')
    agent = ToolConversationAgent(object(), model_id='fake/test-wire')
    from prompt_registry import CONTEXT_VARIABLES
    rendered = agent.render_system_prompt({k: '隔离样本' for k in CONTEXT_VARIABLES})
    assert agent.prompt_version == 'v99'
    assert 'QA_PROMPT_ACTUAL' in rendered
    assert ProseContinuerAgent(provider=object(), model_id='fake/test-wire').prompt_version == 'v99'
    assert loader.current_prompt_version('prose_writer') == 'v1'


def test_invalid_active_usage_never_silently_falls_back(templates):
    path = templates / 'conversation_responder/meta.yaml'
    meta = yaml.safe_load(path.read_text(encoding='utf-8'))
    meta['current_version'] = 'v2'
    path.write_text(yaml.safe_dump(meta), encoding='utf-8')
    with pytest.raises(ValueError, match='用途不匹配'):
        loader.current_prompt_version('conversation_responder')
