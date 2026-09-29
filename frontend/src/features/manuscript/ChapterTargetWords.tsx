/**
 * 本章目标字数（迁移 027）。挂在纸上「当前字数」旁边。
 *
 * 数据从章节上下文的 identity 读，而不是另发一次请求：状态线也读同一份，
 * 改完只要 refresh 上下文，两处一起变，不会出现纸上写 5000、状态线还是 3000。
 *
 * 没设过时显示「作品默认」而不是只显示一个数：用户得分得清这一章是定过了
 * 还是在跟随默认——后者会随作品设置一起变。
 */

import { useEffect, useState } from 'react';

import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import {
  TARGET_WORDS_MAX, TARGET_WORDS_MIN, setChapterTargetWords,
} from '@/services/chapterTargetWordsClient';

interface Props {
  chapterId: string;
  readOnly: boolean;
}

export function ChapterTargetWords({ chapterId, readOnly }: Props) {
  const { context, refresh } = useChapterContext();
  const identity = context?.identity ?? null;
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // 换章时收起编辑框：留着会把上一章的草稿值提交到这一章。
  useEffect(() => { setEditing(false); setError(null); }, [chapterId]);

  // 上下文属于另一章（切章途中）时不显示：那个数字不是这一章的。
  if (identity === null || identity.chapter_id !== chapterId) return null;

  const own = identity.target_words;
  const fallback = identity.default_target_words;
  const effective = own ?? fallback;
  if (effective === null) return null;

  const save = async (value: number | null) => {
    setBusy(true); setError(null);
    try {
      await setChapterTargetWords(chapterId, value);
      await refresh();
      setEditing(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存目标字数失败，请稍后重试。');
    } finally {
      setBusy(false);
    }
  };

  const submit = () => {
    const value = Number(draft);
    if (!Number.isInteger(value) || value < TARGET_WORDS_MIN || value > TARGET_WORDS_MAX) {
      setError(`目标字数应为 ${TARGET_WORDS_MIN} 至 ${TARGET_WORDS_MAX} 的整数。`);
      return;
    }
    void save(value);
  };

  const label = `目标 ${effective.toLocaleString('zh-CN')} 字${own === null ? '（作品默认）' : ''}`;

  if (!editing) {
    return readOnly
      ? <span>{label}</span>
      : <button
          type="button"
          className="target-words-toggle"
          title="设定本章写多少字。写手按这个数写，字数判定也按它比。"
          onClick={() => { setDraft(String(effective)); setError(null); setEditing(true); }}
        >{label}</button>;
  }

  return <span className="target-words-edit">
    <label>
      本章目标
      <input
        type="number"
        min={TARGET_WORDS_MIN}
        max={TARGET_WORDS_MAX}
        step={100}
        value={draft}
        disabled={busy}
        autoFocus
        onChange={event => setDraft(event.target.value)}
        onKeyDown={event => {
          if (event.key === 'Enter') submit();
          if (event.key === 'Escape') setEditing(false);
        }}
      />
      字
    </label>
    <button type="button" className="btn primary small" disabled={busy} onClick={submit}>保存</button>
    {own !== null && fallback !== null && <button
      type="button"
      className="btn small"
      disabled={busy}
      title={`不再单独设定，跟随作品默认（当前 ${fallback.toLocaleString('zh-CN')} 字）`}
      onClick={() => void save(null)}
    >跟随作品默认</button>}
    <button type="button" className="btn small" disabled={busy} onClick={() => setEditing(false)}>取消</button>
    {error !== null && <span className="op-error" role="alert">{error}</span>}
  </span>;
}
