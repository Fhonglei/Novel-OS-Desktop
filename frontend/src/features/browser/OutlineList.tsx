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

import { useEffect, useRef, useState } from 'react';
import { OutlineEditor } from './OutlineEditor';

import {
  outlineChapterLabel, outlineChapters, outlineDetails, outlineRange,
  type OutlineChapterNavigation, type OutlineChapterTarget,
} from '@/features/browser/outlineChapters';
import { fetchOutline } from '@/services/inspectorClient';
import { loadVolumeTree } from '@/services/novelClient';
import type { OutlineQueryResponse } from '@/types/inspector';
import type { VolumeWithChapters } from '@/types/novel';

/** 三级层次的中文名与显示顺序。顺序即叙事粒度：从粗到细。 */
const LEVELS: { id: string; label: string }[] = [
  { id: 'volume', label: '卷纲' },
  { id: 'near_term', label: '近纲' },
  { id: 'chapter', label: '单章纲' },
];

interface Props {
  projectId: string;
  initialAssetId?: string | undefined;
  query?: string;
  reloadToken?: number;
  onOpenChapter?: OutlineChapterNavigation | undefined;
  navigationDisabled?: boolean | undefined;
  onChanged?: (() => void) | undefined;
}

export function OutlineList({
  projectId, initialAssetId, query = '', reloadToken = 0, onOpenChapter, navigationDisabled = false, onChanged,
}: Props) {
  const [data, setData] = useState<OutlineQueryResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const [directory, setDirectory] = useState<{ projectId: string; tree: VolumeWithChapters[] } | null>(null);
  const [directoryError, setDirectoryError] = useState<string | null>(null);
  const [directoryRetry, setDirectoryRetry] = useState(0);
  const [selectedChapters, setSelectedChapters] = useState<Record<string, string>>({});
  const [opening, setOpening] = useState<{ key: string; destination: OutlineChapterTarget['destination'] } | null>(null);
  const [navigationError, setNavigationError] = useState<{ key: string; message: string } | null>(null);
  const navigationIntent = useRef(0);
  const navigationPending = useRef(false);
  const currentProject = useRef(projectId);
  currentProject.current = projectId;
  const canNavigate = onOpenChapter !== undefined;
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [editNotice, setEditNotice] = useState<string | null>(null);
  const targetItem = useRef<HTMLLIElement | null>(null);
  const positionedTarget = useRef('');

  useEffect(() => {
    setData(null);
    setError(null);
    setSelectedChapters({});
    setNavigationError(null);
    setEditingKey(null);
    if (!projectId) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    fetchOutline(projectId)
      .then(response => {
        if (cancelled) return;
        if (response.project_id !== projectId) throw new Error('大纲的项目归属不一致，请重新读取。');
        setData(response);
      })
      .catch((caught: unknown) => {
        if (cancelled) return;
        setError(caught instanceof Error ? caught.message : '读取大纲失败。');
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [projectId, retry, reloadToken]);

  useEffect(() => {
    setDirectory(null);
    setDirectoryError(null);
    if (!projectId || !canNavigate) return;
    let cancelled = false;
    loadVolumeTree(projectId).then(tree => {
      if (cancelled) return;
      if (tree.some(({ volume, chapters }) => volume.project_id !== projectId
        || chapters.some(chapter => chapter.volume_id !== volume.volume_id))) {
        throw new Error('章节目录的项目归属不一致，请重新读取。');
      }
      setDirectory({ projectId, tree });
    }).catch((caught: unknown) => {
      if (!cancelled) setDirectoryError(caught instanceof Error ? caught.message : '读取章节目录失败。');
    });
    return () => { cancelled = true; };
  }, [projectId, canNavigate, directoryRetry, reloadToken]);

  useEffect(() => {
    navigationPending.current = false;
    setOpening(null);
    return () => { navigationIntent.current += 1; };
  }, [projectId, reloadToken]);

  useEffect(() => {
    const identity = `${projectId}/${initialAssetId ?? ''}`;
    if (!initialAssetId || data?.project_id !== projectId || !targetItem.current || positionedTarget.current === identity) return;
    positionedTarget.current = identity;
    const content = targetItem.current.querySelector<HTMLDetailsElement>('.outline-content');
    if (content) content.open = true;
    targetItem.current.scrollIntoView?.({ block: 'center' });
  }, [data, initialAssetId, projectId]);

  async function navigate(key: string, targetChapterId: string, destination: OutlineChapterTarget['destination']) {
    if (!onOpenChapter || navigationPending.current || navigationDisabled) return;
    navigationPending.current = true;
    const intent = ++navigationIntent.current;
    setOpening({ key, destination });
    setNavigationError(null);
    const isCurrent = () => intent === navigationIntent.current && currentProject.current === projectId;
    try {
      await onOpenChapter({ projectId, chapterId: targetChapterId, destination });
    } catch (caught: unknown) {
      if (isCurrent()) setNavigationError({
        key, message: caught instanceof Error ? caught.message : '打开章节失败，请重试。',
      });
    } finally {
      if (isCurrent()) { navigationPending.current = false; setOpening(null); }
    }
  }

  if (!projectId) return <p className="tree-empty">请先在顶栏选择项目。</p>;
  if (loading) return <p className="tree-empty">正在读取大纲……</p>;
  if (error !== null) return <div className="tree-empty" role="alert">{error}
    <button type="button" className="btn small" onClick={() => setRetry(value => value + 1)}>重试</button>
  </div>;
  // 切项目的首帧也不允许旧项目的条目触发新项目动作。
  if (data === null || data.project_id !== projectId) return <p className="tree-empty">正在读取大纲……</p>;

  const { by_level: byLevel, message } = data;
  const total = LEVELS.reduce((sum, level) => sum + (byLevel[level.id]?.length ?? 0), 0);
  if (total === 0) {
    // 后端的 message 已经说清了「没有符合条件的大纲，可以先生成并确认」，
    // 直接用它，不要自己拼一句信息量更少的「暂无数据」。
    return <p className="tree-empty">{message || '本项目还没有已确认的大纲。'}</p>;
  }

  const needle = query.trim().toLocaleLowerCase();
  const matches = (item: OutlineQueryResponse['outlines'][number]) => {
    const details = outlineDetails(item, '');
    return !needle || [details.title, details.summary, details.content, outlineRange(details)]
      .join(' ').toLocaleLowerCase().includes(needle);
  };
  const matched = LEVELS.reduce((sum, level) => sum + (byLevel[level.id] ?? []).filter(matches).length, 0);
  if (matched === 0) return <p className="tree-empty">没有匹配“{query.trim()}”的大纲。可换个词，或清空搜索查看全部大纲。</p>;

  const tree = directory?.projectId === projectId ? directory.tree : null;
  return <div className="asset-list outline-list">
    {editNotice && <p className="hint" role="status">{editNotice}</p>}
    <button type="button" className="btn small" onClick={() => setRetry(value => value + 1)}>刷新大纲</button>
    {canNavigate && navigationDisabled && <p className="hint" role="status">当前操作进行中，完成后可打开对应章节。</p>}
    {canNavigate && directoryError && <div className="error-note outline-directory-status" role="alert">
      对应章节暂时无法读取：{directoryError}
      <button type="button" className="btn small" onClick={() => setDirectoryRetry(value => value + 1)}>重试章节目录</button>
    </div>}
    {canNavigate && !directoryError && tree === null && <p className="hint" role="status">正在读取对应章节……</p>}
    {LEVELS.map(level => {
      const items = (byLevel[level.id] ?? []).map((item, index) => ({ item, index }))
        .filter(({ item }) => matches(item));
      if (needle && items.length === 0) return null;
      return <section className="outline-level" key={level.id}>
        <p className="outline-level-title">{level.label}（{items.length}）</p>
        {items.length === 0
          ? <p className="hint" style={{ padding: '2px 5px' }}>还没有{level.label}。</p>
          : <ul className="asset-items">
              {items.map(({ item, index }) => {
                const key = `${level.id}:${String(item.outline_id ?? item.asset_id ?? index)}`;
                const details = outlineDetails(item, `${level.label} ${index + 1}`);
                const range = outlineRange(details);
                const correspondence = tree === null ? null : outlineChapters(item.level, details, tree);
                const targetChapterId = correspondence?.directChapterId || selectedChapters[key] || '';
                const target = correspondence?.options.find(chapter => chapter.chapter_id === targetChapterId);
                const disabled = !target || opening !== null || navigationDisabled;
                return <li className="outline-item" key={key} data-asset-id={item.asset_id}
                  aria-current={item.asset_id === initialAssetId && initialAssetId ? 'true' : undefined}
                  ref={item.asset_id === initialAssetId && initialAssetId ? targetItem : undefined}>
                  <div className="outline-row">
                    <span className="asset-name">{details.title}</span>
                    <span className="chapter-meta">{item.status === 'plan' ? '计划' : item.status === 'canon' ? '正式' : item.status}</span>
                    {range && <span className="chapter-meta">{range}</span>}
                  </div>
                  {details.summary && <p className="asset-summary">{details.summary}</p>}
                  {details.content && details.content !== details.summary && <details className="outline-content">
                    <summary>查看大纲正文</summary><p>{details.content}</p>
                  </details>}
                  {item.status === 'plan' && typeof item.asset_id === 'string' && Number.isInteger(item.revision) && Number(item.revision) > 0 && <>
                    {editingKey === key ? <OutlineEditor key={`${projectId}:${item.asset_id}`} projectId={projectId} item={item}
                      onClose={() => setEditingKey(null)} onApplied={() => { setEditingKey(null); setEditNotice('大纲变更已确认并应用，列表已更新到最新版本。'); setRetry(value => value + 1); onChanged?.(); }} />
                      : <button type="button" className="btn small" disabled={navigationDisabled || editingKey !== null}
                        onClick={() => { setEditingKey(key); setEditNotice(null); }}>编辑大纲</button>}
                  </>}
                  {canNavigate && correspondence && <div className="outline-chapter-actions">
                    {correspondence.reason ? <p className="hint">{correspondence.reason}</p> : <>
                      {correspondence.directChapterId && target
                        ? <p className="outline-chapter-label">对应：{outlineChapterLabel(target)}</p>
                        : <label className="outline-chapter-picker">对应章节
                          <select aria-label={`${details.title}的对应章节`} value={target?.chapter_id ?? ''}
                            disabled={opening !== null || navigationDisabled}
                            onChange={event => {
                              setSelectedChapters(current => ({ ...current, [key]: event.target.value }));
                              setNavigationError(null);
                            }}>
                            <option value="">选择覆盖范围中的章节</option>
                            {correspondence.options.map(chapter => <option key={chapter.chapter_id} value={chapter.chapter_id}>
                              {outlineChapterLabel(chapter)}
                            </option>)}
                          </select>
                        </label>}
                      <div className="outline-action-buttons">
                        <button type="button" className="btn small" disabled={disabled}
                          onClick={() => { void navigate(key, targetChapterId, 'manuscript'); }}>
                          {opening?.key === key && opening.destination === 'manuscript' ? '正在打开……' : '打开章节'}
                        </button>
                        <button type="button" className="btn small" disabled={disabled}
                          onClick={() => { void navigate(key, targetChapterId, 'wizard'); }}>
                          {opening?.key === key && opening.destination === 'wizard' ? '正在打开……' : '生成本章'}
                        </button>
                      </div>
                    </>}
                    {navigationError?.key === key && <p className="error-note" role="alert">{navigationError.message}</p>}
                  </div>}
                </li>;
              })}
            </ul>}
      </section>;
    })}
  </div>;
}
