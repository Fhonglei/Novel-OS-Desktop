import { useEffect, useState } from 'react';

import { fetchKnowledgeDocumentContent } from '@/services/knowledgeClient';
import type {
  KnowledgeDocumentContent, KnowledgeReference, KnowledgeReferenceTarget,
} from '@/types/knowledge';

export function KnowledgeReferenceActions({ reference, canReferenceChapter, onReference }: {
  reference: KnowledgeReference;
  canReferenceChapter: boolean;
  onReference?: ((reference: KnowledgeReference, target: KnowledgeReferenceTarget) => void) | undefined;
}) {
  if (!onReference) return null;
  return <div className="kb-reference-actions">
    <button type="button" className="btn small" onClick={() => onReference(reference, 'chat')}>引用到对话</button>
    <button
      type="button" className="btn small" disabled={!canReferenceChapter}
      title={canReferenceChapter ? '附到本章对话，发送前可编辑' : '先打开一个章节，再引用到本章对话'}
      onClick={() => onReference(reference, 'chapter')}
    >引用到本章对话</button>
    {reference.document_id && <>
      <button type="button" className="btn small" disabled={!canReferenceChapter}
        title={canReferenceChapter ? '保存为本章后续任务的参考资料' : '请先打开一个章节'}
        onClick={() => onReference(reference, 'chapter_reference')}>加入本章参考</button>
      <button type="button" className="btn small" onClick={() => onReference(reference, 'proposal')}>整理为设定提案</button>
    </>}
  </div>;
}

/** 单篇原文按需加载，保留完整文本；长资料分段阅读，避免详情栏一次铺满。 */
export function KnowledgeOriginal({ projectId, documentId, canReferenceChapter, onReference }: {
  projectId: string;
  documentId: string;
  canReferenceChapter: boolean;
  onReference?: ((reference: KnowledgeReference, target: KnowledgeReferenceTarget) => void) | undefined;
}) {
  const [content, setContent] = useState<KnowledgeDocumentContent | null>(null);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const [page, setPage] = useState(0);
  const [selectedText, setSelectedText] = useState('');
  const PAGE_SIZE = 8000;

  useEffect(() => {
    let active = true;
    setContent(null); setError(''); setPage(0); setSelectedText('');
    void fetchKnowledgeDocumentContent(projectId, documentId).then(next => {
      if (active) setContent(next);
    }).catch(caught => {
      if (active) setError(caught instanceof Error ? caught.message : '读取原文失败，请重试。');
    });
    return () => { active = false; };
  }, [projectId, documentId, revision]);

  if (error) return <section className="kb-original">
    <p className="op-error" role="alert">{error}</p>
    <button type="button" className="btn small" onClick={() => setRevision(value => value + 1)}>重试原文</button>
  </section>;
  if (!content) return <p className="hint kb-original" role="status">正在读取原文…</p>;

  const pages = Math.max(1, Math.ceil(content.text.length / PAGE_SIZE));
  const visible = content.text.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);
  const reference: KnowledgeReference = {
    title: content.title, text: selectedText || visible,
    source_type: 'knowledge_document', source_id: documentId,
    document_id: documentId, source_url: content.source_url,
  };

  return <section className="kb-original" aria-label="资料原文">
    <h3>原文</h3>
    <p className="kb-source-line">
      {content.source_url
        ? <>出处：<a href={content.source_url} target="_blank" rel="noreferrer">{content.source_url}</a></>
        : '出处：导入资料未记录网页地址'}
    </p>
    <div
      className="kb-original-text" tabIndex={0}
      onMouseUp={event => {
        const selection = window.getSelection();
        if (selection?.anchorNode && selection.focusNode
          && event.currentTarget.contains(selection.anchorNode) && event.currentTarget.contains(selection.focusNode)) {
          setSelectedText(selection.toString());
        }
      }}
      onKeyUp={event => {
        const selection = window.getSelection();
        if (selection?.anchorNode && selection.focusNode
          && event.currentTarget.contains(selection.anchorNode) && event.currentTarget.contains(selection.focusNode)) {
          setSelectedText(selection.toString());
        }
      }}
    >{visible || '这份资料没有可显示的原文。'}</div>
    {pages > 1 && <nav className="kb-original-pages" aria-label="原文分页">
      <button type="button" className="btn small" disabled={page === 0} onClick={() => { setPage(page - 1); setSelectedText(''); }}>上一段</button>
      <span>{page + 1} / {pages}</span>
      <button type="button" className="btn small" disabled={page + 1 >= pages} onClick={() => { setPage(page + 1); setSelectedText(''); }}>下一段</button>
    </nav>}
    {onReference && <p className="hint">{selectedText ? `引用已选中的 ${selectedText.length} 字` : '选中文字可引用片段，未选择时引用当前显示的原文'}，发送前仍可编辑。</p>}
    {visible && <KnowledgeReferenceActions reference={reference} canReferenceChapter={canReferenceChapter} onReference={onReference} />}
  </section>;
}
