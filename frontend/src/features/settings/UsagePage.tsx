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
import type { ModelConfig, ProviderView } from '@/types/models';

interface Props {
  usage: UsageSummary | null;
  loading: boolean;
  error: string | null;
  onReload: () => void;
  onConfigurePrices?: (modelConfigId?: string) => void;
  unpricedModels?: ModelConfig[];
  providers?: ProviderView[];
}

function formatCost(value: number): string {
  return value >= 1 ? value.toFixed(2) : value.toFixed(4);
}

/*
 * 两张表各自的列模板，表头与数据行共用。设计稿把 `grid-template-columns`
 * 写在每一行的 style 里（稿 2467-2470），这里照它的做法，但提成常量——
 * 稿是静态 HTML 只需写死三行，这里行数由数据决定。
 *
 * 数字列定宽、名字列吃剩余宽度：定宽才能让上下几十行的数字右端对齐，
 * 而对齐是这张表唯一的用处（比大小）。
 */
const AGENT_COLS = 'minmax(0,1.4fr) minmax(0,1fr) minmax(0,1.2fr) 90px 76px 60px 56px 84px';
const DAY_COLS = 'minmax(0,1fr) 90px 76px 60px';

export function UsagePage({ usage, loading, error, onReload, onConfigurePrices, unpricedModels = [], providers = [] }: Props) {
  /*
    不再写一遍「调用统计」这个标题：它是这一页的名字，外层 `.ov-hd h1`
    已经写着了。同一个词上下叠两遍，用户会以为下面是另一块内容。

    数据来源那句留着，但改成 `.note`——它是一条要一直看得见的口径说明
    （数字是上游返回的真实 usage，不是本地估算），不是标题的副标。
  */
  return <section className="sec" aria-label="调用统计">
    <p className="note">
      数字来自每次调用后 Provider 返回的真实 usage，不是本地估算。
    </p>

    <div className="section-body">
      {/*
        不再渲染后端的 `usage.message`。它只有三种形态，三种在这一页都已经
        有更准的说法，并排放会让同一件事说两遍（实测这一屏上「金额被低估」
        出现了三次：这里、费用卡的注、下面那段 .warning）：

        - run_count == 0 →「还没有模型调用记录…」：下面的空态已经说了，
          而且多说了一句下一步做什么。
        - without_cost   →「…金额被低估；在设置里…」：与下面那段 .warning
          同义，而 .warning 指的是真实页名「模型管理」，后端说的「设置里」
          在这个界面上找不到对应的东西。
        - 其余           →「共 N 次调用。」：就是上面那张「调用次数」卡。

        后端那句仍然是接口契约的一部分，只是这一屏不需要转述它。
      */}
      <div className="actions">
        <button type="button" className="btn small" disabled={loading} onClick={onReload}>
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
        {/*
          三个头条数字走设计稿的 `.metric` 卡片（mockup.css:897 起），不再和
          输入/输出/缓存/失败/重试挤在同一个 <dl> 里——那样九个数字一样大，
          「一共花了多少」和「重试了几次」看起来同等重要。

          这一页在 MkScope 内，所以 `.metric` 命中的是 mockup.css 那份
          （`.mk .metric`，0,2,0）而不是 stats.css 那份（0,1,0）。两份是同一份
          设计稿的移植，取哪份都对，但要知道取的是哪份。

          标题不写设计稿的「本月」：这份 usage 是全量而非当月，照抄那个词
          就是在标签上说谎。
        */}
        <div className="metric-grid">
          <div className="metric">
            <div className="metric-label">Token 合计</div>
            <div className="metric-value">{usage.total_tokens.toLocaleString('zh-CN')}</div>
            <div className="metric-note neutral">无预算上限</div>
          </div>
          <div className="metric">
            <div className="metric-label">费用合计</div>
            <div className={`metric-value${usage.cost_is_partial ? ' is-text' : ''}`}>
              {usage.cost_is_partial ? '费用未完整计价' : formatCost(usage.cost)}
            </div>
            {/*
              金额不完整时这条必须是警示色而不是中性色：卡片里的数字最显眼，
              而它偏低——用中性色等于默认它是准的。
            */}
            <div className={`metric-note ${usage.cost_is_partial ? 'warn' : 'neutral'}`}>
              {usage.cost_is_partial ? `已知费用 $${formatCost(usage.cost)} · ${usage.runs_without_cost} 次未计价` : '按已配置价格统计'}
            </div>
          </div>
          <div className="metric">
            <div className="metric-label">调用次数</div>
            <div className="metric-value">{usage.run_count.toLocaleString('zh-CN')}</div>
            {usage.failed_runs > 0 && <div className="metric-note warn">
              其中 {usage.failed_runs} 次失败
            </div>}
          </div>
        </div>

        {/* 明细：上面三张卡已经承担了「总量」，这里只留分解量。 */}
        <dl className="mc-usage-totals">
          <div><dt>输入</dt><dd>{usage.input_tokens.toLocaleString('zh-CN')}</dd></div>
          <div><dt>输出</dt><dd>{usage.output_tokens.toLocaleString('zh-CN')}</dd></div>
          {usage.cached_tokens > 0 && <div>
            <dt>命中缓存</dt>
            <dd>{usage.cached_tokens.toLocaleString('zh-CN')}</dd>
          </div>}
          {usage.retry_count > 0 && <div>
            <dt>重试次数</dt><dd>{usage.retry_count}</dd>
          </div>}
        </dl>

        {usage.cost_is_partial && <div className="warning model-missing-prices">
          <p>
          有 {usage.runs_without_cost} 次调用未计价，已知费用不代表总花费。
          {onConfigurePrices && <button type="button" className="btn small" onClick={() => onConfigurePrices()}>补充模型价格</button>}
          </p>
          {unpricedModels.length > 0 && <p>当前缺少价格的模型：</p>}
          {unpricedModels.length > 0 && <ul>
            {unpricedModels.map(model => <li key={model.model_config_id}>
              <span>{providers.find(provider => provider.provider_id === model.provider_id)?.display_name ?? '服务商'} · {model.display_name ?? model.wire_model_id}</span>
              <span>{model.price_input_per_1m === null ? '缺输入价格' : ''}{model.price_input_per_1m === null && model.price_output_per_1m === null ? '、' : ''}{model.price_output_per_1m === null ? '缺输出价格' : ''}</span>
              {onConfigurePrices && <button type="button" className="btn small" onClick={() => onConfigurePrices(model.model_config_id)}>
                配置 {model.display_name ?? model.wire_model_id} 的价格
              </button>}
            </li>)}
          </ul>}
          <p className="hint">价格保存后用于后续调用计价；已有未计价记录仍会保留。</p>
        </div>}

        {usage.by_agent.length > 0 && <>
          {/*
            按 Agent 是这一页的主表：用户来模型中心是为了调配置，
            「哪个槽位在烧钱」「哪个模型老失败」才是他要的答案。

            结构换成设计稿的 `.rtbl` 栅格（稿 2466-2471）。同一屏的模型路由与
            红线管理都是这一套，这两张表原来用本项目的 `.data-table`——两套表格
            画法并存，行高、边框、表头底色都不一样，翻页时会以为换了个界面。

            比稿多四列（能力槽位 / 模型 / 失败 / 平均耗时）。稿只有四列
            （Agent/调用/Token/费用），但它自己在下面那句 hint 里写着「按 Agent
            聚合需要新写 SQL，目前没有任何聚合查询」——它画的是还没有的数据。
            这里的接口已经把这几列都返回了，而它们正是这一页的用处：
            哪个槽位在烧钱、哪个模型老失败。有真数据的列不删。
          */}
          <h3 className="sec-h" id="usage-by-agent">按 Agent</h3>
          <div className="rtbl" role="table" aria-labelledby="usage-by-agent">
            <div className="rrow head" role="row" style={{ gridTemplateColumns: AGENT_COLS }}>
              <span role="columnheader">Agent</span>
              <span role="columnheader">能力槽位</span>
              <span role="columnheader">模型</span>
              <span role="columnheader">Token</span>
              <span role="columnheader">费用</span>
              <span role="columnheader">调用</span>
              <span role="columnheader">失败</span>
              <span role="columnheader">平均耗时</span>
            </div>
            {usage.by_agent.map(row => <div
              className="rrow"
              role="row"
              key={`${row.agent_id}-${row.capability_slot}`}
              style={{ gridTemplateColumns: AGENT_COLS }}
            >
              <span role="cell">{row.agent_id}</span>
              {/*
                槽位名与 wire ID 用 `.mono` 而不是 `.slug`：`.rrow .slug` 是
                10px + `--faint`（mockup.css:445），那是给「主标下面的副行」
                准备的；这两列自己就是主内容，用副行的样式会读不清。
                wire model ID 原样显示（原则 15、16）。
              */}
              <span role="cell" className="mono">{row.capability_slot}</span>
              <span role="cell" className="mono">{row.model_name ?? '—'}</span>
              <span role="cell" className="mono">
                {(row.input_tokens + row.output_tokens).toLocaleString('zh-CN')}
              </span>
              <span role="cell" className="mono">{formatCost(row.cost)}</span>
              <span role="cell" className="mono">{row.run_count}</span>
              {/* 失败数为 0 时显示 —，不显示 0：一列 0 会把视线引到没问题的地方。 */}
              <span role="cell" className={`mono${row.failed_runs > 0 ? ' op-error' : ''}`}>
                {row.failed_runs > 0 ? row.failed_runs : '—'}
              </span>
              <span role="cell" className="mono">
                {row.avg_latency_ms > 0 ? `${Math.round(row.avg_latency_ms)} ms` : '—'}
              </span>
            </div>)}
          </div>
        </>}

        {usage.by_day.length > 0 && <>
          <h3 className="sec-h" id="usage-by-day">按天</h3>
          <div className="rtbl" role="table" aria-labelledby="usage-by-day">
            <div className="rrow head" role="row" style={{ gridTemplateColumns: DAY_COLS }}>
              <span role="columnheader">日期</span>
              <span role="columnheader">Token</span>
              <span role="columnheader">费用</span>
              <span role="columnheader">调用</span>
            </div>
            {usage.by_day.map(row => <div
              className="rrow"
              role="row"
              key={row.day}
              style={{ gridTemplateColumns: DAY_COLS }}
            >
              <span role="cell" className="mono">{row.day}</span>
              <span role="cell" className="mono">
                {(row.input_tokens + row.output_tokens).toLocaleString('zh-CN')}
              </span>
              <span role="cell" className="mono">{formatCost(row.cost)}</span>
              <span role="cell" className="mono">{row.run_count}</span>
            </div>)}
          </div>
        </>}
      </>}
    </div>
  </section>;
}
