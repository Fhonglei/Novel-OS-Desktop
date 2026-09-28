import { usePanelData } from '@/hooks/usePanelData';
import { getChapter } from '@/services/chapterClient';
import { fetchAsset } from '@/services/inspectorClient';
import type { ChapterContextResponse } from '@/features/chapter/chapterContextTypes';
import { fieldsFor, formatFieldValue } from '@/features/browser/assetFields';

export function ReferencePreview({ tag, label, context, selectionText, onClose }: {
  tag: string; label: string; context: ChapterContextResponse | null;
  selectionText?: string | undefined; onClose: () => void;
}) {
  const { data, loading, error, reload } = usePanelData(async () => {
    if (tag === 'selection') {
      if (!selectionText) throw new Error('当前选区已不可用，请重新选中文字后引用。');
      return selectionText;
    }
    if (!context) throw new Error('章节上下文尚未加载，请重试。');
    const id = tag.slice(tag.indexOf(':') + 1);
    if (tag.startsWith('chapter_id:')) {
      const chapter = await getChapter(id);
      if (chapter.project_id !== context.identity.project_id) throw new Error('引用章节不属于当前作品，请重新选择引用。');
      return `已保存的章节内容\n\n${chapter.draft_content ?? chapter.content}`;
    }
    if (tag.startsWith('outline_id:')) {
      const outline = context.outlines.find(item => item.outline_id === id);
      if (!outline) throw new Error('这份大纲已不在本章上下文中，请重新添加引用。');
      return outline.content;
    }
    const entity = context.entities.find(item => item.asset_id === id);
    const type = entity?.asset_type ?? (context.foreshadows.some(item => item.asset_id === id) ? 'foreshadow' : null);
    if (!type) throw new Error('引用已不在本章上下文中，请重新添加引用。');
    const asset = await fetchAsset(type, id);
    if (asset.project_id !== context.identity.project_id) throw new Error('这条设定不属于当前作品。');
    const fields = fieldsFor(asset.asset_type);
    return [asset.summary, ...[...fields.state, ...fields.profile].map(field => {
      const value = formatFieldValue(asset.payload[field.key], { assetType: asset.asset_type, key: field.key });
      return value ? `${field.label}：${value}` : null;
    })].filter(Boolean).join('\n\n') || '这条设定尚未填写正文内容。';
  }, [tag, context, selectionText], '引用内容读取失败，请重试。');
  return <section className="section-card" aria-label={`引用内容 ${label}`}>
    <header className="section-head"><strong>{label}</strong><button type="button" className="btn small" onClick={onClose}>收起引用</button></header>
    {loading && <p role="status">正在读取引用…</p>}
    {error ? <div role="alert"><p>{error}</p><button type="button" className="btn small" onClick={() => void reload()}>重试</button></div>
      : <p style={{ maxHeight: 220, overflow: 'auto', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{data}</p>}
  </section>;
}
