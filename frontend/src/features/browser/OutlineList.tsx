/**
 * 左栏大纲分类（规格 26.3 大纲查询、第 12 章三级大纲）。
 *
 * 大纲不走资产列表：它有自己的三级层次（卷纲 / 近纲 / 单章纲）与投影表，
 * 后端返回的是按层级分好的 `by_level`。硬套资产列表会把层次拍平，
 * 而层次正是大纲的主要信息——「这是卷级目标」和「这是第 12 章要写什么」
 * 完全不是一回事。
 *
 * 默认不含 candidate：后端 `list_outline` 只在显式传 `status=candidate` 时
 * 才返回待确认大纲，避免未确认内容混进生成可见集合（最高原则 17）。
 * 这里沿用默认值，所以显示的都是已确认或计划中的。
 */

import { useEffect, useState } from 'react';

import { fetchOutline } from '@/services/inspectorClient';
import type { OutlineProjection } from '@/types/inspector';

/** 三级层次的中文名与显示顺序。顺序即叙事粒度：从粗到细。 */
const LEVELS: { id: string; label: string }[] = [
  { id: 'volume', label: '卷纲' },
  { id: 'near_term', label: '近纲' },
  { id: 'chapter', label: '单章纲' },
];

function rangeText(item: OutlineProjection): string | null {
  const from = item.chapter_from;
  const to = item.chapter_to;
  if (typeof from === 'number' && typeof to === 'number') {
    return from === to ? `第 ${from} 章` : `第 ${from}-${to} 章`;
  }
  if (typeof from === 'number') return `第 ${from} 章起`;
  return null;
}

export function OutlineList({ projectId }: { projectId: string }) {
  const [byLevel, setByLevel] = useState<Record<string, OutlineProjection[]>>({});
  const [message, setMessage] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!projectId) {
      setByLevel({});
      setMessage('');
      setError(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    fetchOutline(projectId)
      .then(response => {
        if (cancelled) return;
        setByLevel(response.by_level);
        setMessage(response.message);
        setError(null);
      })
      .catch((caught: unknown) => {
        if (cancelled) return;
        setError(caught instanceof Error ? caught.message : '读取大纲失败。');
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [projectId]);

  if (!projectId) return <p className="tree-empty">请先在顶栏选择项目。</p>;
  if (loading) return <p className="tree-empty">正在读取大纲……</p>;
  if (error !== null) return <p className="tree-empty" role="alert">{error}</p>;

  const total = LEVELS.reduce((sum, level) => sum + (byLevel[level.id]?.length ?? 0), 0);
  if (total === 0) {
    // 后端的 message 已经说清了「没有符合条件的大纲，可以先生成并确认」，
    // 直接用它，不要自己拼一句信息量更少的「暂无数据」。
    return <p className="tree-empty">{message || '本项目还没有已确认的大纲。'}</p>;
  }

  return <div className="asset-list">
    {LEVELS.map(level => {
      const items = byLevel[level.id] ?? [];
      return <section className="outline-level" key={level.id}>
        <p className="outline-level-title">{level.label}（{items.length}）</p>
        {items.length === 0
          ? <p className="hint" style={{ padding: '2px 5px' }}>还没有{level.label}。</p>
          : <ul className="asset-items">
              {items.map((item, index) => {
                const range = rangeText(item);
                const title = typeof item.title === 'string' && item.title
                  ? item.title
                  : `${level.label} ${index + 1}`;
                return <li key={String(item.outline_id ?? `${level.id}-${index}`)}>
                  <div className="outline-row">
                    <span className="asset-name">{title}</span>
                    {range && <span className="chapter-meta">{range}</span>}
                  </div>
                  {typeof item.summary === 'string' && item.summary
                    && <p className="asset-summary">{item.summary}</p>}
                </li>;
              })}
            </ul>}
      </section>;
    })}
  </div>;
}
