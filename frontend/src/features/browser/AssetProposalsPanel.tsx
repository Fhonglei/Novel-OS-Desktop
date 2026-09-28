/** 独立设定候选确认，不依赖当前章节或章节提交清单。 */
import { useEffect, useMemo, useRef, useState } from 'react';

import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import { AssetDetailPane } from '@/features/browser/AssetDetailPane';
import { AssetForm } from '@/features/browser/AssetForm';
import { isFormSupported } from '@/features/browser/assetFormFields';
import { assetTypeLabel } from '@/features/browser/bibleSections';
import { acceptAssetProposal, fetchPendingAssetProposals, rejectAssetProposal } from '@/services/bibleClient';
import { fetchSettingImport } from '@/services/settingImportClient';
import type { AssetProposalTarget } from '@/types/assetProposal';
import type { AssetView } from '@/types/inspector';

interface Props {
  projectId: string;
  target?: AssetProposalTarget | null;
  onChanged: () => void;
}

function sourceLabel(asset: AssetView): string {
  if (asset.proposed_in_run) return `来源任务 ${asset.proposed_in_run.slice(0, 8)}`;
  if (asset.proposed_by_agent === 'setting_structurer') return '设定整理提案';
  if (asset.proposed_by_agent) return 'AI 提案';
  return '手工录入';
}

export function AssetProposalsPanel({ projectId, target, onChanged }: Props) {
  const [items, setItems] = useState<AssetView[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [batchTitle, setBatchTitle] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [query, setQuery] = useState('');
  const [revision, setRevision] = useState(0);
  const generation = useRef(0);
  const busyRef = useRef(false);
  const assetId = target?.assetId;
  const importSessionId = target?.importSessionId;

  useEffect(() => {
    const current = ++generation.current;
    setLoading(true); setError(null); setNotice(null); setBatchTitle(null);
    setEditing(false); setReason(''); setBusy(false); busyRef.current = false;
    if (!projectId) { setLoading(false); setItems([]); return; }
    Promise.all([
      fetchPendingAssetProposals(projectId),
      importSessionId ? fetchSettingImport(importSessionId) : Promise.resolve(null),
    ]).then(([pending, batch]) => {
      if (current !== generation.current) return;
      if (batch !== null && batch.project_id !== projectId) throw new Error('这次导入属于另一部作品，请返回原作品查看。');
      if (batch !== null && batch.created_total > 0 && batch.chunks.every(chunk => chunk.created_asset_ids === undefined)) {
        throw new Error('导入记录尚未提供候选定位信息，请更新后端后重试。');
      }
      const batchIds = batch === null ? null : new Set(batch.chunks.flatMap(chunk => chunk.created_asset_ids ?? []));
      const scoped = pending.filter(asset => asset.project_id === projectId
        && asset.status === 'candidate' && asset.lifecycle === 'active'
        && (!assetId || asset.asset_id === assetId)
        && (batchIds === null || batchIds.has(asset.asset_id)));
      setItems(scoped);
      setBatchTitle(batch?.title ?? null);
      setSelectedId(previous => scoped.some(asset => asset.asset_id === previous) ? previous : scoped[0]?.asset_id ?? null);
    }).catch((caught: unknown) => {
      if (current === generation.current) setError(caught instanceof Error ? caught.message : '读取待确认设定失败。');
    }).finally(() => { if (current === generation.current) setLoading(false); });
    return () => { generation.current += 1; };
  }, [projectId, assetId, importSessionId, revision]);

  const selected = items.find(asset => asset.asset_id === selectedId) ?? null;
  const groups = useMemo(() => {
    const result = new Map<string, AssetView[]>();
    const needle = query.trim().toLocaleLowerCase();
    for (const asset of items) {
      if (needle && ![asset.name, asset.summary ?? '', ...asset.tags].join(' ').toLocaleLowerCase().includes(needle)) continue;
      const label = batchTitle === null ? sourceLabel(asset) : `导入：${batchTitle}`;
      result.set(label, [...(result.get(label) ?? []), asset]);
    }
    return [...result.entries()];
  }, [items, query, batchTitle]);

  async function decide(action: 'canon' | 'plan' | 'reject') {
    if (selected === null || busyRef.current) return;
    if (action === 'reject' && reason.trim() === '') {
      setError('请写明拒绝原因，之后可在回收站查看或恢复。');
      return;
    }
    const current = generation.current;
    const asset = selected;
    busyRef.current = true; setBusy(true); setError(null); setNotice(null);
    try {
      if (action === 'reject') await rejectAssetProposal(asset.asset_id, reason.trim());
      else await acceptAssetProposal(asset.asset_id, { targetStatus: action, ...(reason.trim() ? { reason: reason.trim() } : {}) });
      if (current !== generation.current) return;
      setItems(previous => previous.filter(item => item.asset_id !== asset.asset_id));
      setSelectedId(null);
      setReason('');
      setNotice(action === 'reject' ? `已拒绝「${asset.name}」，可在回收站恢复。`
        : `已将「${asset.name}」确认为${action === 'canon' ? '正式设定' : '计划'}。确认记录已保存。`);
      onChanged();
    } catch (caught: unknown) {
      if (current === generation.current) setError(caught instanceof Error ? caught.message : '处理没有完成，请重试。');
    } finally {
      if (current === generation.current) { busyRef.current = false; setBusy(false); }
    }
  }

  if (!projectId) return <StateBlock type="empty" title="请先选择作品" description="待确认设定属于整部作品。" />;
  if (loading) return <StateBlock type="loading" title="正在读取待确认设定……" />;
  if (error !== null && items.length === 0) return <StateBlock type="error" title="待确认设定未能读取" description={error}
    action={<button type="button" className="btn small" onClick={() => setRevision(value => value + 1)}>重试</button>} />;

  return <MkScope><section className="asset-proposals-page" aria-label="待确认设定">
    <div className="asset-proposals-summary">
      <div><h3>{batchTitle === null ? assetId ? '确认这条设定' : '作品待确认设定' : `导入：${batchTitle}`}</h3>
        <p className="hint">{items.length} 条待处理。逐条确认正式设定、保留为计划或拒绝；这里的操作只处理设定。</p></div>
      <button type="button" className="btn small" disabled={busy || editing} onClick={() => setRevision(value => value + 1)}>刷新</button>
    </div>
    {notice !== null && <p className="success-note" role="status">{notice}</p>}
    {items.length === 0 ? <StateBlock type="ok" title="当前范围没有待确认设定"
      description={assetId ? '这条设定已处理，或已不在待确认列表中。' : batchTitle !== null ? '本批已产生的候选均已处理，或本批尚未产生候选。' : '后续手工录入和 AI 整理产生的候选会出现在这里。'} />
      : <div className={`asset-proposals-layout${editing ? ' is-editing' : ''}`}>
        <nav className="asset-proposals-list" aria-label="待确认清单">
          <input aria-label="搜索待确认设定" value={query} disabled={busy || editing} placeholder="搜索名称、摘要、标签" onChange={event => setQuery(event.target.value)} />
          {groups.length === 0 && <p className="hint">没有匹配项，可清空搜索。</p>}
          {groups.map(([label, assets]) => <section key={label}>
            <h4>{label}</h4>{assets.map(asset => <button type="button" key={asset.asset_id}
              className="bible-search-result" aria-pressed={selectedId === asset.asset_id} disabled={busy || editing}
              onClick={() => { setSelectedId(asset.asset_id); setReason(''); setError(null); }}>
              <strong>{asset.name}</strong><span className="hint">{assetTypeLabel(asset.asset_type)} · 待确认</span>
              {asset.summary && <span className="asset-summary">{asset.summary}</span>}
            </button>)}
          </section>)}
        </nav>
        <div className="asset-proposals-detail">
          {selected === null ? <StateBlock size="mini" type="empty" title="选择下一条设定继续确认" />
            : editing ? <AssetForm key={selected.asset_id} projectId={projectId} assetType={selected.asset_type}
              label={assetTypeLabel(selected.asset_type)} editing={selected} onCancel={() => setEditing(false)}
              onSaved={saved => {
                setItems(previous => previous.map(asset => asset.asset_id === saved.asset_id ? saved : asset));
                setEditing(false); setNotice('修改已保存，仍为待确认。核对后可选择正式或计划。'); onChanged();
              }} />
              : <>
                <AssetDetailPane asset={selected} sectionLabel={assetTypeLabel(selected.asset_type)} />
                <div className="asset-proposals-actions">
                  <div className="field"><label htmlFor="proposal-reason">处理原因（拒绝时必填）</label>
                    <textarea id="proposal-reason" value={reason} maxLength={1000} rows={2} disabled={busy}
                      onChange={event => setReason(event.target.value)} placeholder="写明依据，之后可在变更历史回看" /></div>
                  {error !== null && <p className="error-note" role="alert">{error}</p>}
                  <div className="acts">
                    {selected.allowed_transitions.includes('canon') && selected.asset_type !== 'reference' && <button type="button"
                      className="btn primary small" disabled={busy} onClick={() => void decide('canon')}>确认正式设定</button>}
                    {selected.allowed_transitions.includes('plan') && <button type="button" className="btn small" disabled={busy}
                      onClick={() => void decide('plan')}>接受为计划</button>}
                    {isFormSupported(selected.asset_type) && <button type="button" className="btn small" disabled={busy}
                      onClick={() => setEditing(true)}>修改后确认</button>}
                    <button type="button" className="btn small" disabled={busy} onClick={() => void decide('reject')}>拒绝这条设定</button>
                    {busy && <span className="hint" role="status">正在保存处理结果……</span>}
                  </div>
                  <p className="hint">正式设定会影响后续生成；计划保持可调整。参考素材不能确认为作品事实。</p>
                </div>
              </>}
        </div>
      </div>}
  </section></MkScope>;
}
