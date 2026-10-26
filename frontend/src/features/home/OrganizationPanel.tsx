import { useEffect, useRef, useState } from 'react';
import { loadVolumeTree } from '@/services/novelClient';
import { listManagedProjects, moveChapter, renameVolume, setProjectHidden } from '@/services/organizationClient';
import type { ManagedProject } from '@/services/organizationClient';
import type { VolumeWithChapters } from '@/types/novel';

export function OrganizationPanel({ onChanged, compact = false }: { onChanged?: (hiddenProjectId?: string) => void; compact?: boolean }) {
  const [open, setOpen] = useState(false);
  return <section className={compact ? 'home-organization-compact' : 'home-panel'}>
    <header className="home-panel-head">
      <button type="button" className="btn small" aria-expanded={open} onClick={() => setOpen(!open)}>作品与目录整理</button>
    </header>
    {open && <OrganizationContent onChanged={onChanged} />}
  </section>;
}

function OrganizationContent({ onChanged }: { onChanged: ((hiddenProjectId?: string) => void) | undefined }) {
  const [projects, setProjects] = useState<ManagedProject[]>([]);
  const [projectId, setProjectId] = useState('');
  const [tree, setTree] = useState<VolumeWithChapters[]>([]);
  const [volumeId, setVolumeId] = useState('');
  const [title, setTitle] = useState('');
  const [chapterId, setChapterId] = useState('');
  const [targetId, setTargetId] = useState('');
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const request = useRef(0);

  useEffect(() => {
    let active = true;
    listManagedProjects().then(items => { if (active) setProjects(items); })
      .catch(e => { if (active) setError(e instanceof Error ? e.message : '作品读取失败，请重新展开面板。'); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    const ticket = ++request.current;
    setTree([]); setVolumeId(''); setTitle(''); setChapterId(''); setTargetId('');
    if (!projectId) return;
    setLoading(true);
    loadVolumeTree(projectId).then(items => { if (request.current === ticket) setTree(items); })
      .catch(e => { if (request.current === ticket) setError(e instanceof Error ? e.message : '目录读取失败，请重新选择作品。'); })
      .finally(() => { if (request.current === ticket) setLoading(false); });
    return () => { request.current++; };
  }, [projectId]);

  const project = projects.find(p => p.project_id === projectId);
  const volume = tree.find(v => v.volume.volume_id === volumeId);
  const chapter = volume?.chapters.find(c => c.chapter_id === chapterId);
  const run = async (action: () => Promise<unknown>, success: string) => {
    setBusy(true); setError(''); setMessage('');
    try {
      const result = await action();
      setMessage(success);
      const hidden = result && typeof result === 'object' && 'is_hidden' in result && result.is_hidden;
      onChanged?.(hidden ? projectId : undefined);
      const [items, updatedTree] = await Promise.all([listManagedProjects(), loadVolumeTree(projectId)]);
      setProjects(items); setTree(updatedTree); setChapterId('');
    } catch (e) { setError(e instanceof Error ? e.message : '整理失败，请刷新后重试。'); }
    finally { setBusy(false); }
  };

  return <div className="home-panel-body">
    <p className="home-copy">隐藏作品后可在这里恢复，正文和设定全部保留。章节移动保留章号；已定稿章节暂不支持移动。</p>
    {error && <p role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    {loading && <p role="status">正在读取目录……</p>}
    <fieldset disabled={busy || loading} style={{ border: 0, padding: 0, display: 'grid', gap: 12 }}>
      <label>整理作品 <select aria-label="整理作品" value={projectId} onChange={e => { setProjectId(e.target.value); setError(''); setMessage(''); }}>
        <option value="">请选择作品</option>
        {projects.map(p => <option key={p.project_id} value={p.project_id}>{p.title}{p.is_hidden ? '（已隐藏）' : ''} · {p.project_id.slice(0, 6)}</option>)}
      </select></label>
      {project && <>
        <button type="button" className="btn small" onClick={() => void run(() => setProjectHidden(projectId, !project.is_hidden), project.is_hidden ? '作品已恢复到日常列表。' : '作品已隐藏，可在这里恢复。')}>
          {project.is_hidden ? '恢复作品显示' : '隐藏作品'}
        </button>
        <label>整理卷 <select aria-label="整理卷" value={volumeId} onChange={e => { setVolumeId(e.target.value); setTitle(tree.find(v => v.volume.volume_id === e.target.value)?.volume.title ?? ''); setChapterId(''); setTargetId(''); }}>
          <option value="">请选择卷</option>
          {tree.map(v => <option key={v.volume.volume_id} value={v.volume.volume_id}>第 {v.volume.volume_number} 卷 {v.volume.title}</option>)}
        </select></label>
      </>}
      {volume && <>
        <label>卷标题 <input aria-label="卷标题" value={title} maxLength={200} onChange={e => setTitle(e.target.value)} /></label>
        <button type="button" className="btn small" disabled={!title.trim() || title.trim() === volume.volume.title} onClick={() => void run(() => renameVolume(volumeId, title.trim()), '卷标题已保存。')}>保存卷标题</button>
        <label>移动章节 <select aria-label="移动章节" value={chapterId} onChange={e => setChapterId(e.target.value)}>
          <option value="">请选择未定稿章节</option>
          {volume.chapters.map(c => <option key={c.chapter_id} value={c.chapter_id} disabled={c.status === 'committed'}>第 {c.chapter_number} 章 {c.title}{c.status === 'committed' ? '（已定稿）' : ''}</option>)}
        </select></label>
        <label>目标卷 <select aria-label="目标卷" value={targetId} onChange={e => setTargetId(e.target.value)}>
          <option value="">请选择目标卷</option>
          {tree.filter(v => v.volume.volume_id !== volumeId).map(v => <option key={v.volume.volume_id} value={v.volume.volume_id}>第 {v.volume.volume_number} 卷 {v.volume.title}</option>)}
        </select></label>
        <button type="button" className="btn small" disabled={!chapter || chapter.status === 'committed' || !targetId} onClick={() => void run(() => moveChapter(chapterId, volumeId, targetId), '章节已移动，章号与正文保持不变。需要撤回时可移回原卷。')}>移动到目标卷</button>
      </>}
    </fieldset>
  </div>;
}
