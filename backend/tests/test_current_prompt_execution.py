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
    # 光标续写换了模板，整章的默认用途不跟着变（2026-10-26 起默认是纯文本 v2）。
    assert loader.current_prompt_version('prose_writer') == 'v2'


def _set_output(root, version, output):
    path = root / 'prose_writer' / 'meta.yaml'
    meta = yaml.safe_load(path.read_text(encoding='utf-8'))
    entry = next(item for item in meta['versions'] if item['version'] == version)
    if output is None:
        entry.pop('output', None)
    else:
        entry['output'] = output
    path.write_text(yaml.safe_dump(meta, allow_unicode=True), encoding='utf-8')


def _run_writer(text):
    from agents.prose_writer import ProseWriterAgent
    requests = []

    async def complete(request):
        requests.append(request)
        return CompletionResponse(model_name='w', text=text, usage=TokenUsage(10, 10))
    result = ProseWriterAgent(provider=SimpleNamespace(complete=complete), model_id='fake/w').write_prose(
        context_packet='背景', chapter_blueprint={'scene_list': []}, pacing_plan={}, foreshadow_plan={},
        character_constraints=[], worldbuilding_constraints=[])
    return result, requests


PLAIN = '　　林舟推开门。'


@pytest.mark.parametrize('source,output,wants_schema', [
    ('v2', 'plain_text', False),
    # 声明优先于内容：基于 v1（模板里渲染了 Schema）却声明纯文本，按声明走。
    ('v1', 'plain_text', False),
    ('v2', 'json', True),
    # 没声明的旧版本才看渲染结果：v1 模板含 Schema → JSON，v2 不含 → 纯文本。
    ('v1', None, True),
    ('v2', None, False),
])
def test_writer_mode_follows_declared_output(templates, source, output, wants_schema):
    activate(templates, 'prose_writer', source, 'default')
    _set_output(templates, 'v99', output)
    reply = json.dumps({'content': PLAIN, 'word_count': 0, 'paragraph_count': 0}, ensure_ascii=False)
    result, requests = _run_writer(reply)
    assert result.status.value == 'ok', result.error_detail
    assert (requests[0].response_schema is not None) is wants_schema
    assert result.output.content == PLAIN


def test_writer_rejects_unknown_declared_output_without_request(templates):
    activate(templates, 'prose_writer', 'v2', 'default')
    _set_output(templates, 'v99', 'markdown')
    result, requests = _run_writer(PLAIN)
    assert requests == [] and result.retry_count == 0
    assert '无法识别' in result.error_detail


def test_invalid_active_usage_never_silently_falls_back(templates):
    path = templates / 'conversation_responder/meta.yaml'
    meta = yaml.safe_load(path.read_text(encoding='utf-8'))
    meta['current_version'] = 'v2'
    path.write_text(yaml.safe_dump(meta), encoding='utf-8')
    with pytest.raises(ValueError, match='用途不匹配'):
        loader.current_prompt_version('conversation_responder')
