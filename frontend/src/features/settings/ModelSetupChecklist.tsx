/** 生成准备按真实配置推进，连接测试和任务执行不混作配置完成。 */
import { useState } from 'react';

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
}

export function ModelSetupChecklist({ providers, models, readiness, loading, error, consented, onGoto, onRecheck }: Props) {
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
    {readiness?.operations && <ul className="hint" aria-label="按操作检查模型">
      {([['conversation', '对话'], ['chapter_generate', '章节生成'], ['chapter_review', '综合审稿'], ['setting_structuring', '设定整理'], ['memory_extract', '记忆提取与摘要']] as const).map(([id, label]) => {
        const item = readiness.operations?.[id];
        return <li key={id}>{label}：{!item ? '待检查' : item.ready ? item.requires_cloud_consent ? '配置可用 · 含云端服务' : '配置可用 · 本机服务' : item.issues.join(' ') || '待配置'}</li>;
      })}
      <li>连接测试通过仅证明接口有响应；结构化输出支持与实际章节效果需分别验证。</li>
    </ul>}
    {!loading && !error && next && <div className="model-setup-next">
      <span>下一步：{next.label}</span>
      <button type="button" className="btn small primary" onClick={() => next.page ? onGoto(next.page) : onRecheck()}>继续配置</button>
    </div>}
  </section>;
}
