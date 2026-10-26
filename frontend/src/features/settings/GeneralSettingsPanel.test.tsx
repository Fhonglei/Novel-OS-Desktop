/** 应用偏好要真正生效，固定规则与作品参数不能伪装成可操作开关。 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { GeneralSettingsPanel } from '@/features/settings/GeneralSettingsPanel';
import { GENERAL_SETTINGS_PAGES, generalPageMetaOf } from '@/features/settings/generalSettingsPages';
import { DEFAULT_EDITOR_DISPLAY } from '@/hooks/useEditorDisplay';
import { DEFAULT_PROSE } from '@/hooks/useProsePreferences';
import type { ThemeController } from '@/hooks/useTheme';

function renderPanel(overrides: Partial<React.ComponentProps<typeof GeneralSettingsPanel>> = {}) {
  const theme: ThemeController = { mode: 'dark', theme: 'dark', setTheme: vi.fn(), toggleTheme: vi.fn() };
  const props = {
    theme, prose: DEFAULT_PROSE, onProseChange: vi.fn(), onResetProse: vi.fn(),
    display: DEFAULT_EDITOR_DISPLAY, onDisplayChange: vi.fn(),
    project: { name: '雪夜', chapters: 3, totalChapters: 20, words: 5000 },
    onOpenArchive: vi.fn(), onOpenProjectSettings: vi.fn(), onOpenModels: vi.fn(),
    onOpenConsole: vi.fn(), onOpenAgents: vi.fn(), ...overrides,
  };
  render(<GeneralSettingsPanel {...props} />);
  return props;
}

describe('应用设置的真实功能与作用范围', () => {
  it('分类只保留可用偏好与运行说明', () => {
    renderPanel();
    expect(GENERAL_SETTINGS_PAGES.map(page => page.id)).toEqual(['general', 'editor', 'keys', 'rules']);
    for (const page of GENERAL_SETTINGS_PAGES) expect(screen.getByRole('button', { name: page.label })).toBeTruthy();
    expect(screen.queryByRole('switch')).toBeNull();
    expect(screen.getByText('简体中文')).toBeTruthy();
    expect(screen.getByText('自动恢复最近打开的作品和章节')).toBeTruthy();
    expect(screen.queryByLabelText('启动页面')).toBeNull();
  });

  it('未知分类不会静默回落', () => {
    // @ts-expect-error 验证运行时错误输入。
    expect(() => generalPageMetaOf('nope')).toThrow(/GENERAL_SETTINGS_PAGES/);
  });

  it('主题保留深浅与跟随系统三档，修改向外传递', () => {
    const { theme } = renderPanel();
    expect(screen.getAllByRole('radio')).toHaveLength(3);
    expect(screen.getByRole<HTMLInputElement>('radio', { name: '深色' }).checked).toBe(true);
    fireEvent.click(screen.getByRole('radio', { name: '跟随系统' }));
    expect(theme.setTheme).toHaveBeenCalledWith('system');
  });

  it('跟随系统时显示实际解析后的主题', () => {
    renderPanel({ theme: { mode: 'system', theme: 'light', setTheme: vi.fn(), toggleTheme: vi.fn() } });
    expect(screen.getByText('浅色', { selector: 'strong' })).toBeTruthy();
  });

  it('编辑器排版与显示修改接到同一套受控偏好', () => {
    const props = renderPanel({ display: { goal: true, wordCount: false, aiMarks: true, lineNumbers: false } });
    fireEvent.click(screen.getByRole('button', { name: '编辑器' }));
    fireEvent.change(screen.getByLabelText('字号'), { target: { value: '18' } });
    expect(props.onProseChange).toHaveBeenCalledWith({ fontSize: 18 });
    expect(screen.getByLabelText<HTMLInputElement>('当前字数').checked).toBe(false);
    fireEvent.click(screen.getByLabelText('行号'));
    expect(props.onDisplayChange).toHaveBeenCalledWith('lineNumbers');
    fireEvent.click(screen.getByRole('button', { name: '恢复默认' }));
    expect(props.onResetProse).toHaveBeenCalledOnce();
  });

  it('正文与设定确认是说明行，不能通过开关跳过', () => {
    const props = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: '运行说明' }));
    expect(screen.getByText('需作者确认')).toBeTruthy();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByRole('switch')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '查看任务' }));
    fireEvent.click(screen.getByRole('button', { name: '查看 Agent' }));
    expect(props.onOpenConsole).toHaveBeenCalledOnce();
    expect(props.onOpenAgents).toHaveBeenCalledOnce();
  });

  it('作品设置、模型和归档各有真实去处', () => {
    const props = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: '打开作品设置' }));
    fireEvent.click(screen.getByRole('button', { name: '模型与连接' }));
    fireEvent.click(screen.getByRole('button', { name: '数据导出与还原' }));
    expect(props.onOpenProjectSettings).toHaveBeenCalledOnce();
    expect(props.onOpenModels).toHaveBeenCalledOnce();
    expect(props.onOpenArchive).toHaveBeenCalledOnce();
  });

  it('没有作品时保留工作台归档入口，隐藏作品设置', () => {
    const props = renderPanel({ project: null });
    expect(screen.queryByRole('button', { name: '打开作品设置' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '数据导出与还原' }));
    expect(props.onOpenArchive).toHaveBeenCalledOnce();
  });

  it('快捷键只列当前实现的动作', () => {
    renderPanel(); fireEvent.click(screen.getByRole('button', { name: '快捷键' }));
    expect(screen.getByText('Ctrl + K')).toBeTruthy();
    expect(screen.getByText('Ctrl + J')).toBeTruthy();
    expect(screen.getByText('Ctrl + Shift + F')).toBeTruthy();
    expect(screen.queryByText('Ctrl + Enter')).toBeNull();
    expect(screen.queryByText('Ctrl + S')).toBeNull();
  });
});
