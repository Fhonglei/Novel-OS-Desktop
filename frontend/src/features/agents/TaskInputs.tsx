import { useState } from 'react';
import { callSidecar } from '@/services/sidecarClient';
import { SOURCE_TYPE_LABELS } from '@/features/context/contextTypes';
import type { ContextPacketDetail } from '@/features/context/contextTypes';

/** 按任务 ID 读取冻结输入，不能用章节最新上下文冒充历史任务输入。 */
export function TaskInputs({ jobId }: { jobId: string }) {
  const [packet, setPacket] = useState<ContextPacketDetail | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function load() {
    setBusy(true); setError('');
    try {
      const result = await callSidecar<{ packet: ContextPacketDetail | null }>(`/api/jobs/${encodeURIComponent(jobId)}/context-packet`);
      setPacket(result.packet); setLoaded(true);
    } catch (reason) { setError(reason instanceof Error ? reason.message : '读取任务资料失败，请重试。'); }
    finally { setBusy(false); }
  }
  return <section aria-label="本任务输入资料">
    <h3>输入资料</h3>
    <button className="btn small" disabled={busy} onClick={() => void load()}>{loaded ? '刷新本任务输入资料' : '读取本任务输入资料'}</button>
    {error && <p role="alert">{error}</p>}
    {loaded && !packet && <p>本任务尚未记录上下文，无法确认使用了哪些资料。</p>}
    {packet && <>
      <p>任务启动时保存的资料 · {packet.total_tokens.toLocaleString('zh-CN')} token</p>
      {packet.sections.map((section, index) => <details key={index}>
        <summary>{SOURCE_TYPE_LABELS[section.source_type] ?? section.source_type} · {section.token_count} token</summary>
        <p>来源：{section.source_id ?? '未记录'}</p><pre className="collaboration-prose">{section.content}</pre>
      </details>)}
      {(packet.source_manifest ?? []).filter(item => !item.injected).map((item, index) => <p className="hint" key={index}>
        未采用：{item.label ?? SOURCE_TYPE_LABELS[item.source_type] ?? item.source_type} · {item.excluded_detail ?? item.excluded_reason ?? '无可用资料'}
      </p>)}
    </>}
  </section>;
}
