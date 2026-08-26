/**
 * 控制台「token 用量」分页（设计稿 `#csTokens`，规格 18.1）。
 *
 * ## 金额不完整时必须说出来
 *
 * `cost` 依赖用户在设置里给模型填的价格。没填时 Provider 算不出金额，
 * 后端返回的 `cost` 会偏低而 token 数正常。把一个偏低的数字当账单显示
 * 比不显示金额更糟：用户会据此判断「这功能很便宜」然后放开用。
 *
 * 所以 `cost_is_partial` 为真时，金额旁边常驻一句说明，不靠 hover。
 *
 * ## 0 次调用不等于免费
 *
 * 后端的 message 已经区分了「还没有调用记录」与「共 N 次调用」。
 * 直接显示那句话，不要自己拼「本轮 0 token」——那会让用户以为
 * 统计接上了而且真的没花钱。
 *
 * ## 与设计稿的两处偏差
 *
 * 1. **指标卡写「累计」而不是「本月」。** 设计稿的四格是「本月 token」
 *    「本月费用」。`UsageSummary` 没有按月的口径——它是按项目（或全部）
 *    的累计值。写「本月」而给的是累计数，用户会拿它去对账然后发现对不上。
 *    按天的明细在 `by_day` 里，那是真的；月聚合要新写 SQL。
 * 2. **没有时间范围筛选（本月 / 本周 / 今天）。** 同一个原因：后端不按范围
 *    聚合，前端自己筛只能筛 `by_day` 那几行，筛不了总数——那会让上面四格
 *    与下面表格的口径不一致，比不给筛选更糟。
 */

import { StateBlock } from '@/components/StateBlock';
import { usePanelData } from '@/hooks/usePanelData';
import { fetchUsageSummary } from '@/services/inspectorClient';

interface UsageTabProps {
  /** 为空时统计全部项目。 */
  projectId: string;
}

function formatCost(value: number): string {
  // 单次调用常在几分钱量级，两位小数会全变成 0.00。
  return value >= 1 ? value.toFixed(2) : value.toFixed(4);
}

function n(value: number): string {
  return value.toLocaleString('zh-CN');
}

export function UsageTab({ projectId }: UsageTabProps) {
  const { data, loading, error, reload } = usePanelData(
    () => fetchUsageSummary(projectId || undefined),
    [projectId],
    '读取 token 用量失败。',
  );

  if (loading && data === null) return <p className="empty">正在读取用量统计……</p>;
  if (error !== null) {
    return <div className="error-note" role="alert">
      <p>{error}</p>
      {/* 读不到 ≠ 记错了：用量在每次调用结束时落库。 */}
      <p className="hint">用量记录在每次调用结束时落库，读不到不影响计费准确性。</p>
      <button type="button" className="btn small" onClick={() => void reload()}>重试</button>
    </div>;
  }
  if (data === null) return <p className="empty">暂时读不到用量统计。</p>;

  if (data.run_count === 0) {
    return <StateBlock
      type="empty"
      title="还没有调用记录"
      description={data.message}
      /* 只显示已用量，不显示预算上限——项目没有预算功能，写一个分母就是假的。 */
      nextStep="这里只显示已用量，不显示预算上限——项目没有预算功能，写一个分母就是假的。"
    />;
  }

  return <>
    <div className="cs-toolbar">
      <span className="hint">{data.message}</span>
      <span className="grow" />
      {/*
        时间范围筛选不做，原因写在这里而不是留一排点了不动的 chip。
        设计稿画了「本月 / 本周 / 今天」。
      */}
      <span className="hint">口径为累计，按天明细见下方</span>
      <button type="button" className="btn small" onClick={() => void reload()}>刷新</button>
    </div>

    <div className="usage-grid">
      <div className="usage-card">
        <label>累计 token</label>
        <b>{n(data.total_tokens)}</b>
        <span>输入 {n(data.input_tokens)} · 输出 {n(data.output_tokens)}</span>
      </div>
      <div className="usage-card">
        <label>累计费用</label>
        {/*
          「不完整」这三个字必须挨着金额本身，不能只写在下面那行说明里：
          用户扫四格指标时看的是数字，一个没有标记的偏低金额会被当成账单。
          不靠 hover——用户不会去 hover 一个他不知道有问题的数字。
        */}
        <b>
          {formatCost(data.cost)}
          {data.cost_is_partial && <span className="tag amber" style={{
            marginLeft: 6, fontSize: 10, verticalAlign: 'middle',
          }}>不完整</span>}
        </b>
        <span>
          {data.cost_is_partial
            ? `被低估：${data.runs_without_cost} 次调用没配价格`
            : '没有预算上限功能'}
        </span>
      </div>
      <div className="usage-card">
        <label>调用次数</label>
        <b>{n(data.run_count)}</b>
        <span>
          成功 {n(data.run_count - data.failed_runs)}
          {data.failed_runs > 0 && ` · 失败 ${n(data.failed_runs)}`}
        </span>
      </div>
      <div className="usage-card">
        <label>命中缓存 token</label>
        <b>{n(data.cached_tokens)}</b>
        <span>cached_tokens 字段</span>
      </div>
    </div>

    {/* 不靠 hover：用户不会去 hover 一个他不知道有问题的数字。 */}
    {data.cost_is_partial && <p className="op-error" role="alert" style={{ padding: '0 16px' }}>
      有 {data.runs_without_cost} 次调用没有价格配置，上面的金额被低估了。
      在设置里为对应模型填写价格后金额才完整。
    </p>}

    <div style={{ padding: '0 16px 16px' }}>
      {data.by_agent.length > 0 && <>
        <div className="sec-h" style={{ marginBottom: 9 }}>按 Agent</div>
        <div className="cx-tbl">
          <div className="cx-r head" style={{
            gridTemplateColumns: 'minmax(0,1.6fr) 108px 92px 84px 74px',
          }}>
            <span>Agent</span><span>槽位</span><span>token</span><span>费用</span><span>次数</span>
          </div>
          {data.by_agent.map(row => <div
            key={`${row.agent_id}-${row.capability_slot}`}
            className="cx-r"
            style={{ gridTemplateColumns: 'minmax(0,1.6fr) 108px 92px 84px 74px' }}
          >
            <span className="nm">
              {row.agent_id}
              {row.model_name !== null && <small>{row.model_name}</small>}
            </span>
            <span className="ty">{row.capability_slot}</span>
            <span className="mono">{n(row.input_tokens + row.output_tokens)}</span>
            <span className="mono">{formatCost(row.cost)}</span>
            <span className="mono">
              {row.run_count}
              {row.failed_runs > 0 && <small style={{ color: 'var(--red)' }}>
                失败 {row.failed_runs}
              </small>}
            </span>
          </div>)}
        </div>
      </>}

      {data.by_day.length > 0 && <>
        <div className="sec-h" style={{ margin: '18px 0 9px' }}>按天</div>
        <div className="cx-tbl">
          <div className="cx-r head" style={{
            gridTemplateColumns: 'minmax(0,1fr) 92px 84px 74px',
          }}>
            <span>日期</span><span>token</span><span>费用</span><span>次数</span>
          </div>
          {data.by_day.map(row => <div
            key={row.day}
            className="cx-r"
            style={{ gridTemplateColumns: 'minmax(0,1fr) 92px 84px 74px' }}
          >
            <span className="nm">{row.day}</span>
            <span className="mono">{n(row.input_tokens + row.output_tokens)}</span>
            <span className="mono">{formatCost(row.cost)}</span>
            <span className="mono">{row.run_count}</span>
          </div>)}
        </div>
      </>}

      {data.recent_runs.length > 0 && <>
        <div className="sec-h" style={{ margin: '18px 0 9px' }}>最近调用</div>
        <div className="cx-tbl">
          <div className="cx-r head" style={{
            gridTemplateColumns: 'minmax(0,1.4fr) 92px 74px 88px 74px',
          }}>
            <span>Agent</span><span>token</span><span>延迟</span><span>时刻</span><span>状态</span>
          </div>
          {data.recent_runs.map(run => <div
            key={run.run_id}
            className="cx-r"
            style={{ gridTemplateColumns: 'minmax(0,1.4fr) 92px 74px 88px 74px' }}
          >
            <span className="nm">
              {run.agent_id}
              {run.error_detail !== null && <small style={{ color: 'var(--red)' }}>
                {run.error_detail}
              </small>}
            </span>
            <span className="mono">{n(run.input_tokens + run.output_tokens)}</span>
            <span className="mono">{run.latency_ms !== null ? `${run.latency_ms} ms` : '—'}</span>
            <span className="mono">{run.created_at}</span>
            <span className={`job-st st-txt ${run.status === 'ok' ? 'done' : 'err'}`}>
              <i className={`dot ${run.status === 'ok' ? '' : 'err'}`} />
              {run.status === 'ok' ? '成功' : '失败'}
            </span>
          </div>)}
        </div>
      </>}

      {/* 失败也计费：请求已经发出去了。用户看到「失败 6 次」会以为那 6 次免费。 */}
      {data.failed_runs > 0 && <p className="hint" style={{ marginTop: 10 }}>
        失败的调用也计费——请求已经发出去了。
      </p>}
    </div>
  </>;
}
