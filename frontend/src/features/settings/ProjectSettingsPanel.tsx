/** 作品参数沿用项目接口，提交时只发送用户真正修改的字段。 */
import { useEffect, useRef, useState } from 'react';

import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import { fetchProjectSettings, updateProjectSettings } from '@/services/projectSettingsClient';
import type { ProjectSettingsView } from '@/services/projectSettingsClient';
import '@/styles/project-settings.css';

interface Props {
  projectId: string;
  onSaved: () => void;
  onOpenWizard: () => void;
  onOpenCraft: () => void;
  onOpenStyle: () => void;
  onOpenArchive: () => void;
}

const GENRES = [
  { value: 'default', label: '通用' }, { value: 'fantasy', label: '玄幻' },
  { value: 'urban', label: '都市' }, { value: 'mystery', label: '悬疑' }, { value: 'scifi', label: '科幻' },
];
const NUMBERS = [
  { key: 'target_total_words', label: '全书目标字数', min: 1000, nullable: true },
  { key: 'chapter_target_words', label: '单章目标字数', min: 200, max: 50000 },
  { key: 'chapter_word_tolerance', label: '字数允许偏差（%）', min: 0, max: 100 },
  { key: 'candidate_count', label: '每次候选稿数', min: 1, max: 5 },
  { key: 'revision_max_rounds', label: '最多修订轮数', min: 0, max: 10 },
  { key: 'chapter_token_budget', label: '单章 token 预算', min: 1000, nullable: true },
  { key: 'scenes_per_chapter_min', label: '每章场景数下限', min: 1, max: 20 },
  { key: 'scenes_per_chapter_max', label: '每章场景数上限', min: 1, max: 20 },
] as const;

function toDraft(project: ProjectSettingsView): Record<string, string> {
  return Object.fromEntries([
    ['title', project.title], ['genre', project.genre], ['pov_mode', project.pov_mode], ['hook_required', String(project.hook_required)],
    ...NUMBERS.map(field => [field.key, project[field.key] === null ? '' : String(field.key === 'chapter_word_tolerance'
      ? Math.round(project.chapter_word_tolerance * 10000) / 100 : project[field.key])]),
  ]);
}

export function ProjectSettingsPanel({ projectId, onSaved, onOpenWizard, onOpenCraft, onOpenStyle, onOpenArchive }: Props) {
  const [project, setProject] = useState<ProjectSettingsView | null>(null);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const requestVersion = useRef(0);
  const saveInFlight = useRef(false);
  useEffect(() => {
    const version = ++requestVersion.current;
    saveInFlight.current = false;
    setSaving(false); setProject(null); setDraft({}); setNotice(null);
    if (!projectId) { setLoading(false); return; }
    setLoading(true); setError(null);
    fetchProjectSettings(projectId).then(loaded => {
      if (version === requestVersion.current) { setProject(loaded); setDraft(toDraft(loaded)); }
    }).catch((caught: unknown) => { if (version === requestVersion.current) setError(caught instanceof Error ? caught.message : '读取作品设置失败。'); })
      .finally(() => { if (version === requestVersion.current) setLoading(false); });
    return () => { requestVersion.current += 1; };
  }, [projectId, retry]);

  const initial = project === null ? {} : toDraft(project);
  const dirty = Object.keys(draft).some(key => draft[key] !== initial[key]);
  function change(key: string, value: string) { setDraft(current => ({ ...current, [key]: value })); setNotice(null); }

  async function save() {
    if (project === null || saveInFlight.current || !dirty) return;
    const changes: Record<string, string | number | boolean | null> = {};
    for (const key of ['title', 'genre', 'pov_mode']) {
      const value = draft[key]?.trim() ?? '';
      if (value === '') { setError('作品名、题材和叙述视角不能为空。'); return; }
      if (value !== initial[key]) changes[key] = value;
    }
    if (draft.hook_required !== initial.hook_required) changes.hook_required = draft.hook_required === 'true';
    for (const field of NUMBERS) {
      const raw = draft[field.key] ?? '';
      // 未改动的旧值不被界面重新归一化或发送。
      if (raw === initial[field.key]) continue;
      if (raw === '' && 'nullable' in field) {
        if (initial[field.key] !== '') changes[field.key] = null;
        continue;
      }
      const value = Number(raw);
      if (raw === '' || !Number.isFinite(value) || value < field.min || (field.key === 'chapter_word_tolerance' && value === 0) || ('max' in field && value > field.max)
        || (field.key !== 'chapter_word_tolerance' && !Number.isSafeInteger(value))) {
        setError(field.key === 'chapter_word_tolerance' ? '字数允许偏差应大于 0%，且不超过 100%。'
          : `${field.label}应为${field.min}${'max' in field ? ` 至 ${field.max}` : '及以上'}的整数。`);
        return;
      }
      if (raw !== initial[field.key]) changes[field.key] = field.key === 'chapter_word_tolerance' ? value / 100 : value;
    }
    if (Number(draft.scenes_per_chapter_min) > Number(draft.scenes_per_chapter_max)) {
      setError('每章场景数下限不能大于上限。'); return;
    }
    if (Object.keys(changes).length === 0) {
      setDraft(toDraft(project)); setError(null); setNotice('设置未发生变化。'); return;
    }
    const version = requestVersion.current;
    saveInFlight.current = true;
    setSaving(true); setError(null); setNotice(null);
    try {
      const saved = await updateProjectSettings(projectId, changes);
      if (version !== requestVersion.current) return;
      setProject(saved); setDraft(toDraft(saved)); setNotice('作品设置已保存，后续新任务会采用这些默认值。'); onSaved();
    } catch (caught: unknown) {
      if (version === requestVersion.current) setError(caught instanceof Error ? caught.message : '保存失败，输入已保留。');
    } finally {
      if (version === requestVersion.current) { saveInFlight.current = false; setSaving(false); }
    }
  }

  if (!projectId) return <StateBlock type="empty" title="请先选择作品" description="题材、章节默认参数、创作基线与文风都按作品保存。" />;
  if (loading) return <StateBlock type="loading" title="正在读取作品设置……" />;
  if (project === null) return <StateBlock type="error" title="未能读取作品设置" description={error}
    action={<button type="button" className="btn small" onClick={() => setRetry(value => value + 1)}>重试</button>} />;
  return <MkScope><section className="project-settings-page" aria-label="当前作品设置">
    <div className="project-settings-head"><div><h3>{project.title}</h3>
      <p className="hint">{project.chapter_count} 章 · 已确认 {project.committed_word_count.toLocaleString('zh-CN')} 字</p>
      <p className="hint">以下内容仅属于这部作品。生成向导中还可单独调整本轮参数。</p>
    </div><button type="button" className="btn small" onClick={onOpenWizard} disabled={saving}>打开生成向导</button></div>
    <form onSubmit={event => { event.preventDefault(); void save(); }}>
      <fieldset className="project-settings-form" disabled={saving}>
        <legend>作品与章节默认值</legend>
        <div className="field"><label htmlFor="project-setting-title">作品名</label><input id="project-setting-title" maxLength={200} value={draft.title ?? ''} onChange={event => change('title', event.target.value)} /></div>
        <div className="field"><label htmlFor="project-setting-genre">题材</label><select id="project-setting-genre" value={draft.genre} onChange={event => change('genre', event.target.value)}>
          {!GENRES.some(item => item.value === draft.genre) && <option value={draft.genre}>{draft.genre}</option>}
          {GENRES.map(item => <option value={item.value} key={item.value}>{item.label}</option>)}
        </select></div>
        {NUMBERS.map(field => <div className="field" key={field.key}><label htmlFor={`project-setting-${field.key}`}>{field.label}</label>
          <input id={`project-setting-${field.key}`} inputMode="decimal" value={draft[field.key] ?? ''}
            onChange={event => change(field.key, event.target.value)} placeholder={'nullable' in field ? '留空表示不设置上限' : undefined} />
          {field.key === 'candidate_count' && <span className="hint">通常 1–3 稿；最多 5 稿。</span>}
        </div>)}
        <div className="field"><label htmlFor="project-setting-pov">叙述视角</label><select id="project-setting-pov" value={draft.pov_mode} onChange={event => change('pov_mode', event.target.value)}>
          <option value="third_limited">第三人称限知</option><option value="third_omniscient">第三人称全知</option><option value="first">第一人称</option>
        </select></div>
        <div className="field"><label className="inline-field"><input type="checkbox" checked={draft.hook_required === 'true'} onChange={event => change('hook_required', String(event.target.checked))} /><span>要求章末钩子</span></label></div>
      </fieldset>
      <div className="project-settings-save"><span className="hint">{dirty ? '有未保存的作品参数。' : '与已保存设置一致。'}</span>
        <button type="submit" className="btn primary small" disabled={saving || !dirty}>{saving ? '正在保存……' : '保存作品设置'}</button>
        <button type="button" className="btn small" disabled={saving || !dirty} onClick={() => { setDraft(toDraft(project)); setError(null); setNotice(null); }}>撤销修改</button>
        {error !== null && <p className="error-note" role="alert">{error}</p>}
        {notice !== null && <p className="success-note" role="status">{notice}</p>}
      </div>
    </form>
    <div className="project-settings-links">
      <button type="button" className="btn small" onClick={onOpenCraft} disabled={saving}>创作基线</button>
      <button type="button" className="btn small" onClick={onOpenStyle} disabled={saving}>文风档案</button>
      <button type="button" className="btn small" onClick={onOpenArchive} disabled={saving}>作品导出与还原</button>
    </div>
  </section></MkScope>;
}
