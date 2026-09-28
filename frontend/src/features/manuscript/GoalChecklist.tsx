/**
 * 章节目标勾选清单（图 1 正文上方那一块）。
 *
 * ## 勾选由用户点，不由 AI 判定
 *
 * 「这条目标写到了没有」是判断，不是确定性计算。做成自动勾选就是把模型
 * 意见显示成事实——用户会据此认为某条已经交代过，然后不再检查。所以这里
 * 只有用户能改勾选状态，界面上也不出现任何「AI 认为已完成」的暗示。
 *
 * ## 自由文本不会被静默拆开
 *
 * 已有项目的 `chapter_goal` 是一段自由文本。把它自动切成条目会产出一堆
 * 读不通的项，用户看到的是「系统把我写的东西弄乱了」。所以拆分是一个
 * 显式按钮，且原文保留——拆得不满意，删掉条目就回到原状。
 *
 * ## 默认收起
 *
 * 这块东西在纸的最上方，而纸是用来写字的。展开状态记在 localStorage：
 * 用户把它收起来，是希望它一直收着，不是只收这一次。
 */

import { useCallback, useEffect, useState } from 'react';

import {
  addGoalItem, deleteGoalItem, fetchChapterGoal, splitGoalText, updateGoalItem,
} from '@/services/chapterGoalClient';
import type { ChapterGoal, GoalItem } from '@/types/chapterGoal';

interface Props {
  chapterId: string;
  /** 只读态（预览别的章节）时不给任何写操作。 */
  readOnly?: boolean;
}

/** 展开状态的存储键。带版本号，与项目其余持久化键一致。 */
const OPEN_KEY = 'novel-os.goal-open.v1';

function readOpen(): boolean {
  try {
    return window.localStorage.getItem(OPEN_KEY) === '1';
  } catch {
    // 隐私模式下 getItem 会抛。收起是更安全的默认——它不占正文的地方。
    return false;
  }
}

export function GoalChecklist({ chapterId, readOnly = false }: Props) {
  const [open, setOpen] = useState(readOpen);
  const [goal, setGoal] = useState<ChapterGoal | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState('');

  useEffect(() => {
    try {
      window.localStorage.setItem(OPEN_KEY, open ? '1' : '0');
    } catch { /* 仅保留本次会话的展开状态。 */ }
  }, [open]);

  /**
   * 取清单。
   *
   * 收起时也取：折叠标题上要显示「3/4」这个进度，那是用户不展开就想知道的
   * 唯一信息。不取的话折叠态只能显示「章节目标」四个字，等于纯家具。
   */
  const load = useCallback(async () => {
    if (chapterId === '') { setGoal(null); setError(null); return; }
    try {
      setGoal(await fetchChapterGoal(chapterId));
      setError(null);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '读取章节目标失败。');
    }
  }, [chapterId]);

  useEffect(() => { void load(); }, [load]);

  /** 所有写操作共用：置忙、接住错误、用返回的整份清单替换本地状态。 */
  async function mutate(action: () => Promise<ChapterGoal>) {
    if (busy || readOnly) return;
    setBusy(true);
    setError(null);
    try {
      setGoal(await action());
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '操作失败。');
    } finally {
      setBusy(false);
    }
  }

  if (chapterId === '') return null;

  const total = goal?.total_count ?? 0;
  const done = goal?.done_count ?? 0;

  return <section className="goal-block" aria-label="章节目标">
    <button
      type="button"
      className="goal-toggle"
      aria-expanded={open}
      onClick={() => setOpen(!open)}
    >
      <span aria-hidden="true">{open ? '▾' : '▸'}</span>
      <span>章节目标</span>
      {!open && goal?.goal_text && <span className="goal-summary">{goal.goal_text}</span>}
      {/*
        折叠态唯一的信息量。没有条目时不显示「0/0」——那读起来像
        「一条都没完成」，而实际是「还没有目标」。
      */}
      {total > 0 && <span className="goal-progress">{done}/{total}</span>}
    </button>

    {open && <div className="goal-body">
      {error !== null && <p className="op-error" role="alert">{error}</p>}

      {goal !== null && <>
        {/*
          自由文本目标。有条目时它退成次要信息——两块内容都当主角会让用户
          不知道该看哪一个。
        */}
        {goal.goal_text !== null && <p className="goal-text">{goal.goal_text}</p>}

        {goal.can_split_text && !readOnly && <div className="goal-split">
          <span>这段文字可以拆成可勾选的条目。原文会保留，拆得不满意可以删掉条目。</span>
          <button
            type="button"
            disabled={busy}
            onClick={() => void mutate(() => splitGoalText(chapterId))}
          >拆成清单项</button>
        </div>}

        {goal.items.length > 0 && <ul className="goal-list">
          {goal.items.map((item, index) => <GoalRow
            key={item.item_id}
            item={item}
            index={index}
            last={index === goal.items.length - 1}
            readOnly={readOnly}
            busy={busy}
            onToggle={() => void mutate(
              () => updateGoalItem(item.item_id, { done: !item.done }),
            )}
            onRename={text => void mutate(() => updateGoalItem(item.item_id, { text }))}
            onMove={to => void mutate(() => updateGoalItem(item.item_id, { position: to }))}
            onDelete={() => void mutate(() => deleteGoalItem(item.item_id))}
          />)}
        </ul>}

        {/* 后端已经区分了「没填过」与「填了文字还没拆」，直接显示那句话。 */}
        {goal.items.length === 0 && <p className="goal-empty">{goal.message}</p>}

        {!readOnly && <form
          className="goal-add"
          onSubmit={event => {
            event.preventDefault();
            const text = draft.trim();
            if (text === '') return;
            setDraft('');
            void mutate(() => addGoalItem(chapterId, text));
          }}
        >
          <input
            aria-label="新目标"
            value={draft}
            disabled={busy}
            placeholder="加一条目标，回车确认"
            onChange={event => setDraft(event.target.value)}
          />
          <button type="submit" disabled={busy || draft.trim() === ''}>添加</button>
        </form>}
      </>}
    </div>}
  </section>;
}

/**
 * 一条目标。
 *
 * 文字点一下即可就地改。用 blur 提交而不是给每行一个「保存」按钮：
 * 一行文字配一个按钮，四条目标就是四个按钮，全是家具。
 */
function GoalRow({
  item, index, last, readOnly, busy, onToggle, onRename, onMove, onDelete,
}: {
  item: GoalItem;
  index: number;
  last: boolean;
  readOnly: boolean;
  busy: boolean;
  onToggle: () => void;
  onRename: (text: string) => void;
  onMove: (to: number) => void;
  onDelete: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(item.text);

  // 外部数据变了而用户没在编辑时跟随。编辑中不跟随，否则会把他打的一半吃掉。
  useEffect(() => { if (!editing) setText(item.text); }, [item.text, editing]);

  function commit() {
    setEditing(false);
    const next = text.trim();
    // 空串或没变就回退到原值，不发请求。清空一条目标应该走删除，
    // 而不是留一条空白行。
    if (next === '' || next === item.text) { setText(item.text); return; }
    onRename(next);
  }

  return <li className={`goal-item ${item.done ? 'is-done' : ''}`}>
    {/*
      真的用 checkbox，不用 div 加图标：勾选是标准表单语义，
      读屏软件会念「复选框，已选中」，键盘空格键直接可用。
    */}
    <input
      type="checkbox"
      checked={item.done}
      disabled={readOnly || busy}
      aria-label={`目标：${item.text}`}
      onChange={onToggle}
    />

    {editing && !readOnly
      ? <input
          className="goal-edit"
          aria-label={`修改目标：${item.text}`}
          value={text}
          autoFocus
          onChange={event => setText(event.target.value)}
          onBlur={commit}
          onKeyDown={event => {
            if (event.key === 'Enter') { event.preventDefault(); commit(); }
            // Esc 放弃这次修改。没有退路的就地编辑会让人不敢点。
            if (event.key === 'Escape') { setText(item.text); setEditing(false); }
          }}
        />
      : <span
          className="goal-item-text"
          onDoubleClick={() => { if (!readOnly) setEditing(true); }}
        >{item.text}</span>}

    {!readOnly && !editing && <span className="goal-item-actions">
      <button
        type="button"
        className="btn-icon"
        aria-label={`上移：${item.text}`}
        disabled={busy || index === 0}
        onClick={() => onMove(index - 1)}
      >↑</button>
      <button
        type="button"
        className="btn-icon"
        aria-label={`下移：${item.text}`}
        disabled={busy || last}
        onClick={() => onMove(index + 1)}
      >↓</button>
      <button
        type="button"
        className="btn-icon"
        aria-label={`修改：${item.text}`}
        disabled={busy}
        onClick={() => setEditing(true)}
      >改</button>
      <button
        type="button"
        className="btn-icon"
        aria-label={`删除：${item.text}`}
        disabled={busy}
        onClick={onDelete}
      >×</button>
    </span>}
  </li>;
}
