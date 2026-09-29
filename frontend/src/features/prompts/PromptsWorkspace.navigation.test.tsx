import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { PromptsWorkspace } from '@/features/prompts/PromptsWorkspace';
import { listAgents } from '@/services/modelsClient';
import { createVersion, getPrompt, getVersion, listPrompts, setCurrentVersion } from '@/services/promptsClient';

vi.mock('@/services/promptsClient', () => ({
  createVersion: vi.fn(), getPrompt: vi.fn(), getVersion: vi.fn(),
  listPrompts: vi.fn(), setCurrentVersion: vi.fn(),
}));
vi.mock('@/services/modelsClient', () => ({ listAgents: vi.fn() }));

const BODY = '## ROLE\n按原来的规则写作。\n## INPUT\n章节\n## RULES\n保留事实\n## OUTPUT\n正文\n## EXAMPLES\n示例';

beforeEach(() => {
  vi.mocked(listPrompts).mockReset().mockResolvedValue([
    { agent_id: 'ai_style_detector', current_version: 'v2' },
    { agent_id: 'prose_writer', current_version: 'v2' },
  ]);
  vi.mocked(listAgents).mockReset().mockResolvedValue([
    ['ai_style_detector', 'AI 味检测'], ['prose_writer', '正文写手'],
  ].map(([agent_id, agent_name]) => ({
    agent_id: agent_id!, agent_name: agent_name!, agent_group: 'writing',
    capability_slot: 'creative_longform', requires_structured_output: false,
    requires_streaming: false, max_cost: null, max_retries: 3, implemented: true,
    resolution: null, error: null,
  })));
  vi.mocked(getPrompt).mockReset().mockImplementation(async agentId => ({
    agent_id: agentId, current_version: 'v2', versions: ['v1', 'v2'],
  }));
  vi.mocked(getVersion).mockReset().mockImplementation(async (agentId, version) => ({
    content: BODY + '\n' + agentId + ' / ' + version,
  }));
  vi.mocked(createVersion).mockReset().mockResolvedValue({});
  vi.mocked(setCurrentVersion).mockReset().mockResolvedValue({});
});

async function openWriter() {
  const result = render(<PromptsWorkspace initialAgentId="prose_writer" />);
  const area = await screen.findByLabelText('Prompt 正文') as HTMLTextAreaElement;
  await waitFor(() => expect(area.value).toContain('prose_writer / v2'));
  return { ...result, area };
}

describe('目标与草稿连续性', () => {
  it('指定正文写手时不打开清单首项 AI 味检测', async () => {
    await openWriter();
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('正文写手');
    expect(getPrompt).toHaveBeenCalledWith('prose_writer');
    expect(getPrompt).not.toHaveBeenCalledWith('ai_style_detector');
  });

  it('切换角色及重开页面都能恢复正文与自定义版本号', async () => {
    const { area, unmount } = await openWriter();
    fireEvent.change(area, { target: { value: '这段输入还没创建版本。' } });
    fireEvent.change(screen.getByLabelText('新版本号'), { target: { value: 'v7' } });
    fireEvent.click(within(screen.getByRole('navigation', { name: 'Agent 列表' }))
      .getByRole('button', { name: /AI 味检测/ }));
    await waitFor(() => expect((screen.getByLabelText('Prompt 正文') as HTMLTextAreaElement).value)
      .toContain('ai_style_detector / v2'));
    fireEvent.click(within(screen.getByRole('navigation', { name: 'Agent 列表' }))
      .getByRole('button', { name: /正文写手/ }));
    await screen.findByDisplayValue('这段输入还没创建版本。');
    expect((screen.getByLabelText('新版本号') as HTMLInputElement).value).toBe('v7');
    unmount();
    render(<PromptsWorkspace initialAgentId="prose_writer" />);
    await screen.findByDisplayValue('这段输入还没创建版本。');
    expect(screen.getByText(/本地草稿已保留/)).toBeTruthy();
    expect(createVersion).not.toHaveBeenCalled();
  });

  it('历史版本草稿独立保留，切到另一版本不会覆盖它', async () => {
    const { area } = await openWriter();
    fireEvent.click(screen.getByRole('button', { name: 'v1' }));
    await waitFor(() => expect(area.value).toContain('prose_writer / v1'));
    fireEvent.change(area, { target: { value: '基于 v1 的草稿' } });
    fireEvent.click(screen.getByRole('button', { name: /^v2\s*当前$/ }));
    await waitFor(() => expect(area.value).toContain('prose_writer / v2'));
    fireEvent.click(screen.getByRole('button', { name: 'v1' }));
    await waitFor(() => expect(area.value).toBe('基于 v1 的草稿'));
  });

  it('快速切版本时迟到响应不会盖住当前版本', async () => {
    const { area } = await openWriter();
    let resolveOld!: (value: { content: string }) => void;
    vi.mocked(getVersion).mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }));
    fireEvent.click(screen.getByRole('button', { name: 'v1' }));
    fireEvent.click(screen.getByRole('button', { name: /^v2\s*当前$/ }));
    await waitFor(() => expect(area.disabled).toBe(false));
    await act(async () => resolveOld({ content: '迟到的 v1' }));
    expect(area.value).toContain('prose_writer / v2');
    expect(screen.getByRole('button', { name: /^v2\s*当前$/ }).getAttribute('aria-pressed')).toBe('true');
  });

  it('读取另一个版本失败时保留原正文与原版本选择', async () => {
    const { area } = await openWriter();
    vi.mocked(getVersion).mockRejectedValueOnce(new Error('版本读取失败'));
    fireEvent.click(screen.getByRole('button', { name: 'v1' }));
    await screen.findByText('版本读取失败');
    expect(area.value).toContain('prose_writer / v2');
    expect(screen.getByRole('button', { name: /^v2\s*当前$/ }).getAttribute('aria-pressed')).toBe('true');
  });

  it('保存失败时保留输入，不能把未保存正文误设为生效版本', async () => {
    const { area } = await openWriter();
    fireEvent.click(screen.getByRole('button', { name: 'v1' }));
    await waitFor(() => expect(area.value).toContain('prose_writer / v1'));
    fireEvent.change(area, { target: { value: BODY + '\n必须保留的未保存内容' } });
    expect((screen.getByRole('button', { name: /设为当前版本/ }) as HTMLButtonElement).disabled).toBe(true);
    vi.mocked(createVersion).mockRejectedValueOnce(new Error('保存失败，请重试'));
    fireEvent.click(screen.getByRole('button', { name: '新建版本' }));
    await screen.findByText('保存失败，请重试');
    expect(area.value).toBe(BODY + '\n必须保留的未保存内容');
    expect(setCurrentVersion).not.toHaveBeenCalled();
  });
});

describe('模板比较与生效版本', () => {
  it('差异显示真实新增和删除，比较不改写草稿也不调用模型', async () => {
    const { area } = await openWriter();
    const edited = area.value.replace('按原来的规则写作。', '使用新规则写作。');
    fireEvent.change(area, { target: { value: edited } });
    fireEvent.click(screen.getByRole('button', { name: '比较版本差异' }));
    const diff = await screen.findByRole('region', { name: 'Prompt 版本差异' });
    expect(diff.querySelector('del')?.textContent).toBe('按原来的规则写作。');
    expect(diff.querySelector('ins')?.textContent).toBe('使用新规则写作。');
    expect(diff.textContent).toContain('新增 1 行 · 删除 1 行');
    expect(area.value).toBe(edited);
    expect(createVersion).not.toHaveBeenCalled();
    expect(setCurrentVersion).not.toHaveBeenCalled();
  });

  it('创建版本后明确尚未生效，激活后标题和左栏同步更新', async () => {
    const { area } = await openWriter();
    fireEvent.change(area, { target: { value: BODY + '\n新的规则' } });
    fireEvent.click(screen.getByRole('button', { name: '新建版本' }));
    await screen.findByText(/v3 已创建，尚未生效/);
    expect(screen.getByText(/当前生效 v2/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '把 v3 设为当前版本' }));
    await waitFor(() => expect(setCurrentVersion).toHaveBeenCalledWith('prose_writer', 'v3'));
    expect(screen.getByText(/当前生效 v3/)).toBeTruthy();
    expect(within(screen.getByRole('navigation', { name: 'Agent 列表' }))
      .getByRole('button', { name: /正文写手.*v3/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /^v3\s*当前$/ })).toBeTruthy();
  });
});
