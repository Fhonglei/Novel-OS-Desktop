import { useEffect, useRef, useState } from 'react';

import { fetchSummaryHealth, rebuildSummary, type SummaryHealthResponse, type SummaryReason } from '@/services/summaryRepairClient';

const REASONS: Record<SummaryReason, string> = {
  no_data: '尚无摘要',
  unverified_summary: '尚未核验原文',
  stale_summary: '原文或摘要已变化',
};

/** 查看报告不调用模型；作者逐章重建，避免一次点击无意间重跑全书。 */
export function SummaryRepairPanel({ projectId, chapterId }: { projectId: string; chapterId: string }) {
  const [page, setPage] = useState<SummaryHealthResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const mounted = useRef(true);
  const operation = useRef(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  async function load(offset = 0) {
    if (operation.current) return;
    operation.current = true;
    setLoading(true);
    setError(null);
    try {
      const result = await fetchSummaryHealth(projectId, chapterId, offset);
      if (mounted.current) setPage(result);
    } catch (caught) {
      if (mounted.current) setError(caught instanceof Error ? caught.message : '检查摘要失败，请重试。');
    } finally {
      operation.current = false;
      if (mounted.current) setLoading(false);
    }
  }

  async function rebuild(id: string) {
    if (operation.current) return;
    operation.current = true;
    setBusy(id);
    setError(null);
    setMessage(null);
    try {
      const result = await rebuildSummary(id);
      if (!mounted.current) return;
      if (result.status === 'completed') {
        setPage(current => current ? { ...current, items: current.items.map(item => item.chapter_id === id ? { ...item, reason: null } : item) } : null);
        setMessage(result.message);
      } else {
        setError(result.message);
      }
    } catch (caught) {
      if (mounted.current) setError(caught instanceof Error ? caught.message : '摘要重建失败，请查看任务记录后重试。');
    } finally {
      operation.current = false;
      if (mounted.current) setBusy(null);
    }
  }

  return <section aria-label="前情摘要核验" className="context-summary-repair">
    <button type="button" className="btn small" disabled={loading || busy !== null} onClick={() => void load()}>
      {loading ? '正在检查摘要…' : '检查前情摘要'}
    </button>
    {page !== null && <>
      <p className="note">检查原文证据不调用模型。点击某章的「重新生成摘要」会使用已配置的记忆模型，可能产生费用；每次只处理这一章。</p>
      {page.items.length === 0 && <p>这章之前还没有已提交的章节。</p>}
      <ul className="summary-repair-list">
        {page.items.map(item => <li key={item.chapter_id}>
          <div><strong>第 {item.chapter_number} 章 {item.title}</strong><span>{item.reason === null ? '原文证据有效' : REASONS[item.reason]}</span></div>
          {item.reason !== null && <button type="button" className="btn small" disabled={busy !== null || loading}
            aria-label={`重新生成第 ${item.chapter_number} 章摘要`} onClick={() => void rebuild(item.chapter_id)}>
            {busy === item.chapter_id ? '正在生成并核验…' : '重新生成摘要'}
          </button>}
        </li>)}
      </ul>
      {page.next_offset !== null && <button type="button" className="btn small" disabled={loading || busy !== null}
        onClick={() => void load(page.next_offset ?? 0)}>查看后面的章节</button>}
    </>}
    {message !== null && <p role="status" className="note">{message}</p>}
    {error !== null && <p role="alert" className="note warn">{error}</p>}
  </section>;
}
