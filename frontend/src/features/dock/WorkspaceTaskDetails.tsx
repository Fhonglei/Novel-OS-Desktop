import { useEffect, useMemo, useRef, useState } from 'react';
import { getAssistantTaskDetails, type AssistantTaskDetails } from '@/services/workspaceAssistantClient';
import type { NavigateWorkspace } from '@/services/workspaceCommandClient';

const fields: Record<string, string> = { title: '标题', content: '正文', draft_content: '草稿', chapter_goal: '章节目标', volume_id: '所属卷', status: '状态' };

export function WorkspaceTaskDetails({ sessionId, taskId, revision, status, onNavigate }: {
  sessionId: string; taskId: string; revision: number; status: string; onNavigate?: NavigateWorkspace | undefined;
}) {
  const [open, setOpen] = useState(false);
  const [details, setDetails] = useState<AssistantTaskDetails | null>(null);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const scope = useMemo(() => ({ sessionId, taskId }), [sessionId, taskId]);
  const currentScope = useRef<typeof scope | null>(scope);
  currentScope.current = scope;
  useEffect(() => {
    currentScope.current = scope;
    setDetails(null); setError(''); setLoadingEarlier(false);
    return () => { if (currentScope.current === scope) currentScope.current = null; };
  }, [scope]);
  useEffect(() => {
    if (!open) return;
    let active = true;
    void getAssistantTaskDetails(sessionId, taskId).then(result => {
      if (!active) return;
      setDetails(current => ({ ...result.details, revisions: [...new Map([
        ...(current?.revisions ?? []), ...result.details.revisions,
      ].map(item => [item.revision, item])).values()].sort((a, b) => b.revision - a.revision),
      next_revision_cursor: current && (result.details.revisions[0]?.revision ?? 0) <= (current.revisions[0]?.revision ?? 0)
        ? current.next_revision_cursor : result.details.next_revision_cursor }));
      setError('');
    }).catch(reason => { if (active) setError(reason instanceof Error ? reason.message : '验收记录读取失败，请重试。'); });
    return () => { active = false; };
  }, [open, sessionId, taskId, revision, status, refresh]);

  async function loadEarlier() {
    if (details?.next_revision_cursor == null) return;
    setLoadingEarlier(true);
    try {
      const result = await getAssistantTaskDetails(sessionId, taskId, details.next_revision_cursor);
      if (currentScope.current !== scope) return;
      setDetails(current => current ? { ...current, next_revision_cursor: result.details.next_revision_cursor,
        revisions: [...current.revisions, ...result.details.revisions.filter(item => !current.revisions.some(old => old.revision === item.revision))] } : result.details);
    } catch (reason) { if (currentScope.current === scope) setError(reason instanceof Error ? reason.message : '追加记录读取失败，请重试。'); }
    finally { if (currentScope.current === scope) setLoadingEarlier(false); }
  }

  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>目标、验收与追加记录</summary>
    {open && <div>
      <button type="button" className="btn-quiet" onClick={() => setRefresh(value => value + 1)}>更新核验结果</button>
      {!details && !error && <p className="hint">正在读取实际验收记录…</p>}
      {details && <>
        {!!details.goals.length && <><strong>任务目标</strong><ul>{details.goals.map(goal => <li key={goal}>{goal}</li>)}</ul></>}
        {!!details.prohibitions.length && <><strong>禁止改动</strong><ul>{details.prohibitions.map(item => <li key={item}>{item}</li>)}</ul></>}
        <strong>当前结果核验</strong>
        {!details.acceptance.length && <p className="hint">尚未登记自动验收项，请结合原始要求和执行成果核对。</p>}
        <ul>{details.acceptance.map(item => <li key={item.item_id}>
          {item.passed ? '已满足' : '未满足'} · {item.chapter_label} · {fields[item.field ?? ''] ?? '保护章节不变'}
          {onNavigate && <button type="button" className="btn-quiet" onClick={() => {
            void onNavigate({ view: 'chapter', chapter_id: item.chapter_id }, () => currentScope.current === scope)
              .then(opened => { if (!opened && currentScope.current === scope) setError('章节尚未打开，请先处理未保存编辑。'); })
              .catch(reason => { if (currentScope.current === scope) setError(String(reason)); });
          }}>核对章节</button>}
        </li>)}</ul>
        <strong>追加要求</strong>
        {!details.revisions.length && <p className="hint">此任务尚无追加要求。</p>}
        <ul>{details.revisions.map(item => <li key={item.revision}>第 {item.revision} 版：{item.content}</li>)}</ul>
        {details.next_revision_cursor !== null && <button type="button" className="btn-quiet" disabled={loadingEarlier} onClick={() => void loadEarlier()}>
          {loadingEarlier ? '正在读取…' : '加载更早追加要求'}</button>}
      </>}
      {error && <p role="alert">{error}</p>}
    </div>}
  </details>;
}
