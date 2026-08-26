/**
 * 布局偏好持久化测试。
 *
 * 契约已从 v1 换到 v2（LAYOUT_STORAGE_KEY = 'novel-os.layout.v2'）：
 * `consoleOpen` / `toggleConsole` 随「底部控制台常驻区」一起下线，
 * 换成 `dockMode`（右坞装助手还是审阅）与 `focusMode`（专注模式）。
 *
 * 本文件的四条原有意图一条不少，只是达成方式换成新字段：
 * 损坏数据回退默认、超范围夹紧、持久化后重新挂载能恢复、键盘步长可用。
 */

import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import {
  clampWidth,
  DEFAULT_LAYOUT,
  LAYOUT_STORAGE_KEY,
  LEFT_RANGE,
  parseLayout,
  RIGHT_RANGE,
  usePersistentLayout,
} from '@/hooks/usePersistentLayout';

describe('usePersistentLayout', () => {
  it('读取损坏的存储数据时回退默认布局', () => {
    expect(parseLayout('{not json')).toEqual(DEFAULT_LAYOUT);
    expect(parseLayout(JSON.stringify({ leftWidth: 'wrong' }))).toEqual(DEFAULT_LAYOUT);
  });

  it('读取布局时夹紧超范围宽度并补齐缺失字段', () => {
    // 上界 360 / 下界 300 是 v2 的新区间：左栏不再承载八类设定的完整列表，
    // 右坞下限 300 是提案卡「原文 / 建议」并排两列的可读下限。
    expect(
      parseLayout(JSON.stringify({ leftWidth: 900, rightWidth: 1, leftCollapsed: true })),
    ).toEqual({
      leftWidth: LEFT_RANGE.max,
      rightWidth: RIGHT_RANGE.min,
      leftCollapsed: true,
      rightCollapsed: false,
      // 存储里没有这两个字段，必须补成默认值而不是 undefined——
      // 半残状态会让右坞不知道该装哪一块内容。
      dockMode: 'assistant',
      focusMode: false,
    });
    expect(clampWidth('left', -1)).toBe(LEFT_RANGE.min);
    expect(clampWidth('right', 999)).toBe(RIGHT_RANGE.max);
  });

  it('五个坞模式都能从存储里读回来，不认识的值回落到默认', () => {
    /*
     * `readDockMode` 用白名单而不是「不是 A 就是 B」。这条同时守住两件事：
     *
     * 1. 新增的档位真的能被读回——漏加白名单的话，用户选了上下文、
     *    重启软件后会回到助手，而这种「界面在忘事」极难被注意到。
     * 2. 不认识的值回落到默认——正因为有这一条，加新档位不必换存储 key：
     *    旧存档里没有新值，读到的是默认值，行为与升级前一致。
     */
    for (const mode of ['assistant', 'inspector', 'editorial', 'context', 'log'] as const) {
      window.localStorage.setItem(
        LAYOUT_STORAGE_KEY, JSON.stringify({ ...DEFAULT_LAYOUT, dockMode: mode }),
      );
      expect(parseLayout(window.localStorage.getItem(LAYOUT_STORAGE_KEY)).dockMode)
        .toBe(mode);
    }

    for (const bogus of ['', 'timeline', 42, null]) {
      expect(
        parseLayout(JSON.stringify({ ...DEFAULT_LAYOUT, dockMode: bogus })).dockMode,
      ).toBe(DEFAULT_LAYOUT.dockMode);
    }
  });

  it('旧的 review 值迁移到 inspector，不把老用户弹回助手页', () => {
    /*
     * `review` 是审阅坞的旧名，改成设计稿的 `inspector`（同一个面板）。
     * 这一条不能删：没有它，所有停在审阅页的老用户升级后会被白名单
     * 判成「不认识的值」而落回 assistant——看起来像「我上次待的地方没记住」，
     * 而这类缺陷不报错、也没人会想到去查存储里的字符串。
     */
    window.localStorage.setItem(
      LAYOUT_STORAGE_KEY, JSON.stringify({ ...DEFAULT_LAYOUT, dockMode: 'review' }),
    );
    expect(parseLayout(window.localStorage.getItem(LAYOUT_STORAGE_KEY)).dockMode)
      .toBe('inspector');
  });

  it('v1 遗留值不被继承，整体回退到 v2 默认布局', () => {
    // 换 key 的理由：v1 的字段集里有 consoleOpen 没有 dockMode，
    // 直接沿用会得到一个「右坞模式未定义」的半残状态。
    window.localStorage.setItem(
      'novel-os.layout.v1',
      JSON.stringify({ leftWidth: 300, rightWidth: 320, consoleOpen: true }),
    );
    const { result } = renderHook(() => usePersistentLayout());
    expect(result.current.layout).toEqual(DEFAULT_LAYOUT);
  });

  it('持久化拖拽宽度、折叠与右坞模式偏好，并在重新挂载时恢复', () => {
    const { result, unmount } = renderHook(() => usePersistentLayout());
    act(() => {
      result.current.setWidth('left', 300);
      result.current.toggleCollapsed('right');
      result.current.toggleFocusMode();
    });
    expect(result.current.layout).toEqual({
      leftWidth: 300,
      rightWidth: DEFAULT_LAYOUT.rightWidth,
      leftCollapsed: false,
      rightCollapsed: true,
      dockMode: 'assistant',
      focusMode: true,
    });
    expect(JSON.parse(window.localStorage.getItem(LAYOUT_STORAGE_KEY) ?? '')).toEqual(
      result.current.layout,
    );
    unmount();

    const restored = renderHook(() => usePersistentLayout());
    expect(restored.result.current.layout).toEqual(result.current.layout);
  });

  it('切换右坞模式时顺带展开折叠的右坞', () => {
    // 产品决策，不是实现细节：用户点「审阅」是想看审阅内容，
    // 不是想在一条折叠的图标带上标记一个偏好。
    const { result } = renderHook(() => usePersistentLayout());
    act(() => result.current.toggleCollapsed('right'));
    expect(result.current.layout.rightCollapsed).toBe(true);

    act(() => result.current.setDockMode('inspector'));
    expect(result.current.layout.dockMode).toBe('inspector');
    expect(result.current.layout.rightCollapsed).toBe(false);
  });

  it('提供固定步长的键盘调整路径', () => {
    const { result } = renderHook(() => usePersistentLayout());
    act(() => result.current.nudgeWidth('left', 1));
    expect(result.current.layout.leftWidth).toBe(DEFAULT_LAYOUT.leftWidth + LEFT_RANGE.step);
  });
});
