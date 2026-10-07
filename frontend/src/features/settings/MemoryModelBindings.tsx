/** 设定与记忆使用独立槽位，作者可以把这些工作交给本机模型。 */
import { useEffect, useState } from 'react';

import type { AgentModelStatus, CapabilityBinding, CapabilitySlot, ModelConfig, ProviderView } from '@/types/models';

const MEMORY_SLOTS = [
  { slot: 'setting_structuring', label: '设定整理', description: '把自然语言设定整理成待确认提案。' },
  { slot: 'extraction_structured', label: '记忆提取与摘要', description: '提取章节事实变化、实体与伏笔，生成章节摘要。' },
] as const;

interface MemoryModelBindingsProps {
  providers: ProviderView[];
  models: ModelConfig[];
  bindings: Map<CapabilitySlot, CapabilityBinding>;
  agents: AgentModelStatus[];
  disabled: boolean;
  onBindSlot: (slot: CapabilitySlot, modelConfigId: string | null) => void;
  onOpenProviders: () => void;
  onOpenAssignment: () => void;
}

export function MemoryModelBindings({
  providers, models, bindings, agents, disabled, onBindSlot, onOpenProviders, onOpenAssignment,
}: MemoryModelBindingsProps) {
  // 本机判据由后端随 Provider 下发，避免两端对免 Key 地址产生分歧。
  const available = models.filter(model => model.enabled && providers.some(provider =>
    provider.provider_id === model.provider_id && provider.enabled
    && (!provider.requires_api_key || provider.has_api_key)));
  const local = available.filter(model => providers.some(provider =>
    provider.provider_id === model.provider_id && !provider.requires_api_key));
  const remote = available.filter(model => !local.includes(model));
  const memoryAgents = agents.filter(agent => agent.implemented
    && MEMORY_SLOTS.some(item => item.slot === agent.capability_slot));
  const overrides = memoryAgents.filter(agent => agent.resolution !== null
    && agent.resolution.resolved_by !== 'capability_slot');
  // 失效的独立绑定仍优先于槽位，解析失败时也必须给出原因和修复入口。
  const unresolved = memoryAgents.filter(agent => agent.resolution === null);

  return <section className="sec" aria-labelledby="memory-model-heading">
    <h3 className="sec-h" id="memory-model-heading">设定与记忆整理模型</h3>
    <p className="sec-desc">
      推荐优先尝试支持结构化输出的本机小模型，也可继续选用已配置 API Key 的模型。
      选择后点击保存才会修改绑定；本机服务失败时会报告错误，不会自动改用云端模型。
    </p>
    {MEMORY_SLOTS.map(item => <MemoryModelRow
      key={item.slot}
      {...item}
      boundId={bindings.get(item.slot)?.model_config_id ?? ''}
      models={models}
      providers={providers}
      local={local}
      remote={remote}
      disabled={disabled}
      onSave={modelId => onBindSlot(item.slot, modelId || null)}
    />)}
    {overrides.length > 0 && <p className="warning">
      {overrides.map(agent => agent.agent_name).join('、')}已有独立绑定或本轮指定，优先于这里的槽位设置。
    </p>}
    {unresolved.map(agent => <p className="warning" key={agent.agent_id}>
      <b>{agent.agent_name}暂不可用：</b>
      {agent.error || '尚未找到可用模型，请先保存上方对应的模型绑定。'}
    </p>)}
    {unresolved.length > 0 && <p className="hint">
      若上方已经绑定模型但仍不可用，请检查该角色的独立绑定。保存槽位模型不会清除已有的独立绑定。
    </p>}
    {(overrides.length > 0 || unresolved.length > 0) && <button type="button" className="btn small"
      disabled={disabled} onClick={onOpenAssignment}>检查模型覆盖</button>}
    <p className="hint">
      本机服务可用 Ollama 或 LM Studio 的 OpenAI 兼容接口接入。
      请先启动服务、加载模型，在 API 管理中添加服务商，再到模型管理添加模型并测试连接。
      新增事实仍需作者确认；下方的向量检索模型另行配置。
    </p>
    <button type="button" className="btn small" disabled={disabled} onClick={onOpenProviders}>配置本机或 API 服务商</button>
  </section>;
}

function MemoryModelRow({
  slot, label, description, boundId, models, providers, local, remote, disabled, onSave,
}: {
  slot: string; label: string; description: string; boundId: string;
  models: ModelConfig[]; providers: ProviderView[]; local: ModelConfig[]; remote: ModelConfig[];
  disabled: boolean; onSave: (id: string) => void;
}) {
  const [selected, setSelected] = useState(boundId);
  useEffect(() => { setSelected(boundId); }, [boundId]);
  const available = [...local, ...remote];
  const selectedModel = models.find(model => model.model_config_id === selected);
  const unavailable = selected !== '' && !available.some(model => model.model_config_id === selected);
  const option = (model: ModelConfig) => <option key={model.model_config_id} value={model.model_config_id}>
    {model.display_name ?? model.wire_model_id} · {providers.find(provider => provider.provider_id === model.provider_id)?.display_name}
  </option>;

  return <div>
    <div className="set-row">
      <div><label className="lbl" htmlFor={`memory-${slot}`}>{label}</label><div className="desc">{description}</div></div>
      <div className="set-ctl">
        <select id={`memory-${slot}`} className="pick" value={selected} disabled={disabled}
          onChange={event => setSelected(event.target.value)}>
          <option value="">未绑定</option>
          {unavailable && <option value={selected} disabled>{selectedModel?.display_name ?? selectedModel?.wire_model_id ?? selected}（当前不可用）</option>}
          {local.length > 0 && <optgroup label="本机模型">{local.map(option)}</optgroup>}
          {remote.length > 0 && <optgroup label="API Key 模型">{remote.map(option)}</optgroup>}
        </select>
        <button type="button" className="btn small" disabled={disabled || selected === boundId || unavailable}
          onClick={() => onSave(selected)}>保存{label}</button>
      </div>
    </div>
    {selectedModel && !selectedModel.supports_structured && <p className="warning">
      {label}所选模型未声明支持结构化输出，整理结果可能校验失败。请核实服务与模型能力，并用实际章节验证。
    </p>}
    {unavailable && <p className="warning">{label}当前模型不可用，请检查模型、服务商是否启用及 API Key 是否已配置。</p>}
  </div>;
}
