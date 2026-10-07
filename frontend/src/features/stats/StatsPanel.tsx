/**
 * 数据统计（交接文档阶段 9，mockup `#scrStats`）。
 *
 * ## 这一屏回答「我写了多少」，不回答「我花了多少钱」
 *
 * token / 费用 / 调用次数在模型配置的「调用统计」里（`navDestinations.ts`
 * 边界 3）。放一屏会让作者每次想看进度都先看见一堆基础设施数字，
 * 而这两件事的使用时机完全不同。屏内有一句话指路，不让用户以为功能没做。
 *
 * ## 口径全部由后端下发
 *
 * `writing.note` / `streak_note` / `unavailable[].reason` 都是后端的中文说明，
 * 这里只负责显示。不在组件里另写一套措辞——两处各自演化之后，界面上的
 * 说法就会和后端实际算的东西对不上，而这种错没有任何测试能自动发现。
 *
 * ## 「算不出来」与「是 0」必须分开
 *
 * 所有比率字段可空：null 是「还没有数据」，0 是「确实是零」。
 * 混成一个 0% 会让用户以为「我的通过率是 0」，而事实是还没审过。
 * 所以每个可空值都走 `metricValue()`，null 显示成一句说明而不是数字。
 *
 * ## mockup 的黄条已经过期，这里不照抄
 *
 * mockup 写「AI 生成字数 / 人工修改字数 / 审核通过率算不出来」。前两项确实
 * 算不出（那是刻意的设计决定，见后端 `StatsUnavailable`），但审校数据现在是
 * 实的：`findings` 与 `revision_patches` 都在，所以已解决比例与修订接受率
 * 照实给出。清单由后端下发，不在这里硬编码。
 *
 * ## 类名一律取设计稿的，不另造近似品
 *
 * `.sec` / `.sec-h` / `.sec-desc`（分节）、`.note`（说明块）、
 * `.dim` + `.mini-bar`（标签+条+数值一行）、`.metric*`（指标卡）都在
 * mockup.css 里定义好了。此前这一屏用的是自造的 `.section-card` /
 * `.dist-row` / `.notice`——数值各差一两像素、灰色各差一档，单看都「差不多」，
 * 叠起来就是「整屏都不对」，而且没有任何测试能发现两边在分叉。
 *
 * 唯一保留自造类的地方是日产出柱图（`.output-*`）：设计稿的统计屏没有柱图，
 * mockup.css 里也没有可复用的图形类，只有 `.mini-bar` 那种单条比例条。
 *
 * 设计稿的统计屏只有四张指标卡加两句说明，是演示稿的简化。审校与修订那几节
 * 背后是库里真有的数据（`findings` / `revision_patches`），按设计稿砍掉等于
 * 删功能，所以保留内容、只换外壳类名。
 */

import { StateBlock } from '@/components/StateBlock';
import {
  FINDING_SEVERITY_COLOR, findingCategoryLabel, findingSeverityLabel,
} from '@/features/inspector/findingLabels';
import { usePanelData } from '@/hooks/usePanelData';
import { fetchProjectStats } from '@/services/statsClient';
import type { FindingSeverity } from '@/types/inspector';
import type { StatsResponse } from '@/types/stats';

interface Props {
  projectId: string;
  /** 去写第一章。空态时的下一步动作。 */
  onOpenWizard?: (() => void) | undefined;
  /** 去模型配置看 token 与费用。 */
  onOpenUsage?: (() => void) | undefined;
}

/** 千分位。统计屏的数字动辄六位，不分组读不出量级。 */
const num = (value: number) => value.toLocaleString('zh-CN');

/** 百分比。保留一位小数——章节完成率经常是 7.0% 这种量级，取整会变成 7%。 */
const pct = (ratio: number) => `${(ratio * 100).toFixed(1)}%`;

/**
 * 可空数值的显示。
 *
 * null 走 `.is-empty`：压暗、缩小，读起来是一句说明而不是一个数。
 * 这样「还没有数据」在一屏数字里不会被误读成某个真实的值。
 */
function MetricValue({ value, empty }: { value: string | null; empty: string }) {
  if (value === null) return <div className="metric-value is-empty">{empty}</div>;
  return <div className="metric-value">{value}</div>;
}

/*
 * 严重度与类别的文案、配色来自共用表。
 *
 * 这一屏原来写的是 阻断 / 重要 / 次要，与审阅坞和状态矩阵都不一样——
 * 同一条意见在三屏上三个名字。取值以后端为准，理由见 `findingLabels.ts`。
 *
 * 条色那句原注释说的仍然成立（红=拦住你的、黄=要处理的、灰=可以放着的，
 * 未知取值不给色、落回 `.mini-bar span` 的默认色，不猜），只是表挪走了。
 */

export function StatsPanel({ projectId, onOpenWizard, onOpenUsage }: Props) {
  const { data, loading, error, reload } = usePanelData<StatsResponse>(
    () => fetchProjectStats(projectId),
    [projectId],
    '读取统计失败。',
  );

  if (loading && data === null) {
    return <StateBlock type="loading" title="正在汇总统计……" />;
  }

  if (error !== null) {
    return <StateBlock
      type="error"
      title="读不到统计"
      description={<>统计是按章节实时汇总出来的，<b>不单独存储</b>，所以读不到只是这次请求没成功，
        没有任何数据丢失。重试即可。</>}
      nextStep="如果一直失败，去控制台看运行日志里的请求记录。"
      action={<button type="button" className="btn small primary" onClick={reload}>重试</button>}
      detail={error}
    />;
  }

  if (data === null) return null;

  const { writing, review, revision } = data;

  /* 一章都没有：统计无从计算。说明为什么，并给出下一步。 */
  if (writing.chapter_count === 0) {
    return <StateBlock
      type="empty"
      title="还没有可统计的数据"
      description={data.message}
      nextStep="写下第一章之后，这里会开始有产出曲线。注意这一页是「我写了多少」，不是 token 与费用。"
      action={onOpenWizard != null
        ? <button type="button" className="btn small primary" onClick={onOpenWizard}>写第一章</button>
        : undefined}
    />;
  }

  /* `mk` 让这一屏落进设计稿的作用域，下面的类名全部出自 mockup.css。 */
  return <div className="mk stats-panel">
    {/* 总结句放最前：一屏数字之前先给一句人话结论。 */}
    <p className="note" role="status">{data.message}</p>

    {/* ── 写作链路 ────────────────────────────────────────────── */}
    <section className="sec">
      <h3 className="sec-h">写作</h3>
      <p className="sec-desc">{writing.note}</p>
      <div className="metric-grid">
        <div className="metric">
          <div className="metric-label">总字数</div>
          <MetricValue value={num(writing.committed_words)} empty="—" />
          <div className="metric-note neutral">已提交入库的正文</div>
        </div>

        <div className="metric">
          <div className="metric-label">章节完成率</div>
          <MetricValue
            value={writing.chapter_completion_ratio === null
              ? null
              : pct(writing.chapter_completion_ratio)}
            empty="还没有章节"
          />
          <div className="metric-note neutral">
            {num(writing.committed_chapter_count)} / {num(writing.chapter_count)} 章入库
          </div>
        </div>

        <div className="metric">
          <div className="metric-label">日均产出</div>
          <MetricValue
            value={writing.avg_daily_words === null ? null : num(writing.avg_daily_words)}
            empty="还没有产出记录"
          />
          {/*
            除数是「有产出的天数」而不是窗口长度。这两个算法差别很大
            （隔天写一次的人，后者会腰斩），所以把除数写在界面上。
          */}
          <div className="metric-note neutral">
            近 {writing.window_days} 天里有产出的 {writing.active_day_count} 天平均
          </div>
        </div>

        <div className="metric">
          <div className="metric-label">连续写作</div>
          <MetricValue
            value={writing.streak_days > 0 ? `${writing.streak_days} 天` : null}
            empty="今天与昨天都没有产出"
          />
          <div className="metric-note neutral">{writing.streak_note}</div>
        </div>
      </div>

      {/* 目标总字数是用户自己填的，没填就不画进度——不假装 0%。 */}
      {writing.progress_ratio !== null && writing.target_total_words !== null && (
        <DimRow
          label="目标进度"
          ratio={writing.progress_ratio}
          value={pct(writing.progress_ratio)}
          color="var(--purple)"
          barLabel={`已完成目标总字数的 ${pct(writing.progress_ratio)}`}
        />
      )}
      {writing.progress_ratio === null && (
        <p className="hint" style={{ marginTop: 8 }}>
          没填目标总字数，所以不显示进度条。在项目设置里填了之后这里会出现。
        </p>
      )}

      {writing.avg_chapter_words !== null && (
        <p className="hint" style={{ marginTop: 8 }}>
          平均每章 {num(writing.avg_chapter_words)} 字（只按已入库的章算）。
        </p>
      )}
    </section>

    {/* ── 日产出 ──────────────────────────────────────────────── */}
    <section className="sec">
      <h3 className="sec-h">近 {writing.window_days} 天产出</h3>
      <p className="sec-desc">
        缺一根柱子就是那天没有正文落库。向下的黄柱是净删字——那天在精简，不是没写。
      </p>
      {writing.daily_output.length === 0
        ? <StateBlock
          type="empty"
          size="mini"
          title="这个窗口内还没有正文落库"
          description="草稿不进版本记录，所以在编辑器里写但还没提交的内容不出现在这里。"
          nextStep="在写作区保存正文（不是草稿），或者走确认本章的流程，这根柱子就会出现。"
        />
        : <DailyChart
          startDay={writing.window_start}
          endDay={writing.window_end}
          days={writing.daily_output}
        />}
    </section>

    {/* ── 审校链路 ────────────────────────────────────────────── */}
    <section className="sec">
      <h3 className="sec-h">历史审校统计</h3>
      <p className="sec-desc">{review.note}</p>
      {review.finding_total === 0
        ? <StateBlock
          type="empty"
          size="mini"
          title={(review.review_run_count ?? 0) > 0 ? '有历史审校记录，暂无可统计意见' : '还没有审校记录'}
          description={(review.review_run_count ?? 0) > 0 ? `可统计的历史记录包含 ${review.review_run_count} 次审稿，覆盖 ${review.reviewed_chapter_count} 章。改稿后需在审阅面板确认当前稿是否已审，不能据此判断当前稿没有问题。` : '这个项目没有可统计的审校记录。这不等于「零问题」。'}
          nextStep="生成一章正文后审校会自动跟着跑；也可以在右栏「审阅」里对当前章单独发起。"
        />
        : <>
          <div className="metric-grid">
            <div className="metric">
              <div className="metric-label">审校意见</div>
              <MetricValue value={num(review.finding_total)} empty="—" />
              <div className="metric-note neutral">
                覆盖 {num(review.reviewed_chapter_count)} 章
              </div>
            </div>
            <div className="metric">
              <div className="metric-label">已解决比例</div>
              <MetricValue
                value={review.resolved_ratio === null ? null : pct(review.resolved_ratio)}
                empty="还没有意见"
              />
              <div className="metric-note neutral">
                已解决 {num(review.resolved_count)} · 未解决 {num(review.unresolved_count)}
              </div>
            </div>
            <div className="metric">
              <div className="metric-label">记录中的未解决阻断项</div>
              <MetricValue value={num(review.unresolved_blocker_count)} empty="—" />
              {/* 历史阻断项只提示去审阅核对，不能用统计计数代替当前稿提交门禁。 */}
              <div className={`metric-note ${review.unresolved_blocker_count > 0 ? 'warn' : 'neutral'}`}>
                {review.unresolved_blocker_count > 0 ? '到审阅面板核对当前稿意见' : '历史记录中没有未解决阻断项'}
              </div>
            </div>
            <div className="metric">
              <div className="metric-label">修订轮次</div>
              <MetricValue
                value={review.avg_revision_round === null
                  ? null
                  : review.avg_revision_round.toFixed(1)}
                empty="还没有修订"
              />
              <div className="metric-note neutral">平均 · 最高 {review.max_revision_round} 轮</div>
            </div>
          </div>

          <h4 className="sec-h" style={{ margin: '18px 0 9px' }}>按严重度</h4>
          {Object.entries(review.by_severity).map(([severity, count]) => (
            <DimRow
              key={severity}
              label={findingSeverityLabel(severity)}
              ratio={review.finding_total > 0 ? count / review.finding_total : 0}
              color={FINDING_SEVERITY_COLOR[severity as FindingSeverity]}
              value={num(count)}
            />
          ))}

          {Object.keys(review.by_category).length > 0 && <>
            <h4 className="sec-h" style={{ margin: '18px 0 9px' }}>按类别</h4>
            {Object.entries(review.by_category).map(([category, count]) => (
              <DimRow
                key={category}
                label={findingCategoryLabel(category)}
                ratio={review.finding_total > 0 ? count / review.finding_total : 0}
                value={num(count)}
              />
            ))}
          </>}
        </>}
    </section>

    {/* ── 修订接受率（9d） ────────────────────────────────────── */}
    <section className="sec">
      <h3 className="sec-h">AI 改写的处置</h3>
      <p className="sec-desc">{revision.note}</p>
      {revision.patch_total === 0
        ? <StateBlock
          type="empty"
          size="mini"
          title="还没有 AI 改写记录"
          description="跑过修订之后，这里会显示你接受了多少、拒绝了多少。"
          nextStep="在正文里选一段用改写、扩写或润色，产出的修订会进「修订记录」等你逐条处置。"
        />
        : <div className="metric-grid">
          <div className="metric">
            <div className="metric-label">接受率</div>
            <MetricValue
              value={revision.acceptance_ratio === null
                ? null
                : pct(revision.acceptance_ratio)}
              empty="还没有处置过"
            />
            <div className="metric-note neutral">
              已处置 {num(revision.decided_count)} 次改写
            </div>
          </div>
          <div className="metric">
            <div className="metric-label">全部接受</div>
            <MetricValue value={num(revision.accepted_count)} empty="—" />
          </div>
          <div className="metric">
            <div className="metric-label">部分接受</div>
            <MetricValue value={num(revision.partial_count)} empty="—" />
            <div className="metric-note neutral">只留下了其中一些编辑</div>
          </div>
          <div className="metric">
            <div className="metric-label">已拒绝</div>
            <MetricValue value={num(revision.rejected_count)} empty="—" />
            {revision.pending_count > 0 && (
              <div className="metric-note warn">
                另有 {num(revision.pending_count)} 次等你处置
              </div>
            )}
          </div>
        </div>}
    </section>

    {/* ── 刻意不提供的指标 ────────────────────────────────────── */}
    <section className="sec">
      <h3 className="sec-h">这里没有的数，与为什么</h3>
      <p className="sec-desc">
        不编造没有数据源的指标。下面每一条都说明是「算不出来」还是「有意不放在这一屏」。
      </p>
      {/*
        每条走设计稿的 `.note`：左侧一道竖条 + 淡底，正是「这是一段说明」的
        写法。此前是自造的 `.stats-unavailable li`（四边灰边框），在一屏
        指标卡里反而更像一张失败的卡片。
      */}
      <ul style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        {data.unavailable.map(item => (
          <li key={item.metric}>
            <p className="note">
              <b>{item.metric}</b>：{item.reason}
            </p>
          </li>
        ))}
      </ul>
      {/*
        这里原来挂着 `.acts`，但设计稿的 `.acts` 只在三个父级下有定义
        （`.ov-hd` / `.errow` / `.state-box`），这个 `<section>` 不是其中任何一个，
        那个类名一条规则都匹配不上。真正在起作用的一直是旁边的内联 marginTop。
        留着一个不生效的类名，下一个人会以为间距是它给的。
      */}
      {onOpenUsage != null && (
        <div style={{ marginTop: 14 }}>
          <button type="button" className="btn small" onClick={onOpenUsage}>
            去看 token 与费用
          </button>
        </div>
      )}
    </section>
  </div>;
}

/**
 * 把窗口铺成一格一天，再把有产出的天填进去。
 *
 * 后端只下发有产出记录的那些天（不补零，因为「净写 0 字」与「没碰过正文」
 * 是两件事）。但图必须按**整个窗口**排格子，否则「缺一根柱子就是那天没写」
 * 这句话是假的——只画存在的天，缺口永远不会出现。
 *
 * 实测过后果：只有一天有产出时，`.output-col{flex:1 0 8px}` 让那唯一一根柱子
 * 撑满 1576px，屏幕上是一个通幅 1576×80 的紫色实心块，读起来像渲染坏了。
 *
 * 日期一律按字符串算，不进 `Date`：`window_start` 是服务端的本地日期，
 * 用 `new Date('2026-08-27')` 会按 UTC 解析，再取本地日期就可能退一天。
 */
function buildWindow(
  startDay: string, endDay: string, days: { day: string; words: number }[],
): { day: string; words: number | null }[] {
  const known = new Map(days.map(item => [item.day, item.words]));
  const slots: { day: string; words: number | null }[] = [];

  /* UTC 递日：只做「加一天」的算术，不涉及时区换算，所以不会偏。 */
  const cursor = new Date(`${startDay}T00:00:00Z`);
  const end = new Date(`${endDay}T00:00:00Z`);
  /* 上限兜底：端点异常时不至于转成死循环。 */
  for (let guard = 0; cursor <= end && guard < 400; guard++) {
    const day = cursor.toISOString().slice(0, 10);
    slots.push({ day, words: known.get(day) ?? null });
    cursor.setUTCDate(cursor.getUTCDate() + 1);
  }
  return slots;
}

/**
 * 日产出柱图。
 *
 * 高度按窗口内绝对值最大的一天归一化。用绝对值而不是最大正值：否则某天
 * 净删了很多字时，那根负柱会画出容器。
 */
function DailyChart({ startDay, endDay, days }: {
  startDay: string;
  endDay: string;
  days: { day: string; words: number }[];
}) {
  const slots = buildWindow(startDay, endDay, days);
  const peak = Math.max(...days.map(item => Math.abs(item.words)), 1);

  return <>
    <div className="output-chart">
      {slots.map(item => {
        /* 那天没有记录：格子占位、不画柱子。缺口本身就是信息。 */
        if (item.words === null) {
          return <div className="output-col" key={item.day} title={`${item.day}：没有正文落库`} />;
        }
        const negative = item.words < 0;
        const height = `${Math.max(2, (Math.abs(item.words) / peak) * 100)}%`;
        return (
          <div
            key={item.day}
            className={`output-col${negative ? ' is-negative' : ''}`}
            /* 图形无文字，title 让鼠标悬停能读到具体数值。 */
            title={`${item.day}：${negative ? '' : '+'}${item.words.toLocaleString('zh-CN')} 字`}
          >
            <div
              className={`output-bar${negative ? ' is-negative' : ''}`}
              style={{ height }}
              role="img"
              aria-label={`${item.day} ${negative ? '净减少' : '新增'} ${Math.abs(item.words)} 字`}
            />
          </div>
        );
      })}
    </div>
    {/* 轴标是窗口两端，不是数据两端——后者会让 30 天的图标成只有一天。 */}
    <div className="output-axis">
      <span>{startDay}</span>
      <span>{endDay}</span>
    </div>
  </>;
}

/**
 * 一行「标签 + 比例条 + 数值」，即设计稿的 `.dim` + `.mini-bar`。
 *
 * 数值始终在右侧以文字给出，条长只是辅助——条本身不承载精确信息，
 * 也不单靠颜色区分严重度（product-ui.md §9）。
 *
 * `color` 走 inline style 覆盖 `.mini-bar span` 的默认青色，这是设计稿自己的
 * 做法（见 mockup 第 1918 / 3206 行），比再定义三个 `.is-*` 修饰类更贴近原稿。
 */
function DimRow({
  label, ratio, value, color, barLabel,
}: {
  label: string;
  ratio: number;
  value: string;
  color?: string | undefined;
  barLabel?: string | undefined;
}) {
  return <div className="dim">
    {/* 设计稿用 <label>，但这里不关联任何控件，用 <span> 才是正确语义。 */}
    <span className="dim-lbl">{label}</span>
    <div className="mini-bar">
      <span
        style={{ width: `${ratio * 100}%`, ...(color != null ? { background: color } : {}) }}
        {...(barLabel != null ? { role: 'img', 'aria-label': barLabel } : {})}
      />
    </div>
    <em>{value}</em>
  </div>;
}
