import { useEffect, useState } from 'react';
import { listChapterReferences, removeChapterReference, type ChapterReference } from '@/services/chapterReferencesClient';

export function ChapterReferences({ projectId, chapterId, refresh, onOpenDocument }: {
  projectId: string; chapterId: string; refresh: number; onOpenDocument: (id: string) => void;
}) {
  const [items, setItems] = useState<ChapterReference[]>([]);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let alive = true;
    setError('');
    void listChapterReferences(projectId, chapterId).then(data => { if (alive) setItems(data); })
      .catch(reason => { if (alive) setError(String(reason)); });
    return () => { alive = false; };
  }, [projectId, chapterId, refresh, revision]);
  return <details className="kb-chapter-references">
    <summary>本章参考 · {items.length}</summary>
    <p className="hint">新写作任务按预算使用；已启动任务保留原输入。参考不会成为正式设定。</p>
    {error && <p role="alert">{error}<button className="btn small" onClick={() => setRevision(v => v + 1)}>重试</button></p>}
    {items.map(item => <div className="kb-reference-row" key={item.reference_id}>
      <button className="btn small" onClick={() => onOpenDocument(item.document_id)}>{item.title}</button>
      <span>{item.state === 'ready' ? '可用于新任务' : '原文已变化或删除，暂不使用'}</span>
      <button className="btn small" disabled={busy} onClick={() => {
        setBusy(true);
        void removeChapterReference(projectId, chapterId, item.reference_id).then(() => setRevision(v => v + 1))
          .catch(reason => setError(String(reason))).finally(() => setBusy(false));
      }}>移除</button>
    </div>)}
    {items.length === 0 && <p className="hint">打开资料，选取原文后点击“加入本章参考”。</p>}
  </details>;
}
