/** 当前协作仅使用真实任务与持久委派关系，不从职责目录推测执行顺序。 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { MkScope } from '@/components/MkScope';
import { WorkflowTimeline } from './WorkflowTimeline';
import { roleName } from './roleCatalog';
import { JOB_STATUS_LABELS, JOB_TYPE_LABELS } from '@/features/console/jobLabels';
import { useVisiblePolling } from '@/hooks/useVisiblePolling';
import { fetchCollaborations, type CollaborationItem, type CollaborationResponse } from '@/services/agentCenterClient';
import { cancelJob, pauseJob, resumeJob, fetchJobNodeEvents } from '@/services/inspectorClient';
import { getWorkflowState, type WorkflowSnapshot } from '@/services/wizardClient';
import { callSidecar } from '@/services/sidecarClient';
import { BlueprintView } from '@/features/wizard/BlueprintView';
import { TaskInputs } from './TaskInputs';
import type { JobNodeEvents } from '@/types/inspector';

const ACTIVE = ['pending', 'running', 'paused', 'awaiting_user', 'approved'];
const launchLabels: Record<string, string> = { pending: '等待操作批准', succeeded: '操作已返回', rejected: '操作未批准', approved: '操作已批准' };
function status(item: CollaborationItem) {
  if (item.kind === 'delegation') return launchLabels[item.status] ?? JOB_STATUS_LABELS[item.status as keyof typeof JOB_STATUS_LABELS] ?? item.status;
  return JOB_STATUS_LABELS[item.status as keyof typeof JOB_STATUS_LABELS] ?? item.status;
}
function title(item: CollaborationItem) {
  if (item.delegation) return roleName({ agent_id: item.delegation.agent_id, agent_name: item.delegation.agent_id });
  if (item.kind === 'postcommit') return '设定与记忆整理';
  return JOB_TYPE_LABELS[item.job?.job_type ?? ''] ?? '创作任务';
}
function chapter(item: CollaborationItem) {
  return item.chapter_title ? `${item.chapter_number ?? ''} · ${item.chapter_title}` : '未关联章节';
}
function key(item: CollaborationItem) { return `${item.kind}:${item.id}`; }
function source(item: CollaborationItem) {
  return item.delegation ? `主助手 · ${item.delegation.session_title}` : item.kind === 'postcommit' ? '定稿后处理' : '工作台任务 · 发起来源未记录';
}
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false });

export function CurrentCollaboration({ projectId, onOpenJob, onOpenMemory }: {
  projectId: string;
  onOpenJob?: ((jobId: string, chapterId: string) => void) | undefined;
  onOpenMemory?: (() => void) | undefined;
}) {
  const [data, setData] = useState<CollaborationResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [offset, setOffset] = useState(0);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [session, setSession] = useState('all');
  const [detailOpen, setDetailOpen] = useState(false);
  const detailRef = useRef<HTMLElement>(null);
  const returnFocus = useRef<HTMLElement | null>(null);
  function closeDetail() { setDetailOpen(false); returnFocus.current?.focus(); }
  useEffect(() => { if (detailOpen) detailRef.current?.focus(); }, [detailOpen, selectedKey]);
  const request = useRef(0);
  const load = useCallback(async () => {
    const version = ++request.current;
    if (!projectId) return;
    setLoading(true);
    try {
      const next = await fetchCollaborations(projectId, offset);
      if (version !== request.current) return;
      setData(next); setError(null);
      setSelectedKey(current => next.items.some(x => key(x) === current) ? current
        : next.items.length ? key(next.items.find(x => ACTIVE.includes(x.status)) ?? next.items[0]!) : null);
    } catch (e) {
      if (version === request.current) setError(e instanceof Error ? e.message : '读取协作记录失败，请重试。');
    } finally { if (version === request.current) setLoading(false); }
  }, [projectId, offset]);
  useEffect(() => { void load(); return () => { request.current++; }; }, [load]);
  // 即使选中历史任务也继续发现新任务；后台页由可见性钩子暂停。
  useVisiblePolling(() => { if (!loading) void load(); }, 5000, projectId !== '');
  const items = data?.items ?? [];
  const sessions = [...new Map(items.filter(x => x.delegation).map(x => [x.delegation!.session_id, x.delegation!.session_title])).entries()];
  const filtered = items.filter(x => session === 'all' || (session === 'direct' ? !x.delegation : x.delegation?.session_id === session));
  const selected = filtered.find(x => key(x) === selectedKey) ?? filtered[0] ?? null;
  const siblings = selected?.delegation ? items.filter(x => x.delegation?.session_id === selected.delegation!.session_id) : selected ? [selected] : [];
  const plan = selected?.delegation ? data?.plans[selected.delegation.session_id] : null;
  return <MkScope><div className="agent-collaboration">
    <nav className="collaboration-list" aria-label="协作记录">
      <label>会话与任务<select aria-label="筛选协作会话" value={session} onChange={e => { setSession(e.target.value); setDetailOpen(false); }}>
        <option value="all">全部协作记录</option><option value="direct">工作台与定稿后处理</option>
        {sessions.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
      </select></label>
      <div className="collaboration-actions"><span>{items.filter(x => ACTIVE.includes(x.status)).length} 项未结束</span><button className="btn small" onClick={() => void load()} disabled={loading}>刷新</button></div>
      {error && <p role="alert">{error} {data && '保留上次读取的记录。'}</p>}
      {!data && loading && <p role="status">正在读取协作记录……</p>}
      {filtered.map(item => <button key={key(item)} className={`collaboration-record${key(item) === (selected && key(selected)) ? ' on' : ''}`} aria-pressed={selected !== null && key(item) === key(selected)} onClick={() => { setSelectedKey(key(item)); setDetailOpen(false); }}>
        <strong>{title(item)} <span>{status(item)}</span></strong><span>{chapter(item)}</span><small>{source(item)}</small><time>{date(item.created_at)}</time>
      </button>)}
      {data && !filtered.length && <p>这里还没有协作记录。可以在 AI 助手中提出写作要求，或从工作台发起任务。</p>}
      <div className="collaboration-actions"><button className="btn small" disabled={offset === 0 || loading} onClick={() => { setOffset(v => Math.max(0, v - 30)); setSession('all'); }}>上一页</button><span>历史 {Math.floor(offset / 30) + 1} 页</span><button className="btn small" disabled={!data || offset + data.limit >= data.history_total || loading} onClick={() => { setOffset(v => v + 30); setSession('all'); }}>下一页</button></div>
    </nav>
    <main className="collaboration-main">
      {selected ? <>
        <header><small>{ACTIVE.includes(selected.status) ? '进行中的协作' : `历史记录 · ${date(selected.created_at)}`}</small><h2>{source(selected)}</h2>
          <p>{selected.delegation ? '以下是此会话本页已登记的委派任务；更早记录可在左侧翻页查看。' : '此任务没有主助手委派记录，按实际任务展示。'}</p></header>
        {plan && <details><summary>助手计划 · 与执行状态分开记录</summary><p>{plan.explanation}</p><ol>{plan.steps.map((step, i) => <li key={i}>{step.title} · {({ pending: '计划待办', in_progress: '计划进行中', completed: '计划标记完成' } as Record<string, string>)[step.status] ?? step.status}</li>)}</ol></details>}
        <div className="collaboration-cards">{siblings.map(item => <article key={key(item)} className={`collaboration-card${key(item) === key(selected) ? ' on' : ''}`}>
          <div className="collaboration-actions"><h3>{title(item)}</h3><span className="tag">{status(item)}</span></div>
          <p>{chapter(item)}</p><p>{item.delegation?.instruction || item.job?.progress_note || '任务要求见详情。'}</p>
          {item.delegation?.blueprint_job_id && <p className="collaboration-dependency">← 复用已登记的章节蓝图{items.some(x => x.id === item.delegation?.blueprint_job_id) && <button className="btn small" onClick={() => setSelectedKey(`job:${item.delegation!.blueprint_job_id}`)}>查看蓝图来源</button>}</p>}
          {item.audit_count === 0 && item.status === 'completed' && <p className="hint">任务已结束，模型调用记录缺失；成果可在详情中读取。</p>}
          <button className="btn small" onClick={event => { returnFocus.current = event.currentTarget; setSelectedKey(key(item)); setDetailOpen(true); }}>查看任务详情</button>
        </article>)}</div>
        <p className="hint">这里只展示已登记的任务。规划、写作、审稿等内部工作流步骤可在任务时间线查看。</p>
      </> : <><h2>当前没有可展示的协作</h2><p>切换到“全部职责”了解各类 Agent 的用途和配置。</p></>}
    </main>
    {selected && <aside ref={detailRef} tabIndex={-1} className={`collaboration-detail${detailOpen ? ' is-open' : ''}`} aria-label="任务详情" onKeyDown={event => { if (event.key === 'Escape' && detailOpen) { event.stopPropagation(); closeDetail(); } }}>
      <button className="btn small collaboration-detail-close" onClick={closeDetail}>返回协作</button>
      <TaskDetail key={key(selected)} item={selected} onChanged={load} onOpenJob={onOpenJob} onOpenMemory={onOpenMemory} />
    </aside>}
  </div></MkScope>;
}

function TaskDetail({ item, onChanged, onOpenJob, onOpenMemory }: {
  item: CollaborationItem; onChanged: () => Promise<void>;
  onOpenJob?: ((jobId: string, chapterId: string) => void) | undefined;
  onOpenMemory?: (() => void) | undefined;
}) {
  const [events, setEvents] = useState<JobNodeEvents | null>(null);
  const [eventError, setEventError] = useState<string | null>(null);
  const [snapshot, setSnapshot] = useState<WorkflowSnapshot | null>(null);
  const [artifacts, setArtifacts] = useState<unknown>(null);
  const [artifactError, setArtifactError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const eventRequest = useRef(0);
  useEffect(() => {
    if (item.kind !== 'job') return;
    const version = ++eventRequest.current;
    void fetchJobNodeEvents(item.id).then(next => { if (version === eventRequest.current) { setEvents(next); setEventError(null); } })
      .catch(e => { if (version === eventRequest.current) setEventError(String(e)); });
    return () => { eventRequest.current++; };
  }, [item.id, item.kind, item.updated_at, item.audit_count]);
  async function control(action: 'pause' | 'resume' | 'cancel') {
    setBusy(true); setActionError(null);
    try { await ({ pause: pauseJob, resume: resumeJob, cancel: cancelJob })[action](item.id); }
    catch (e) { setActionError(e instanceof Error ? e.message : '操作失败，请刷新状态后重试。'); }
    finally { await onChanged(); setBusy(false); }
  }
  async function readArtifacts() {
    setBusy(true); setArtifactError(null);
    try {
      if (item.kind === 'postcommit') {
        setArtifacts(await callSidecar(`/api/postcommit-tasks/audits?task_id=${encodeURIComponent(item.id)}`));
      } else {
        const next = await getWorkflowState(item.id);
        setSnapshot(next);
        const result = await callSidecar(`/api/jobs/${encodeURIComponent(item.id)}/${item.job?.job_type === 'chapter_summarize' ? 'summary' : 'findings'}`);
        setArtifacts(result);
      }
      setLoaded(true);
    } catch (e) { setArtifactError(e instanceof Error ? e.message : '读取成果失败，请重试。'); }
    finally { setBusy(false); }
  }
  return <>
    <h2>{title(item)}</h2><p>{chapter(item)} · {status(item)}</p>
    <h3>任务要求</h3><p>{item.delegation?.instruction || snapshot?.instruction || '未读取到具体要求。可读取成果与工作流快照核对。'}</p>
    <p>{item.job?.progress_note}</p>{item.job?.error_detail && <p role="alert">{item.job.error_detail}</p>}
    <div className="collaboration-actions">{item.actions.map(action => <button className="btn small" key={action} disabled={busy} onClick={() => void control(action)}>{{ pause: '暂停', resume: '继续', cancel: '停止任务' }[action]}</button>)}</div>
    {actionError && <p role="alert">{actionError}</p>}
    {item.status === 'awaiting_user' && <p>等待作者处理，请进入本任务的原有确认流程。</p>}
    {item.job && ['chapter_generate', 'chapter_review', 'chapter_revise'].includes(item.job.job_type) && item.chapter_id && onOpenJob && <button className="btn small" onClick={() => onOpenJob(item.id, item.chapter_id!)}>打开本任务工作流</button>}
    <h3>任务成果</h3>
    {item.kind === 'job' && <TaskInputs key={item.id} jobId={item.id} />}
    {item.kind === 'delegation' ? <p>尚未关联后台任务 ID。操作返回不代表专业任务已完成，请回到助手核对执行响应。</p> : <button className="btn small" disabled={busy} onClick={() => void readArtifacts()}>{loaded ? '刷新本任务成果' : '读取本任务成果'}</button>}
    {artifactError && <p role="alert">{artifactError}</p>}
    {loaded && <div className="collaboration-artifacts">
      {snapshot?.prose_draft && <details open><summary>正文{snapshot.prose_committed ? ' · 已确认稿件' : ' · 草稿'}</summary><p className="collaboration-prose">{snapshot.prose_draft}</p></details>}
      {snapshot?.blueprint && <details><summary>章节蓝图</summary>{Array.isArray(snapshot.blueprint.key_beats) && Array.isArray(snapshot.blueprint.scene_list) ? <BlueprintView blueprint={snapshot.blueprint} /> : <Artifact value={snapshot.blueprint} />}</details>}
      {snapshot?.blueprint_source_job_id && <p>蓝图来源：{snapshot.blueprint_source_job_id}</p>}
      <Artifact value={artifacts} />
      {!snapshot?.blueprint && !snapshot?.prose_draft && isEmptyArtifact(artifacts) && <p>未找到此任务的对应成果。{item.status === 'completed' ? '任务虽标记完成，仍需核对原始执行记录。' : '可在任务推进后刷新。'}</p>}
    </div>}
    {item.kind === 'postcommit' && <><p>提取完成不等于正式记忆已更新，提案仍需作者确认。</p>{onOpenMemory && <button className="btn small" onClick={onOpenMemory}>查看待确认设定提案</button>}</>}
    {item.job && <><h3>本次实际调用</h3><p>{events?.entries.length ? [...new Set(events.entries.map(x => x.model_name))].join('、') : '模型未知 · 没有可用的调用记录'}</p>
      {events && events.total_count > 0 && <p>已显示记录的用量：{events.entries.reduce((n, x) => n + x.input_tokens + x.output_tokens, 0).toLocaleString('zh-CN')} token{events.truncated ? '（记录未全部载入）' : ''}</p>}
      <WorkflowTimeline workflow={{ job: item.job, events, loading: !events && !eventError, error: eventError }} onRetry={() => { void fetchJobNodeEvents(item.id).then(setEvents).then(() => setEventError(null)).catch(e => setEventError(String(e))); }} /></>}
    <details><summary>高级信息</summary><p>来源：{source(item)}</p><p>任务 ID：{item.id}</p><p>创建：{date(item.created_at)}</p><p>更新：{date(item.updated_at)}</p>{item.delegation && <><p>回合：{item.delegation.turn_id}</p>{item.delegation.blueprint_job_id && <p>蓝图来源任务：{item.delegation.blueprint_job_id}</p>}</>}</details>
  </>;
}

function isEmptyArtifact(value: unknown): boolean {
  if (value === null || value === undefined || value === '') return true;
  if (Array.isArray(value)) return value.length === 0;
  if (typeof value === 'object') return Object.entries(value).every(([k, v]) => ['job_id', 'message', 'total', 'total_count'].includes(k) || isEmptyArtifact(v));
  return false;
}
/** 结构化产物递归展示；内容作为文本渲染，不能执行模型输出的 HTML。 */
function Artifact({ value }: { value: unknown }) {
  if (value === null || value === undefined) return null;
  if (typeof value !== 'object') return <p className="collaboration-prose">{String(value)}</p>;
  if (Array.isArray(value)) return <div>{value.map((v, i) => <Artifact key={i} value={v} />)}</div>;
  const labels: Record<string, string> = { summary: '摘要', key_points: '要点', covered_chars: '覆盖字数', findings: '审稿意见', items: '执行记录', description: '说明', suggestion: '建议', severity: '严重度', message: '说明', written: '写入记录', outcome: '结果', attempt_no: '尝试次数' };
  return <dl>{Object.entries(value).filter(([k, v]) => !['job_id', 'chapter_id', 'project_id', 'total', 'total_count'].includes(k) && v !== null && !(Array.isArray(v) && !v.length)).map(([k, v]) => <div key={k}><dt>{labels[k] ?? k}</dt><dd><Artifact value={v} /></dd></div>)}</dl>;
}
