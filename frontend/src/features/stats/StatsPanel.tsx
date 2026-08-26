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
 */

import { StateBlock } from '@/components/StateBlock';
import { usePanelData } from '@/hooks/usePanelData';
import { fetchProjectStats } from '@/services/statsClient';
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

const SEVERITY_LABEL: Record<string, string> = {
  blocker: '阻断',
  major: '重要',
  minor: '次要',
};

/** 审校意见类别的中文名。键与 `findings.category` 的 CHECK 取值一致。 */
const CATEGORY_LABEL: Record<string, string> = {
  logic: '逻辑',
  character: '人物',
  pacing: '节奏',
  style: '文风',
  fact: '事实',
  redline: '红线',
  ai_style: 'AI 味',
  naming: '命名',
};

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
      action={<button type="button" className="btn-primary btn-sm" onClick={reload}>重试</button>}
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
        ? <button type="button" className="btn-primary btn-sm" onClick={onOpenWizard}>写第一章</button>
        : undefined}
    />;
  }

  /*
    `mk` 让这一屏套用设计稿原样的 `.metric-grid` / `.metric` /
    `.metric-label` / `.metric-value` / `.metric-note`——类名本来就与
    设计稿一致，加上作用域标记即可，不必再维护 stats.css 里那套近似值。
  */
  return <div className="mk stats-panel">
    {/* 总结句放最前：一屏数字之前先给一句人话结论。 */}
    <p className="notice" role="status">{data.message}</p>

    {/* ── 写作链路 ────────────────────────────────────────────── */}
    <section className="section-card">
      <div className="section-head">
        <h3>写作</h3>
        <p className="section-desc">{writing.note}</p>
      </div>
      <div className="section-body">
        <div className="metric-grid">
          <div className="metric">
            <div className="metric-label">总字数</div>
            <MetricValue value={num(writing.committed_words)} empty="—" />
            <div className="metric-note">已提交入库的正文</div>
          </div>

          <div className="metric">
            <div className="metric-label">章节完成率</div>
            <MetricValue
              value={writing.chapter_completion_ratio === null
                ? null
                : pct(writing.chapter_completion_ratio)}
              empty="还没有章节"
            />
            <div className="metric-note">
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
            <div className="metric-note">
              近 {writing.window_days} 天里有产出的 {writing.active_day_count} 天平均
            </div>
          </div>

          <div className="metric">
            <div className="metric-label">连续写作</div>
            <MetricValue
              value={writing.streak_days > 0 ? `${writing.streak_days} 天` : null}
              empty="今天与昨天都没有产出"
            />
            <div className="metric-note">{writing.streak_note}</div>
          </div>
        </div>

        {/* 目标总字数是用户自己填的，没填就不画进度——不假装 0%。 */}
        {writing.progress_ratio !== null && writing.target_total_words !== null && (
          <div className="dist-row" style={{ marginTop: 'var(--s3)' }}>
            <span className="dist-label">目标进度</span>
            <div className="dist-track">
              <div
                className="dist-fill"
                style={{ width: pct(writing.progress_ratio) }}
                role="img"
                aria-label={`已完成目标总字数的 ${pct(writing.progress_ratio)}`}
              />
            </div>
            <span className="dist-count">{pct(writing.progress_ratio)}</span>
          </div>
        )}
        {writing.progress_ratio === null && (
          <p className="hint" style={{ marginTop: 'var(--s2)' }}>
            没填目标总字数，所以不显示进度条。在项目设置里填了之后这里会出现。
          </p>
        )}

        {writing.avg_chapter_words !== null && (
          <p className="hint" style={{ marginTop: 'var(--s2)' }}>
            平均每章 {num(writing.avg_chapter_words)} 字（只按已入库的章算）。
          </p>
        )}
      </div>
    </section>

    {/* ── 日产出 ──────────────────────────────────────────────── */}
    <section className="section-card">
      <div className="section-head">
        <h3>近 {writing.window_days} 天产出</h3>
        <p className="section-desc">
          缺一根柱子就是那天没有正文落库。向下的黄柱是净删字——那天在精简，不是没写。
        </p>
      </div>
      <div className="section-body">
        {writing.daily_output.length === 0
          ? <StateBlock
            type="empty"
            size="mini"
            title="这个窗口内还没有正文落库"
            description="草稿不进版本记录，所以在编辑器里写但还没提交的内容不出现在这里。"
          />
          : <DailyChart days={writing.daily_output} />}
      </div>
    </section>

    {/* ── 审校链路 ────────────────────────────────────────────── */}
    <section className="section-card">
      <div className="section-head">
        <h3>审校</h3>
        <p className="section-desc">{review.note}</p>
      </div>
      <div className="section-body">
        {review.finding_total === 0
          ? <StateBlock
            type="empty"
            size="mini"
            title="还没有审校记录"
            description="这个项目还没跑过审校，所以没有意见可以统计。这不等于「零问题」。"
          />
          : <>
            <div className="metric-grid">
              <div className="metric">
                <div className="metric-label">审校意见</div>
                <MetricValue value={num(review.finding_total)} empty="—" />
                <div className="metric-note">
                  覆盖 {num(review.reviewed_chapter_count)} 章
                </div>
              </div>
              <div className="metric">
                <div className="metric-label">已解决比例</div>
                <MetricValue
                  value={review.resolved_ratio === null ? null : pct(review.resolved_ratio)}
                  empty="还没有意见"
                />
                <div className="metric-note">
                  已解决 {num(review.resolved_count)} · 未解决 {num(review.unresolved_count)}
                </div>
              </div>
              <div className="metric">
                <div className="metric-label">未解决阻断项</div>
                <MetricValue value={num(review.unresolved_blocker_count)} empty="—" />
                {/* 阻断项是门禁（规格 17.2），有就得处理，所以标黄。 */}
                <div className={`metric-note${review.unresolved_blocker_count > 0 ? ' is-warn' : ''}`}>
                  {review.unresolved_blocker_count > 0 ? '提交前必须处理' : '没有卡住提交的意见'}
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
                <div className="metric-note">平均 · 最高 {review.max_revision_round} 轮</div>
              </div>
            </div>

            <h4 className="group-label" style={{ margin: 'var(--s4) 0 var(--s2)' }}>按严重度</h4>
            {Object.entries(review.by_severity).map(([severity, count]) => (
              <DistRow
                key={severity}
                label={SEVERITY_LABEL[severity] ?? severity}
                count={count}
                total={review.finding_total}
                fillClass={`is-${severity}`}
              />
            ))}

            {Object.keys(review.by_category).length > 0 && <>
              <h4 className="group-label" style={{ margin: 'var(--s4) 0 var(--s2)' }}>按类别</h4>
              {Object.entries(review.by_category).map(([category, count]) => (
                <DistRow
                  key={category}
                  label={CATEGORY_LABEL[category] ?? category}
                  count={count}
                  total={review.finding_total}
                />
              ))}
            </>}
          </>}
      </div>
    </section>

    {/* ── 修订接受率（9d） ────────────────────────────────────── */}
    <section className="section-card">
      <div className="section-head">
        <h3>AI 改写的处置</h3>
        <p className="section-desc">{revision.note}</p>
      </div>
      <div className="section-body">
        {revision.patch_total === 0
          ? <StateBlock
            type="empty"
            size="mini"
            title="还没有 AI 改写记录"
            description="跑过修订之后，这里会显示你接受了多少、拒绝了多少。"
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
              <div className="metric-note">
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
              <div className="metric-note">只留下了其中一些编辑</div>
            </div>
            <div className="metric">
              <div className="metric-label">已拒绝</div>
              <MetricValue value={num(revision.rejected_count)} empty="—" />
              {revision.pending_count > 0 && (
                <div className="metric-note is-warn">
                  另有 {num(revision.pending_count)} 次等你处置
                </div>
              )}
            </div>
          </div>}
      </div>
    </section>

    {/* ── 刻意不提供的指标 ────────────────────────────────────── */}
    <section className="section-card">
      <div className="section-head">
        <h3>这里没有的数，与为什么</h3>
        <p className="section-desc">
          不编造没有数据源的指标。下面每一条都说明是「算不出来」还是「有意不放在这一屏」。
        </p>
      </div>
      <div className="section-body">
        <ul className="stats-unavailable">
          {data.unavailable.map(item => (
            <li key={item.metric}>
              <span className="metric-name">{item.metric}</span>
              <span className="metric-reason">{item.reason}</span>
            </li>
          ))}
        </ul>
        {onOpenUsage != null && (
          <div className="actions" style={{ marginTop: 'var(--s3)' }}>
            <button type="button" className="btn-sm" onClick={onOpenUsage}>
              去看 token 与费用
            </button>
          </div>
        )}
      </div>
    </section>
  </div>;
}

/**
 * 日产出柱图。
 *
 * 高度按窗口内绝对值最大的一天归一化。用绝对值而不是最大正值：否则某天
 * 净删了很多字时，那根负柱会画出容器。
 */
function DailyChart({ days }: { days: { day: string; words: number }[] }) {
  const peak = Math.max(...days.map(item => Math.abs(item.words)), 1);

  return <>
    <div className="output-chart">
      {days.map(item => {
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
    <div className="output-axis">
      <span>{days[0]?.day}</span>
      <span>{days[days.length - 1]?.day}</span>
    </div>
  </>;
}

/** 一行分布条。数值在右侧文字列给出，柱长只是辅助。 */
function DistRow({
  label, count, total, fillClass,
}: { label: string; count: number; total: number; fillClass?: string }) {
  const ratio = total > 0 ? count / total : 0;
  return <div className="dist-row">
    <span className="dist-label">{label}</span>
    <div className="dist-track">
      <div
        className={`dist-fill${fillClass != null ? ` ${fillClass}` : ''}`}
        style={{ width: `${ratio * 100}%` }}
      />
    </div>
    <span className="dist-count">{count.toLocaleString('zh-CN')}</span>
  </div>;
}
