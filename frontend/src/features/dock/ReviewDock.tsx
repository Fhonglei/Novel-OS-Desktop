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

import { useState } from 'react';

import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { FindingMatrixPanel } from '@/features/inspector/FindingMatrixPanel';
import { AiStylePanel, FindingsPanel, ReviewPanel } from '@/features/inspector/ReviewPanels';
import {
  ContextSourcePanel, ForeshadowPanel, HealthPanel, NarrativeLinePanel,
} from '@/features/inspector/StatusPanels';

interface Props {
  projectId: string;
  onOpenCanon: () => void;
}

type PanelId = 'findings' | 'review' | 'aiStyle' | 'foreshadow' | 'lines' | 'context'
  | 'health' | 'matrix';

const PANEL_LABELS: Record<PanelId, string> = {
  findings: '本章审校意见',
  review: '三视角审校',
  aiStyle: 'AI 味整改',
  foreshadow: '伏笔提醒',
  lines: '叙事线状态',
  context: '上下文来源',
  health: '故事健康',
  matrix: '状态矩阵',
};

/** 默认展开的两个：写完一章最先要看的是「有没有问题」。 */
const DEFAULT_OPEN: PanelId[] = ['findings', 'review'];

export function ReviewDock({ projectId, onOpenCanon }: Props) {
  const chapter = useChapterContext();
  const [open, setOpen] = useState<Set<PanelId>>(new Set(DEFAULT_OPEN));
  const chapterId = chapter.displayChapterId;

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
      </button>
      {expanded && <div style={{ padding: '0 var(--s2) var(--s2)' }}>{content}</div>}
    </div>;
  }

  const overdue = chapter.context?.foreshadows.filter(item => item.overdue) ?? [];

  return <div className="dock" style={{ overflowY: 'auto' }}>
    <div className="dock-head">
      <span className="tree-head-title" style={{ flex: 1 }}>审阅</span>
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

    <section className="panel-block" style={{ margin: '0 var(--s2)' }}>
      <h3>事实冲突</h3>
      <p className="hint">
        章节写完后在这里确认哪些变更能成为正式事实。冲突项默认不勾选，也不会自动提交。
      </p>
      {/* dock 是窄栏，取 `.btn small` 档（29px）而不是 34px：与同处 dock 的
          提案卡、编辑部面板保持同一档，稿里 dock 内的钮也都是 small。 */}
      <button type="button" className="btn small primary" onClick={onOpenCanon}>
        打开 Canon 变更确认
      </button>
    </section>

    {chapterId === ''
      ? <p className="hint" style={{ padding: 'var(--s3)' }}>
          选一章之后这里会显示它的审校意见。
        </p>
      : <>
          {section('findings', <FindingsPanel chapterId={chapterId} />)}
          {section('review', <ReviewPanel chapterId={chapterId} />)}
          {section('aiStyle', <AiStylePanel chapterId={chapterId} />)}
          {section('foreshadow', <ForeshadowPanel projectId={projectId} />)}
          {section('lines', <NarrativeLinePanel projectId={projectId} />)}
          {section('context', <ContextSourcePanel chapterId={chapterId} />)}
          {section('health', <HealthPanel projectId={projectId} />)}
          {/*
            状态矩阵放在最后（右坞底部）。
            它是 findings 的**索引**而不是又一份意见列表，放底部的理由：
            上面几块是「有什么问题」，矩阵回答「哪些查过、哪些还没查」——
            后者是看完前面几块之后才会问的问题。
          */}
          {section('matrix', <FindingMatrixPanel chapterId={chapterId} />)}
        </>}
  </div>;
}
