/**
 * 主题（规格 18.6「默认深色主题，提供浅色主题切换」）。
 *
 * ## 三个取值，不是两个
 *
 * 原先只有 dark / light 与一个 `toggleTheme`。那个形态**表达不了「跟随系统」**——
 * toggle 只能在两个值之间翻，没有第三个位置可去。设置页要给出三选一，
 * 所以这里改成 `Theme = 'dark' | 'light' | 'system'` 加 `setTheme(value)`。
 *
 * `system` 不是「第三种配色」，它是「跟着操作系统走」：解析成 dark 或 light
 * 之后再写到 `<html data-theme>`，由 tokens.css 的两组变量接管。
 * 所以 DOM 上永远只出现 dark 或 light，不会出现 `data-theme="system"`——
 * CSS 不需要为它多写一套。
 *
 * ## 为什么监听要在 effect 里加、也要在 effect 里撤
 *
 * 选了 system 之后，用户在操作系统里切了深浅色，界面必须跟着变。
 * 这要靠 `matchMedia` 的 change 事件。监听器只在 mode 为 system 时挂，
 * 换到 dark / light 时立刻撤掉——留着它会在系统切换时覆盖用户的显式选择。
 */

import { useCallback, useEffect, useState } from 'react';

import type { Theme, ThemeMode } from '@/types/ui';
import { persistPreference } from './preferencePersistence';

export const THEME_STORAGE_KEY = 'novel-os.theme.v1';

/** 规格要求默认深色，所以没有存储值时不去读系统偏好。 */
export const DEFAULT_THEME_MODE: ThemeMode = 'dark';

const MEDIA = '(prefers-color-scheme: dark)';

function loadMode(): ThemeMode {
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (raw === 'light' || raw === 'system' || raw === 'dark') return raw;
    return DEFAULT_THEME_MODE;
  } catch {
    return DEFAULT_THEME_MODE;
  }
}

/** 系统当前是深色吗。matchMedia 不可用时按深色算（与默认值一致）。 */
function systemPrefersDark(): boolean {
  try {
    return window.matchMedia(MEDIA).matches;
  } catch {
    return true;
  }
}

/** 把 mode 解析成实际生效的两个值之一。 */
export function resolveTheme(mode: ThemeMode): Theme {
  if (mode === 'system') return systemPrefersDark() ? 'dark' : 'light';
  return mode;
}

export interface ThemeController {
  /** 用户选的档位，含 system。设置页的三选一绑这个。 */
  mode: ThemeMode;
  /** 实际生效的主题，只会是 dark 或 light。 */
  theme: Theme;
  setTheme: (next: ThemeMode) => void;
  /**
   * 深浅对翻。
   *
   * 保留它是因为顶栏之外仍有「快速翻一下」的用法；从 system 出发时，
   * 按当前解析结果的反面走，避免点一下没反应。
   */
  toggleTheme: () => void;
}

export function useTheme(): ThemeController {
  const [mode, setMode] = useState<ThemeMode>(loadMode);
  const [theme, setThemeValue] = useState<Theme>(() => resolveTheme(loadMode()));
  useEffect(() => {
    const reload = () => setMode(loadMode());
    window.addEventListener('novel-os:preferences-updated', reload);
    return () => window.removeEventListener('novel-os:preferences-updated', reload);
  }, []);

  // mode 变了：重算生效值、写 DOM、存盘。
  useEffect(() => {
    const resolved = resolveTheme(mode);
    setThemeValue(resolved);
    document.documentElement.dataset.theme = resolved;
    // color-scheme 跟着切，否则浅色主题下滚动条、原生控件还是深色的。
    document.documentElement.style.colorScheme = resolved;
    persistPreference(THEME_STORAGE_KEY, mode, '主题');
  }, [mode]);

  // 只在 system 档位下跟随操作系统。
  useEffect(() => {
    if (mode !== 'system') return undefined;
    let media: MediaQueryList;
    try {
      media = window.matchMedia(MEDIA);
    } catch {
      return undefined;
    }
    const onChange = () => {
      const resolved: Theme = media.matches ? 'dark' : 'light';
      setThemeValue(resolved);
      document.documentElement.dataset.theme = resolved;
      document.documentElement.style.colorScheme = resolved;
    };
    media.addEventListener('change', onChange);
    return () => media.removeEventListener('change', onChange);
  }, [mode]);

  const setTheme = useCallback((next: ThemeMode) => setMode(next), []);
  const toggleTheme = useCallback(() => {
    setMode(current => (resolveTheme(current) === 'dark' ? 'light' : 'dark'));
  }, []);

  return { mode, theme, setTheme, toggleTheme };
}
