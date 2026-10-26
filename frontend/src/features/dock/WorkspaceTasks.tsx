import { useEffect, useRef, useState } from 'react';
import { controlAssistantTask, getAssistantTask, listAssistantTaskHistory, reviseAssistantTask, type AssistantTask } from '@/services/workspaceAssistantClient';
import type { NavigateWorkspace } from '@/services/workspaceCommandClient';
import { WorkspaceTaskDetails } from './WorkspaceTaskDetails';

const labels: Record<string, string> = { pending: '等待执行', running: '正在执行', awaiting_user: '等待你处理', paused: '已暂停', completed: '已结束', cancelled: '已停止', failed: '执行失败' };

export function WorkspaceTasks({ sessionId, refreshKey, onChange, onNavigate }: {
  sessionId: string; refreshKey: number; onChange: (task: AssistantTask | null) => void; onNavigate?: NavigateWorkspace | undefined;
}) {
  const [tasks, setTasks] = useState<AssistantTask[]>([]);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState('');
  const [busy, setBusy] = useState(false);
  const [selectedId, setSelectedId] = useState('');
  const [nextCursor, setNextCursor] = useState<number | null>(null);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const earlierLoaded = useRef(false);
  const selected = useRef('');
  const revisionRequest = useRef<{ taskId: string; content: string; id: string } | null>(null);
  const activeSession = useRef(sessionId);
  activeSession.current = sessionId;
  const callback = useRef(onChange);
  callback.current = onChange;
  useEffect(() => {
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    setTasks([]);
    setNextCursor(null); setLoadingEarlier(false); earlierLoaded.current = false;
    setRevision('');
    selected.current = ''; setSelectedId('');
    revisionRequest.current = null;
    setBusy(false);
    let signature = '';
    async function refresh() {
      try {
        const page = await listAssistantTaskHistory(sessionId);
        const value = page.items;
        // 已加载的旧任务继续按 ID 查状态，不会因最新一页变化而失去选择。
        const older = selected.current && !value.some(item => item.task_id === selected.current)
          ? await getAssistantTask(sessionId, selected.current) : null;
        if (disposed) return;
        setTasks(current => {
          const latest = new Map([...value, ...(older ? [older] : [])].map(item => [item.task_id, item]));
          return [...value, ...current.filter(item => !value.some(next => next.task_id === item.task_id)).map(item => latest.get(item.task_id) ?? item)];
        });
        if (!earlierLoaded.current) setNextCursor(page.next_cursor);
        setError('');
        const current = older ?? value.find(item => item.task_id === selected.current) ?? value[0] ?? null;
        const next = JSON.stringify(current);
        if (signature !== next) { signature = next; callback.current(current); }
      } catch (e) { if (!disposed) setError(e instanceof Error ? e.message : '读取任务失败，请稍后重试。'); }
      finally { if (!disposed) timer = setTimeout(() => void refresh(), 1500); }
    }
    void refresh();
    return () => { disposed = true; clearTimeout(timer); };
  }, [sessionId, refreshKey]);

  const task = tasks.find(item => item.task_id === selectedId) ?? tasks[0];
  if (!task) return error ? <p role="alert">{error}</p> : null;
  const active = ['pending', 'running', 'awaiting_user', 'paused'].includes(task.status);
  async function loadEarlier() {
    if (nextCursor === null) return;
    setLoadingEarlier(true);
    try {
      const page = await listAssistantTaskHistory(sessionId, nextCursor);
      if (activeSession.current !== sessionId) return;
      earlierLoaded.current = true;
      setTasks(current => [...current, ...page.items.filter(item => !current.some(existing => existing.task_id === item.task_id))]);
      setNextCursor(page.next_cursor); setError('');
    } catch (e) { if (activeSession.current === sessionId) setError(e instanceof Error ? e.message : '历史任务读取失败，请重试。'); }
    finally { if (activeSession.current === sessionId) setLoadingEarlier(false); }
  }
  async function act(action: 'pause' | 'resume' | 'revise' | 'cancel', configurationHash?: string) {
    if (!task) return;
    setBusy(true);
    try {
      if (action === 'revise' && (revisionRequest.current?.taskId !== task.task_id || revisionRequest.current.content !== revision)) {
        revisionRequest.current = { taskId: task.task_id, content: revision, id: crypto.randomUUID() };
      }
      const result = action === 'revise'
        ? await reviseAssistantTask(sessionId, task.task_id, revision, revisionRequest.current!.id)
        : configurationHash ? await controlAssistantTask(sessionId, task.task_id, action, configurationHash)
          : await controlAssistantTask(sessionId, task.task_id, action);
      if (activeSession.current !== sessionId) return;
      setTasks(items => items.map(item => item.task_id === result.task_id ? result : item));
      callback.current(result);
      if (action === 'revise') { setRevision(''); revisionRequest.current = null; }
      setError('');
    } catch (e) { if (activeSession.current === sessionId) setError(e instanceof Error ? e.message : '操作失败，请重试。'); }
    finally { if (activeSession.current === sessionId) setBusy(false); }
  }
  return <section className="workspace-steps" aria-label="后台助手任务">
    {tasks.length > 1 && <select aria-label="选择助手任务" value={task.task_id} onChange={event => {
      selected.current = event.target.value; setSelectedId(event.target.value); setRevision('');
      callback.current(tasks.find(item => item.task_id === event.target.value) ?? null);
    }}>{tasks.map(item => <option key={item.task_id} value={item.task_id}>{labels[item.status] ?? item.status} · {item.original_request.slice(0, 50)}</option>)}</select>}
    {nextCursor !== null && <button className="btn-quiet" type="button" disabled={loadingEarlier} onClick={() => void loadEarlier()}>
      {loadingEarlier ? '正在读取…' : '加载更早任务'}</button>}
    <strong>{labels[task.status] ?? task.status} · 第 {task.revision} 版要求</strong>
    <p>{task.original_request}</p>
    <p className="hint">{task.message}</p>
    <p className="hint">已调用 {task.usage.calls ?? 0}/{task.budget.max_calls} 次 · {task.usage.tokens ?? 0} token
      {task.usage.cost_unknown ? ' · 部分费用未知' : ''}</p>
    <WorkspaceTaskDetails key={`${sessionId}/${task.task_id}`} sessionId={sessionId} taskId={task.task_id}
      revision={task.revision} status={task.status} onNavigate={onNavigate} />
    {task.configuration_change && <div>
      <p>配置有变更：{task.configuration_change.changes.join('、')}。</p>
      <p className="hint">原模型：{task.configuration_change.previous_model}；当前模型：{task.configuration_change.current_model}。继续使用原任务的累计预算。</p>
      <button className="btn small" type="button" disabled={busy || task.status !== 'paused'}
        onClick={() => void act('resume', task.configuration_change!.hash)}>采用当前配置继续原任务</button>
    </div>}
    {task.waiting_kind === 'answer' && <div>
      <p>{task.pending_question}</p>
      {task.pending_options?.map(option => <button key={option.label} className="btn small" type="button"
        onClick={() => setRevision(option.fills)}>{option.label}</button>)}
      <textarea aria-label="回答原任务的问题" value={revision} onChange={event => setRevision(event.target.value)} />
      <button className="btn primary small" type="button" disabled={busy || !revision.trim()} onClick={() => void act('revise')}>回答并继续原任务</button>
    </div>}
    {['running', 'awaiting_user'].includes(task.status) && <button className="btn small" type="button" disabled={busy || task.control_pending} onClick={() => void act('pause')}>暂停任务</button>}
    {['paused', 'awaiting_user'].includes(task.status) && <button className="btn small" type="button" disabled={busy} onClick={() => void act('resume')}>继续原任务</button>}
    {(active || task.children?.some(child => ['pending', 'running', 'paused', 'awaiting_user'].includes(child.status))) &&
      <button className="btn danger small" type="button" disabled={busy || task.control_pending} onClick={() => void act('cancel')}>停止任务及子任务</button>}
    {!!task.children?.length && <details><summary>所属子任务（{task.children.length}）</summary>
      <ul>{task.children.map(child => <li key={child.job_id}>{labels[child.status] ?? child.status} · {child.progress_note ?? child.job_id}</li>)}</ul>
    </details>}
    {active && task.waiting_kind !== 'answer' && <details><summary>追加要求</summary>
      <textarea aria-label="追加任务要求" value={revision} onChange={e => setRevision(e.target.value)} placeholder="例如：第四章先别动，其他继续" />
      <button className="btn small" type="button" disabled={busy || !revision.trim()} onClick={() => void act('revise')}>保存追加要求</button>
      <p className="hint">已完成的操作会保留；当前调用结束后，按新要求重新安排。</p>
    </details>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
