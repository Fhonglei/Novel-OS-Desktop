import { useEffect, useRef, useState } from 'react';

import { fetchSettingImport, listSettingImports } from '@/services/settingImportClient';
import type { SettingImportSession, SettingImportSummary } from '@/types/settingImport';

const STATUS = { planning: '未开始', running: '可继续', done: '已结束', cancelled: '已暂停' };

/** 恢复只读取已有计划，用户点继续后才会再次调用模型。 */
export function SettingImportHistory({ projectId, onResume, disabled = false, onBusyChange }: {
  projectId: string; onResume: (session: SettingImportSession) => void;
  disabled?: boolean; onBusyChange?: (busy: boolean) => void;
}) {
  const [items, setItems] = useState<SettingImportSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [opening, setOpening] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const generation = useRef(0);

  useEffect(() => {
    const current = ++generation.current;
    setLoading(true); setError(null); setOpening(null);
    listSettingImports(projectId).then(loaded => {
      if (generation.current === current) setItems(loaded);
    }).catch((caught: unknown) => {
      if (generation.current === current) setError(caught instanceof Error ? caught.message : '读取导入历史失败。');
    }).finally(() => { if (generation.current === current) setLoading(false); });
    return () => { generation.current += 1; };
  }, [projectId, retry]);

  async function resume(sessionId: string) {
    if (opening !== null || disabled) return;
    const current = generation.current;
    setOpening(sessionId); setError(null);
    onBusyChange?.(true);
    try {
      const session = await fetchSettingImport(sessionId);
      if (generation.current !== current) return;
      if (session.project_id !== projectId) throw new Error('这条导入记录不属于当前作品。');
      onResume(session);
    } catch (caught: unknown) {
      if (generation.current === current) setError(caught instanceof Error ? caught.message : '恢复导入失败。');
    } finally {
      onBusyChange?.(false);
      if (generation.current === current) setOpening(null);
    }
  }

  return <details className="setting-import-history" open>
    <summary>导入历史{items.length > 0 ? `（${items.length}）` : ''}</summary>
    {loading ? <p className="hint">正在读取导入历史……</p>
      : error !== null ? <p className="error-note" role="alert">{error} <button type="button" className="btn small" onClick={() => setRetry(value => value + 1)}>重试</button></p>
      : items.length === 0 ? <p className="hint">还没有导入记录。计划和处理进度会保存在这里。</p>
      : <ul className="asset-items">{items.map(item => <li key={item.session_id}>
          <div className="setting-import-history-row"><div><strong>{item.title}</strong>
            <p className="hint">{STATUS[item.status]} · {item.chunk_count - item.pending_count} / {item.chunk_count} 块 · 产出 {item.created_total} 条</p>
          </div><button type="button" className="btn small" disabled={disabled || opening !== null}
            onClick={() => void resume(item.session_id)}>{opening === item.session_id ? '正在恢复……' : '查看 / 继续'}</button></div>
        </li>)}</ul>}
  </details>;
}
