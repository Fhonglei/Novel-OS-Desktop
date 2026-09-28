/** 样本、只读预览与正式版本分开，避免一次统计直接改变写作基线。 */
import { useEffect, useRef, useState } from 'react';

import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import { StyleProfilePanel } from '@/features/phase8/StyleProfilePanel';
import type { OperationController } from '@/hooks/useOperation';
import { getChapter } from '@/services/chapterClient';
import { loadVolumeTree } from '@/services/novelClient';
import { distillStyleProfile, fetchStyleProfile, fetchStyleProfileVersions, previewStyleProfile } from '@/services/phase8Client';
import type { VolumeWithChapters } from '@/types/novel';
import type { StyleProfile, StyleProfileVersion } from '@/types/phase8';
import '@/styles/style-profile.css';

interface Props { projectId: string; operation: OperationController }
interface Preview { profile: StyleProfile; sample: string; sourceNote: string }
interface SampleOrigin { description: string; edited: boolean }

const SOURCE_LABEL = { self_written: '本人创作', revised_from_ai: '由 AI 稿修改', preset: '预设基线' };
function messageOf(error: unknown) { return error instanceof Error ? error.message : '请求失败，请重试。'; }
function dateOf(value: string | null) {
  if (value === null) return '时间未记录';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false });
}

export function StyleProfileWorkspace(props: Props) {
  if (!props.projectId) return <StateBlock type="empty" title="请先选择作品" description="文风档案按作品保存。" />;
  // 作品切换时连同异步请求归属和未保存预览一并隔离。
  return <StyleProfileEditor key={props.projectId} {...props} />;
}

function StyleProfileEditor({ projectId, operation }: Props) {
  const [current, setCurrent] = useState<StyleProfile | null>(null);
  const [versions, setVersions] = useState<StyleProfileVersion[]>([]);
  const [selectedId, setSelectedId] = useState('current');
  const [mode, setMode] = useState<'profile' | 'sample'>('profile');
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const [sample, setSample] = useState('');
  const [origin, setOrigin] = useState<SampleOrigin | null>(null);
  const [sourceNote, setSourceNote] = useState('');
  const [selfWritten, setSelfWritten] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pending, setPending] = useState<'sample' | 'preview' | 'save' | null>(null);
  const [tree, setTree] = useState<VolumeWithChapters[] | null>(null);
  const [treeLoading, setTreeLoading] = useState(false);
  const [treeError, setTreeError] = useState<string | null>(null);
  const [chapterId, setChapterId] = useState('');
  const alive = useRef(true);
  const inFlight = useRef(false);
  const didLoad = useRef(false);
  const sampleRevision = useRef(0);
  const treeInFlight = useRef(false);

  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setLoadError(null); setHistoryError(null);
    void Promise.allSettled([
      fetchStyleProfile(projectId, controller.signal), fetchStyleProfileVersions(projectId, controller.signal),
    ]).then(([profileResult, versionsResult]) => {
      if (controller.signal.aborted) return;
      if (profileResult.status === 'fulfilled') {
        setCurrent(profileResult.value.profile);
        if (!didLoad.current) setMode(profileResult.value.profile === null ? 'sample' : 'profile');
      } else setLoadError(messageOf(profileResult.reason));
      if (versionsResult.status === 'fulfilled') setVersions(versionsResult.value.items);
      else setHistoryError(messageOf(versionsResult.reason));
      didLoad.current = true; setLoading(false);
    });
    return () => controller.abort();
  }, [projectId, retry]);

  const busy = pending !== null || operation.busy;
  const sampleWords = sample.match(/[一-鿿]/g)?.length ?? 0;
  const displayed = selectedId === 'current' ? current : versions.find(item => item.asset_id === selectedId)?.profile ?? null;
  const combinedNote = [origin === null ? '手动提供的本人样章' : `${origin.description}${origin.edited ? '；读取后经过编辑' : ''}`, sourceNote.trim()].filter(Boolean).join('；');
  const validSample = sampleWords >= 20 && sampleWords <= 200000 && selfWritten && combinedNote.length <= 500;
  const historicalVersions = versions.filter(item => item.profile.version !== current?.version);

  function invalidatePreview() {
    sampleRevision.current += 1; setPreview(null); setError(null); setNotice(null);
  }
  async function perform(kind: 'sample' | 'preview' | 'save', label: string, task: (signal: AbortSignal) => Promise<void>) {
    if (inFlight.current || operation.busy) return;
    inFlight.current = true; setPending(kind); setError(null); setNotice(null);
    try {
      await operation.run(label, async signal => {
        try { await task(signal); }
        catch (caught: unknown) {
          if (alive.current) setError(signal.aborted ? '已停止等待，样本已保留。保存结果可重新读取确认。' : messageOf(caught));
          throw caught;
        }
      });
    } finally {
      inFlight.current = false;
      if (alive.current) setPending(null);
    }
  }
  async function loadChapters() {
    if (tree !== null || treeInFlight.current) return;
    treeInFlight.current = true; setTreeLoading(true); setTreeError(null);
    try {
      const loaded = await loadVolumeTree(projectId);
      if (alive.current) setTree(loaded);
    } catch (caught: unknown) { if (alive.current) setTreeError(messageOf(caught)); }
    finally { treeInFlight.current = false; if (alive.current) setTreeLoading(false); }
  }
  function readSampleChapter() {
    if (!chapterId) return;
    const revision = sampleRevision.current;
    void perform('sample', '读取文风样本章节', async signal => {
      const chapter = await getChapter(chapterId);
      if (!alive.current || signal.aborted || revision !== sampleRevision.current) return;
      if (chapter.project_id !== projectId) throw new Error('章节不属于当前作品，请重新选择。');
      const text = chapter.draft_content ?? chapter.content;
      if (!text.trim()) throw new Error('所选章节没有已保存正文，请选择另一章或粘贴本人样章。');
      const summary = tree?.flatMap(item => item.chapters).find(item => item.chapter_id === chapterId);
      invalidatePreview(); setSample(text); setSelfWritten(false);
      setOrigin({ description: `第${summary?.chapter_number ?? ''}章《${chapter.title}》 · ${chapter.draft_content !== null ? '已保存草稿' : '正式正文'} · 章节 ${chapter.chapter_id} · ${chapter.updated_at}`, edited: false });
      setNotice('已读取保存在本机的正文。请检查样本，并确认它由你本人创作。');
    });
  }
  function previewSample() {
    if (!validSample) return;
    const revision = sampleRevision.current;
    void perform('preview', '预览文风统计', async signal => {
      const response = await previewStyleProfile(projectId, sample, combinedNote, signal);
      if (!alive.current || signal.aborted || revision !== sampleRevision.current) return;
      if (response.profile === null) throw new Error('未获得统计结果，样本已保留，请重试。');
      setPreview({ profile: response.profile, sample, sourceNote: combinedNote });
    });
  }
  function savePreview() {
    if (preview === null || !selfWritten) return;
    void perform('save', '保存文风档案新版本', async signal => {
      const response = await distillStyleProfile(projectId, preview.sample, signal, preview.sourceNote);
      if (!alive.current || signal.aborted) return;
      if (response.profile === null) throw new Error('保存未返回档案，请重新读取确认结果。');
      setCurrent(response.profile); setSelectedId('current'); setMode('profile');
      setLoadError(null);
      setSample(''); setOrigin(null); setSourceNote(''); setSelfWritten(false); setPreview(null);
      setNotice(`v${response.profile.version} 已保存为当前文风档案，已有版本保留。`);
      operation.reportNotice(`文风档案 v${response.profile.version} 已保存。`);
      try {
        const history = await fetchStyleProfileVersions(projectId, signal);
        if (alive.current && !signal.aborted) { setVersions(history.items); setHistoryError(null); }
      } catch (caught: unknown) { if (alive.current) setHistoryError(`新版本已保存，版本列表读取失败：${messageOf(caught)}`); }
    });
  }

  return <MkScope><section className="style-profile-workspace" aria-label="作品文风档案">
    <div className="style-profile-main">
      <header className="style-profile-header"><div><h3>{mode === 'sample' ? '准备本人样章' : '文风统计基线'}</h3>
        <p className="hint">在本机统计句长、对白占比等特征，不会调用模型。保存后作为后续写作与审阅参考。</p>
      </div>{mode === 'profile' && <button type="button" className="btn small primary" disabled={busy || loading} onClick={() => { setMode('sample'); setNotice(null); }}>{sample ? '继续编辑样本' : '创建新版本'}</button>}</header>
      {loading && <StateBlock type="loading" title="正在读取文风档案……" />}
      {loadError !== null && <StateBlock type="error" title="未能读取当前文风档案" description={loadError}
        action={<button type="button" className="btn small" onClick={() => setRetry(value => value + 1)} disabled={busy}>重新读取</button>} />}
      {notice !== null && <p className="success-note" role="status">{notice}</p>}
      {error !== null && <p className="error-note" role="alert">{error}</p>}
      {!loading && mode === 'profile' && displayed !== null && <>
        <div className="style-profile-version-heading"><h4>v{displayed.version} <span className="tag">{selectedId === 'current' ? '当前版本' : '历史版本'}</span></h4>
          <p className="hint">{dateOf(displayed.distilled_at)} · {SOURCE_LABEL[displayed.source_type]}</p></div>
        <StyleProfilePanel profile={displayed} />
        <div className="style-sample-origin"><strong>样本来源</strong><p>{displayed.source_note ?? '这个旧版本没有记录来源说明。'}</p></div>
      </>}
      {!loading && mode === 'profile' && displayed === null && loadError === null && <StateBlock type="empty" title="还没有文风档案"
        description="提供一段本人样章，先查看统计，再决定是否保存。" action={<button type="button" className="btn small primary" onClick={() => setMode('sample')}>准备样章</button>} />}
      {!loading && mode === 'sample' && <>
        <ol className="style-profile-steps" aria-label="建立档案步骤"><li aria-current={preview === null ? 'step' : undefined}>1 准备样章</li><li aria-current={preview !== null ? 'step' : undefined}>2 查看统计</li><li>3 保存版本</li></ol>
        <fieldset className="style-sample-form" disabled={busy}>
          <p className="hint">只使用你本人创作的样章。AI 生成的章节不会自动加入样本，避免将生成文本反复作为自己的文风基线。</p>
          <details className="style-chapter-picker" onToggle={event => { if (event.currentTarget.open) void loadChapters(); }}>
            <summary>从本书章节读取样本</summary>
            <p className="hint">读取已保存的草稿或正式正文。应用不能自动判断作者，读取后需确认样本来源。</p>
            {treeLoading ? <p role="status" className="hint">正在读取章节……</p> : <div className="style-chapter-controls">
              <select aria-label="样本章节" value={chapterId} onChange={event => setChapterId(event.target.value)}><option value="">选择一章</option>
                {(tree ?? []).map(item => <optgroup key={item.volume.volume_id} label={`第${item.volume.volume_number}卷 ${item.volume.title}`}>{item.chapters.map(chapter => <option key={chapter.chapter_id} value={chapter.chapter_id}>第{chapter.chapter_number}章 {chapter.title}</option>)}</optgroup>)}</select>
              <button type="button" className="btn small" disabled={!chapterId} onClick={readSampleChapter}>{sample ? '用所选章节替换样本' : '读取所选章节'}</button>
            </div>}
            {treeError !== null && <p className="error-note" role="alert">{treeError}<button type="button" className="btn small" onClick={() => void loadChapters()}>重试</button></p>}
            {tree !== null && tree.every(item => item.chapters.length === 0) && <p className="hint">本书还没有章节，可以直接粘贴样章。</p>}
          </details>
          <div className="field"><label htmlFor="style-sample">本人样章</label><textarea id="style-sample" value={sample} rows={8} maxLength={2000000}
            placeholder="粘贴一段能代表你写作习惯的正文……" onChange={event => { invalidatePreview(); setSample(event.target.value); if (origin !== null) setOrigin({ ...origin, edited: true }); }} />
            <span className="hint">{sampleWords.toLocaleString('zh-CN')} 个有效汉字 · 至少 20 字，最多 20 万字</span></div>
          {origin !== null && <p className="hint">{origin.description}{origin.edited ? '（已编辑）' : ''}</p>}
          <div className="field"><label htmlFor="style-source-note">来源补充（选填）</label><input id="style-source-note" value={sourceNote} maxLength={200} placeholder="例如：旧作第三章，修改于本周"
            onChange={event => { invalidatePreview(); setSourceNote(event.target.value); }} /></div>
          {combinedNote.length > 500 && <p className="error-note" role="alert">来源记录超过 500 字，请缩短补充说明。</p>}
          <label className="style-source-confirm"><input type="checkbox" checked={selfWritten} onChange={event => { invalidatePreview(); setSelfWritten(event.target.checked); }} /><span>我确认这段样本由本人创作</span></label>
          <div className="style-sample-actions"><button type="button" className="btn small primary" disabled={!validSample} onClick={previewSample}>{pending === 'preview' ? '正在统计……' : preview === null ? '预览本地统计' : '重新统计'}</button>
            {sample !== '' && <button type="button" className="btn small" onClick={() => { invalidatePreview(); setSample(''); setOrigin(null); setSelfWritten(false); }}>清空样本</button>}
            {current !== null && <button type="button" className="btn small" onClick={() => setMode('profile')}>查看已保存档案</button>}</div>
        </fieldset>
        {preview !== null && <section className="style-profile-preview" aria-label="尚未保存的文风预览"><h4>统计预览 <span className="tag amber">尚未保存</span></h4>
          <StyleProfilePanel profile={preview.profile} />
          <div className="style-profile-save"><p className="hint">保存为新版本后用于后续写作。旧版本会保留，可在右侧查看。</p><button type="button" className="btn small primary" disabled={busy} onClick={savePreview}>{pending === 'save' ? '正在保存……' : '保存为新版本'}</button></div>
        </section>}
      </>}
    </div>
    <aside className="style-version-sidebar" aria-label="文风版本"><div className="style-version-sidebar-head"><h4>已保存版本</h4><button type="button" className="btn small" disabled={busy || loading} onClick={() => setRetry(value => value + 1)}>刷新</button></div>
      {current !== null && <button type="button" className="style-version-button" aria-pressed={mode === 'profile' && selectedId === 'current'} onClick={() => { setSelectedId('current'); setMode('profile'); }}>当前档案 <strong>v{current.version}</strong></button>}
      <div className="style-version-list">{historicalVersions.map(item => <button type="button" className="style-version-button" key={item.asset_id} aria-pressed={mode === 'profile' && selectedId === item.asset_id}
        onClick={() => { setSelectedId(item.asset_id); setMode('profile'); }}><strong>v{item.profile.version} · {item.profile.sample_word_count.toLocaleString('zh-CN')} 字</strong><span>{dateOf(item.profile.distilled_at)}</span></button>)}</div>
      {!loading && versions.length === 0 && historyError === null && <p className="hint">保存第一版后，来源和统计会留在这里。</p>}
      {!loading && current !== null && versions.length > 0 && historicalVersions.length === 0 && <p className="hint">还没有历史版本。</p>}
      {historyError !== null && <p className="error-note" role="alert">{historyError}</p>}
      <p className="hint">查看历史版本不会改变当前使用的档案。</p>
    </aside>
  </section></MkScope>;
}
