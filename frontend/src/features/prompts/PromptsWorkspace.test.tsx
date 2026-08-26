/**
 * Prompt 编辑器测试（阶段 7 改版后，规格第 28 章）。
 *
 * ## 这里守的三件事
 *
 * 1. **改 Prompt 是新建版本，不是原地改**。旧版本必须留着——已提交章节是用
 *    旧版跑出来的，覆盖掉之后「这一章当时用的什么 Prompt」永远查不到。
 * 2. **五段结构检查**（ROLE / INPUT / RULES / OUTPUT / EXAMPLES）。缺段是告警
 *    不是阻断，但缺 OUTPUT 的后果要说清：结构化解析会随机失败。
 * 3. **禁止写死凭据与服务地址**（规格 28.5）。检查是告警，因为模式匹配必然
 *    有误判；但命中时必须显眼。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { PromptsWorkspace } from '@/features/prompts/PromptsWorkspace';
import { createVersion, setCurrentVersion } from '@/services/promptsClient';

vi.mock('@/services/promptsClient', () => ({
  createVersion: vi.fn(async () => ({})),
  getPrompt: vi.fn(async () => ({
    agent_id: 'demo_agent', current_version: 'v1', versions: ['v1'],
  })),
  getVersion: vi.fn(async () => ({ content: '## ROLE\n你是校对助手。' })),
  listPrompts: vi.fn(async () => [{ agent_id: 'demo_agent', current_version: 'v1' }]),
  setCurrentVersion: vi.fn(async () => ({})),
}));

/** 载入正文：textarea 的可访问名是「Prompt 正文」。 */
async function typeContent(value: string) {
  const area = await screen.findByLabelText('Prompt 正文');
  fireEvent.change(area, { target: { value } });
}

describe('版本永不覆盖', () => {
  it('默认使用下一个版本号，而不是当前版本', async () => {
    render(<PromptsWorkspace />);
    const input = await screen.findByLabelText('新版本号') as HTMLInputElement;
    await waitFor(() => expect(input.value).toBe('v2'));

    await typeContent('内容');
    fireEvent.click(screen.getByRole('button', { name: '新建版本' }));
    await waitFor(() => expect(createVersion)
      .toHaveBeenCalledWith('demo_agent', 'v2', '内容', '前端新建版本'));
  });

  it('保存后明确旧版本没被覆盖', async () => {
    render(<PromptsWorkspace />);
    await screen.findByLabelText('新版本号');
    await typeContent('内容');
    fireEvent.click(screen.getByRole('button', { name: '新建版本' }));

    const notice = await screen.findByRole('status');
    expect(notice.textContent).toContain('旧版本没有被覆盖');
  });

  it('非法版本号禁用保存并说明格式', async () => {
    render(<PromptsWorkspace />);
    const input = await screen.findByLabelText('新版本号');
    await typeContent('内容');
    fireEvent.change(input, { target: { value: 'next' } });

    expect((screen.getByRole('button', { name: '新建版本' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/版本号必须是 vN 形式/)).toBeTruthy();
  });

  it('顶部常驻「新建版本不是原地改」的理由', async () => {
    render(<PromptsWorkspace />);
    expect(await screen.findByText(/改 Prompt 是新建版本，不是原地改/)).toBeTruthy();
    expect(screen.getByText(/永远查不到/)).toBeTruthy();
  });

  it('切换当前版本时说明已提交章节不受影响', async () => {
    render(<PromptsWorkspace />);
    const input = await screen.findByLabelText('新版本号');
    // 载入 v1 之后当前版本就是 v1，切换按钮应禁用；先造一个非当前版本。
    fireEvent.change(input, { target: { value: 'v2' } });
    await typeContent('内容');
    fireEvent.click(screen.getByRole('button', { name: '新建版本' }));
    await waitFor(() => expect(createVersion).toHaveBeenCalled());

    // 保存后 version 变成 v2，而 meta.current_version 仍是 v1，按钮可用。
    const button = await screen.findByRole('button', { name: /设为当前版本/ });
    fireEvent.click(button);
    await waitFor(() => expect(setCurrentVersion).toHaveBeenCalled());
    const notice = await screen.findByRole('status');
    expect(notice.textContent).toContain('已提交的章节不受影响');
  });
});

describe('五段结构检查（规格 28）', () => {
  it('五段都列出来，在与不在各有标记', async () => {
    render(<PromptsWorkspace />);
    await typeContent('## ROLE\n你是谁\n## OUTPUT\nJSON');

    for (const name of ['ROLE', 'INPUT', 'RULES', 'OUTPUT', 'EXAMPLES']) {
      expect(screen.getByText(name)).toBeTruthy();
    }
    // 缺的那几段要汇总成一句可读的告警。
    expect(screen.getByText(/缺 INPUT、RULES、EXAMPLES/)).toBeTruthy();
  });

  it('缺 OUTPUT 的后果要写出来——它表现为「有时候好有时候坏」', async () => {
    render(<PromptsWorkspace />);
    await typeContent('## ROLE\n你是谁');
    expect(screen.getByText(/结构化解析随机失败/)).toBeTruthy();
  });

  it('五段齐全时不再告警', async () => {
    render(<PromptsWorkspace />);
    await typeContent('ROLE:\na\nINPUT:\nb\nRULES:\nc\nOUTPUT:\nd\nEXAMPLES:\ne');
    expect(screen.queryByText(/^缺 /)).toBeNull();
  });

  it('缺段不阻断保存——格式检查不该拦住一个正确的 Prompt', async () => {
    render(<PromptsWorkspace />);
    await screen.findByLabelText('新版本号');
    await typeContent('只有一句话');
    expect((screen.getByRole('button', { name: '新建版本' }) as HTMLButtonElement).disabled).toBe(false);
  });
});

describe('禁止写死凭据与服务地址（规格 28.5）', () => {
  it('疑似 API Key 会被指出来，并说明它会被发给模型', async () => {
    render(<PromptsWorkspace />);
    await typeContent('## ROLE\n用 sk-abcdefghijklmnopqrstuvwxyz 调用');

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('疑似 API Key');
    expect(alert.textContent).toContain('发给模型');
  });

  it('凭据字面量赋值会被指出来', async () => {
    render(<PromptsWorkspace />);
    await typeContent('api_key: 请用这个');
    expect((await screen.findByRole('alert')).textContent).toContain('凭据字面量');
  });

  it('写死的服务地址会被指出来', async () => {
    render(<PromptsWorkspace />);
    await typeContent('base_url: https://example.invalid/v1');
    expect((await screen.findByRole('alert')).textContent).toContain('写死的服务地址');
  });

  it('是告警不是阻断，保存按钮仍可用', async () => {
    render(<PromptsWorkspace />);
    await screen.findByLabelText('新版本号');
    await typeContent('api_key: x');
    expect((screen.getByRole('button', { name: '新建版本' }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.getByText(/模式匹配会误判/)).toBeTruthy();
  });

  it('干净的正文不告警', async () => {
    render(<PromptsWorkspace />);
    await typeContent('## ROLE\n你是连续性检查员。\n## OUTPUT\n返回 JSON。');
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('不做没实跑过的对比', () => {
  it('明说这里比的是模板差异，不是模型输出差异', async () => {
    render(<PromptsWorkspace />);
    await typeContent('内容');
    expect(screen.getByText(/不是模型输出差异/)).toBeTruthy();
  });
});
