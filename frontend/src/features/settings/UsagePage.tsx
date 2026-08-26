/**
 * 模型中心的「调用统计」页（图 2 左栏第四项）。
 *
 * ## 与控制台里那个用量分区的分工
 *
 * 控制台的 `UsageTab` 按**项目**统计，它回答「这本小说花了多少钱」。
 * 这一页是全局的，回答「我配的这些模型，钱花在哪个环节上」——用户来模型
 * 中心是为了调配置，他要看的是「哪个槽位在烧钱」「哪个模型老失败」。
 *
 * 所以这里按 Agent 分组的那张表带上 capability_slot 与失败次数，
 * 而不是像控制台那样把按天分布放在前面。
 *
 * ## 金额不完整必须常驻说明
 *
 * `cost` 依赖用户给模型填的价格。没填时 Provider 算不出金额，后端返回的
 * `cost` 会偏低而 token 数正常。把偏低的数字当账单显示比不显示更糟：
 * 用户会据此判断「这功能很便宜」然后放开用。不靠 hover——他不会去 hover
 * 一个自己不知道有问题的数字。
 */

import type { UsageSummary } from '@/types/inspector';

interface Props {
  usage: UsageSummary | null;
  loading: boolean;
  error: string | null;
  onReload: () => void;
}

function formatCost(value: number): string {
  return value >= 1 ? value.toFixed(2) : value.toFixed(4);
}

export function UsagePage({ usage, loading, error, onReload }: Props) {
  return <section className="section-card" aria-labelledby="usage-page-heading">
    <div className="section-head">
      <h3 id="usage-page-heading">调用统计</h3>
      <p className="section-desc">
        数字来自每次调用后 Provider 返回的真实 usage，不是本地估算。
      </p>
    </div>

    <div className="section-body">
      <div className="actions">
        {usage !== null && <span className="hint">{usage.message}</span>}
        <button type="button" className="btn-sm" disabled={loading} onClick={onReload}>
          {loading ? '正在读取…' : '刷新'}
        </button>
      </div>

      {error !== null && <p className="error-note" role="alert">{error}</p>}

      {usage !== null && usage.run_count === 0 && <p className="empty">
        {/*
          「统计到 0」与「功能没接」是两件事。后端的 message 已经区分了，
          这里只补一句「下一步做什么」。
        */}
        还没有调用记录。绑定槽位并在章节生成向导里跑一次，这里就会有数字。
      </p>}

      {usage !== null && usage.run_count > 0 && <>
        <dl className="mc-usage-totals">
          <div><dt>输入</dt><dd>{usage.input_tokens.toLocaleString('zh-CN')}</dd></div>
          <div><dt>输出</dt><dd>{usage.output_tokens.toLocaleString('zh-CN')}</dd></div>
          <div><dt>合计</dt><dd>{usage.total_tokens.toLocaleString('zh-CN')}</dd></div>
          {usage.cached_tokens > 0 && <div>
            <dt>命中缓存</dt>
            <dd>{usage.cached_tokens.toLocaleString('zh-CN')}</dd>
          </div>}
          <div>
            <dt>费用</dt>
            <dd>
              {formatCost(usage.cost)}
              {usage.cost_is_partial && <span className="round-tag">不完整</span>}
            </dd>
          </div>
          <div><dt>调用次数</dt><dd>{usage.run_count.toLocaleString('zh-CN')}</dd></div>
          {usage.failed_runs > 0 && <div>
            <dt>其中失败</dt>
            <dd className="op-error">{usage.failed_runs}</dd>
          </div>}
          {usage.retry_count > 0 && <div>
            <dt>重试次数</dt><dd>{usage.retry_count}</dd>
          </div>}
        </dl>

        {usage.cost_is_partial && <p className="warning">
          有 {usage.runs_without_cost} 次调用没有价格配置，上面的金额被低估了。
          在「模型管理」里给对应模型填写价格后金额才完整。
        </p>}

        {usage.by_agent.length > 0 && <>
          {/*
            按 Agent 是这一页的主表：用户来模型中心是为了调配置，
            「哪个槽位在烧钱」「哪个模型老失败」才是他要的答案。
          */}
          <table className="data-table mc-usage-table">
            <caption className="mc-table-caption">按 Agent</caption>
            <thead>
              <tr>
                <th scope="col">Agent</th>
                <th scope="col">能力槽位</th>
                <th scope="col">模型</th>
                <th scope="col" className="num-cell">Token</th>
                <th scope="col" className="num-cell">费用</th>
                <th scope="col" className="num-cell">调用</th>
                <th scope="col" className="num-cell">失败</th>
                <th scope="col" className="num-cell">平均耗时</th>
              </tr>
            </thead>
            <tbody>
              {usage.by_agent.map(row => <tr key={`${row.agent_id}-${row.capability_slot}`}>
                <td>{row.agent_id}</td>
                <td className="mc-slot-cell">{row.capability_slot}</td>
                {/* wire model ID 原样显示（原则 15、16）。 */}
                <td className="model-wire">{row.model_name ?? '—'}</td>
                <td className="num-cell">
                  {(row.input_tokens + row.output_tokens).toLocaleString('zh-CN')}
                </td>
                <td className="num-cell">{formatCost(row.cost)}</td>
                <td className="num-cell">{row.run_count}</td>
                <td className={`num-cell ${row.failed_runs > 0 ? 'op-error' : ''}`}>
                  {row.failed_runs > 0 ? row.failed_runs : '—'}
                </td>
                <td className="num-cell">
                  {row.avg_latency_ms > 0 ? `${Math.round(row.avg_latency_ms)} ms` : '—'}
                </td>
              </tr>)}
            </tbody>
          </table>
        </>}

        {usage.by_day.length > 0 && <table className="data-table mc-usage-table">
          <caption className="mc-table-caption">按天</caption>
          <thead>
            <tr>
              <th scope="col">日期</th>
              <th scope="col" className="num-cell">Token</th>
              <th scope="col" className="num-cell">费用</th>
              <th scope="col" className="num-cell">调用</th>
            </tr>
          </thead>
          <tbody>
            {usage.by_day.map(row => <tr key={row.day}>
              <td>{row.day}</td>
              <td className="num-cell">
                {(row.input_tokens + row.output_tokens).toLocaleString('zh-CN')}
              </td>
              <td className="num-cell">{formatCost(row.cost)}</td>
              <td className="num-cell">{row.run_count}</td>
            </tr>)}
          </tbody>
        </table>}
      </>}
    </div>
  </section>;
}
