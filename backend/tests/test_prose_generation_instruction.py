"""复用蓝图生成正文时，本次指令须穿过节点、适配器进入真实请求形状。"""
import json
from types import SimpleNamespace

import pytest

from agents.prose_writer import ProseWriterAgent
from providers.base import CompletionResponse, TokenUsage
from schemas.workflow import ChapterWorkflowState
from services.job_execution import CancellationRegistry
from workflows.adapters import ProseWriterAdapter
from workflows.nodes import make_write_prose


@pytest.mark.parametrize('nested', [False, True])
def test_generation_instruction_reaches_writer_request(nested):
    instruction = '在涨潮前撤离浅滩；载重只能通过吃水标志判断。'
    params = {'instruction': instruction, 'chapter_target_words': 3000, 'chapter_word_tolerance': 0.2}
    intent = {'payload': params, 'instruction': '旧顶层要求'} if nested else params
    requests = []
    content = '林舟离开浅滩。' * 400

    class Provider:
        provider_type = 'fake'

        async def complete(self, request):
            requests.append(request)
            return CompletionResponse(model_name=request.model_name, text=json.dumps({'content': content, 'word_count': 2400, 'paragraph_count': 1}),
                                      usage=TokenUsage(input_tokens=10, output_tokens=10))

    adapter = ProseWriterAdapter(
        lambda job: ProseWriterAgent(provider=Provider(), model_id='fake/writer'),
        SimpleNamespace(get=lambda **kwargs: SimpleNamespace(render=lambda: '已经确认的背景。')),
    )
    state = ChapterWorkflowState(job_id='job-test', thread_id='thread-test', project_id='project-test',
        chapter_id='chapter-test', context_packet_id='packet-test', intent_request=intent,
        chapter_blueprint={'scene_list': [{'summary': '离港'}]})
    result = make_write_prose(adapter, CancellationRegistry())(state)
    assert result['prose_draft'] == content
    assert len(requests) == 1
    prompt = requests[0].messages[0]['content']
    assert instruction in prompt
    assert '旧顶层要求' not in prompt
    assert '3000' in prompt and '2400' in prompt
    # 额度按目标字数换算（utils.prose_budget），不再是写死的 8192。
    from utils.prose_budget import prose_token_budget
    assert requests[0].max_output_tokens == prose_token_budget(3000, 0.2).preferred_tokens
    # 默认模板 v2 只要正文本身：请求不带 Schema。模型仍按旧习惯整段回 JSON 时取 content。
    assert requests[0].response_schema is None


def test_complete_but_length_limited_writer_stops_without_prompt_retry(tmp_path, monkeypatch):
    """实际SSE经过Provider、验收计量器、Agent后，截断只记一次，保留真实用量。"""
    import httpx
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'scripts/e2e'))
    from workspace_assistant_meter import InvocationMeter
    from providers import registry
    from tests.test_openai_complete_stream import stream_bytes
    from tests.test_native_complete_stream import FragmentedStream

    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                              stream=FragmentedStream(stream_bytes(reason='length')))
    meter = InvocationMeter(output=tmp_path,
        budget={'max_calls': 3, 'max_total_tokens': 200000, 'max_output_tokens': 8192, 'max_seconds': 60},
        configurations={'synthetic': {'provider': {'base_url': 'http://127.0.0.1:19999'},
                                      'model': {'wire_model_id': 'synthetic'}}})
    with meter.install():
        provider = registry.LiteLLMProvider(provider_type='openai_compatible', base_url='http://127.0.0.1:19999',
            api_key='synthetic', transport=httpx.MockTransport(handler), complete_via_stream=True,
            structured_output_mode='json_object')
        result = ProseWriterAgent(provider=provider, model_id='fake/synthetic', max_attempts=3).write_prose(
            context_packet='合成背景', chapter_blueprint={'scene_list': []}, pacing_plan={},
            foreshadow_plan={}, character_constraints=[], worldbuilding_constraints=[])
    assert result.output is None
    assert result.retry_count == 0
    assert len(requests) == 1
    assert (result.tokens_in, result.tokens_out) == (32, 19)
    assert meter.totals()['calls'] == 1
    assert meter.totals()['tokens'] == 51
    assert meter.totals()['unknown_token_reservation'] == 0


@pytest.mark.parametrize('counts', [{'word_count': 9999, 'paragraph_count': 88}, {}])
@pytest.mark.parametrize('version', ['v1', 'v2'])
def test_writer_recounts_complete_content_without_loosening_schema(counts, version):
    from providers.fake import FakeProvider, FakeProviderConfig
    provider = FakeProvider(FakeProviderConfig(structured_response={
        'content': '林舟。\n\n离港！', **counts}))
    agent = ProseWriterAgent(provider=provider, model_id='fake/synthetic', max_attempts=1)
    agent.prompt_version = version
    result = agent.write_prose(
        context_packet='合成背景', chapter_blueprint={'scene_list': []}, pacing_plan={},
        foreshadow_plan={}, character_constraints=[], worldbuilding_constraints=[])
    if counts or version == 'v2':
        # v2 不要求模型报数，整段 JSON 只取 content；两种模板都由本地重新统计。
        assert (result.output.word_count, result.output.paragraph_count) == (4, 2)
        assert result.output.content == '林舟。\n\n离港！'
    else:
        # v1 的 JSON 契约不因改造放宽：缺必填字段仍按校验失败处理。
        assert result.output is None
        assert result.error_type == 'validation_error'


#: 低于下限作废；高于上限照常交付（规格 29.3 too_long 是 minor，由字数报告标出），
#: 理由见 `ProseWriterAgent._check_range`。
@pytest.mark.parametrize('length,valid', [(1035, False), (2399, False), (2400, True), (3600, True), (3601, True), (9000, True)])
def test_writer_checks_actual_target_range_before_delivering_draft(length, valid):
    from providers.fake import FakeProvider, FakeProviderConfig
    provider = FakeProvider(FakeProviderConfig(structured_response={
        'content': '舟' * length, 'word_count': 3000, 'paragraph_count': 1}))
    result = ProseWriterAgent(provider=provider, model_id='fake/synthetic', max_attempts=1).write_prose(
        context_packet='合成背景', chapter_blueprint={'scene_list': []}, pacing_plan={},
        foreshadow_plan={}, character_constraints=[], worldbuilding_constraints=[],
        chapter_target_words=3000, chapter_word_tolerance=0.2)
    assert (result.output is not None) is valid
    if not valid:
        assert f'实测{length}个汉字' in result.error_detail


def test_incomplete_json_at_full_output_budget_does_not_repeat_even_with_stop():
    calls = []
    class Provider:
        async def complete(self, request):
            calls.append(request)
            return CompletionResponse(model_name=request.model_name, text='{"', usage=TokenUsage(9940, 8192))
    result = ProseWriterAgent(provider=Provider(), model_id='fake/synthetic', max_attempts=3).write_prose(
        context_packet='合成背景', chapter_blueprint={'scene_list': []}, pacing_plan={},
        foreshadow_plan={}, character_constraints=[], worldbuilding_constraints=[])
    assert result.output is None and len(calls) == 1
    assert result.error_type == 'output_format_error' and result.retry_count == 0
    assert result.tokens_in + result.tokens_out == 18132
