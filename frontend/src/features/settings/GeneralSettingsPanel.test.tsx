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
import { DEFAULT_EDITOR_DISPLAY, type EditorDisplay } from '@/hooks/useEditorDisplay';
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
  display?: EditorDisplay;
  onDisplayChange?: (key: keyof EditorDisplay) => void;
} = {}) {
  const theme = overrides.theme ?? makeTheme();
  const onProseChange = overrides.onProseChange ?? vi.fn();
  const onDisplayChange = overrides.onDisplayChange ?? vi.fn();
  render(<GeneralSettingsPanel
    theme={theme}
    prose={DEFAULT_PROSE}
    onProseChange={onProseChange}
    onResetProse={vi.fn()}
    display={overrides.display ?? DEFAULT_EDITOR_DISPLAY}
    onDisplayChange={onDisplayChange}
    project={overrides.project === undefined
      ? { name: '九天剑主', chapters: 35, totalChapters: 500, words: 532284 }
      : overrides.project}
    onOpenArchive={vi.fn()}
  />);
  return { theme, onProseChange, onDisplayChange };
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
    /*
      标签从「正文字体」改成「字体」（稿 4365 就是「字体」）。
      它现在在「正文排版」分区里，分区标题已经说了是正文的，标签里再带一遍
      「正文」是重复——而同一页的「正文区宽度」保留了「正文」二字，因为
      那一项要与界面宽度区分开。
    */
    expect(screen.getByLabelText('字体')).toBeTruthy();
    expect(screen.getByLabelText('字号')).toBeTruthy();
    expect(screen.getByLabelText('行距')).toBeTruthy();
    expect(screen.getByLabelText('正文区宽度')).toBeTruthy();
  });
});

/*
 * 稿把「创作 / AI 行为 / 工作流 / 高级」四页画成完整表单并把没接的行置灰
 * （例如 4504 的「开发者模式 · 暂未接入」、4509 的「并发任务数」）。
 * 此前实现把整页换成一段话，用户连「有哪些可调项」都看不到。
 *
 * 这一组守四件事：
 * 1. 四页各自的分区都在（不再是一段话）
 * 2. 置灰行的控件真的 disabled——「看着是灰的但点得动」是最坏的一种
 * 3. Canon 那条红线还在（它是产品约束，不是文案）
 * 4. 每个置灰行都说清缺什么，不能只写「暂未接入」
 */
describe('没接后端的页照稿画出来并置灰', () => {
  async function open(label: string) {
    const user = userEvent.setup();
    renderPanel();
    await user.click(screen.getByRole('button', { name: new RegExp(label) }));
  }

  it('创作页有两个分区，不再是一段话', async () => {
    await open('创作');
    expect(screen.getByRole('region', { name: '默认行为' })).toBeTruthy();
    expect(screen.getByRole('region', { name: '生成后自动执行' })).toBeTruthy();
  });

  it('创作页的置灰控件真的不能点', async () => {
    await open('创作');
    /*
      查 disabled 而不是查 `.off` 类：类只管外观。这条用例存在的理由是
      「灰着但点得动」——那种控件会让用户以为设置生效了。
    */
    expect(screen.getByLabelText<HTMLInputElement>('默认章节目标字数').disabled).toBe(true);
    expect(screen.getByLabelText<HTMLInputElement>('候选方案数量').disabled).toBe(true);
  });

  it('创作页写明不提供跳过 Canon 确认的开关', async () => {
    await open('创作');
    /*
      这不是文案检查。用户看到一排「自动执行」复选框时会去找「自动写入
      Canon」，找不到会以为是漏了——所以必须明写「没有这一项，且不提供」。
    */
    const note = screen.getByText(/没有「自动写入 Canon」这一项/);
    expect(note.textContent).toContain('永远需要人工确认');
  });

  it('AI 行为页两个分区都在，且历史消息数说清缺什么', async () => {
    await open('AI 行为');
    expect(screen.getByRole('region', { name: 'AI 修改行为' })).toBeTruthy();
    expect(screen.getByRole('region', { name: '主动提示' })).toBeTruthy();
    /* 「暂未接入」四个字不够：要说清缺的是哪一环，用户才知道什么时候能用。 */
    expect(screen.getByText(/现在取全部历史/)).toBeTruthy();
  });

  it('工作流页两组单选的 name 不同，不会互相抢选中态', async () => {
    await open('工作流');
    const fail = screen.getByLabelText<HTMLInputElement>('输出问题列表，等我处理');
    const agent = screen.getByLabelText<HTMLInputElement>('自动重试');
    /* 同名会让两组单选串成一组：在一组里选一项会把另一组清空。 */
    expect(fail.name).not.toBe(agent.name);
    expect(fail.checked).toBe(true);
    expect(agent.checked).toBe(true);
  });

  it('高级页两个分区都在', async () => {
    await open('高级');
    expect(screen.getByRole('region', { name: '调试' })).toBeTruthy();
    expect(screen.getByRole('region', { name: '性能' })).toBeTruthy();
    /* 稿上这句是给用户的隐私保证，与开关能不能点无关，所以置灰也要留着。 */
    expect(screen.getByText(/不记明文 prompt，只记 hash/)).toBeTruthy();
  });
});

describe('编辑器显示开关', () => {
  it('四项都画出来，且按传进来的值勾选', async () => {
    const user = userEvent.setup();
    renderPanel({ display: { goal: true, wordCount: false, aiMarks: true, lineNumbers: false } });
    await user.click(screen.getByRole('button', { name: /编辑器/ }));
    const section = screen.getByRole('region', { name: '显示' });
    const boxes = section.querySelectorAll<HTMLInputElement>('input[type="checkbox"]');
    expect(boxes.length).toBe(4);
    /* 顺序照稿 4378-4381：章节目标 / 当前字数 / AI 修改标记 / 行号。 */
    expect([...boxes].map(box => box.checked)).toEqual([true, false, true, false]);
  });

  it('勾选会按键名回调，而不是整份替换', async () => {
    const user = userEvent.setup();
    const onDisplayChange = vi.fn();
    renderPanel({ onDisplayChange });
    await user.click(screen.getByRole('button', { name: /编辑器/ }));
    await user.click(screen.getByRole('region', { name: '显示' })
      .querySelectorAll<HTMLInputElement>('input[type="checkbox"]')[3]!);
    /* 传键名让手稿工具条的行号钮与这里共用同一个入口，两处改的是同一份。 */
    expect(onDisplayChange).toHaveBeenCalledWith('lineNumbers');
  });
});

describe('数据页', () => {
  it('没有项目时仍然画出导出与危险区域', async () => {
    const user = userEvent.setup();
    renderPanel({ project: null });
    await user.click(screen.getByRole('button', { name: /数据/ }));
    /*
      稿把「还没有项目」放在「当前项目」分区里（4468），下面两组照旧画。
      此前整页换成一句话，于是用户连「这软件能导出、有还原点、有回收站」
      都看不到——而那正是他新建项目后要用的东西。
    */
    expect(screen.getByText(/还没有项目/)).toBeTruthy();
    expect(screen.getByRole('region', { name: '导出与还原点' })).toBeTruthy();
    expect(screen.getByRole('region', { name: '危险区域' })).toBeTruthy();
  });

  it('删除项目置灰，并说明缺的是后端接口', async () => {
    const user = userEvent.setup();
    renderPanel();
    await user.click(screen.getByRole('button', { name: /数据/ }));
    const button = screen.getByRole('button', { name: '删除项目' });
    /* 后端没有 DELETE /projects/{id}，点下去无处可去。 */
    expect(button.hasAttribute('disabled')).toBe(true);
    expect(screen.getByText(/后端还没有删除项目的接口/)).toBeTruthy();
  });

  it('章节数为 0 时压暗，与有内容的项目区分开', async () => {
    const user = userEvent.setup();
    renderPanel({ project: { name: '新书', chapters: 0, totalChapters: 500, words: 0 } });
    await user.click(screen.getByRole('button', { name: /数据/ }));
    /*
      「0 / 500」用正常色会和「35 / 500」一样醒目，而它说的是「这里还什么
      都没有」。压暗让人一眼看出是空的，不是数字小。
    */
    const zero = screen.getByText('0 / 500');
    expect(zero.getAttribute('style')).toContain('faint');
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
