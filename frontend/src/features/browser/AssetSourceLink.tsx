import { useEffect, useRef, useState } from 'react';
import { loadVolumeTree } from '@/services/novelClient';
import type { AssetView } from '@/types/inspector';
import type { OutlineChapterNavigation } from './outlineChapters';

/** 使用真实章节归属与唯一原文匹配；找不到来源时不猜偏移。 */
export function AssetSourceLink({ asset, onOpenChapter }: {
  asset: AssetView; onOpenChapter?: OutlineChapterNavigation | undefined;
}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const intent = useRef(0);
  useEffect(() => { setError(null); setBusy(false); return () => { intent.current += 1; }; }, [asset.asset_id, asset.project_id]);
  const field = asset.asset_type === 'foreshadow' ? 'planted_in_chapter'
    : asset.asset_type === 'narrative_line' ? 'last_active_chapter'
      : asset.asset_type === 'character' ? 'first_appearance_chapter' : null;
  const number = field ? asset.payload[field] : null;
  if (!onOpenChapter || typeof number !== 'number' || !Number.isInteger(number) || number < 1) return null;
  async function open() {
    const request = ++intent.current; setBusy(true); setError(null);
    try {
      const tree = await loadVolumeTree(asset.project_id);
      if (request !== intent.current) return;
      const candidates = tree.filter(volume => volume.volume.project_id === asset.project_id)
        .flatMap(volume => volume.chapters.filter(chapter => chapter.volume_id === volume.volume.volume_id))
        .filter(chapter => chapter.chapter_number === number);
      if (candidates.length !== 1) throw new Error('找不到唯一的来源章节，请核对章节号，或在回收站恢复章节后重试。');
      await onOpenChapter!({ projectId: asset.project_id, chapterId: candidates[0]!.chapter_id, destination: 'manuscript',
        excerpt: asset.asset_type === 'foreshadow' && typeof asset.payload.hint_description === 'string' ? asset.payload.hint_description : undefined });
    } catch (caught) {
      if (request === intent.current) setError(caught instanceof Error ? caught.message : '打开来源失败，请重试。');
    } finally { if (request === intent.current) setBusy(false); }
  }
  return <div className="dgrp">
    <button type="button" className="btn small" disabled={busy} onClick={() => void open()}>
      {busy ? '正在打开来源…' : asset.asset_type === 'foreshadow' ? '跳到埋设原文' : asset.asset_type === 'character' ? '查看首次出场章' : '查看最近推进章'}
    </button>
    {error && <p className="error-note" role="alert">{error}</p>}
  </div>;
}
