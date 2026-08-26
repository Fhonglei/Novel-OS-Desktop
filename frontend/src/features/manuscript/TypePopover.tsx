/**
 * 排版浮层。
 *
 * 字体、字号、行距、单页宽度是一个项目设一次的偏好，不是写作时反复调的东西。
 * 改版前它们是常驻工具条，无章节时也还在——文档不存在，排版控件没有意义。
 */

import { useEffect, useRef, useState } from 'react';

import { clampProsePreference, PROSE_FONTS, type ProsePreferences } from '@/hooks/useProsePreferences';

interface Props {
  preferences: ProsePreferences;
  onChange: (next: ProsePreferences) => void;
  onClose: () => void;
}

/** 三个数字框的键。 */
type NumericKey = 'fontSize' | 'lineHeight' | 'pageWidth';

/**
 * 数字输入框：打字期间不钳制，失焦或回车才提交。
 *
 * ## 为什么不能在 onChange 里钳制
 *
 * 原先每次 onChange 都立刻 `clampProsePreference`，于是用户还没打完的中间态被
 * 当成完整值处理。实测：清空 → 12（空串按 0 算，钳到下限），敲「2」→ 28
 * （"12"+"2"="122" 钳到上限），再敲「0」→ 还是 28。也就是**键盘完全没法输入
 * 任何值**，只剩微调箭头可用。
 *
 * 所以这里自己持一份字符串：打字只更新字符串，不解析不钳制不上报；
 * 失焦或回车时才解析并钳制。解析失败或空串回退到上一个有效值——
 * 不写 0，也不写下限，那两种都是在替用户编一个他没有输入过的数。
 *
 * 微调箭头（上下键与 spinner）的现有行为是对的，走 commit 同一条路径。
 */
function NumberField({ label, value, min, max, step, onCommit }: {
  label: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  onCommit: (next: number) => void;
}) {
  const [draft, setDraft] = useState(String(value));
  const [editing, setEditing] = useState(false);

  // 外部值变了（微调箭头、其他路径改的）而用户没在打字时，跟随外部值。
  // 用户正在打字时不能跟随，否则会把他打的一半吃掉。
  useEffect(() => {
    if (!editing) setDraft(String(value));
  }, [value, editing]);

  function commit() {
    setEditing(false);
    const parsed = Number(draft.trim());
    // 空串或解析不出数就回到上一个有效值，界面与状态保持一致。
    if (draft.trim() === '' || !Number.isFinite(parsed)) {
      setDraft(String(value));
      return;
    }
    onCommit(parsed);
  }

  return <label className="field">
    <span>{label}</span>
    <input
      type="number"
      aria-label={label}
      min={min}
      max={max}
      {...(step === undefined ? {} : { step })}
      value={draft}
      onChange={event => { setEditing(true); setDraft(event.target.value); }}
      onBlur={commit}
      onKeyDown={event => {
        if (event.key === 'Enter') { event.preventDefault(); commit(); }
      }}
    />
  </label>;
}

export function TypePopover({ preferences, onChange, onClose }: Props) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    function handlePointerDown(event: PointerEvent) {
      if (!ref.current?.contains(event.target as Node)) onClose();
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') onClose();
    }
    window.addEventListener('pointerdown', handlePointerDown);
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('pointerdown', handlePointerDown);
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [onClose]);

  // 钳制留在提交那一刻，不在每次按键。
  const set = (key: NumericKey, value: number) =>
    onChange({ ...preferences, [key]: clampProsePreference(key, value) });

  return <div className="type-popover" ref={ref} role="group" aria-label="排版设置">
    <label className="field">
      <span>字体</span>
      <select
        aria-label="字体"
        value={preferences.font}
        onChange={event => onChange({ ...preferences, font: event.target.value })}
      >
        {PROSE_FONTS.map(item => (
          <option key={item.value} value={item.value}>{item.label}</option>
        ))}
      </select>
    </label>

    {/* 三个数字框同一个病，一起换成提交时才钳制的实现。 */}
    <NumberField
      label="字号" value={preferences.fontSize} min={12} max={28}
      onCommit={next => set('fontSize', next)}
    />

    <NumberField
      label="行距" value={preferences.lineHeight} min={1.2} max={2.6} step={0.1}
      onCommit={next => set('lineHeight', next)}
    />

    <NumberField
      label="单页宽度" value={preferences.pageWidth} min={480} max={1200}
      onCommit={next => set('pageWidth', next)}
    />

    {/* 说明讲后果，不重复标签名。 */}
    <p className="helper">
      16px 中文下 690px 一行约 36 字。一行超过 40 字，视线回到行首会更费劲。
    </p>
  </div>;
}
