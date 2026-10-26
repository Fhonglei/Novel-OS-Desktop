"""兼容协议流必须完整、真实计量，并保留下一轮工具调用所需字段。"""
import json

import httpx
import pytest
from pydantic import ValidationError

from providers.base import CompletionRequest, ProviderError
from providers.litellm_provider import LiteLLMProvider
from schemas.compact_workflow import ChapterPlanBundle
from tests.test_native_complete_stream import FragmentedStream


def stream_bytes(*, reason='stop', done=True, usage=True, tools=False):
    def event(delta, finish=None):
        return {'id':'response-test','object':'chat.completion.chunk','created':1,'model':'synthetic',
            'choices':[{'index':0,'delta':delta,'finish_reason':finish}]}
    rows = [event({'role':'assistant','reasoning_content':'合成思考依据'})]
    if tools:
        rows += [event({'tool_calls':[{'index':0,'id':'tool-one','type':'function',
            'function':{'name':'read_one','arguments':'{"标题":'}}]}),
            event({'tool_calls':[{'index':0,'function':{'arguments':'"北港"}'}}]})]
    else:
        rows += [event({'content':'{"标题":'}),event({'content':'"北港"}'})]
    rows.append(event({},reason))
    if usage:
        rows.append({'id':'response-test','object':'chat.completion.chunk','created':1,'model':'synthetic',
            'choices':[], 'usage':{'prompt_tokens':32,'completion_tokens':19,'total_tokens':51,
                'prompt_tokens_details':{'cached_tokens':7}}})
    return b''.join(('data: '+json.dumps(row,ensure_ascii=False)+'\r\n\r\n').encode() for row in rows) + (b'data: [DONE]\r\n\r\n' if done else b'')


async def complete(data, sink, **changes):
    def handler(request):
        sink.append(json.loads(request.content))
        return httpx.Response(200,headers={'content-type':'text/event-stream'},stream=FragmentedStream(data))
    provider=LiteLLMProvider(provider_type='openai_compatible',base_url='http://127.0.0.1:19999',
        api_key='synthetic-key',transport=httpx.MockTransport(handler),complete_via_stream=True,
        structured_output_mode='json_object',extra_body={'reasoning_effort':'low'})
    return await provider.complete(CompletionRequest(model_name='synthetic',system_prompt=None,
        messages=[{'role':'user','content':'完整合成任务'}],max_output_tokens=100,**changes))


@pytest.mark.asyncio
async def test_object_stream_uses_actual_usage_and_explicit_schema_prompt():
    sink=[]
    schema={'type':'object','properties':{'标题':{'type':'string'}},'required':['标题']}
    result=await complete(stream_bytes(),sink,response_schema=schema)
    assert len(sink)==1 and sink[0]['stream'] is True
    assert sink[0]['response_format']=={'type':'json_object'}
    assert sink[0]['reasoning_effort']=='low'
    assert json.dumps(schema,ensure_ascii=False) in sink[0]['messages'][0]['content']
    assert json.loads(result.text)=={'标题':'北港'}
    assert (result.usage.input_tokens,result.usage.output_tokens,result.usage.cached_tokens)==(32,19,7)
    assert result.reasoning_content=='合成思考依据'
    # 合法 JSON 不能替代完整业务结构；原严格契约仍拒绝缺失的五份计划。
    with pytest.raises(ValidationError):
        ChapterPlanBundle.model_validate_json(result.text,strict=True)


@pytest.mark.asyncio
async def test_tool_stream_preserves_arguments_and_reasoning_for_followup():
    from agents.tool_conversation import RoundResult
    from services.chat_tool_loop import _assistant_message
    result=await complete(stream_bytes(tools=True,reason='tool_calls'),[])
    assert [(c.call_id,c.tool_name,json.loads(c.arguments)) for c in result.tool_calls]==[('tool-one','read_one',{'标题':'北港'})]
    followup=_assistant_message(RoundResult(text=result.text,tool_calls=result.tool_calls,reasoning_content=result.reasoning_content))
    assert followup['reasoning_content']=='合成思考依据'


@pytest.mark.asyncio
@pytest.mark.parametrize('changes',[{'done':False},{'usage':False},{'reason':'length'},{'reason':'content_filter'}])
async def test_incomplete_stream_or_unknown_usage_is_never_delivered(changes):
    sink=[]
    with pytest.raises(ProviderError) as raised:
        await complete(stream_bytes(**changes),sink)
    assert len(sink)==1
    if changes.get('reason') in {'length', 'content_filter'}:
        assert (raised.value.usage.input_tokens, raised.value.usage.output_tokens)==(32,19)
        assert raised.value.finish_reason == changes['reason']
    else:
        assert raised.value.usage is None
