/**
 * 配置检查卡。
 *
 * ## 为什么每行都要给实际值
 *
 * 「✓ 已配置」这种行是没有价值的：用户还得滚回去逐个确认自己填了什么。
 * 「✓ 正文生成与精修 → claude-opus-5」才让他能就地校对。
 * 这也是这张卡能替代「点了提交才知道缺什么」的原因。
 *
 * 三种状态严格区分：
 *   通过（--up） / 阻断（--down，挡住功能） / 建议（--warn，不挡）。
 * 建议和阻断混成一种颜色，用户很快会学会两种都忽略。
 */

import type { CapabilitySlot, CapabilityBinding, ModelConfig, ProviderView, ReadinessReport } from '@/types/models';
import { SLOT_LABELS, SLOT_ORDER, isOptionalSlot } from '@/features/settings/slots';
import { resolveReadiness } from '@/features/settings/readinessState';

type RowKind = 'pass' | 'block' | 'advice';

interface CheckRow {
  kind: RowKind;
  label: string;
  value: string;
}

const ICON: Record<RowKind, string> = { pass: '✓', block: '✕', advice: '!' };
const ROW_CLASS: Record<RowKind, string> = {
  pass: 'check-pass', block: 'check-block', advice: 'check-advice',
};

/*
 * `.st-txt` 的后缀 → 那颗圆点的后缀。
 *
 * 稿里这两套不同名：文字是 `.st-txt.done/.wait/.err/.none/.run`，
 * 而圆点默认就是绿的，只有非绿档才加后缀（`.dot.wait/.err/.none`，mockup.css:66-71）。
 * 不映射而直接把 `st-txt` 的后缀拼到 `.dot` 上，绿色那一档会变成 `.dot.done`——
 * 这个类不存在，圆点仍然是绿的所以看不出错，但下次有人改绿色就会漏掉它。
 */
const DOT_CLASS: Record<string, string> = {
  done: '',
  /*
    「正在检查」配空心点。稿没有紫色圆点这一档，而琥珀（`.wait`）在这一屏
    表示「有问题」——加载中不是问题，染成琥珀会让人以为自检已经发现了什么。
    文字那一半仍是紫色（`.st-txt.run`），紫色由那个类给。
  */
  run: 'none',
  wait: 'wait', err: 'err', none: 'none',
};

interface ConfigCheckProps {
  readiness: ReadinessReport | null;
  readinessLoading: boolean;
  readinessError: string | null;
  providers: ProviderView[];
  models: ModelConfig[];
  bindings: Map<CapabilitySlot, CapabilityBinding>;
}

export function ConfigCheck({
  readiness, readinessLoading, readinessError, providers, models, bindings,
}: ConfigCheckProps) {
  const state = resolveReadiness(readiness, readinessLoading, readinessError);
  const bindingIssues = readiness?.binding_issues ?? [];
  const rows: CheckRow[] = [];

  // 1. Provider 与凭据。
  //
  // 「缺 Key」只对**需要** Key 的 Provider 成立。本机无鉴权端点（Ollama /
  // llama.cpp / LM Studio 之类）压根不要凭据，把它算成待办会让这份清单永远
  // 清不空 —— 而清不空的清单等于没有清单，用户会连真的问题一起忽略。
  //
  // 判据读后端下发的 requires_api_key，不在这里照 base_url 再判一遍。
  const needsKey = providers.filter(provider => provider.requires_api_key);
  const missingKey = needsKey.filter(provider => !provider.has_api_key);
  const ready = providers.filter(
    provider => provider.has_api_key || !provider.requires_api_key,
  );
  rows.push(providers.length === 0
    ? { kind: 'block', label: 'Provider', value: '还没有添加任何 Provider' }
    : ready.length === 0
      ? { kind: 'block', label: 'Provider', value: `${providers.length} 个 Provider，但都没有配置 API Key` }
      : missingKey.length > 0
        ? {
          kind: 'advice',
          label: 'Provider',
          value: `${providers.length} 个，${ready.length} 个可用；`
            + `${missingKey.length} 个还缺 API Key（${missingKey.map(p => p.display_name).join('、')}）`,
        }
        : { kind: 'pass', label: 'Provider', value: `${providers.length} 个，均已就绪` });

  // 2. 模型配置。手填的 wire ID 单独点出来——本轮故障就出在这里。
  const enabledModels = models.filter(model => model.enabled);
  const manual = enabledModels.filter(model => model.discovered_from === 'manual');
  rows.push(enabledModels.length === 0
    ? { kind: 'block', label: '模型配置', value: '没有已启用的模型配置' }
    : { kind: 'pass', label: '模型配置', value: `${enabledModels.length} 个已启用，共 ${models.length} 个` });
  if (manual.length > 0) {
    rows.push({
      kind: 'advice',
      label: '手填 wire ID',
      value: `${manual.length} 个模型的 ID 是手填的（${manual.map(model => model.wire_model_id).join('、')}）。`
        + '手填容易把显示名填进 ID 位置，上游会返回找不到渠道。建议改从「获取模型列表」里选。',
    });
  }

  // 3. 连接测试。「请求发出去了」不等于「配置正确」，所以这里看的是真实测试结果。
  const tested = providers.filter(provider => provider.last_test_success !== null);
  const failed = providers.filter(provider => provider.last_test_success === false);
  rows.push(providers.length === 0
    ? { kind: 'block', label: '连接测试', value: '还没有可测试的 Provider' }
    : tested.length === 0
      ? { kind: 'advice', label: '连接测试', value: '所有 Provider 都还没做过连接测试，可用性未经验证' }
      : failed.length > 0
        ? { kind: 'block', label: '连接测试', value: `${failed.map(item => item.display_name).join('、')} 最近一次测试失败` }
        : { kind: 'pass', label: '连接测试', value: `${tested.length} 个 Provider 最近一次测试均成功` });

  // 4. 九个槽位逐条。必需槽位未绑定是阻断，可选槽位未绑定只是降级。
  for (const slot of SLOT_ORDER) {
    const binding = bindings.get(slot);
    const bound = binding?.model_config_id
      ? models.find(model => model.model_config_id === binding.model_config_id)
      : undefined;
    const optional = isOptionalSlot(slot);
    if (bound) {
      rows.push({
        kind: 'pass',
        label: SLOT_LABELS[slot],
        value: `${bound.display_name ?? bound.wire_model_id}（${bound.wire_model_id}）`,
      });
    } else {
      rows.push({
        kind: optional ? 'advice' : 'block',
        label: SLOT_LABELS[slot],
        value: optional ? '未绑定，该功能降级运行' : '未绑定，相关功能会被阻断',
      });
    }
  }

  const blockers = rows.filter(row => row.kind === 'block').length;
  const advices = rows.filter(row => row.kind === 'advice').length;

  return <div className={`check-card ${blockers > 0 ? 'is-blocked' : 'is-ready'}`}>
    {/*
      这一块保留 `.check-card` 的边框与底色，不改成裸的 `.sec`：设计稿的分层
      惯例是「顶层分区不带框，分区内部的盒子带框」，而它是模型管理页里的一个
      结论盒子，不是顶层分区。只把标题行换成设计稿的 `.sec-h`，并去掉那个 ✓ 圆标。
    */}
    <div className="sec-h">
      配置检查
      <div className="actions">
        {/*
          走设计稿的 `.st-txt` + 圆点，不用本项目的 `.status-chip`：这一屏别处
          （路由表、红线表、API 表、记忆页）已经全是这一套，剩这一个胶囊
          在同一屏里就是另一种视觉语言。判定仍来自 `resolveReadiness` 那一份。
        */}
        <span className={`st st-txt ${state.stClass}`}>
          <i className={`dot ${DOT_CLASS[state.stClass] ?? ''}`} aria-hidden="true" />
          {state.label}
        </span>
      </div>
    </div>
    <p className="sec-desc">
        {/* 五态里的失败与无数据要单独说清，不能混成「未绑定 0 个」。 */}
        {state.phase === 'loading' ? '正在读取就绪状态。'
          : state.phase === 'failed' ? `读取就绪状态失败：${readinessError}。这是后端连接问题，不是模型配置问题。`
          : state.phase === 'unknown' ? '还没有拿到就绪状态，下面的槽位判断仅基于本地已读数据。'
          : blockers > 0 ? `发现 ${blockers} 项阻断${advices > 0 ? `、${advices} 项建议` : ''}。阻断项清空后功能才会解锁。`
          : advices > 0 ? `没有阻断项，另有 ${advices} 项建议。` : '全部检查通过。'}
    </p>

    <ul className="check-list">
      {rows.map(row => <li className={`check-row ${ROW_CLASS[row.kind]}`} key={`${row.label}-${row.value}`}>
        <span className="check-icon" aria-hidden="true">{ICON[row.kind]}</span>
        <span className="check-label">{row.label}</span>
        <span className="check-value">{row.value}</span>
        <span className="tag">{row.kind === 'pass' ? '通过' : row.kind === 'block' ? '阻断' : '建议'}</span>
      </li>)}
    </ul>

    {readiness && (readiness.blocked_features.length > 0 || readiness.degraded_features.length > 0
      || readiness.provider_issues.length > 0 || bindingIssues.length > 0) && <div className="section-body">
      {readiness.blocked_features.map(item => <p className="error-note" key={item}>被阻断的功能：{item}</p>)}
      {readiness.degraded_features.map(item => <p className="warning" key={item}>降级运行：{item}</p>)}
      {readiness.provider_issues.map(item => <p className="warning" key={item}>Provider 问题：{item}</p>)}
      {/* 绑定问题用 error-note 而不是 warning：它表示「界面显示已配置，
          但实际不会生效」，比「还没配」更需要用户立刻处理。 */}
      {bindingIssues.map(item => <p className="error-note" key={item}>绑定问题：{item}</p>)}
    </div>}
  </div>;
}
