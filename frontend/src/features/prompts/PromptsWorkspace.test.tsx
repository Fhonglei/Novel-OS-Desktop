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

/*
 * 中文名来自另一个接口（`/api/agents`）：`/api/prompts` 读的是模板目录名，
 * 只有 agent_id。这份桩让左栏能显示「校对助手」而不是「demo_agent」。
 */
vi.mock('@/services/modelsClient', () => ({
  listAgents: vi.fn(async () => [{
    agent_id: 'demo_agent',
    agent_name: '校对助手',
    agent_group: '审校',
    capability_slot: 'reviewer',
    requires_structured_output: false,
    requires_streaming: false,
    implemented: true,
    resolution: null,
    error: null,
  }]),
}));

const VALID_PROMPT = '## ROLE\n角色\n## INPUT\n输入\n## RULES\n规则\n## OUTPUT\n输出\n## EXAMPLES\n示例';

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

    await typeContent(VALID_PROMPT);
    fireEvent.click(screen.getByRole('button', { name: '新建版本' }));
    await waitFor(() => expect(createVersion)
      .toHaveBeenCalledWith('demo_agent', 'v2', VALID_PROMPT, '前端新建版本', 'v1'));
  });

  it('保存后明确旧版本没被覆盖', async () => {
    render(<PromptsWorkspace />);
    await screen.findByLabelText('新版本号');
    await typeContent(VALID_PROMPT);
    fireEvent.click(screen.getByRole('button', { name: '新建版本' }));

    const notice = await screen.findByRole('status');
    expect(notice.textContent).toContain('旧版本没有被覆盖');
  });

  it('非法版本号禁用保存并说明格式', async () => {
    render(<PromptsWorkspace />);
    const input = await screen.findByLabelText('新版本号');
    await typeContent(VALID_PROMPT);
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
    await typeContent(VALID_PROMPT);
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
    await typeContent(VALID_PROMPT);
    expect(screen.queryByText(/^缺 /)).toBeNull();
  });

  it('缺段时拒绝创建，避免前端允许而服务端拒绝', async () => {
    render(<PromptsWorkspace />);
    await screen.findByLabelText('新版本号');
    await typeContent('只有一句话');
    expect((screen.getByRole('button', { name: '新建版本' }) as HTMLButtonElement).disabled).toBe(true);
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

  it('凭据不能创建为可发往模型的模板', async () => {
    render(<PromptsWorkspace />);
    await screen.findByLabelText('新版本号');
    await typeContent('api_key: x');
    expect((screen.getByRole('button', { name: '新建版本' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/请移除凭据或写死的服务地址后再保存/)).toBeTruthy();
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
    await typeContent(VALID_PROMPT);
    expect(screen.getByText(/不是模型输出差异/)).toBeTruthy();
  });
});

/*
 * 这一屏此前左栏与标题都显示 `agent_id`（`ai_style_detector`、`prose_writer`），
 * 一整屏中文界面里列着三十个英文标识符，读不出哪个是干什么的。
 * 设计稿 `#scrPrompts` 标题写的是「剧情策划」。
 */
describe('显示中文名而不是 agent_id', () => {
  it('左栏与标题都用中文名', async () => {
    render(<PromptsWorkspace />);
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 }).textContent)
      .toBe('校对助手'));
    expect(screen.getByRole('button', { name: /校对助手/ })).toBeTruthy();
  });

  it('agent_id 仍然看得到——模板目录与日志里用的是它', async () => {
    render(<PromptsWorkspace />);
    await screen.findByLabelText('新版本号');
    // 只显示中文名的话，报错信息里的 demo_agent 就对不上屏幕上任何东西。
    expect(screen.getByText(/demo_agent/)).toBeTruthy();
  });

  it('搜中文名能搜到——屏幕上显示的词必须搜得出结果', async () => {
    render(<PromptsWorkspace />);
    await screen.findByLabelText('新版本号');
    fireEvent.change(screen.getByLabelText('搜索 Agent'), { target: { value: '校对' } });
    expect(screen.getByRole('button', { name: /校对助手/ })).toBeTruthy();
    expect(screen.queryByText(/没有匹配/)).toBeNull();
  });

  it('名字表拉不到时退回 agent_id，模板照样能编', async () => {
    const { listAgents } = await import('@/services/modelsClient');
    vi.mocked(listAgents).mockRejectedValueOnce(new Error('网络断了'));
    render(<PromptsWorkspace />);

    await waitFor(() => expect(screen.getByRole('heading', { level: 1 }).textContent)
      .toBe('demo_agent'));
    // 名字拉不到不是这一屏的故障，不该弹错误提示。
    expect(screen.queryByRole('alert')).toBeNull();
    expect(await screen.findByLabelText('Prompt 正文')).toBeTruthy();
  });
});

/*
 * 此前切到一个 Agent 后正文框是空的，要再点一下版本号才载入；而五段结构检查
 * 以 `content === ''` 为「不检查」，于是那一屏最重要的两样东西都要多点一次才出现。
 * 设计稿 `#scrPrompts` 打开就是有正文、有五段标记的。
 */
describe('进屏即载入当前版本正文', () => {
  it('不点版本号也能看到正文', async () => {
    render(<PromptsWorkspace />);
    const area = await screen.findByLabelText('Prompt 正文') as HTMLTextAreaElement;
    await waitFor(() => expect(area.value).toContain('你是校对助手'));
  });

  it('五段结构检查随正文一起出现，不必先手输内容', async () => {
    render(<PromptsWorkspace />);
    // 桩里的正文只有 ROLE，所以缺段告警应该点名其余四段。
    await waitFor(() => expect(screen.getByText(/缺 INPUT、RULES、OUTPUT、EXAMPLES/)).toBeTruthy());
  });

  it('正文读不到时不清掉元数据，也不盖住版本列表', async () => {
    const { getVersion } = await import('@/services/promptsClient');
    vi.mocked(getVersion).mockRejectedValueOnce(new Error('文件没了'));
    render(<PromptsWorkspace />);

    // 版本号仍在，用户还能点它重试——这条路不该被一条错误提示盖掉。
    expect(await screen.findByLabelText('新版本号')).toBeTruthy();
    const area = await screen.findByLabelText('Prompt 正文') as HTMLTextAreaElement;
    expect(area.value).toBe('');
  });
});

