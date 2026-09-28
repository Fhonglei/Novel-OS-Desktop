import { useEffect, useRef, useState } from 'react';
import { fetchAsset, fetchOutline } from '@/services/inspectorClient';
import { confirmAction, rejectAction } from '@/services/chatClient';
import { applyOutlineEdit, isOutlineEditProposal, proposeOutlineEdit, type OutlineDraft, type OutlineEditProposal } from '@/services/outlineClient';
import { ApiError } from '@/services/sidecarClient';
import type { OutlineProjection } from '@/types/inspector';
import { outlineDetails } from './outlineChapters';

interface SavedEdit { name: string; content: string; reason: string; revision: number; proposal: OutlineEditProposal | null; confirmed: boolean }

function initialEdit(item: OutlineProjection, key: string): SavedEdit {
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem(key) ?? 'null');
    if (saved && typeof saved === 'object') {
      const value = saved as Partial<SavedEdit>;
      if (typeof value.name === 'string' && typeof value.content === 'string' && typeof value.reason === 'string' && typeof value.revision === 'number') {
        return { name: value.name, content: value.content, reason: value.reason, revision: value.revision,
          proposal: isOutlineEditProposal(value.proposal) ? value.proposal : null, confirmed: value.confirmed === true };
      }
    }
  } catch { /* 存储不可用时仍允许在当前面板编辑，保存失败会另行提示。 */ }
  const details = outlineDetails(item, '');
  return { name: details.title, content: details.content, reason: '', revision: Number(item.revision), proposal: null, confirmed: false };
}

/** 保存只创建提案；用户再次确认后才调用现有 State Manager 写入口。 */
export function OutlineEditor({ projectId, item, onApplied, onClose }: {
  projectId: string; item: OutlineProjection; onApplied: () => void; onClose: () => void;
}) {
  const assetId = typeof item.asset_id === 'string' ? item.asset_id : '';
  const key = `novel-os.outline-edit:${projectId}:${assetId}`;
  const [edit, setEdit] = useState(() => initialEdit(item, key));
  const [base, setBase] = useState<OutlineDraft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [storageError, setStorageError] = useState(false);
  const [busy, setBusy] = useState(false);
  const mounted = useRef(true);
  const busyRef = useRef(false);
  const completed = useRef(false);
  const stale = edit.revision !== Number(item.revision);

  useEffect(() => {
    mounted.current = true; let cancelled = false;
    fetchAsset('outline', assetId).then(asset => {
      if (cancelled) return;
      if (asset.project_id !== projectId || asset.asset_id !== assetId) throw new Error('大纲不属于当前作品，请刷新后重新选择。');
      if (edit.proposal && isOutlineEditProposal(edit.proposal) && item.confirmed_request_id === edit.proposal.request_id
        && item.revision === edit.revision + 1) { complete(); return; }
      if (asset.status !== 'plan') throw new Error('这里只能编辑计划大纲；正式大纲须通过事实确认流程处理。');
      if (asset.payload.revision !== item.revision) throw new Error('大纲版本已变化，请关闭编辑并刷新列表。');
      const payload = asset.payload;
      if (payload.level !== item.level || !['volume', 'near_term', 'chapter'].includes(String(payload.level))) throw new Error('大纲层级不一致，请重新读取。');
      if (Array.isArray(payload.target_line_asset_ids) && payload.target_line_asset_ids.length && !Array.isArray(payload.narrative_lines)) {
        throw new Error('这条旧大纲缺少完整叙事线关联信息，无法安全保留关联，请先核对数据。');
      }
      const details = outlineDetails(item, asset.name);
      setBase({ level: payload.level as OutlineDraft['level'], name: asset.name, content: String(payload.content ?? details.content),
        covers_from: details.from, covers_to: details.to, volume_id: details.volumeId, volume_number: details.volumeNumber,
        beats: Array.isArray(payload.beats) ? payload.beats as string[] : [],
        narrative_lines: Array.isArray(payload.narrative_lines) ? payload.narrative_lines as OutlineDraft['narrative_lines'] : [] });
    }).catch(caught => { if (!cancelled) setError(caught instanceof Error ? caught.message : '大纲读取失败，请关闭后重新打开。'); });
    return () => { cancelled = true; mounted.current = false; };
  }, [assetId, projectId, item.revision, item.level]);

  useEffect(() => {
    if (completed.current) return;
    try { sessionStorage.setItem(key, JSON.stringify(edit)); setStorageError(false); }
    catch { setStorageError(true); }
  }, [key, edit]);

  function validProposal(proposal: OutlineEditProposal): boolean {
    return isOutlineEditProposal(proposal) && proposal.patch.project_id === projectId && proposal.request_id === proposal.patch.request_id
      && proposal.patch.items.length === 1 && proposal.patch.items[0]?.asset_id === assetId
      && proposal.patch.items[0]?.expected_revision === edit.revision
      && proposal.patch.items[0]?.operation === 'update'
      && proposal.patch.items[0].draft.name === edit.name.trim() && proposal.patch.items[0].draft.content === edit.content.trim();
  }

  async function run(action: () => Promise<void>) {
    if (busyRef.current) return;
    busyRef.current = true; setBusy(true); setError(null);
    try { await action(); } catch (caught) { if (mounted.current) setError(caught instanceof Error ? caught.message : '操作失败，修改已保留，请重试。'); }
    finally { busyRef.current = false; if (mounted.current) setBusy(false); }
  }
  function complete() {
    completed.current = true;
    try { sessionStorage.removeItem(key); } catch { /* 当前页面仍能以服务端版本为准刷新。 */ }
    if (mounted.current) onApplied();
  }
  async function apply() {
    const proposal = edit.proposal;
    if (!proposal || !validProposal(proposal)) throw new Error('变更单据与当前大纲不一致，已阻止确认。请返回修改后重新生成。');
    if (!edit.confirmed) {
      try {
        await confirmAction(proposal.request_id);
        // 用户已明确点击确认并应用，关闭面板不应把操作卡在半途。
        const confirmedEdit = { ...edit, confirmed: true };
        try { sessionStorage.setItem(key, JSON.stringify(confirmedEdit)); } catch { /* 写操作仍由服务端校验。 */ }
        if (mounted.current) setEdit(confirmedEdit);
      } catch (caught) {
        // 已确认但回执丢失时再次确认会返回 409；应用端仍会验证真实状态与版本。
        if (!(caught instanceof ApiError) || caught.status !== 409) throw caught;
      }
    }
    try {
      const result = await applyOutlineEdit(proposal.request_id);
      if (!result.asset_ids.includes(assetId)) throw new Error('服务端返回的应用对象不一致，请刷新核对。');
      complete();
    } catch (caught) {
      // 网络中断可能发生在成功写入之后；只有同一请求的新版投影才能证明已应用。
      const latest = await fetchOutline(projectId).catch(() => null);
      if (latest?.project_id === projectId && latest.outlines.some(row => row.asset_id === assetId
        && row.confirmed_request_id === proposal.request_id && row.revision === edit.revision + 1)) complete();
      else throw caught;
    }
  }

  return <section className="section-card" aria-label="编辑大纲">
    <header className="section-head"><strong>编辑计划大纲 · 第 {edit.revision} 版</strong></header>
    {error && <p className="error-note" role="alert">{error}</p>}
    {storageError && <p className="warning">当前浏览器无法保留跨页草稿，请保持此面板打开。</p>}
    {!base && !error && <p role="status">正在核对大纲归属与版本…</p>}
    {stale && <p className="warning">服务端已更新到第 {String(item.revision)} 版，旧修改仍保留在下面。请先核对后再重新编辑。</p>}
    <label className="field">大纲名称<input value={edit.name} maxLength={200} disabled={busy || edit.proposal !== null}
      onChange={e => setEdit(current => ({ ...current, name: e.target.value }))} /></label>
    <label className="field">大纲正文<textarea rows={6} value={edit.content} disabled={busy || edit.proposal !== null}
      onChange={e => setEdit(current => ({ ...current, content: e.target.value }))} /></label>
    <label className="field">修改原因<textarea rows={2} maxLength={2000} value={edit.reason} disabled={busy || edit.proposal !== null}
      onChange={e => setEdit(current => ({ ...current, reason: e.target.value }))} /></label>
    {base && <p className="hint">章节范围、节拍与叙事线关联保留；保存不会立即影响后续写作。</p>}
    {edit.proposal && <div className="section-body" aria-label="大纲变更预览">
      <p>{edit.proposal.summary}</p><p className="hint">{edit.confirmed ? '已确认，尚需应用。' : '尚未应用，请核对原文与修改内容。'}</p>
      <details><summary>修改前的正文</summary><p style={{ whiteSpace: 'pre-wrap' }}>{base?.content}</p></details>
      <p style={{ whiteSpace: 'pre-wrap' }}>{edit.proposal.patch.items[0]?.draft.content}</p>
    </div>}
    <div className="actions">
      {!edit.proposal && <button type="button" className="btn primary small" disabled={!base || busy || stale || !edit.name.trim() || !edit.content.trim() || !edit.reason.trim()}
        onClick={() => void run(async () => {
          const proposal = await proposeOutlineEdit(assetId, { ...base!, name: edit.name.trim(), content: edit.content.trim() }, edit.revision, edit.reason.trim());
          if (!mounted.current) return;
          if (!validProposal(proposal)) throw new Error('返回的变更不属于当前大纲，已阻止确认。');
          setEdit(current => ({ ...current, proposal, confirmed: false }));
        })}>保存为待确认变更</button>}
      {edit.proposal && <>
        <button type="button" className="btn primary small" disabled={busy || stale || !base} onClick={() => void run(apply)}>确认并应用大纲变更</button>
        <button type="button" className="btn small" disabled={busy} onClick={() => void run(async () => {
          if (!validProposal(edit.proposal!)) throw new Error('单据归属不一致，不能操作。');
          await rejectAction(edit.proposal!.request_id);
          if (mounted.current) setEdit(current => ({ ...current, proposal: null, confirmed: false }));
        })}>返回修改</button>
      </>}
      {stale && <button type="button" className="btn small" disabled={busy || !base} onClick={() => setEdit({ name: base!.name, content: base!.content, reason: '', revision: Number(item.revision), proposal: null, confirmed: false })}>放弃旧修改，使用最新版</button>}
      <button type="button" className="btn small" disabled={busy} onClick={onClose}>收起编辑（保留草稿）</button>
    </div>
  </section>;
}
