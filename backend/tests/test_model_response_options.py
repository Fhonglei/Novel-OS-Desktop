"""响应格式与传输选择经生产配置接口持久化，旧默认值保持兼容。"""
from tests.test_models_api import client, token  # noqa: F401


def test_response_options_roundtrip_and_capability_gate(client):
    provider=client.post('/api/providers',json={'display_name':'合成','provider_type':'openai_compatible',
        'base_url':'http://127.0.0.1:19999'}).json()
    created=client.post('/api/models',json={'provider_id':provider['provider_id'],'wire_model_id':'synthetic',
        'context_window':8192})
    assert created.status_code==201
    model=created.json();mid=model['model_config_id']
    assert model['structured_output_mode']=='json_schema' and model['completion_transport']=='default'
    rejected=client.patch('/api/models/'+mid,json={'completion_transport':'stream'})
    assert rejected.status_code==400
    response=client.patch('/api/models/'+mid,json={'supports_streaming':True,'supports_structured':True,
        'structured_output_mode':'json_object','completion_transport':'stream'})
    assert response.status_code==200
    actual=client.get('/api/models').json()[0]
    assert actual['structured_output_mode']=='json_object' and actual['completion_transport']=='stream'
    assert client.patch('/api/models/'+mid,json={'supports_streaming':False}).status_code==400
    assert client.patch('/api/models/'+mid,json={'structured_output_mode':'unknown'}).status_code==422
