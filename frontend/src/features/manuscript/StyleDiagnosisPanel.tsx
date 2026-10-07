import { useEffect, useRef, useState } from 'react';
import { callSidecar } from '@/services/sidecarClient';

interface Diagnosis {
  draft_hash: string; stale: boolean; model_name: string; tokens_in: number; tokens_out: number;
  observations: { quote: string; problem: string; suggestion: string }[];
}

export function StyleDiagnosisPanel({ chapterId, projectId, text, flush, disabled, consented }: {
  chapterId: string; projectId: string; text: string; flush: () => Promise<boolean>; disabled: boolean; consented: boolean;
}) {
  const [readiness, setReadiness] = useState<{ ready: boolean; message: string; requires_cloud_consent?: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [report, setReport] = useState<{ source: string; result: Diagnosis } | null>(null);
  const alive = useRef(true);
  const epoch = useRef(0);
  const configTicket = useRef(0);
  async function refreshReadiness() {
    const ticket = ++configTicket.current;
    try {
      const value = await callSidecar<{ ready: boolean; message: string; requires_cloud_consent?: boolean }>('/api/style-diagnosis/readiness');
      if (alive.current && ticket === configTicket.current) setReadiness(value);
    } catch { if (alive.current && ticket === configTicket.current) setReadiness({ ready: false, message: '无法读取文风模型配置，请检查连接后刷新。' }); }
  }
  useEffect(() => {
    alive.current = true;
    void refreshReadiness();
    return () => { alive.current = false; epoch.current++; configTicket.current++; };
  }, []);
  async function run() {
    if (busy || disabled || !readiness?.ready || readiness.requires_cloud_consent && !consented) return;
    const ticket = ++epoch.current;
    setBusy(true); setError('');
    const source = text;
    try {
      if (!await flush()) throw new Error('正文尚未保存，请保存成功后再诊断。');
      if (!alive.current || ticket !== epoch.current) return;
      const result = await callSidecar<Diagnosis>(`/api/chapters/${encodeURIComponent(chapterId)}/style-diagnosis`, {
        method: 'POST', body: JSON.stringify({ project_id: projectId, expected_text: source, cloud_consented: consented }),
      });
      if (alive.current && ticket === epoch.current) setReport({ source, result });
    } catch (cause) { if (alive.current && ticket === epoch.current) setError(cause instanceof Error ? cause.message : '文风诊断失败，请重试。'); }
    finally { if (alive.current && ticket === epoch.current) setBusy(false); }
  }
  const stale = report && (report.source !== text || report.result.stale);
  return <details className="hint">
    <summary>可选文风诊断</summary>
    <p>手动调用文风模型，按当前稿件给出原文依据和修改建议。报告不影响确认正文，也不会自动改文；不提供 AI 率或真实性判断。</p>
    <p>{readiness?.message ?? '正在读取模型配置…'}</p>
    {readiness?.requires_cloud_consent && !consented && <p>本次诊断使用云端模型，请先在模型设置中确认云端传输告知。</p>}
    <button type="button" className="btn small" disabled={busy} onClick={() => void refreshReadiness()}>刷新文风模型配置</button>
    <button type="button" className="btn small" disabled={busy || disabled || !readiness?.ready || !text.trim() || Boolean(readiness?.requires_cloud_consent && !consented)} onClick={() => void run()}>
      {busy ? '正在诊断…' : '诊断当前稿件'}</button>
    {error && <p role="alert">{error}</p>}
    {report && <div>
      <p>模型：{report.result.model_name} · 输入 {report.result.tokens_in} / 输出 {report.result.tokens_out} token</p>
      <p>稿件版本：{report.result.draft_hash.slice(0, 12)}{stale ? ' · 稿件已变化，请重新诊断；以下为旧稿建议。' : ' · 对应当前稿件'}</p>
      {report.result.observations.length === 0 && <p>本次没有给出具体文风问题。</p>}
      <ol>{report.result.observations.map((item, index) => <li key={index}>
        <blockquote>{item.quote}</blockquote><p>{item.problem}</p><p>建议：{item.suggestion}</p>
      </li>)}</ol>
    </div>}
  </details>;
}
