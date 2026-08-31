/**
 * 插入设定 / 插入伏笔的选择器。
 *
 * ## 这不是 AI 命令
 *
 * 它做的事是：列出已有的设定或伏笔，用户挑一条，在光标处插入它的引用。
 * 不调模型、不产生任务、不需要 diff 确认——插进去的是用户自己选的一条既有
 * 条目，让它走一遍「审阅 AI 修改」的流程是没有意义的仪式。
 *
 * 这个区别在界面上也要看得见（工具栏把它分在「不调模型」那一组），
 * 否则用户会以为点「插入设定」也要等二十秒。
 *
 * ## 只列 canon 与 plan，不列 candidate
 *
 * `candidate` 是「Agent 提的，等你确认」。把它插进正文等于让一条未确认的提案
 * 直接进入本作的文本，而后续生成会把正文当既有事实读——那正是最高原则 17
 * 要挡住的东西。要用它，先去设定里确认它。
 *
 * ## 插入的是引用记号，不是整段内容
 *
 * 插一大段设定原文进正文会污染稿子（用户要的是在这里提到它，不是把资料抄进
 * 小说）。所以插入的是 `【设定：姬夜璃】` 这种记号——短、可读、写完之后
 * 自己能找到并删掉。
 */

import { useEffect, useState } from 'react';

import { fetchAssets } from '@/services/inspectorClient';
import type { AssetView } from '@/types/inspector';

/** 插入设定时可选的四类。与规格第 10 章的 asset_type 枚举值对应。 */
const ASSET_KINDS: { type: string; label: string }[] = [
  { type: 'character', label: '人物' },
  { type: 'location', label: '地点' },
  { type: 'faction', label: '势力' },
  { type: 'world_rule', label: '世界规则' },
];

interface Props {
  /** 'insert-asset' 或 'insert-foreshadow'。 */
  commandId: string;
  projectId: string;
  onClose: () => void;
  /** 用户选定后要插入的文本。 */
  onInsert: (text: string) => void;
}

export function InsertPicker({ commandId, projectId, onClose, onInsert }: Props) {
  const isForeshadow = commandId === 'insert-foreshadow';
  const [kind, setKind] = useState(isForeshadow ? 'foreshadow' : 'character');
  const [items, setItems] = useState<AssetView[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState('');

  useEffect(() => {
    if (!projectId) { setItems([]); return; }
    let cancelled = false;
    /*
     * 换类别时先清空。
     *
     * 不清的话，取数失败时屏幕上是「势力」按钮被按下、一条错误、下面列着
     * **人物**——用户没有任何线索知道那不是势力，而他会照着点一条插进去。
     * 上一类的条目不是新问题的答案。
     *
     * 代价是切类别时会闪一下「正在读取…」。这比列一份贴错标签的清单好。
     */
    setItems([]);
    setLoading(true);
    fetchAssets(projectId, kind)
      .then(loaded => {
        if (cancelled) return;
        setItems(loaded);
        setError(null);
      })
      .catch((caught: unknown) => {
        if (cancelled) return;
        setError(caught instanceof Error ? caught.message : '读取失败。');
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [projectId, kind]);

  const keyword = query.trim().toLowerCase();
  const visible = items
    // candidate 不可插入，见文件头。
    .filter(item => item.status !== 'candidate')
    .filter(item => keyword === '' || item.name.toLowerCase().includes(keyword));

  return <div className="insert-picker" role="dialog" aria-label={isForeshadow ? '插入伏笔' : '插入设定'}>
    <div className="insert-picker-head">
      <span className="insert-picker-title">{isForeshadow ? '插入伏笔' : '插入设定'}</span>
      <button type="button" className="btn-icon" aria-label="关闭" onClick={onClose}>×</button>
    </div>

    {!isForeshadow && <div className="insert-picker-kinds" role="group" aria-label="设定类别">
      {ASSET_KINDS.map(item => <button
        key={item.type}
        type="button"
        /* 尺寸由 `.insert-picker-kinds button` 给，同 AssetList 的角色筛选片。 */
        className={kind === item.type ? 'is-active' : ''}
        aria-pressed={kind === item.type}
        onClick={() => setKind(item.type)}
      >{item.label}</button>)}
    </div>}

    <input
      value={query}
      aria-label="搜索"
      placeholder="按名字搜"
      onChange={event => setQuery(event.target.value)}
    />

    {loading && items.length === 0 && <p className="empty">正在读取…</p>}
    {error !== null && <p className="error-note" role="alert">{error}</p>}

    {!loading && error === null && visible.length === 0 && <p className="empty">
      {items.length === 0
        ? `还没有${isForeshadow ? '伏笔' : '这一类设定'}。`
        : '没有匹配的条目。'}
    </p>}

    <ul className="insert-picker-list">
      {visible.map(item => <li key={item.asset_id}>
        <button
          type="button"
          className="insert-picker-item"
          onClick={() => onInsert(
            // 短记号而不是整段原文，见文件头。
            `【${isForeshadow ? '伏笔' : '设定'}：${item.name}】`,
          )}
        >
          <span className="insert-picker-name">{item.name}</span>
          {item.summary !== null && <span className="insert-picker-summary">{item.summary}</span>}
        </button>
      </li>)}
    </ul>
  </div>;
}
