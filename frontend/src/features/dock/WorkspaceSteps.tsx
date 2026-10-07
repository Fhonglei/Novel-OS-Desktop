import { useEffect, useRef, useState } from 'react';
import { callSidecar, downloadFile } from '@/services/sidecarClient';
import '@/styles/workspace-agent.css';

export interface WorkspaceStep {
  step_id: string;
  turn_id: string;
  operation: string;
  title: string;
  status: string;
  arguments: { path?: Record<string, unknown>; query?: Record<string, unknown>; body?: Record<string, unknown>; before?: Record<string, unknown> };
  result: { status_code?: number; data?: Record<string, unknown>; message?: string; restore_path?: string } | null;
}

const LABELS: Record<string, string> = {
  pending: '等待确认', approved: '已确认', running: '正在执行', succeeded: '已完成',
  failed: '执行失败', rejected: '已拒绝', cancelled: '已取消', interrupted: '结果待核对',
  deferred: '等待恢复确认',
};
const FIELD_LABELS: Record<string, string> = {
  title: '标题', content: '正文', draft_content: '草稿', summary: '摘要', chapter_goal: '章节目标',
  status: '状态', instruction: '要求', name: '名称', target_words: '目标字数',
};

export function WorkspaceSteps({ sessionId, running, onChanged, onResume }: {
  sessionId: string; running: boolean; onChanged: (result: Record<string, unknown>) => void;
  onResume?: () => void;
}) {
  const [steps, setSteps] = useState<WorkspaceStep[]>([]);
  const [error, setError] = useState('');
  const [deciding, setDeciding] = useState<string | null>(null);
  const [showEarlier, setShowEarlier] = useState(false);
  const changedRef = useRef(onChanged);
  changedRef.current = onChanged;
  const seen = useRef(new Set<string>());
  // 快速任务可能在第一次轮询返回前结束；终态补拉仍须应用本轮的新结果。
  const ranSinceLastPoll = useRef(running);
  if (running) ranSinceLastPoll.current = true;
  const prefix = `/api/chat/sessions/${encodeURIComponent(sessionId)}/steps`;

  useEffect(() => {
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let initialized = false;
    let followPending = false;
    setSteps([]);
    setShowEarlier(false);
    setError('');
    async function poll() {
      try {
        const next = await callSidecar<WorkspaceStep[]>(prefix);
        if (disposed) return;
        setSteps(next);
        // 页面重载后本地 running 已丢失，服务器仍可能在等待审批。
        followPending = next.some(step => ['pending', 'approved', 'running'].includes(step.status));
        setError('');
        for (const step of next) {
          if (step.status !== 'succeeded' || seen.current.has(step.step_id)) continue;
          seen.current.add(step.step_id);
          if ((initialized || running || ranSinceLastPoll.current) && !step.operation.startsWith('GET ')) {
            changedRef.current(step.result?.data ?? {});
          }
        }
        initialized = true;
        if (!running) ranSinceLastPoll.current = false;
      } catch (e) {
        if (!disposed) setError(e instanceof Error ? e.message : '执行记录读取失败。');
      } finally {
        if (!disposed && (running || followPending)) timer = setTimeout(() => void poll(), 1000);
      }
    }
    void poll();
    return () => { disposed = true; if (timer) clearTimeout(timer); };
  }, [prefix, running]);

  async function decide(stepId: string, approved: boolean) {
    setDeciding(stepId);
    try {
      await callSidecar(`${prefix}/${encodeURIComponent(stepId)}/decision`, {
        method: 'POST', body: JSON.stringify({ approved }),
      });
      setSteps(current => current.map(step => step.step_id === stepId
        ? { ...step, status: approved ? 'approved' : 'rejected' } : step));
    } catch (e) { setError(e instanceof Error ? e.message : '确认失败，请重试。'); }
    finally { setDeciding(null); }
  }

  if (!steps.length && !error) return null;
  const activeTurn = steps.at(-1)?.turn_id;
  const currentSteps = steps.filter(step => step.turn_id === activeTurn);
  return <section className="workspace-steps" aria-label="助手执行记录">
    <div className="workspace-steps-heading">执行记录 <span>{currentSteps.length} 步</span></div>
    {!running && onResume && currentSteps.some(step => ['interrupted', 'cancelled', 'failed'].includes(step.status)) && <div>
      <p className="hint">上次执行有未完成或待核对的步骤。继续前会先核实结果。</p>
      <button type="button" className="btn small" onClick={onResume}>准备继续任务</button>
      <p className="hint">继续指令将填入输入框，请使用“执行任务”发送。</p>
    </div>}
    {error && <p role="alert">{error}</p>}
    {steps.length > currentSteps.length && <button type="button" className="btn-quiet" onClick={() => setShowEarlier(value => !value)}>
      {showEarlier ? '收起更早记录' : `查看更早记录（${steps.length - currentSteps.length} 步）`}</button>}
    {(showEarlier ? steps : currentSteps).map(step => <details key={step.step_id} open={step.status === 'pending' || step.status === 'deferred'} className={`workspace-step is-${step.status}`}>
      <summary><span>{LABELS[step.status] ?? step.status}</span> {step.title}</summary>
      <div className="workspace-step-detail">
        {step.status === 'pending' && Object.entries(step.arguments.body ?? {}).filter(([key]) => key !== 'expected_updated_at').map(([key, value]) =>
          <div key={key}><strong>{FIELD_LABELS[key] ?? key}</strong>
            {step.arguments.before?.[key] != null && <pre aria-label="修改前">{String(step.arguments.before[key])}</pre>}
            <pre aria-label="修改后">{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</pre>
          </div>)}
        <details><summary>查看操作详情</summary><p className="hint">{step.operation}</p>
          <pre>{JSON.stringify(step.arguments, null, 2)}</pre>
          {step.result && <pre>{JSON.stringify(step.result, null, 2)}</pre>}
        </details>
        {typeof (step.result?.data?.download_url ?? step.result?.data?.download_path) === 'string' && <button
          type="button" className="btn small" onClick={() => {
            const path = String(step.result?.data?.download_url ?? step.result?.data?.download_path);
            if (!path.startsWith('/api/')) { setError('下载路径无效，请在导出页面下载。'); return; }
            void downloadFile(path, 'novel-export.zip').catch(e => setError(String(e)));
          }}>下载文件</button>}
        {step.status === 'pending' && <div className="workspace-step-actions">
          <button type="button" className="btn primary small" disabled={deciding !== null}
            onClick={() => void decide(step.step_id, true)}>确认并继续</button>
          <button type="button" className="btn small" disabled={deciding !== null}
            onClick={() => void decide(step.step_id, false)}>拒绝此操作</button>
        </div>}
        {step.status === 'deferred' && <div>
          <p>恢复会替换工作台数据，当前会话可能不再存在。应用会先创建恢复前备份。</p>
          <button type="button" className="btn danger small" disabled={running || deciding !== null}
            onClick={() => {
              const path = step.result?.restore_path;
              if (!path || !/^\/api\/backups\/[^/]+\/restore$/.test(path)) return;
              setDeciding(step.step_id);
              void callSidecar(path, { method: 'POST' }).then(() => window.location.reload())
                .catch(e => { setError(String(e)); setDeciding(null); });
            }}>确认恢复工作台</button>
        </div>}
      </div>
    </details>)}
  </section>;
}

export function WorkspaceAttachment({ disabled, getSession, onUploaded }: {
  disabled: boolean; getSession: () => Promise<string | null>; onUploaded: (filename: string) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function upload(file: File) {
    if (file.size > 32 * 1024 * 1024) { setError('附件不能超过 32 MB。'); return; }
    setBusy(true); setError('');
    try {
      const session = await getSession();
      if (!session) return;
      const form = new FormData(); form.append('file', file);
      const result = await callSidecar<{ filename: string }>(`/api/chat/sessions/${encodeURIComponent(session)}/attachments`, {
        method: 'POST', body: form,
      });
      onUploaded(result.filename);
    } catch (e) { setError(e instanceof Error ? e.message : '上传失败，请重试。'); }
    finally { setBusy(false); if (input.current) input.current.value = ''; }
  }
  return <span>
    <input ref={input} type="file" hidden accept=".txt,.md,.pdf,.docx,.json,.csv,.zip"
      onChange={e => { const file = e.target.files?.[0]; if (file) void upload(file); }} />
    <button type="button" className="btn small" disabled={disabled || busy}
      onClick={() => input.current?.click()}>{busy ? '上传中…' : '添加附件'}</button>
    {error && <span role="alert">{error}</span>}
  </span>;
}
