import { useEffect, useState } from 'react';

import { StateBlock } from '@/components/StateBlock';
import { assetTypeLabel } from '@/features/browser/bibleSections';
import { searchBibleAssets } from '@/services/bibleClient';
import type { AssetView } from '@/types/inspector';

const STATUS = { canon: '正式', plan: '计划', candidate: '待确认' };

export function BibleSearchResults({ projectId, query, reloadToken, selectedId, onSelect, statusFilter = 'all' }: {
  projectId: string; query: string; reloadToken: number; selectedId: string | null;
  onSelect: (asset: AssetView) => void;
  statusFilter?: AssetView['status'] | 'all';
}) {
  const [items, setItems] = useState<AssetView[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    // 全部类型只发一个请求；短暂停顿避免每次按键都读取整部作品。
    const timer = window.setTimeout(() => {
      searchBibleAssets(projectId, query).then(loaded => {
        if (!cancelled) setItems(loaded);
      }).catch((caught: unknown) => {
        if (!cancelled) setError(caught instanceof Error ? caught.message : '读取设定失败。');
      }).finally(() => { if (!cancelled) setLoading(false); });
    }, 180);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [projectId, query, reloadToken, retry]);

  if (loading) return <StateBlock size="mini" type="loading" title="正在搜索全部设定……" />;
  if (error !== null) return <StateBlock size="mini" type="error" title="搜索没有完成" description={error}
    action={<button className="btn small" onClick={() => setRetry(value => value + 1)}>重试</button>} />;
  if (items.length === 0) return <StateBlock size="mini" type="empty" title={query.trim() ? '没有匹配的设定' : '作品还没有设定'}
    description={query.trim() ? '可换个词，或清空搜索查看全部设定。' : '从左侧选一个分类，开始新建或导入。'} />;
  const visible = items.filter(item => statusFilter === 'all' || item.status === statusFilter);
  return <div className="asset-list">
    <p className="hint">全部类型 · {visible.length} 条结果</p>
    {visible.length === 0 && <p className="hint">当前状态没有匹配的设定，可切换到“全部状态”。</p>}
    <ul className="asset-items">{visible.map(asset => <li key={asset.asset_id}>
      <button type="button" className="bible-search-result" aria-pressed={selectedId === asset.asset_id}
        onClick={() => onSelect(asset)}>
        <span><strong>{asset.name}</strong><span className={`tag asset-status-${asset.status}`}>{STATUS[asset.status]}</span></span>
        <span className="hint">{assetTypeLabel(asset.asset_type)}</span>
        {asset.summary && <span className="asset-summary">{asset.summary}</span>}
      </button>
    </li>)}</ul>
  </div>;
}
