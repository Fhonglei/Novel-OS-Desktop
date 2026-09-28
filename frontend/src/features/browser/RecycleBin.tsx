/**
 * 章节回收站（K-3）。
 *
 * ## 为什么软删除而不是直接删
 *
 * 写小说时「这一章写废了」是常态，而真删会连带删掉本章产生的事实事件、事实断言
 * 与历史版本（它们以 CASCADE 挂在章节下）。一次误删不可撤销，代价太大。
 *
 * 软删只是把章节移出卷章树、字数统计与全文检索——正文与历史版本都还在。
 *
 * ## 只收未提交章节
 *
 * 已提交 = Canon。软删一个已提交章节意味着 `fact_assertions` 里那一章提取出的
 * 事实**仍然在 Canon 里**，而用户以为那一章已经删了——后续生成会引用一个「已
 * 删除」章节的事实，且这种矛盾不报错。
 *
 * 所以已提交章节的删除仍走真删路径（要显式确认），后端会拒掉对它的软删并说明
 * 原因。这个界面只列已经在回收站里的章节。
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import { listRecycleBin, restoreChapter } from '@/services/novelClient';
import type { RecycledChapter } from '@/types/novel';

import '@/styles/recycle-bin.css';

interface Props {
  projectId: string;
  /** 恢复成功后通知外层重取卷章树——恢复的章节要回到树里。 */
  onRestored: (chapterId: string) => void;
  onOpenChapter?: (chapterId: string) => void;
}

/** 把 ISO 时间说成「几天前」。回收站里「多久以前删的」比精确时刻有用。 */
function agoOf(iso: string): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return '';
  const days = Math.floor((Date.now() - then) / 86_400_000);
  if (days <= 0) return '今天';
  if (days === 1) return '昨天';
  if (days < 30) return `${days} 天前`;
  return `${Math.floor(days / 30)} 个月前`;
}

export function RecycleBin({ projectId, onRestored, onOpenChapter }: Props) {
  const [items, setItems] = useState<RecycledChapter[]>([]);
  const [message, setMessage] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /** 正在恢复的那一章。恢复期间禁用它的按钮，避免连点两次。 */
  const [restoring, setRestoring] = useState<string | null>(null);
  const [restored, setRestored] = useState<RecycledChapter | null>(null);
  const activeProject = useRef<string | null>(projectId);
  const requestVersion = useRef(0);

  const reload = useCallback(async () => {
    const version = ++requestVersion.current;
    if (!projectId) { setItems([]); return; }
    setLoading(true);
    try {
      const body = await listRecycleBin(projectId);
      if (version !== requestVersion.current || activeProject.current !== projectId) return;
      setItems(body.items);
      setMessage(body.message);
      setError(null);
    } catch (caught) {
      if (version !== requestVersion.current || activeProject.current !== projectId) return;
      // 不清空已有列表：上次取到的内容仍然比空列表有用，而空列表会被当成
      // 「回收站是空的」——那是一个错误的事实。
      setError(caught instanceof Error ? caught.message : '读取回收站失败。');
    } finally {
      if (version === requestVersion.current && activeProject.current === projectId) setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    activeProject.current = projectId;
    setItems([]);
    setRestored(null);
    setMessage('');
    setError(null);
    setRestoring(null);
    void reload();
    return () => { activeProject.current = null; requestVersion.current += 1; };
  }, [projectId, reload]);

  async function restore(item: RecycledChapter) {
    const chapterId = item.chapter_id;
    setRestoring(chapterId);
    setError(null);
    try {
      await restoreChapter(chapterId);
      if (activeProject.current !== projectId) return;
      setRestored(item);
      setItems(current => current.filter(chapter => chapter.chapter_id !== chapterId));
      onRestored(chapterId);
      await reload();
      if (activeProject.current === projectId) onOpenChapter?.(chapterId);
    } catch (caught) {
      if (activeProject.current !== projectId) return;
      setError(caught instanceof Error ? caught.message : '恢复失败。');
    } finally {
      if (activeProject.current === projectId) setRestoring(null);
    }
  }

  if (!projectId) {
    return <p className="tree-empty">请先在顶栏选择项目。</p>;
  }

  return <div className="recycle-bin">
    {error !== null && <div className="tree-error" role="alert">
      <p>{error}</p>
      <button type="button" className="btn small" aria-label="重新读取回收站"
        disabled={loading || restoring !== null} onClick={() => void reload()}>重试读取</button>
    </div>}
    {restored !== null && <div className="recycle-restored" role="status">
      <p>已恢复《{restored.title}》，回到原卷的第 {restored.chapter_number} 章。</p>
      {onOpenChapter && <button type="button" className="btn small"
        onClick={() => onOpenChapter(restored.chapter_id)}>打开已恢复章节</button>}
    </div>}
    {loading && items.length === 0 && <p className="hint">正在读取……</p>}

    {!loading && items.length === 0 && error === null && <p className="tree-empty">
      {message || '回收站是空的。'}
    </p>}

    {items.length > 0 && <>
      <p className="asset-count">{message}</p>
      <ul className="recycle-items">
        {items.map(item => <li key={item.chapter_id} className="recycle-item">
          <div className="recycle-item-main">
            <span className="recycle-item-name">
              第 {item.chapter_number} 章 {item.title}
            </span>
            <span className="recycle-item-meta">
              {item.word_count} 字 · <time dateTime={item.changed_at} title={new Date(item.changed_at).toLocaleString('zh-CN')}>
                {agoOf(item.changed_at)}删除
              </time>
            </span>
            <span className="recycle-item-location">恢复到原卷 · 第 {item.chapter_number} 章</span>
            {/* 有原因就显示：几天后回头判断该不该恢复时，这句话是唯一线索。 */}
            {item.reason !== null && item.reason !== '' && <span className="recycle-item-reason">
              {item.reason}
            </span>}
          </div>
          {/* 稿 4295 的「恢复」原句就是 `class="btn small"`。 */}
          <button
            type="button"
            className="btn small"
            disabled={restoring !== null}
            aria-label={`恢复第 ${item.chapter_number} 章`}
            onClick={() => void restore(item)}
          >{restoring === item.chapter_id ? '恢复中…' : '恢复'}</button>
        </li>)}
      </ul>
      {/*
        说清恢复的落点。用户最关心的是「恢复之后它在哪」——
        章节号一直被占着，所以它回到原来的位置，不会插到末尾。
      */}
      <p className="hint">
        恢复后章节回到原来的章节号位置。回收站里的章节仍然占着章节号，
        所以新建章节不会用到它们的号。
      </p>
    </>}
  </div>;
}
