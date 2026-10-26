/** 生成准备按真实配置推进，连接测试和任务执行不混作配置完成。 */
import { useState } from 'react';
import { groupReadinessIssues, OPERATION_LABELS } from './modelReadiness';

import type { ModelCenterPage } from '@/features/settings/modelCenterPages';
import type { ModelConfig, ProviderView, ReadinessReport } from '@/types/models';

interface Props {
  providers: ProviderView[];
  models: ModelConfig[];
  readiness: ReadinessReport | null;
  loading: boolean;
  error: string | null;
  consented: boolean;
  onGoto: (page: ModelCenterPage) => void;
  onRecheck: () => void;
  onEditModel: (model: ModelConfig) => void;
  agentNames?: Record<string, string>;
}

export function ModelSetupChecklist({ providers, models, readiness, loading, error, consented, onGoto, onRecheck, onEditModel, agentNames = {} }: Props) {
  const [expanded, setExpanded] = useState(false);
  const usableProviders = new Set(providers.filter(provider => provider.enabled
    && (!provider.requires_api_key || provider.has_api_key)).map(provider => provider.provider_id));
  const hasModels = models.some(model => model.enabled && usableProviders.has(model.provider_id));
  const generation = readiness?.operations?.chapter_generate;
  const bindingsReady = generation?.ready ?? (readiness !== null && readiness.unbound_required_slots.length === 0
    && (readiness.binding_issues ?? []).length === 0);
  const checked = bindingsReady && error === null && !loading;
  const steps: { label: string; done: boolean; state: string; page?: ModelCenterPage }[] = [
    { label: '连接服务', done: usableProviders.size > 0, state: usableProviders.size > 0 ? '服务已配置' : '待配置', page: 'api' },
    { label: '选择模型', done: hasModels, state: hasModels ? '已有启用模型' : '待添加', page: 'models' },
    { label: '分配写作用途', done: bindingsReady, state: readiness === null ? '待检查'
      : bindingsReady ? '已配置' : readiness.unbound_required_slots.length > 0
        ? `${readiness.unbound_required_slots.length} 项未绑定` : '绑定需检查', page: 'assignment' },
    ...(generation?.requires_cloud_consent === false ? [] : [{ label: '云端传输告知', done: consented, state: consented ? '已同意' : '使用云端时确认', page: 'consent' as const }]),
    { label: '检查就绪状态', done: checked, state: loading ? '检查中' : checked ? '配置可用' : '待检查' },
  ];
  const next = steps.find(step => !step.done);
  const ready = next === undefined;
  const groups = groupReadinessIssues(readiness);
  return <section className="model-setup" aria-label="生成准备清单">
    <div className="model-setup-header">
      <div>
        <strong>{loading ? '正在检查生成准备' : error ? '暂时无法确认生成准备' : ready ? '生成准备已完成' : '按需要连接服务、选择模型并分配用途'}</strong>
        <p>{ready ? '正文、设定确认和 Agent 分工保持原有流程。配置就绪不代表已执行生成任务。'
          : '先连接本机或云端服务，再选择模型、分配用途；完整槽位与角色覆盖可在高级配置中查看。'}</p>
      </div>
      {ready && <button type="button" className="btn small" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
        {expanded ? '收起清单' : '查看清单'}
      </button>}
      {error && <button type="button" className="btn small" disabled={loading} onClick={onRecheck}>重新检查</button>}
    </div>
    {(!ready || expanded) && <ol className="model-setup-steps">
      {steps.map((step, index) => <li key={step.label} className={step.done ? 'is-done' : ''}>
        <button type="button" disabled={loading} onClick={() => step.page ? onGoto(step.page) : onRecheck()}>
          <span className="model-setup-number" aria-hidden="true">{step.done ? '✓' : index + 1}</span>
          <span><b>{step.label}</b><small>{loading ? '读取中' : error ? '待确认' : step.state}</small></span>
        </button>
      </li>)}
    </ol>}
    {!loading && !error && groups.length > 0 && <div className="model-setup-issues" aria-label="需要处理的模型配置">
      {groups.map((group, index) => {
        const model = models.find(item => item.model_config_id === group.modelId);
        return <div className="model-setup-issue" key={group.modelId ?? index}>
          <div><strong>{model?.display_name ?? model?.wire_model_id ?? '用途配置'} · 影响 {group.operations.length} 项用途</strong>
            <ul>{group.messages.map(message => <li key={message}>{message}</li>)}</ul>
            <details><summary>查看受影响的用途与职责</summary>
              <p>{group.operations.map(id => OPERATION_LABELS[id] ?? id).join('、')}</p>
              {group.agents.length > 0 && <p>{group.agents.map(id => agentNames[id] ?? id).join('、')}</p>}
            </details>
          </div>
          <button type="button" className="btn small" onClick={() => model ? onEditModel(model) : onGoto('assignment')}>
            {model ? '检查模型能力' : '配置用途'}
          </button>
        </div>;
      })}
    </div>}
    {readiness?.operations && (!ready || expanded) && <details className="hint">
      <summary>各用途状态与检查口径</summary>
      <ul aria-label="按操作检查模型">{Object.entries(readiness.operations).map(([id, item]) => <li key={id}>
        {OPERATION_LABELS[id] ?? id}：{item.ready ? '配置可用' : '待处理'}
      </li>)}</ul>
      <p>连接测试仅检查接口响应；能力勾选是配置声明，不代表结构化输出或实际章节效果已验证。</p>
    </details>}
    {!loading && !error && next && <div className="model-setup-next">
      <span>下一步：{next.label}</span>
      <button type="button" className="btn small primary" onClick={() => next.page ? onGoto(next.page) : onRecheck()}>继续配置</button>
    </div>}
  </section>;
}
