/**
 * 上下文报告（设计稿 `#scrContext`，第 3700–3902 行）。
 *
 * ## 这一页回答的问题
 *
 * 「这次生成，AI 到底读到了什么。」排查「AI 怎么忘了第 12 章的设定」时先看这里。
 *
 * ## 「你引用的」与「实际注入的」必须分开
 *
 * 只显示 @标签会给虚假安全感：用户看见标签在，就以为整章都进去了，
 * 实际可能只截进去一部分。所以最值钱的是裁剪告警——规格 11.4 明文要求
 * 「任何裁剪必须记录到 `truncated_sources`，并在 UI 可见」。
 *
 * ## 完整注入顺序要显示，含数量为 0 的那些
 *
 * 后端 `breakdown_by_source()` 返回全部十类。少显示那几个 0，
 * 用户就看不出「语义检索这次没启用」。
 *
 * ## 两栏按设计稿（`.cx-wrap` = 主区 + 300px 右栏）
 *
 * 主区四节：概览 / 已注入来源 / 被裁剪来源 / 上下文组成。
 * 右栏四组：预算 / 警告 / 本次任务 / 可做的事。
 *
 * 把预算与警告移到右栏是设计稿的判断，也确实更好用：读主区那张表时
 * 「上限多少、超了没有」要一直在视野里，否则得来回滚。
 *
 * ## 与设计稿的两处偏差
 *
 * 1. **「可做的事」只留一个真按钮。** 设计稿给了三个：提高该槽位预算 /
 *    重建上下文 / 看构建事件。前两个都没有端点——改槽位预算要在模型设置里改
 *    （这一页只能跳过去），重建上下文没有独立接口（它随任务构建）。
 *    所以这里给「去模型设置改预算」与「打开控制台」两个跳转，不放假动作按钮。
 * 2. **Canon 待确认数不在这一页。** 它属于另一个接口。任务 ID 现在有了
 *    （`packet.job_id`），配复制钮——排查「这次 AI 读了什么」时要贴它。
 */

import { useEffect, useState } from 'react';

import { CopyableCode } from '@/components/CopyableCode';
import { Icon } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import { contextTruncation } from '@/features/context/contextTruncation';
import { SummaryRepairPanel } from '@/features/context/SummaryRepairPanel';
import {
  BUDGET_SOURCE_TEXT, EXCLUDED_REASON_TEXT,
  type ExcludedReason,
} from '@/features/context/contextTypes';
import { fetchLatestContextPacket, type ContextPacketBundle } from '@/services/contextClient';

interface Props {
  chapterId: string;
  /** 「先配置模型」与「去改槽位预算」的出口。 */
  onOpenModels?: (() => void) | undefined;
  /** 打开控制台看构建事件。 */
  onOpenConsole?: (() => void) | undefined;
}

function reasonText(reason: ExcludedReason | null): string {
  if (reason === null) return '未说明原因';
  return EXCLUDED_REASON_TEXT[reason] ?? `未知原因：${reason}`;
}

function n(value: number): string {
  return value.toLocaleString('zh-CN');
}

/**
 * 上下文组成条的配色。
 *
 * 按注入顺序取色，**不按类型硬编码**：`ContextSourceType` 有十类，
 * 而设计稿只画了六段。用顺序取模保证任何一类都有颜色，
 * 新增来源类型时也不会落到 undefined（那会画出一段透明的条）。
 */
const COMP_COLORS = [
  'var(--red)', 'var(--cyan)', 'var(--purple)', 'var(--purple-2)',
  'var(--amber)', '#4a6b8a', 'var(--green)', '#7a5ea8', '#4a8a7b', '#8a7a4a',
];

export function ContextReport({ chapterId, onOpenModels, onOpenConsole }: Props) {
  const [bundle, setBundle] = useState<ContextPacketBundle | null>(null);
  const [bundleChapterId, setBundleChapterId] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [neverBuilt, setNeverBuilt] = useState(false);
  /** 重试计数器。错误态要能重新拉，而不是只能关掉覆盖层再开。 */
  const [retryAt, setRetryAt] = useState(0);

  useEffect(() => {
    if (!chapterId) { setBundle(null); setNeverBuilt(false); setLoading(false); setError(null); return; }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    void fetchLatestContextPacket(chapterId, controller.signal).then(loaded => {
      if (controller.signal.aborted) return;
      setBundle(loaded);
      setBundleChapterId(chapterId);
      setNeverBuilt(loaded === null);
    }).catch(caught => {
      if (controller.signal.aborted) return;
      if (caught instanceof DOMException && caught.name === 'AbortError') return;
      setError(caught instanceof Error ? caught.message : '读取上下文明细失败。');
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [chapterId, retryAt]);

  if (!chapterId) {
    return <StateBlock
      type="empty"
      title="还没有选中章节"
      description="上下文是按章节组装的，所以要先选一章。"
      nextStep="在左栏卷章树选一章，这里显示它最近一次组装的上下文。"
    />;
  }
  if ((loading && bundle === null) || bundleChapterId !== chapterId && error === null) {
    return <StateBlock type="loading" title="正在读取上下文报告……" />;
  }
  if (error !== null) {
    return <StateBlock
      type="error"
      title="读不到上下文报告"
      /*
        这一屏的错误态要说明「这件事为什么要紧」：排查「AI 是不是漏读了设定」
        全靠这份报告，读不到就等于失去了唯一的溯源手段。
      */
      description={`${error} 这次生成用了什么上下文，现在无法确认——排查「AI 是不是漏读了设定」全靠这份报告。上下文数据没有丢，它随任务落库。`}
      nextStep="重试通常能读到。若这次任务本身失败在构建阶段，报告可能确实不存在。"
      action={<button type="button" className="btn primary small" onClick={() => setRetryAt(count => count + 1)}>重试</button>}
    />;
  }
  if (neverBuilt) {
    return <StateBlock
      type="empty"
      title="这一章还没组装过上下文"
      description="上下文在生成任务开始时组装一次：按十类来源依次注入，超预算时从末尾裁剪。没跑过任务，就没有可看的报告。"
      nextStep="这一页回答「这次生成，AI 到底读到了什么」。排查「AI 怎么忘了第 12 章的设定」时先看这里。"
      action={onOpenModels !== undefined
        ? <button type="button" onClick={onOpenModels}>先配置模型</button>
        : undefined}
    />;
  }
  if (bundle === null) return null;

  const { packet, breakdown } = bundle;
  const excluded = packet.source_manifest.filter(item => !item.injected);
  const truncatedSections = packet.sections.filter(item => item.truncated);
  // 缺摘要的章节会以 no_data 出现，那是「postcommit 摘要任务没跑或失败」
  // 留下的真实记忆断层，必须让用户看见。
  const missingSummaries = excluded.filter(item => item.excluded_reason === 'no_data'
    && /summary/.test(item.source_type));
  const untrustedSummaries = excluded.filter(item => item.excluded_reason === 'unverified_summary'
    || item.excluded_reason === 'stale_summary');
  const memoryGaps = missingSummaries.length + untrustedSummaries.length;

  /*
   * 是否发生过裁剪。这是这一屏最重要的一个二元判断（规格 11.4），
   * 所以它决定整个概览区的措辞：「完整注入」还是「已裁剪」。
   *
   * 裁剪记录既含整条丢弃，也含部分截断。片段还会标记 truncated，
   * 所以要合并同一来源，兼容只有片段标记的旧记录，不能重复计数。
   */
  const truncation = contextTruncation(packet);
  const truncationHappened = truncation.count > 0;
  const { droppedTokens, droppedEntirely } = truncation;
  const hit = breakdown.filter(item => item.section_count > 0);
  const hasContent = hit.length > 0 || packet.sections.length > 0;
  const builtAt = new Date(packet.built_at);
  const builtTime = Number.isNaN(builtAt.getTime()) ? packet.built_at : builtAt.toLocaleString('zh-CN', { hour12: false });
  /** 预算占用比例。没有上限时不画条——画一个没有分母的进度条是假信息。 */
  const budgetRatio = packet.budget_limit !== null && packet.budget_limit > 0
    ? Math.min(1, packet.total_tokens / packet.budget_limit)
    : null;

  return <MkScope><div className="cx-wrap">
    <div className="cx-main">
      <p className="context-report-scope">本章最近一次任务的上下文 · {builtTime} 构建。新任务会重新组装。</p>
      {/* ── 1 概览。用户扫一眼就要能回答「这次完整吗、丢了多少」 ── */}
      <div className="sec-h" style={{ marginBottom: 10 }}>概览</div>
      <div className="cx-sum">
        <div className={`cx-cell ${truncationHappened || memoryGaps ? 'warn' : hasContent ? 'ok' : ''}`}>
          <label>状态</label>
          <b style={{ fontSize: 14 }}>{truncationHappened ? '已裁剪' : hasContent ? memoryGaps ? '前情记忆有缺口' : '完整注入' : '上下文为空'}</b>
          <span>
            {truncationHappened
              ? '部分来源没有进入本次上下文'
              : hasContent ? memoryGaps ? '部分摘要缺失或证据未通过核验' : '命中的来源全部按序注入，无丢弃' : '没有实际注入的来源'}
          </span>
        </div>
        <div className="cx-cell">
          <label>命中来源</label>
          <b className="mono">{hit.length}</b>
          <span>共 {breakdown.length} 类可注入来源</span>
        </div>
        <div className={`cx-cell ${truncationHappened ? 'warn' : hasContent ? 'ok' : ''}`}>
          <label>被裁剪</label>
          <b className="mono">{truncation.count}</b>
          <span>
            {truncationHappened
              ? `${droppedEntirely} 条整条丢弃 · ${truncation.partialCount} 段截断 · 已记录丢弃 ${n(droppedTokens)} token`
              : hasContent ? '预算充足' : '没有可裁剪的内容'}
          </span>
        </div>
        <div className="cx-cell">
          <label>预算占用</label>
          <b className="mono">{n(packet.total_tokens)}</b>
          <span>
            {packet.budget_limit !== null ? `上限 ${n(packet.budget_limit)}` : '未设上限'}
            {packet.budget_plan !== null
              && ` · 来源 ${BUDGET_SOURCE_TEXT[packet.budget_plan.source] ?? packet.budget_plan.source}`}
          </span>
        </div>
      </div>

      {/* 预算占用条。只在有上限时画——没有分母的进度条是假信息。 */}
      {budgetRatio !== null && <div className="mini-bar" style={{ height: 6, margin: '-6px 0 16px' }}>
        <span style={{
          width: `${Math.round(budgetRatio * 100)}%`,
          background: truncationHappened ? 'var(--amber)' : 'var(--purple)',
        }} />
      </div>}

      {/* 裁剪告警。它比后面所有信息都值钱，所以紧跟概览且给出可执行的两条路。 */}
      {truncationHappened && <p className="note warn" role="alert" style={{ marginBottom: 16 }}>
        <b>
          有 {packet.truncated_sources.length + truncatedSections.length} 条来源没有完整进入本次模型上下文。
        </b>
        {packet.truncated_sources.length > 0
          && ` ${packet.truncated_sources.length} 条来源被裁掉，共丢了 ${n(droppedTokens)} token。`}
        {truncatedSections.length > 0
          && ` ${truncatedSections.length} 段只注入了一部分，尾部被截断。`}
        {' '}下面「被裁剪来源」一节列出了它们与各自的原因。
        若其中有你认为必须让模型看到的：可以提高该槽位的上下文预算，
        或把那条设定改成常驻（always_on）——常驻条目不参与裁剪。
      </p>}

      <div className="sec-h" style={{ marginBottom: 8 }}>AI 实际读到的内容</div>
      {packet.sections.length > 0 && <div className="context-fragments">
        {packet.sections.map((section, index) => {
          const manifest = packet.source_manifest.find(item => item.section_index === index);
          const sourceLabel = manifest?.label ?? breakdown.find(item => item.source_type === section.source_type)?.label ?? '上下文片段';
          return <details className="context-fragment" key={`${section.source_type}-${index}`}>
            <summary>
              <strong>{sourceLabel}</strong>
              <span>{{ canon: '已确认', plan: '剧情计划', reference: '外部参考', instruction: '作者提醒' }[section.status]} · {n(section.token_count)} token{section.truncated ? ' · 部分内容' : ''}</span>
            </summary>
            <pre>{section.content}</pre>
          </details>;
        })}
      </div>}
      <details className="context-diagnostics">
      <summary>来源分类与注入顺序（{hit.length} 类命中 / {breakdown.length} 类）</summary>
      {/*
        顺序即优先级，这一句必须写出来。裁剪从末尾开始，所以语义检索
        必然最先被丢（规格 11.2：语义检索只是补充，绝不能替代标签与 Canon）。
        不写这一句，用户会以为「语义检索没命中」是检索坏了。
      */}
      <p className="sec-desc">
        按注入顺序排列，<b>顺序即优先级</b>：红线与章节目标最先进，语义检索最后进——
        所以超预算时它最先被丢。共 {n(packet.total_tokens)} token
        {packet.budget_limit !== null && ` / 上限 ${n(packet.budget_limit)}`}
        ，{packet.sections.length} 段。
      </p>
      <div className="cx-tbl">
        <div className="cx-r head" style={{ gridTemplateColumns: SOURCE_COLUMNS }}>
          <span className="ord">#</span><span>类型</span><span>来源</span>
          <span>状态</span><span>token</span><span />
        </div>
        {/* 十类全列，含数量为 0 的：少显示那几个 0，用户就看不出
            「语义检索这次没启用」。 */}
        {breakdown.map(item => <div
          key={item.source_type}
          className={`cx-r${item.section_count === 0 ? ' dropped' : ''}`}
          style={{ gridTemplateColumns: SOURCE_COLUMNS }}
        >
          <span className="ord">{item.order}</span>
          <span className="ty">{item.source_type}</span>
          <span className="nm">
            {item.label}
            {item.section_count > 0 && <small>{item.section_count} 条</small>}
          </span>
          <span className="why" style={item.truncated_count > 0
            ? undefined
            : { color: 'var(--faint)' }}>
            {item.untrimmable
              ? '不可裁剪'
              : item.truncated_count > 0
                ? `${item.truncated_count} 条不完整`
                : item.section_count === 0 ? '未注入' : '完整'}
          </span>
          <span className="mono">{item.section_count === 0 ? '—' : n(item.token_count)}</span>
          <span />
        </div>)}
      </div>
      </details>

      {/* ── 3 被裁剪来源。规格 11.4：必须在 UI 可见，且要逐条 ── */}
      <div className="sec-h" style={{ margin: '22px 0 4px' }}>被裁剪来源</div>
      {packet.truncated_sources.length > 0
        ? <>
            <p className="sec-desc">
              以下内容<b>没有</b>完整进入这次模型上下文。
            </p>
            <div className="cx-tbl">
              <div className="cx-r head" style={{ gridTemplateColumns: DROP_COLUMNS }}>
                <span className="ord">#</span><span>类型</span><span>来源</span>
                <span>原因</span><span>丢弃</span>
              </div>
              {packet.truncated_sources.map((item, index) => {
                /*
                 * 「原多少 token」不在 `TruncatedSource` 上，它在
                 * `SourceManifestEntry.original_tokens`。按 source_type + source_id
                 * 对上同一条——两处描述的是同一个来源，只是一处记「丢了多少」、
                 * 一处记「原本多大」。对不上时不显示，不拿 dropped_tokens 冒充。
                 */
                const origin = packet.source_manifest.find(entry =>
                  entry.source_type === item.source_type
                  && entry.source_id === item.source_id);
                return <div
                key={`${item.source_type}-${item.source_id ?? index}`}
                /* 整条丢弃与截断尾部是两件事：前者用户完全没看到。 */
                className={`cx-r${item.dropped_entirely ? ' dropped' : ''}`}
                style={{
                  gridTemplateColumns: DROP_COLUMNS,
                  ...(item.dropped_entirely
                    ? {}
                    : { background: 'rgba(234,179,107,.05)' }),
                }}
              >
                <span className="ord" aria-hidden="true">✂</span>
                <span className="ty">{item.source_type}</span>
                <span className="nm">
                  {item.label ?? item.source_type}
                  <small>
                    {item.dropped_entirely ? '整条丢弃' : '截断尾部，仍注入了前半'}
                    {origin !== undefined && origin.original_tokens > 0
                      && ` · 原 ${n(origin.original_tokens)} token`}
                  </small>
                </span>
                <span className="why">{reasonText(item.reason)}</span>
                <span
                  className="mono"
                  style={{ color: item.dropped_entirely ? 'var(--red)' : 'var(--amber)' }}
                >−{n(item.dropped_tokens)}</span>
              </div>;
              })}
            </div>
            <p className="hint" style={{ marginTop: 10 }}>
              语义检索是补充来源，预算不足时优先保留红线、章节目标与已确认设定。
            </p>
          </>
        /*
          「没有被裁剪」是好消息，走 StateBlock 的 ok 态（绿）。
          此前这里手搓 `.state-mini` 并叠了七条内联样式在拼边框与绿图标，
          还把 `.state-ico` 从 44 压到 32——那是在设计稿之外另立一套尺寸。

          但一类都没命中时不能报绿：真浏览器里实测到过
          「10 类来源里命中的 0 类全部完整注入」——话没错，可绿色加上
          「没有内容被裁剪」会读成「该注入的都注进去了」，而实际是一条都没注入。
          没被裁剪的原因是没有内容可裁，这是要去查的情况，不是好消息。
        */
        : hit.length === 0 && packet.sections.length > 0
          ? <StateBlock
              description={`上下文包包含 ${packet.sections.length} 条内容，但来源分类统计缺失或不一致。请查看下方原始片段。`}
              nextStep="刷新明细后重试；不能据此判定内容未注入。"
              size="mini"
              title="来源统计暂不可用"
              type="empty"
            />
        : hit.length === 0
          ? <StateBlock
              description={`${breakdown.length} 类来源一条都没命中，所以也无从裁剪。`}
              nextStep="先确认这一章的标签与 Canon 绑定是否为空。"
              size="mini"
              title="没有内容被注入"
              type="empty"
            />
          : memoryGaps > 0 ? <StateBlock
              description="本次没有因预算裁剪内容，但部分前情摘要缺失或证据未通过核验。"
              nextStep="可在下方检查前情摘要，逐章重新生成。"
              size="mini"
              title="未裁剪，仍有记忆缺口"
              type="empty"
            />
          : <StateBlock
              description={`本次预算充足，${breakdown.length} 类来源里命中的 `
                + `${hit.length} 类全部完整注入。`}
              icon={<Icon name="check" small />}
              size="mini"
              title="没有内容被裁剪"
              type="ok"
            />}

      {/* ── 4 上下文组成 ── */}
      {hit.length > 0 && <>
        <div className="sec-h" style={{ margin: '22px 0 4px' }}>上下文组成</div>
        <p className="sec-desc">按来源类别看这次上下文由什么构成。</p>
        <ContextComposition hit={hit} total={packet.total_tokens} />
        {breakdown.length > hit.length && <p className="hint" style={{ marginTop: 12 }}>
          未命中的 {breakdown.length - hit.length} 类：
          {breakdown.filter(item => item.section_count === 0).map(item => item.label).join('、')}。
        </p>}
      </>}

      {/* 没进上下文的（有原因的排除，与「被裁剪」不同：这些根本没被考虑）。 */}
      {excluded.length > 0 && <>
        <div className="sec-h" style={{ margin: '22px 0 4px' }}>
          没进上下文的（{excluded.length} 条）
        </div>
        <p className="sec-desc">
          这些不是被裁剪掉的，是根本没有进入候选——没有数据、被规则排除，或本章无关。
        </p>
        <div className="cx-tbl">
          {excluded.map((item, index) => <div
            key={`${item.source_type}-${item.source_id ?? index}`}
            className="cx-r context-excluded-row"
          >
            <span className="ord">—</span>
            <span className="ty">{item.source_type}</span>
            <span className="nm">{item.label ?? item.source_type}</span>
            {/* 有后端给的具体说明就用它。`reasonText` 是四个枚举名的兜底
                翻译，同一个 `no_data` 在十类来源上都译成同一句话，
                而用户要做的事其实各不相同（规格 23.1）。 */}
            <span className="why" title={item.excluded_detail ?? undefined}>
              {item.excluded_detail ?? reasonText(item.excluded_reason)}
            </span>
            <span className="mono">{n(item.original_tokens)}</span>
          </div>)}
        </div>
      </>}

      {missingSummaries.length > 0 && <p className="note warn" style={{ marginTop: 14 }}>
        <b>{missingSummaries.length} 条内容因为没有摘要而缺席。</b>
        已提交的章节应该有摘要。缺摘要通常是提交后的摘要任务没跑或失败了，
        这会在记忆里留下真实的断层。
        {' '}请在任务记录中查看章节提交后的摘要任务及失败原因。
      </p>}
      {untrustedSummaries.length > 0 && <p className="note warn" role="alert">
        <b>{untrustedSummaries.length} 条摘要未通过原文核验，本次未使用。</b>
        {' '}原有摘要仍保留。可在下方检查前情摘要，逐章重新生成；新的证据会用于下一次生成。
      </p>}
      <SummaryRepairPanel key={`${packet.project_id}:${chapterId}`} projectId={packet.project_id} chapterId={chapterId} />
    </div>

    {/* ── 右栏：预算 / 警告 / 本次构建 / 可做的事 ── */}
    <aside className="cx-side" aria-label="预算与警告">
      <div className="ctx-grp">
        <h4>预算</h4>
        <div className="kv">
          <span>上限</span>
          <strong className="mono">
            {packet.budget_limit !== null ? n(packet.budget_limit) : '未设上限'}
          </strong>
        </div>
        <div className="kv">
          <span>已用</span><strong className="mono">{n(packet.total_tokens)}</strong>
        </div>
        {packet.budget_plan !== null && <>
          <div className="kv">
            <span>来源</span>
            <strong>
              {BUDGET_SOURCE_TEXT[packet.budget_plan.source] ?? packet.budget_plan.source}
            </strong>
          </div>
          {packet.budget_plan.capability_slot !== null && <div className="kv">
            <span>对应槽位</span>
            <strong className="mono" style={{ fontSize: 10 }}>
              {packet.budget_plan.capability_slot}
            </strong>
          </div>}
          <p className="hint" style={{ marginTop: 7 }}>{packet.budget_plan.note}</p>
        </>}
        {/*
          实测事实：packet 常是内容受限而非预算受限（上限 120000 时实际只发 18480）。
          所以强调实际用量，不把预算上限当成成本预估展示。
        */}
        <p className="hint">
          实际用了 {n(packet.total_tokens)} token。上限只是天花板，不是这次的花费。
        </p>
      </div>

      <div className="ctx-grp">
        <h4>警告{truncationHappened ? ` ${packet.truncated_sources.length + truncatedSections.length}` : ''}</h4>
        {truncationHappened
          ? <>
              {packet.truncated_sources.length > 0 && <div className="trunc">
                <b>超出总预算</b>
                <p>
                  {droppedEntirely} 条来源被整条丢弃。若这些内容对本章重要，
                  考虑提高该槽位预算，或把它改成常驻。
                </p>
              </div>}
              {truncatedSections.length > 0 && <div className="trunc">
                <b>单条超限</b>
                <p>
                  {truncatedSections.length} 段超过单条上限被截断，只注入了前半部分。
                </p>
              </div>}
            </>
          : !hasContent ? <p className="hint">上下文为空，尚不能判断资料是否齐全。</p> : <StateBlock
              /*
                同上一处：绿色走 `ok` 态的图标底座，不再拿内联样式染标题文字。
                这样一屏之内「查过了，没问题」永远是同一个样子——绿色只出现在
                图标上，不会一处在字上一处在图标上。
              */
              description="没有超预算，也没有单条超限。"
              icon={<Icon name="check" small />}
              size="mini"
              title="无警告"
              type="ok"
            />}
      </div>

      <div className="ctx-grp">
        <h4>本次构建</h4>
        <div className="kv">
          <span>构建于</span>
          <strong title={packet.built_at}>{builtTime}</strong>
        </div>
        <details className="context-diagnostics"><summary>构建诊断</summary>
        {packet.job_id && <p>任务：<CopyableCode label="任务 ID" value={packet.job_id} /></p>}
        <div className="kv">
          <span>组装器</span>
          <strong className="mono" style={{ fontSize: 10 }}>{packet.builder_version}</strong>
        </div>
        </details>
      </div>

      <div className="ctx-grp" style={{ borderBottom: 0 }}>
        <h4>可做的事</h4>
        {/*
          只放真能跳到的地方。设计稿还画了「重建上下文」——它没有独立端点
          （上下文随任务构建），做成按钮就是个点了不知道发生什么的东西。
        */}
        {onOpenModels !== undefined && <button
          type="button"
          className="btn small"
          style={{ width: '100%' }}
          onClick={onOpenModels}
        >去模型设置改槽位预算</button>}
        {onOpenConsole !== undefined && <button
          type="button"
          className="btn small"
          style={{ width: '100%', marginTop: 6 }}
          onClick={onOpenConsole}
        >打开控制台看任务事件</button>}
        <p className="hint" style={{ marginTop: 7 }}>
          重建上下文没有单独的入口：它在生成任务开始时组装一次，
          要重建就重跑那个任务。
        </p>
      </div>
    </aside>
  </div></MkScope>;
}

/** 已注入来源表的列宽。头行与数据行共用，避免两处写歪导致列错位。 */
const SOURCE_COLUMNS = '26px minmax(96px,.85fr) minmax(0,1.6fr) 88px 84px 30px';
/** 被裁剪 / 未进入表的列宽。没有末尾那一列箭头。 */
const DROP_COLUMNS = '26px minmax(96px,.85fr) minmax(0,1.6fr) 120px 84px';

/**
 * 上下文组成条（设计稿 `.cx-comp` + `.cx-legend`）。
 *
 * 宽度按 token 占比算。占比小于 1% 的仍给 1% 最小宽度——否则一段
 * 420 token 的红线在 18000 总量里是 2.3%，四舍五入成 0 就整段消失了，
 * 而「红线有没有进上下文」恰恰是最需要看到的一项。
 */
function ContextComposition({ hit, total }: {
  hit: { source_type: string; label: string; token_count: number }[];
  total: number;
}) {
  if (total <= 0) return null;

  return <>
    <div className="cx-comp">
      {hit.map((item, index) => <i
        key={item.source_type}
        style={{
          width: `${Math.max(1, (item.token_count / total) * 100)}%`,
          background: COMP_COLORS[index % COMP_COLORS.length] as string,
        }}
        title={`${item.label} ${n(item.token_count)}`}
      />)}
    </div>
    <div className="cx-legend">
      {hit.map((item, index) => <span key={item.source_type}>
        <em style={{ background: COMP_COLORS[index % COMP_COLORS.length] as string }} />
        {item.label} {n(item.token_count)}
      </span>)}
    </div>
  </>;
}
