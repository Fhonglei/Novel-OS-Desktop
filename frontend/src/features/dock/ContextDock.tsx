/**
 * 上下文坞（设计稿 `#dockContext`，右坞第四态）。
 *
 * ## 它与「上下文明细」那一屏的分工
 *
 * 同一份数据（`fetchLatestContextPacket`），两种用法：
 *
 * - **这里**：写的时候顺手一瞥——「这次生成 AI 读到了什么、有没有漏东西」。
 *   所以只给三件事：预算占用、命中的来源、被裁剪的。
 * - **明细那一屏**：出问题之后坐下来排查。逐条列出十类来源、裁剪原因、
 *   token 分布、组成条。
 *
 * 坞里不重复明细屏的表格，给一个入口跳过去。塞一份缩小版的表在 360px 宽的
 * 坞里，结果是两处都不好读。
 *
 * ## 裁剪必须在这里就看得见
 *
 * 规格 11.4：「任何裁剪必须记录到 `truncated_sources`，并在 UI 可见。」
 * 坞是用户写作时唯一常驻可见的地方——把裁剪只放在明细屏，等于要求用户
 * 主动去查才知道 AI 漏读了设定，而他不会想到要查。
 */

import { useEffect, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { StateBlock } from '@/components/StateBlock';
import { contextTruncation } from '@/features/context/contextTruncation';
import { BUDGET_SOURCE_TEXT, EXCLUDED_REASON_TEXT } from '@/features/context/contextTypes';
import { fetchLatestContextPacket, type ContextPacketBundle } from '@/services/contextClient';

interface Props {
  chapterId: string;
  /** 打开上下文明细那一屏。坞里只给摘要，细节在那边。 */
  onOpenReport?: (() => void) | undefined;
  /** 未就绪时去配置模型。 */
  onOpenModels?: (() => void) | undefined;
}

function n(value: number): string {
  return value.toLocaleString('zh-CN');
}

export function ContextDock({ chapterId, onOpenReport, onOpenModels }: Props) {
  const [bundle, setBundle] = useState<ContextPacketBundle | null>(null);
  const [bundleChapterId, setBundleChapterId] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [neverBuilt, setNeverBuilt] = useState(false);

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
      setError(caught instanceof Error ? caught.message : '读取上下文失败。');
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [chapterId]);

  if (!chapterId) {
    return <div className="dock-body">
      <StateBlock
        size="mini"
        type="empty"
        title="还没有选中章节"
        description="上下文是按章节组装的。在左栏选一章，这里显示它最近一次的上下文。"
      />
    </div>;
  }
  if ((loading && bundle === null) || bundleChapterId !== chapterId && error === null) {
    return <div className="dock-body">
      <div className="load-hint"><i className="spin" />正在读取上下文……</div>
    </div>;
  }
  if (error !== null) {
    return <div className="dock-body">
      <StateBlock
        size="mini"
        type="error"
        title="读不到上下文"
        description={`${error} 上下文随任务落库，没有丢。`}
        {...(onOpenReport === undefined ? {} : {
          action: <button type="button" onClick={onOpenReport}>打开明细排查</button>,
        })}
      />
    </div>;
  }
  if (neverBuilt) {
    return <div className="dock-body">
      <StateBlock
        size="mini"
        type="empty"
        title="这一章还没构建过上下文"
        description="第一次生成时会组装一次：检索相关设定、拼前情摘要、按预算裁剪。届时这里会列出用了哪些来源、裁掉了什么。"
        {...(onOpenModels === undefined ? {} : {
          action: <button type="button" onClick={onOpenModels}>前往配置</button>,
        })}
      />
    </div>;
  }
  if (bundle === null) return null;

  const { packet, breakdown } = bundle;
  const hit = breakdown.filter(item => item.section_count > 0);
  const truncatedSections = packet.sections.filter(item => item.truncated);
  const truncation = contextTruncation(packet);
  const truncationHappened = truncation.count > 0;
  const { droppedTokens } = truncation;
  const ratio = packet.budget_limit !== null && packet.budget_limit > 0
    ? Math.min(1, packet.total_tokens / packet.budget_limit)
    : null;

  return <div className="dock-body">
    <p className="hint" title={packet.built_at}>本章最近一次任务 · {new Date(packet.built_at).toLocaleString('zh-CN', { hour12: false })}</p>
    <div className="ctx-grp">
      <h4>预算</h4>
      <div className="kv">
        <span>已用</span><strong className="mono">{n(packet.total_tokens)}</strong>
      </div>
      <div className="kv">
        <span>上限</span>
        <strong className="mono">
          {packet.budget_limit !== null ? n(packet.budget_limit) : '未设上限'}
        </strong>
      </div>
      {packet.budget_plan !== null && <div className="kv">
        <span>来源</span>
        <strong>
          {BUDGET_SOURCE_TEXT[packet.budget_plan.source] ?? packet.budget_plan.source}
        </strong>
      </div>}
      {/* 只在有上限时画条——没有分母的进度条是假信息。 */}
      {ratio !== null && <div className="mini-bar" style={{ marginTop: 9 }}>
        <span style={{
          width: `${Math.round(ratio * 100)}%`,
          background: truncationHappened ? 'var(--amber)' : 'var(--purple)',
        }} />
      </div>}
    </div>

    {/*
      裁剪放在来源清单**之前**：它是这一屏最要紧的一件事（规格 11.4）。
      排在后面的话用户扫完六行来源就以为没问题了。
    */}
    {truncationHappened && <div className="ctx-grp">
      <h4>被裁剪 {truncation.count}</h4>
      {packet.truncated_sources.map((item, index) => <div
        className="trunc"
        key={`${item.source_type}-${item.source_id ?? index}`}
      >
        <b>{item.label ?? item.source_type}</b>
        <p>
          {item.dropped_entirely ? '整条丢弃' : '截断尾部，仍注入了前半'}
          {' · '}
          {EXCLUDED_REASON_TEXT[item.reason] ?? item.reason}
          {' · '}−{n(item.dropped_tokens)} token
        </p>
      </div>)}
      {truncatedSections.length > 0 && <div className="trunc">
        <b>{truncatedSections.length} 段只注入了一部分</b>
        <p>超过单条上限被截断，尾部没有进入模型上下文。</p>
      </div>}
      {/*
        怎么补救不在这里重复写：`EXCLUDED_REASON_TEXT` 的每条原因里已经带了
        针对那个原因的建议（而且比一句通用的更具体）。这里只补一条它没有的：
        改成常驻。常驻条目不参与裁剪，是「这条必须让模型看到」的唯一解。
      */}
      <p className="hint" style={{ marginTop: 8 }}>
        共丢了 {n(droppedTokens)} token。若其中有必须让模型看到的，
        把那条设定改成常驻（always_on）——常驻不参与裁剪。
      </p>
    </div>}

    <div className="ctx-grp">
      <h4>命中来源 {hit.length} / {breakdown.length}</h4>
      {hit.map(item => <div className="ctx-item" key={item.source_type}>
        <b>
          {item.label}
          <span>
            {item.section_count} 条
            {item.untrimmable && ' · 不可裁剪'}
            {item.truncated_count > 0 && ` · ${item.truncated_count} 条不完整`}
          </span>
        </b>
        <span className="tk">{n(item.token_count)}</span>
      </div>)}
      {hit.length === 0 && <p className="hint">
        {packet.sections.length > 0 ? `来源计数暂缺，实际已注入 ${packet.sections.length} 条内容，可打开上下文明细查看。` : '一类来源都没命中。这一章的上下文没有设定与前情。'}
      </p>}
    </div>

    <div className="ctx-grp" style={{ borderBottom: 0 }}>
      {/*
        顺序即优先级这句要在坞里也出现一次：它解释了「为什么语义检索总是
        没命中」——不写的话用户会以为检索坏了。
      */}
      <p className="hint">
        按注入顺序排列，<b>顺序即优先级</b>：红线与章节目标最先进，
        语义检索最后进，所以超预算时它最先被丢。
      </p>
      {onOpenReport !== undefined && <button
        type="button"
        className="btn small"
        style={{ width: '100%', marginTop: 8 }}
        onClick={onOpenReport}
      >打开完整报告 <Icon name="arrow" small /></button>}
    </div>
  </div>;
}
