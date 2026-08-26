/**
 * 工作台布局偏好的本地持久化（规格 18.1）。
 *
 * 只用 localStorage。布局是界面偏好而不是项目数据：写进 SQLite 会被
 * 项目导出导入带走，还会让同一个项目在两台机器上互相覆盖窗口尺寸。
 */

import { useCallback, useEffect, useState } from 'react';

import type { DockMode, LayoutPreferences, PaneWidthRange, SidePane } from '@/types/layout';

/**
 * 版本化 key。
 *
 * v1 存的是旧五区外壳的偏好（含 consoleOpen，无 dockMode / focusMode）。
 * 新结构的字段集不同，直接读 v1 会得到一个「右坞模式未定义」的半残状态，
 * 所以换 v2，让旧值自然失效。用户重新拖一次栏宽，比继承一份错的布局好。
 */
export const LAYOUT_STORAGE_KEY = 'novel-os.layout.v2';

/**
 * 左栏约束。
 *
 * 上限从旧版的 420 收到 360：左栏现在只放卷章树与资料入口，
 * 不再承载八类设定的完整列表，不需要那么宽。
 * 「最常用的区域不能最窄」这条原则约束的是它不能比手稿宽。
 */
export const LEFT_RANGE: PaneWidthRange = { min: 180, max: 360, step: 16 };

/**
 * 右坞约束。下限 300 是提案卡里「原文 / 建议」并排两列的可读下限。
 */
export const RIGHT_RANGE: PaneWidthRange = { min: 300, max: 520, step: 16 };

export const DEFAULT_LAYOUT: LayoutPreferences = {
  leftWidth: 200,
  rightWidth: 356,
  leftCollapsed: false,
  rightCollapsed: false,
  dockMode: 'assistant',
  focusMode: false,
};

export function rangeOf(pane: SidePane): PaneWidthRange {
  return pane === 'left' ? LEFT_RANGE : RIGHT_RANGE;
}

/** 把宽度夹回合法区间。拖拽、键盘、读存储三条路径都要过这一关。 */
export function clampWidth(pane: SidePane, width: number): number {
  const range = rangeOf(pane);
  if (!Number.isFinite(width)) {
    return pane === 'left' ? DEFAULT_LAYOUT.leftWidth : DEFAULT_LAYOUT.rightWidth;
  }
  return Math.min(range.max, Math.max(range.min, Math.round(width)));
}

function readBoolean(
  source: Record<string, unknown>,
  key: keyof LayoutPreferences,
  fallback: boolean,
): boolean {
  const value = source[key];
  return typeof value === 'boolean' ? value : fallback;
}

function readDockMode(source: Record<string, unknown>): DockMode {
  // 白名单而不是「不是 A 就是 B」：存值可能是任何东西（用户改过 localStorage、
  // 或者是更早版本写的），落回默认值比信任它安全。
  //
  // 新增值不必换存储 key：旧存档里没有它，白名单会让它落回默认，
  // 也就是照旧回到 assistant。
  //
  // `'review'` 是**旧名**，迁移到设计稿的 `'inspector'`（同一个面板，改了名，
  // 理由见 types/layout.ts）。这一条不能删：删掉的话所有停在审阅页的老用户
  // 升级后会被弹回助手页，而那看起来像「我上次待的地方没记住」。
  if (source.dockMode === 'inspector' || source.dockMode === 'review') return 'inspector';
  if (source.dockMode === 'editorial') return 'editorial';
  if (source.dockMode === 'context') return 'context';
  if (source.dockMode === 'log') return 'log';
  return DEFAULT_LAYOUT.dockMode;
}

/**
 * 解析存储值。
 *
 * 任何一步不对就整体回退默认布局：宁可用户重新拖一次，
 * 也不要因为半个损坏的字段把手稿挤成 0 宽度。
 */
export function parseLayout(raw: string | null): LayoutPreferences {
  if (!raw) {
    return DEFAULT_LAYOUT;
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return DEFAULT_LAYOUT;
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    return DEFAULT_LAYOUT;
  }
  const source = parsed as Record<string, unknown>;
  return {
    leftWidth: typeof source.leftWidth === 'number'
      ? clampWidth('left', source.leftWidth)
      : DEFAULT_LAYOUT.leftWidth,
    rightWidth: typeof source.rightWidth === 'number'
      ? clampWidth('right', source.rightWidth)
      : DEFAULT_LAYOUT.rightWidth,
    leftCollapsed: readBoolean(source, 'leftCollapsed', DEFAULT_LAYOUT.leftCollapsed),
    rightCollapsed: readBoolean(source, 'rightCollapsed', DEFAULT_LAYOUT.rightCollapsed),
    dockMode: readDockMode(source),
    focusMode: readBoolean(source, 'focusMode', DEFAULT_LAYOUT.focusMode),
  };
}

function loadLayout(): LayoutPreferences {
  try {
    return parseLayout(window.localStorage.getItem(LAYOUT_STORAGE_KEY));
  } catch {
    // 隐私模式或存储被禁用时 getItem 会抛。布局丢了不影响功能，用默认值继续。
    return DEFAULT_LAYOUT;
  }
}

export interface LayoutController {
  layout: LayoutPreferences;
  /** 拖拽用：直接给目标宽度，内部 clamp。 */
  setWidth: (pane: SidePane, width: number) => void;
  /** 键盘用：按步长增减，是拖拽的无障碍替代路径（规格 18.6）。 */
  nudgeWidth: (pane: SidePane, direction: -1 | 1) => void;
  toggleCollapsed: (pane: SidePane) => void;
  /** 切右坞模式。折叠状态下切模式会顺带展开——用户是想看那块内容。 */
  setDockMode: (mode: DockMode) => void;
  toggleFocusMode: () => void;
}

export function usePersistentLayout(): LayoutController {
  const [layout, setLayout] = useState<LayoutPreferences>(loadLayout);

  useEffect(() => {
    try {
      window.localStorage.setItem(LAYOUT_STORAGE_KEY, JSON.stringify(layout));
    } catch {
      // 写不进去就算了，不要因为持久化失败打断用户正在做的事。
    }
  }, [layout]);

  const setWidth = useCallback((pane: SidePane, width: number) => {
    setLayout(current => {
      const next = clampWidth(pane, width);
      const key = pane === 'left' ? 'leftWidth' : 'rightWidth';
      if (current[key] === next) {
        return current;
      }
      return { ...current, [key]: next };
    });
  }, []);

  const nudgeWidth = useCallback((pane: SidePane, direction: -1 | 1) => {
    setLayout(current => {
      const key = pane === 'left' ? 'leftWidth' : 'rightWidth';
      const next = clampWidth(pane, current[key] + direction * rangeOf(pane).step);
      if (current[key] === next) {
        return current;
      }
      return { ...current, [key]: next };
    });
  }, []);

  const toggleCollapsed = useCallback((pane: SidePane) => {
    setLayout(current => {
      const key = pane === 'left' ? 'leftCollapsed' : 'rightCollapsed';
      return { ...current, [key]: !current[key] };
    });
  }, []);

  const setDockMode = useCallback((mode: DockMode) => {
    // 折叠时切模式顺带展开：用户点「审阅」是想看审阅内容，
    // 不是想在一条折叠的图标带上标记一个偏好。
    setLayout(current => ({ ...current, dockMode: mode, rightCollapsed: false }));
  }, []);

  const toggleFocusMode = useCallback(() => {
    setLayout(current => ({ ...current, focusMode: !current.focusMode }));
  }, []);

  return { layout, setWidth, nudgeWidth, toggleCollapsed, setDockMode, toggleFocusMode };
}
