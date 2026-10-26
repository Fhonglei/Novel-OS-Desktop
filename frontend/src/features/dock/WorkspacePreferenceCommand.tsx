import { useEffect, useState } from 'react';
import { claimWorkspaceCommand, commandEndpoint, receiptWorkspaceCommand } from '@/services/workspaceCommandClient';
import { THEME_STORAGE_KEY } from '@/hooks/useTheme';
import { PROSE_STORAGE_KEY, PROSE_FONTS, parseProse, clampProsePreference } from '@/hooks/useProsePreferences';
import { EDITOR_DISPLAY_STORAGE_KEY, parseEditorDisplay } from '@/hooks/useEditorDisplay';

const fontIndexes = { song: 0, kai: 1, hei: 2 } as const;
const displayKeys = { show_goal: 'goal', show_word_count: 'wordCount', show_ai_marks: 'aiMarks', show_line_numbers: 'lineNumbers' } as const;
type ObservedPreferences = { theme?: string; font_size?: number; previous_font_size?: number;
  font?: keyof typeof fontIndexes; line_height?: number; page_width?: number } & Partial<Record<keyof typeof displayKeys, boolean>>;

export interface PreferenceCommand {
  revision: number;
  command_hash: string;
  preferences: { theme: 'light' | 'dark' | 'system' | null; font_size: number | null; font_size_delta: number | null;
    font?: keyof typeof fontIndexes | null; line_height?: number | null; page_width?: number | null;
    show_goal?: boolean | null; show_word_count?: boolean | null; show_ai_marks?: boolean | null; show_line_numbers?: boolean | null };
}

export async function applyPreferenceCommand(stepId: string, command: PreferenceCommand, active: () => boolean) {
  if (!navigator.locks) throw new Error('当前浏览器不支持设置任务互斥，请升级浏览器或在设置页手动修改。');
  return navigator.locks.request('novel-os:assistant-preferences', () => {
    if (!active()) throw new Error('会话已切换，旧命令尚未执行。');
    const key = `novel-os.command.${stepId}`;
    const stored = localStorage.getItem(key);
    const prose = parseProse(localStorage.getItem(PROSE_STORAGE_KEY));
    const pref = command.preferences;
    // 先持久化绝对目标，再改设置；增量命令在丢响应后重试不会再次放大字号。
    const extra: ObservedPreferences = {};
    for (const key of ['font', 'line_height', 'page_width', ...Object.keys(displayKeys)] as (keyof ObservedPreferences)[]) {
      const value = pref[key as keyof typeof pref];
      if (value != null) Object.assign(extra, { [key]: value });
    }
    const target: { hash: string; observed: ObservedPreferences; applied?: boolean } = stored
      ? JSON.parse(stored) : { hash: command.command_hash, observed: {
        ...extra,
        ...(pref.theme !== null ? { theme: pref.theme } : {}),
        ...(pref.font_size !== null || pref.font_size_delta !== null ? {
          font_size: clampProsePreference('fontSize', pref.font_size ?? prose.fontSize + (pref.font_size_delta ?? 0)),
          previous_font_size: prose.fontSize,
        } : {}),
      } };
    if (target.hash !== command.command_hash) throw new Error('命令内容已变化，请重新读取任务。');
    // 回执丢失只补交当时的观察记录；作者之后手动改过的偏好不能被旧命令覆盖。
    if (target.applied) return target.observed;
    localStorage.setItem(key, JSON.stringify(target));
    if (target.observed.theme !== undefined) localStorage.setItem(THEME_STORAGE_KEY, target.observed.theme);
    const expectedProse = { ...prose,
      ...(target.observed.font_size !== undefined ? { fontSize: target.observed.font_size } : {}),
      ...(target.observed.font ? { font: PROSE_FONTS[fontIndexes[target.observed.font]]!.value } : {}),
      ...(target.observed.line_height !== undefined ? { lineHeight: target.observed.line_height } : {}),
      ...(target.observed.page_width !== undefined ? { pageWidth: target.observed.page_width } : {}),
    };
    if (['font_size', 'font', 'line_height', 'page_width'].some(key => key in target.observed)) {
      localStorage.setItem(PROSE_STORAGE_KEY, JSON.stringify(expectedProse));
      if (JSON.stringify(parseProse(localStorage.getItem(PROSE_STORAGE_KEY))) !== JSON.stringify(expectedProse)) throw new Error('正文排版保存后读回不一致，请重试。');
    }
    const display = { ...parseEditorDisplay(localStorage.getItem(EDITOR_DISPLAY_STORAGE_KEY)) };
    const selected = (Object.keys(displayKeys) as (keyof typeof displayKeys)[]).filter(key => target.observed[key] !== undefined);
    if (selected.length) {
      for (const key of selected) display[displayKeys[key]] = target.observed[key]!;
      localStorage.setItem(EDITOR_DISPLAY_STORAGE_KEY, JSON.stringify(display));
      if (JSON.stringify(parseEditorDisplay(localStorage.getItem(EDITOR_DISPLAY_STORAGE_KEY))) !== JSON.stringify(display)) throw new Error('编辑器显示保存后读回不一致，请重试。');
    }
    if (target.observed.theme !== undefined && localStorage.getItem(THEME_STORAGE_KEY) !== target.observed.theme) throw new Error('主题保存后读回不一致，请重试。');
    if (target.observed.font_size !== undefined && parseProse(localStorage.getItem(PROSE_STORAGE_KEY)).fontSize !== target.observed.font_size) throw new Error('字号保存后读回不一致，请重试。');
    localStorage.setItem(key, JSON.stringify({ ...target, applied: true }));
    window.dispatchEvent(new Event('novel-os:preferences-updated'));
    return target.observed;
  });
}

export function WorkspacePreferenceCommand({ sessionId, taskId, stepId, command }: {
  sessionId: string; taskId: string; stepId: string; command: PreferenceCommand;
}) {
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const signature = JSON.stringify(command);
  useEffect(() => {
    let active = true;
    async function apply() {
      try {
        const endpoint = commandEndpoint(sessionId, taskId, stepId);
        const claim = await claimWorkspaceCommand(endpoint, (JSON.parse(signature) as PreferenceCommand).command_hash);
        if (!active || claim.completed) return;
        const observed = await applyPreferenceCommand(stepId, JSON.parse(signature) as PreferenceCommand, () => active);
        // 已写入的事实即使此刻切换会话也要落回执，不能冒充尚未执行。
        await receiptWorkspaceCommand(endpoint, (JSON.parse(signature) as PreferenceCommand).command_hash, claim.claim_id, observed);
        if (active) setError('');
      } catch (e) { if (active) setError(e instanceof Error ? e.message : '设置保存失败，请重试。'); }
    }
    void apply();
    return () => { active = false; };
  }, [sessionId, taskId, stepId, signature, retry]);
  return <div>{error ? <><p role="alert">{error}</p><button type="button" className="btn small" onClick={() => setRetry(value => value + 1)}>重试保存设置</button></> : <p className="hint">正在保存当前设备设置并核对结果…</p>}</div>;
}
