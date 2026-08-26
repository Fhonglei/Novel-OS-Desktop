/**
 * 模型中心左栏（图 2）：七项菜单 + Provider 列表 + 本月用量。
 *
 * ## Provider 列表为什么在左栏而不是「API 管理」页里
 *
 * 「当前 Provider」是模型管理与 API 管理两页共同的轴：模型条目属于某个
 * Provider，连接测试也针对某个 Provider。放在左栏常驻，切页时不会丢选择——
 * 放进其中一页的话，从模型管理跳到 API 管理会看到「没选 Provider」，
 * 而用户并没有取消选择。
 *
 * ## 本月用量只显示已经算得出来的部分
 *
 * 图 2 底部写着「总 Token 12.8M/50M(25%)」「总费用 $8.42/$50(17%)」。
 * 那两个分母是预算上限，得由用户自己填，代码里不能硬编码
 * （50M 与 $50 都是设计稿里的示例值）。预算功能属于另一块，
 * 所以这里只显示实际用量，不画进度条——画一个分母是编的进度条，
 * 比不画更糟。
 */

import type { ProviderView } from '@/types/models';
import type { UsageSummary } from '@/types/inspector';
import {
  MODEL_CENTER_PAGES, type ModelCenterPage,
} from '@/features/settings/modelCenterPages';

interface Props {
  page: ModelCenterPage;
  onPageChange: (page: ModelCenterPage) => void;
  providers: ProviderView[];
  selectedProviderId: string;
  onSelectProvider: (providerId: string) => void;
  /** 每个 Provider 下启用的模型数。0 个时要看得出来。 */
  enabledModelCount: (providerId: string) => number;
  /** 本月用量。null 表示还没取到或取不到。 */
  usage: UsageSummary | null;
}

function formatTokens(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}K`;
  return String(value);
}

function formatCost(value: number): string {
  // 单次调用常在几分钱量级，两位小数会全变成 0.00。
  return value >= 1 ? value.toFixed(2) : value.toFixed(4);
}

export function ModelCenterRail({
  page, onPageChange, providers, selectedProviderId, onSelectProvider,
  enabledModelCount, usage,
}: Props) {
  return <nav className="mc-rail" aria-label="模型中心">
    <ul className="mc-menu">
      {/*
        单行（设计稿 `.ov-nav-item`）。此前是两行：标题 + 一整句说明，
        八项排下来把左栏撑得很高，而那些说明用户看一次就够了。
        说明移到 title，悬停可见；`mk` 是设计稿样式的作用域标记。
      */}
      {MODEL_CENTER_PAGES.map(item => <li key={item.id}>
        <button
          type="button"
          className={`mk ov-nav-item ${page === item.id ? 'is-active' : ''} ${item.pending ? 'is-pending' : ''}`}
          aria-current={page === item.id ? 'page' : undefined}
          title={item.hint}
          onClick={() => onPageChange(item.id)}
        >
          {item.label}
          {/*
            未实现的项标出来但**仍然可点**：点开会说明为什么还没做。
            一个点不动的灰字，用户会当成功能坏了。
          */}
          {item.pending && <span className="mc-menu-tag">未做</span>}
        </button>
      </li>)}
    </ul>

    <div className="mc-rail-group">
      <p className="mc-rail-title">供应商</p>
      {providers.length === 0
        ? <p className="mc-rail-empty">
            还没有 Provider。到「API 管理」里添加一个，填 Base URL 与 API Key。
          </p>
        : <ul className="mc-provider-list">
            {providers.map(provider => {
              const count = enabledModelCount(provider.provider_id);
              return <li key={provider.provider_id}>
                <button
                  type="button"
                  className={provider.provider_id === selectedProviderId ? 'is-active' : ''}
                  aria-pressed={provider.provider_id === selectedProviderId}
                  onClick={() => onSelectProvider(provider.provider_id)}
                >
                  <span className="mc-provider-name">{provider.display_name}</span>
                  {/*
                    「0 个模型」要说出来。只显示名字的话，用户会以为这个
                    Provider 已经可用，而实际它下面还没有任何模型条目。
                  */}
                  <span className={`mc-provider-count ${count === 0 ? 'has-no-model' : ''}`}>
                    {count === 0 ? '无模型' : `${count} 个`}
                  </span>
                  {!provider.enabled && <span className="mc-provider-off">已停用</span>}
                </button>
              </li>;
            })}
          </ul>}
    </div>

    <div className="mc-rail-group">
      <p className="mc-rail-title">用量</p>
      {usage === null
        ? <p className="mc-rail-empty">用量统计还没取到。</p>
        : usage.run_count === 0
          ? <p className="mc-rail-empty">还没有调用记录。</p>
          : <dl className="mc-usage">
              <div>
                <dt>Token</dt>
                <dd>{formatTokens(usage.total_tokens)}</dd>
              </div>
              <div>
                <dt>费用</dt>
                <dd>
                  {formatCost(usage.cost)}
                  {/*
                    金额不完整时必须常驻说明，不靠 hover：用户不会去 hover
                    一个他不知道有问题的数字。
                  */}
                  {usage.cost_is_partial && <span className="mc-usage-partial">偏低</span>}
                </dd>
              </div>
              <div>
                <dt>调用</dt>
                <dd>{usage.run_count.toLocaleString('zh-CN')} 次</dd>
              </div>
            </dl>}
      {usage?.cost_is_partial && <p className="mc-rail-note">
        有 {usage.runs_without_cost} 次调用没有价格配置，金额被低估了。
      </p>}
      {/*
        设计稿底部是「12.8M/50M」带进度条。那个分母是预算上限，得由用户填，
        代码里不能硬编码。预算功能单独做，这里先只报实际用量。
      */}
      <p className="mc-rail-note">用量上限还没有配置入口，所以这里不画进度条。</p>
    </div>
  </nav>;
}
