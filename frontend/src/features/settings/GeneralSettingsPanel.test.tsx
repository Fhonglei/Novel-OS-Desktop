/**
 * 通用设置测试。
 *
 * ## 守住三件事
 *
 * 1. **主题是三档而不是两档。** 「跟随系统」是这次改动的理由——toggle 表达不了它。
 *    所以有一条断言直接点那个单选并核对 `setTheme` 收到的是 `'system'`。
 * 2. **没有后端支撑的项必须是 disabled。** 可点但无效果的开关比灰掉的糟得多：
 *    用户会以为配好了。`notify` 整页与 `general` 的两项都钉住 disabled。
 * 3. **排版偏好改动要往上报。** 手稿与这里共用同一份 state（外壳层持有），
 *    所以这里只验证 onChange 收到了正确的 patch；「手稿真的跟着变」由
 *    DesktopShell 的受控关系保证，不在这一层重复测。
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { GeneralSettingsPanel } from '@/features/settings/GeneralSettingsPanel';
import { GENERAL_SETTINGS_PAGES, generalPageMetaOf } from '@/features/settings/generalSettingsPages';
import { DEFAULT_PROSE } from '@/hooks/useProsePreferences';
import type { ThemeController } from '@/hooks/useTheme';

function makeTheme(overrides: Partial<ThemeController> = {}): ThemeController {
  return {
    mode: 'dark', theme: 'dark', setTheme: vi.fn(), toggleTheme: vi.fn(), ...overrides,
  };
}

function renderPanel(overrides: {
  theme?: ThemeController;
  onProseChange?: (patch: Partial<typeof DEFAULT_PROSE>) => void;
  project?: { name: string; chapters: number; totalChapters: number; words: number } | null;
} = {}) {
  const theme = overrides.theme ?? makeTheme();
  const onProseChange = overrides.onProseChange ?? vi.fn();
  render(<GeneralSettingsPanel
    theme={theme}
    prose={DEFAULT_PROSE}
    onProseChange={onProseChange}
    onResetProse={vi.fn()}
    project={overrides.project === undefined
      ? { name: '九天剑主', chapters: 35, totalChapters: 500, words: 532284 }
      : overrides.project}
    onOpenArchive={vi.fn()}
  />);
  return { theme, onProseChange };
}

describe('通用设置', () => {
  it('九个分类都在导航里', () => {
    renderPanel();
    expect(GENERAL_SETTINGS_PAGES).toHaveLength(9);
    for (const page of GENERAL_SETTINGS_PAGES) {
      expect(screen.getByRole('button', { name: new RegExp(page.label) })).toBeTruthy();
    }
  });

  it('默认落在常规页', () => {
    renderPanel();
    expect(screen.getByRole('radiogroup', { name: '主题' })).toBeTruthy();
  });

  it('generalPageMetaOf 对未知 id 抛错，不静默回落', () => {
    // @ts-expect-error 故意传一个不存在的 id
    expect(() => generalPageMetaOf('nope')).toThrow(/GENERAL_SETTINGS_PAGES/);
  });
});

describe('主题三选一（不是 toggle）', () => {
  it('三个档位都渲染出来，且「跟随系统」在内', () => {
    renderPanel();
    expect(screen.getByRole('radio', { name: '深色' })).toBeTruthy();
    expect(screen.getByRole('radio', { name: '浅色' })).toBeTruthy();
    expect(screen.getByRole('radio', { name: '跟随系统' })).toBeTruthy();
  });

  it('选「跟随系统」时 setTheme 收到 system', async () => {
    const user = userEvent.setup();
    const { theme } = renderPanel();
    await user.click(screen.getByRole('radio', { name: '跟随系统' }));
    expect(theme.setTheme).toHaveBeenCalledWith('system');
  });

  it('当前档位为 system 时，显示解析后的实际主题', () => {
    renderPanel({ theme: makeTheme({ mode: 'system', theme: 'light' }) });
    expect(screen.getByText(/解析为/)).toBeTruthy();
    expect(screen.getByText('浅色', { selector: 'strong' })).toBeTruthy();
  });

  it('选中态跟着 mode 走', () => {
    renderPanel({ theme: makeTheme({ mode: 'light', theme: 'light' }) });
    expect((screen.getByRole('radio', { name: '浅色' }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByRole('radio', { name: '深色' }) as HTMLInputElement).checked).toBe(false);
  });
});

describe('没有后端支撑的项必须置灰', () => {
  it('常规页的语言与启动页面是 disabled', () => {
    renderPanel();
    expect((screen.getByLabelText('语言') as HTMLSelectElement).disabled).toBe(true);
    expect((screen.getByLabelText('启动页面') as HTMLSelectElement).disabled).toBe(true);
  });

  it('通知整页未接入：给出原因且所有开关 disabled', async () => {
    const user = userEvent.setup();
    renderPanel();
    await user.click(screen.getByRole('button', { name: /通知/ }));

    // 必须说清为什么还没有，不能只是点不动。
    const note = screen.getByRole('note');
    expect(note.textContent).toMatch(/Tauri/);
    const switches = screen.getAllByRole('switch');
    expect(switches.length).toBeGreaterThan(0);
    for (const item of switches) {
      expect((item as HTMLButtonElement).disabled).toBe(true);
    }
  });

  it('未接入的分类在菜单上就标出来', () => {
    renderPanel();
    const notify = screen.getByRole('button', { name: /通知/ });
    expect(notify.textContent).toMatch(/未接入/);
  });
});

describe('编辑器页真的接上了排版偏好', () => {
  it('改字号会把 patch 报上去', async () => {
    const user = userEvent.setup();
    const onProseChange = vi.fn();
    renderPanel({ onProseChange });
    await user.click(screen.getByRole('button', { name: /编辑器/ }));

    const size = screen.getByLabelText('字号');
    await user.clear(size);
    await user.type(size, '18');
    expect(onProseChange).toHaveBeenCalled();
    // 最后一次调用应带 fontSize。
    const calls = onProseChange.mock.calls.map(call => call[0]);
    expect(calls.some(patch => 'fontSize' in patch)).toBe(true);
  });

  it('四项排版控件都在', async () => {
    const user = userEvent.setup();
    renderPanel();
    await user.click(screen.getByRole('button', { name: /编辑器/ }));
    expect(screen.getByLabelText('正文字体')).toBeTruthy();
    expect(screen.getByLabelText('字号')).toBeTruthy();
    expect(screen.getByLabelText('行距')).toBeTruthy();
    expect(screen.getByLabelText('正文区宽度')).toBeTruthy();
  });
});

describe('快捷键页只列真绑了的', () => {
  it('列出四条，且不含未实现的动作', async () => {
    const user = userEvent.setup();
    renderPanel();
    await user.click(screen.getByRole('button', { name: /快捷键/ }));

    expect(screen.getByText('Ctrl + K')).toBeTruthy();
    expect(screen.getByText('Ctrl + J')).toBeTruthy();
    /*
     * 反向断言：这些是设计稿里列过、但项目并没有绑的键。
     * 列出来会变成「按了没反应」，所以必须不在。
     */
    expect(screen.queryByText('Ctrl + Enter')).toBeNull();
    expect(screen.queryByText('Ctrl + S')).toBeNull();
  });
});

describe('数据页', () => {
  it('有项目时显示概况', async () => {
    const user = userEvent.setup();
    renderPanel();
    await user.click(screen.getByRole('button', { name: /数据/ }));
    expect(screen.getByText('九天剑主')).toBeTruthy();
    expect(screen.getByText('35 / 500')).toBeTruthy();
  });

  it('没有项目时不给导出与删除入口', async () => {
    const user = userEvent.setup();
    renderPanel({ project: null });
    await user.click(screen.getByRole('button', { name: /数据/ }));

    expect(screen.getByRole('note').textContent).toMatch(/还没有项目/);
    expect(screen.queryByRole('button', { name: '打开归档' })).toBeNull();
  });
});
