import type { AgentModelStatus, ModelConfig } from '@/types/models';

export function AssistantModelBinding({ agents, models, disabled, onBind }: {
  agents: AgentModelStatus[]; models: ModelConfig[]; disabled: boolean;
  onBind: (modelId: string | null) => void;
}) {
  const agent = agents.find(item => item.agent_id === 'conversation_responder');
  const resolution = agent?.resolution;
  const selected = !resolution ? '__unresolved' : resolution.resolved_by === 'agent_binding'
    ? resolution.resolved_model.model_config_id : '';
  return <section className="sec" aria-labelledby="assistant-model-heading">
    <h3 className="sec-h" id="assistant-model-heading">AI 助手模型</h3>
    <p className="sec-desc">控制右侧助手的对话、功能调用与连续执行。单独指定后优先于“对话与剧情讨论”槽位；选择跟随槽位可取消单独指定。修改后从下一次发送生效。</p>
    <p>实际模型：{resolution?.resolved_model.wire_model_id ?? '尚未解析'}</p>
    {agent?.error && <p role="alert">{agent.error}</p>}
    <label>助手使用的模型
      <select aria-label="助手使用的模型" value={selected} disabled={disabled || !agent}
        onChange={event => onBind(event.target.value || null)}>
        {!resolution && <option value="__unresolved" disabled>配置待检查，请选择模型</option>}
        <option value="">跟随“对话与剧情讨论”槽位</option>
        {models.filter(model => model.enabled || model.model_config_id === selected).map(model =>
          <option key={model.model_config_id} value={model.model_config_id} disabled={!model.enabled}>
            {model.display_name ?? model.wire_model_id} · {model.wire_model_id}
          </option>)}
      </select>
    </label>
    <p className="hint">服务地址与 API Key 在“API 管理”中配置，模型 ID 在“模型管理”中配置。执行助手需要上游支持工具调用。</p>
  </section>;
}
