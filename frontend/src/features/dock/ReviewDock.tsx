/**
 * 坞的「审阅」模式。
 *
 * 放本章 Findings、三视角审校、AI 味整改、Canon 入口、伏笔。
 *
 * ## 为什么不是七个空抽屉
 *
 * 改版前右栏是七个全折叠的面板，等于纯家具：七个空标题条平铺，
 * 没有任何一个能在不点开的情况下告诉用户「这里有没有东西」。
 *
 * 现在：有数据的展开，没数据的收成一行带计数的标题。
 * 当前无数据的面板不占垂直空间。
 */

import { useCallback, useEffect, useState } from 'react';

import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { FindingMatrixPanel } from '@/features/inspector/FindingMatrixPanel';
import { AiStylePanel, FindingsPanel, ReviewPanel } from '@/features/inspector/ReviewPanels';
import { DEFAULT_REVIEW_SCOPE } from '@/features/inspector/reviewScope';
import {
  ContextSourcePanel, ForeshadowPanel, HealthPanel, NamingPanel, NarrativeLinePanel,
} from '@/features/inspector/StatusPanels';
import type { Finding, NamingAssetRef } from '@/types/inspector';

interface Props {
  projectId: string;
  onOpenCanon: () => void;
  onOpenPatches?: (finding?: Finding) => void;
  onLocateFinding?: (finding: Finding) => void;
  /** 命名一致性面板里点某条设定时，打开设定库并选中它。 */
  onOpenAsset?: (asset: NamingAssetRef) => void;
  refreshKey?: number;
}

type PanelId = 'findings' | 'review' | 'aiStyle' | 'foreshadow' | 'lines' | 'context'
  | 'health' | 'naming' | 'matrix';

const PANEL_LABELS: Record<PanelId, string> = {
  findings: '本章审校意见',
  review: '审稿来源与历史视角',
  aiStyle: '文风规则与统计',
  foreshadow: '伏笔提醒',
  lines: '叙事线状态',
  context: '上下文来源',
  health: '故事健康',
  naming: '命名一致性',
  matrix: '状态矩阵',
};

/** 默认展开的两个：写完一章最先要看的是「有没有问题」。 */
const DEFAULT_OPEN: PanelId[] = ['findings'];

export function ReviewDock({
  projectId, onOpenCanon, onOpenPatches, onLocateFinding, onOpenAsset, refreshKey = 0,
}: Props) {
  const chapter = useChapterContext();
  const [open, setOpen] = useState<Set<PanelId>>(new Set(DEFAULT_OPEN));
  const chapterId = chapter.displayChapterId;
  const [reviewScope, setReviewScope] = useState(DEFAULT_REVIEW_SCOPE);
  useEffect(() => { setReviewScope(DEFAULT_REVIEW_SCOPE); }, [chapterId]);
  const [summary, setSummary] = useState<{ chapterId: string; refreshKey: number; total: number; blockers: number; checked: boolean } | null>(null);
  const onSummary = useCallback((next: { total: number; blockers: number; checked: boolean }) => {
    setSummary({ ...next, chapterId, refreshKey });
  }, [chapterId, refreshKey]);
  const currentSummary = summary?.chapterId === chapterId && summary.refreshKey === refreshKey ? summary : null;
  const [loadState, setLoadState] = useState<{ chapterId: string; refreshKey: number; loading: boolean; error: string | null } | null>(null);
  const onLoadState = useCallback((state: { loading: boolean; error: string | null }) => {
    setLoadState({ ...state, chapterId, refreshKey });
  }, [chapterId, refreshKey]);
  const summaryError = loadState?.chapterId === chapterId && loadState.refreshKey === refreshKey ? loadState.error : null;
  /**
   * 为审阅动作打开目标章节。
   *
   * `ChapterContextProvider.open()` 在目标就是当前编辑章时只负责退出预览，
   * 不会调用 flush。审阅入口随后会打开覆盖层，手稿的自动保存可能在这段时间
   * 被卸载或被服务端改写；因此同章也要先显式保存。目标是别章时则交给 open()
   * 完成切章与保存，避免重复写入。
   */
  async function openChapterForAction(targetId: string, action: (() => void) | undefined) {
    if (!action || !targetId) return;
    if (targetId === chapter.activeChapterId && !await chapter.prepareToLeave()) return;
    if (await chapter.open(targetId)) action();
  }

  async function openFinding(finding: Finding, action: (() => void) | undefined) {
    if (!action || !finding.chapter_id) return;
    await openChapterForAction(finding.chapter_id, action);
  }
  const actions = {
    onLocate: onLocateFinding ? (finding: Finding) => void openFinding(finding, () => onLocateFinding(finding)) : undefined,
    onRevise: onOpenPatches ? (finding: Finding) => void openFinding(finding, () => onOpenPatches(finding)) : undefined,
  };

  function toggle(id: PanelId) {
    setOpen(current => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function section(id: PanelId, content: React.ReactNode) {
    const expanded = open.has(id);
    return <div key={id} style={{ borderTop: '1px solid var(--border)' }}>
      <button
        type="button"
        className="volume-row"
        aria-expanded={expanded}
        onClick={() => toggle(id)}
      >
        <span className="volume-caret" aria-hidden="true">{expanded ? '▾' : '▸'}</span>
        <span className="volume-name">{PANEL_LABELS[id]}</span>
        {id === 'findings' && currentSummary && <span className="round-tag">{currentSummary.total}</span>}
      </button>
      {(expanded || id === 'findings') && <div hidden={!expanded} style={{ padding: '0 var(--s2) var(--s2)' }}>{content}</div>}
    </div>;
  }

  const overdue = chapter.context?.foreshadows.filter(item => item.overdue) ?? [];

  return <div className="dock" style={{ overflowY: 'auto' }}>
    <div className="dock-subhead">
      <span className="tree-head-title">审阅</span>
    </div>

    {/*
      过期伏笔上到坞顶部：它是需要用户做决定的事，不是需要用户去翻的事。
      规格 24.3 把伏笔到期回收列为本产品差异点。
    */}
    {overdue.length > 0 && <div className="truncation-warning" style={{ margin: '0 var(--s2)' }}>
      <span aria-hidden="true">⚠</span>
      <span>
        {overdue.length} 个伏笔已过计划回收章节：{overdue.map(item => item.name).join('、')}
      </span>
    </div>}

    <section className="review-next-step">
      <p aria-live="polite">{currentSummary
        ? `${currentSummary.total} 条待处理意见 · ${currentSummary.blockers} 条阻塞`
        : chapterId ? summaryError ? '本章审阅状态读取失败，请展开本章审校意见重试。' : '正在读取本章审阅状态…' : '先选择要审阅的章节'}
      </p>
      {currentSummary && !currentSummary.checked && <p className="hint">尚未审校，不代表已经通过。</p>}
      <div className="actions">
        {onOpenPatches && <button type="button" className="btn small" disabled={!chapterId}
          onClick={() => { void openChapterForAction(chapterId, onOpenPatches); }}>
          修订与候选
        </button>}
        <button type="button" className="btn small primary" disabled={!chapterId}
          onClick={() => { void openChapterForAction(chapterId, onOpenCanon); }}>
          确认本章正文与设定
        </button>
      </div>
    </section>

    {chapterId === ''
      ? <p className="hint" style={{ padding: 'var(--s3)' }}>
          选一章之后这里会显示它的审校意见。
        </p>
      : <>
          {section('findings', <FindingsPanel chapterId={chapterId} refreshKey={refreshKey} onSummary={onSummary} onLoadState={onLoadState}
            scope={reviewScope} onScopeChange={setReviewScope} {...actions} />)}
          {section('review', <ReviewPanel chapterId={chapterId} refreshKey={refreshKey} {...actions} />)}
          {section('aiStyle', <AiStylePanel chapterId={chapterId} refreshKey={refreshKey} {...actions} />)}
          {section('foreshadow', <ForeshadowPanel projectId={projectId} />)}
          {section('lines', <NarrativeLinePanel projectId={projectId} />)}
          {section('context', <ContextSourcePanel chapterId={chapterId} />)}
          {section('health', <HealthPanel projectId={projectId} />)}
          {/*
            命名一致性是项目级的设定库检查，跟在故事健康后面：两者都是
            「整本书的库里有什么要处理」，而不是「这一章有什么问题」。
          */}
          {section('naming', <NamingPanel projectId={projectId} onOpenAsset={onOpenAsset} />)}
          {/*
            状态矩阵放在最后（右坞底部）。
            它是 findings 的**索引**而不是又一份意见列表，放底部的理由：
            上面几块是「有什么问题」，矩阵回答「哪些查过、哪些还没查」——
            后者是看完前面几块之后才会问的问题。
          */}
          {section('matrix', <FindingMatrixPanel chapterId={chapterId} refreshKey={refreshKey}
            scope={reviewScope} onScopeChange={setReviewScope} {...actions} />)}
        </>}
  </div>;
}
