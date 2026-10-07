import { useEffect, useState } from 'react';
import { callSidecar } from '@/services/sidecarClient';

type Mode = 'always' | 'auto' | 'disabled';
interface Skill { name: string; content: string; keywords: string[] }
interface Binding { skill_id: string; mode: Mode }
interface Configuration { instructions: string; skills: Binding[] }
interface Response { configuration: Configuration; library: Record<string, Skill> }

export function AgentCustomization({ agentId }: { agentId: string }) {
  const [data, setData] = useState<Response | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [retry, setRetry] = useState(0);
  const [name, setName] = useState('');
  const [content, setContent] = useState('');
  const [keywords, setKeywords] = useState('');
  const endpoint = `/api/agent-customizations/${encodeURIComponent(agentId)}`;
  useEffect(() => {
    let alive = true;
    void callSidecar<Response>(endpoint).then(value => { if (alive) { setData(value); setError(''); } })
      .catch(reason => { if (alive) setError(String(reason)); });
    return () => { alive = false; };
  }, [endpoint, retry]);
  async function save() {
    if (!data) return;
    setBusy(true); setError(''); setNotice('');
    try {
      await callSidecar(endpoint, { method: 'PUT', body: JSON.stringify(data.configuration) });
      setNotice('已保存，后续调用使用新指令与技能。');
    } catch (reason) { setError(String(reason)); }
    finally { setBusy(false); }
  }
  return <section className="agent-customization" aria-label="职责指令与技能">
    <h3>职责指令与技能</h3>
    <p className="hint">此职责在所有作品中共用。作品设定与文风仍在设定库管理。</p>
    {error && <p role="alert">{error}<button className="btn small" onClick={() => setRetry(v => v + 1)}>重试读取</button></p>}
    {notice && <p role="status">{notice}</p>}
    {data && <>
      <label className="field">长期指令<textarea aria-label="职责长期指令" rows={6} maxLength={16000}
        value={data.configuration.instructions} disabled={busy}
        placeholder="例如：规划时明确人物动机与冲突，不提前写正文。"
        onChange={event => setData({ ...data, configuration: { ...data.configuration, instructions: event.target.value } })} /></label>
      <p className="hint">留空沿用默认职责。这里的要求不会覆盖工具权限与设定确认规则。</p>
      <h4>共享技能</h4>
      <p className="hint">“按关键词”仅在输入材料命中所填关键词时加载；“每次使用”固定加载。“不使用”保留技能但不加载。</p>
      {Object.entries(data.library).map(([id, skill]) => <div className="agent-skill-row" key={id}>
        <details><summary>{skill.name}</summary><pre>{skill.content}</pre></details>
        <select aria-label={`${skill.name}使用方式`} disabled={busy} value={data.configuration.skills.find(item => item.skill_id === id)?.mode ?? 'disabled'}
          onChange={event => setData({ ...data, configuration: { ...data.configuration,
            skills: [...data.configuration.skills.filter(item => item.skill_id !== id), { skill_id: id, mode: event.target.value as Mode }] } })}>
          <option value="disabled">不使用</option><option value="auto">按关键词</option><option value="always">每次使用</option>
        </select>
      </div>)}
      <div className="acts"><button className="btn primary small" disabled={busy} onClick={() => void save()}>保存指令与技能</button>
        <button className="btn small" disabled={busy} onClick={() => setData({ ...data, configuration: { instructions: '', skills: [] } })}>恢复默认（保存后生效）</button></div>
      <details className="agent-skill-import"><summary>添加技能 / 导入 SKILL.md</summary>
        <label className="field">技能名称<input value={name} maxLength={80} onChange={event => setName(event.target.value)} /></label>
        <label className="field">触发关键词（逗号分隔）<input value={keywords} onChange={event => setKeywords(event.target.value)} /></label>
        <label className="field">技能内容<textarea value={content} rows={6} maxLength={24000} onChange={event => setContent(event.target.value)} /></label>
        <input type="file" accept=".md,.txt" aria-label="导入技能文件" disabled={busy} onChange={event => {
          const file = event.target.files?.[0];
          if (file) void file.text().then(text => {
            if (text.length > 24000) { setError('技能超过 24000 字，请精简后导入。'); return; }
            setContent(text); if (!name) setName(file.name.replace(/\.(md|txt)$/i, ''));
          }).catch(reason => setError(String(reason)));
          event.target.value = '';
        }} />
        <button className="btn small" disabled={busy || !name.trim() || !content.trim()} onClick={() => {
          setBusy(true); setError('');
          void callSidecar<Skill & { skill_id: string }>('/api/agent-customizations/skills/import', { method: 'POST',
            body: JSON.stringify({ name, content, keywords: keywords.split(/[,，]/).map(word => word.trim()).filter(Boolean) }) })
            .then(skill => { setData(current => current ? { ...current, library: { ...current.library, [skill.skill_id]: skill } } : current);
              setName(''); setContent(''); setKeywords(''); setNotice('已加入共享技能库，选择使用方式并保存后生效。'); })
            .catch(reason => setError(String(reason))).finally(() => setBusy(false));
        }}>加入共享技能库</button>
        <p className="hint">支持文本指令；技能中的脚本与外部文件不会自动执行。</p>
      </details>
    </>}
  </section>;
}
