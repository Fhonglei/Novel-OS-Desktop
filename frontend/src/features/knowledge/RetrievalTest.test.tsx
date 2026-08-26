/**
 * 检索测试的测试（交接文档阶段 6）。
 *
 * ## 这里守的三件事
 *
 * 1. **三种结果必须分开**：没开 / 跑通但零命中 / 命中 N 条。三者的下一步
 *    完全不同（去绑模型 / 换查询词 / 看片段），合成一句「没有结果」会让用户
 *    在错误的方向上排查很久。
 * 2. **未绑定时不置灰整个知识库**，输入框禁用但保留在位（规格 18.5：
 *    置灰要说明去哪配；阶段 10：禁用但保留避免布局跳动）。
 * 3. **命中不等于成为设定**（最高原则 17）。检索测试恰恰是最容易产生这个
 *    误解的地方——用户刚看到 AI「找到」了内容。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { RetrievalTest } from '@/features/knowledge/RetrievalTest';
import { searchKnowledge } from '@/services/knowledgeClient';
import type { KnowledgeSearchResult } from '@/types/knowledge';

vi.mock('@/services/knowledgeClient', () => ({ searchKnowledge: vi.fn() }));

const mockedSearch = vi.mocked(searchKnowledge);

beforeEach(() => { mockedSearch.mockReset(); });

function resultStub(overrides: Partial<KnowledgeSearchResult> = {}): KnowledgeSearchResult {
  return {
    project_id: 'p1',
    query: '主角的师父是谁',
    available: true,
    unavailable_reason: null,
    hits: [],
    message: '',
    ...overrides,
  };
}

function renderTest(options: {
  semanticEnabled?: boolean;
  degradedReason?: string | null;
  onOpenModelSettings?: () => void;
} = {}) {
  return render(<RetrievalTest
    projectId="p1"
    semanticEnabled={options.semanticEnabled ?? true}
    degradedReason={options.degradedReason ?? null}
    onOpenModelSettings={options.onOpenModelSettings}
  />);
}

describe('未绑定 embedding 时的降级', () => {
  it('输入框禁用但保留在位，不隐藏', () => {
    renderTest({ semanticEnabled: false, degradedReason: '还没绑定 embedding 模型。' });

    const input = screen.getByLabelText('检索查询词') as HTMLInputElement;
    // 保留在位：隐藏会让布局跳动，用户还会以为这个功能不存在。
    expect(input).toBeTruthy();
    expect(input.disabled).toBe(true);
    expect((screen.getByRole('button', { name: '开始检索' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('说明去哪配，并明确「不影响什么」——不置灰整个知识库', () => {
    renderTest({ semanticEnabled: false, degradedReason: '还没绑定 embedding 模型。' });

    expect(screen.getByText(/语义检索还没启用，所以测不了/)).toBeTruthy();
    // 这一句是阶段 6 的验收项：未绑定不该让人以为整个知识库废了。
    expect(screen.getByText(/导入资料、按标签检索、全文检索都不受影响/)).toBeTruthy();
  });

  it('用警示黄而非错误红——未配置不是坏了', () => {
    const { container } = renderTest({ semanticEnabled: false });
    expect(container.querySelector('.state-ico.is-warn')).not.toBeNull();
    expect(container.querySelector('.state-ico.is-err')).toBeNull();
  });

  it('给了回调才渲染「去绑定」按钮，不留点了没反应的按钮', async () => {
    const { unmount } = renderTest({ semanticEnabled: false });
    expect(screen.queryByRole('button', { name: /去绑定 embedding 模型/ })).toBeNull();
    unmount();

    const onOpenModelSettings = vi.fn();
    const user = userEvent.setup();
    renderTest({ semanticEnabled: false, onOpenModelSettings });
    await user.click(screen.getByRole('button', { name: /去绑定 embedding 模型/ }));
    expect(onOpenModelSettings).toHaveBeenCalled();
  });

  it('未绑定时点不出请求', async () => {
    renderTest({ semanticEnabled: false });
    expect(mockedSearch).not.toHaveBeenCalled();
  });
});

describe('三种结果各自可辨', () => {
  it('命中若干条时逐条给类型、相关度、片段', async () => {
    mockedSearch.mockResolvedValue(resultStub({
      hits: [{
        source_type: 'knowledge_chunk',
        source_id: 'chunk-7',
        snippet: '青云宗的云长老是苏尘的授业恩师。',
        distance: 0.0842,
        relevance: 0.9223,
      }],
      message: '用 wire-embed 真发了一次检索，命中 1 条。',
    }));
    const user = userEvent.setup();
    renderTest();

    await user.type(screen.getByLabelText('检索查询词'), '主角的师父是谁');
    await user.click(screen.getByRole('button', { name: '开始检索' }));

    await waitFor(() => expect(screen.getByText(/命中 1 条/)).toBeTruthy());
    expect(screen.getByText('知识库切块')).toBeTruthy();
    expect(screen.getByText('相关度 92%')).toBeTruthy();
    expect(screen.getByText(/云长老是苏尘的授业恩师/)).toBeTruthy();
    // 原始距离挂在 title 上供排查——相关度是加工后的数。
    expect(screen.getByTitle('原始距离 0.0842')).toBeTruthy();
  });

  it('跑通但零命中，与「没开」的措辞不同', async () => {
    mockedSearch.mockResolvedValue(resultStub({
      message: '检索跑通了，但没有命中任何条目。可能是还没导入资料、索引还没建。',
    }));
    const user = userEvent.setup();
    renderTest();

    await user.type(screen.getByLabelText('检索查询词'), '不存在的东西');
    await user.click(screen.getByRole('button', { name: '开始检索' }));

    await waitFor(() => expect(screen.getByText(/检索跑通了，但没有命中任何条目/)).toBeTruthy());
    // 这不是「没开」——不该出现去绑模型的引导。
    expect(screen.queryByText(/语义检索还没启用/)).toBeNull();
  });

  it('后端报不可用时按「没开」呈现，不显示成命中 0 条', async () => {
    mockedSearch.mockResolvedValue(resultStub({
      available: false,
      unavailable_reason: '向量检索能力还没绑定 embedding 模型。',
      message: '语义检索没开，所以这次没有真发检索。标签命中与全文检索不受影响。',
    }));
    const user = userEvent.setup();
    renderTest();

    await user.type(screen.getByLabelText('检索查询词'), '任意');
    await user.click(screen.getByRole('button', { name: '开始检索' }));

    await waitFor(() => expect(screen.getByText(/语义检索没开/)).toBeTruthy());
    expect(screen.queryByText(/相关度/)).toBeNull();
  });

  it('请求本身失败时说明资料与索引没被改动，并给重试', async () => {
    mockedSearch.mockRejectedValue(new Error('HTTP 503'));
    const user = userEvent.setup();
    renderTest();

    await user.type(screen.getByLabelText('检索查询词'), '任意');
    await user.click(screen.getByRole('button', { name: '开始检索' }));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('HTTP 503');
    expect(alert.textContent).toContain('资料与索引都没有被改动');
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
  });
});

describe('命中不等于成为设定（最高原则 17）', () => {
  it('有命中时写明「不会成为本作的设定」', async () => {
    mockedSearch.mockResolvedValue(resultStub({
      hits: [{
        source_type: 'knowledge_chunk', source_id: 'c1',
        snippet: '片段', distance: 0.1, relevance: 0.9,
      }],
      message: '命中 1 条。',
    }));
    const user = userEvent.setup();
    renderTest();

    await user.type(screen.getByLabelText('检索查询词'), '任意');
    await user.click(screen.getByRole('button', { name: '开始检索' }));

    const notice = await screen.findByText(/知识库资料/);
    // 这一句必须同时说清「不会成为设定」与「不会改动 Canon」两件事。
    const line = notice.closest('p')?.textContent ?? '';
    expect(line).toContain('不会');
    expect(line).toContain('设定');
    expect(line).toContain('Canon');
  });
});

describe('输入闸门', () => {
  it('空查询词不发请求', async () => {
    const user = userEvent.setup();
    renderTest();

    expect((screen.getByRole('button', { name: '开始检索' }) as HTMLButtonElement).disabled).toBe(true);
    await user.type(screen.getByLabelText('检索查询词'), '   ');
    expect((screen.getByRole('button', { name: '开始检索' }) as HTMLButtonElement).disabled).toBe(true);
    expect(mockedSearch).not.toHaveBeenCalled();
  });

  it('查询词首尾空白被裁掉再发', async () => {
    mockedSearch.mockResolvedValue(resultStub({ message: '命中 0 条。' }));
    const user = userEvent.setup();
    renderTest();

    await user.type(screen.getByLabelText('检索查询词'), '  师父  ');
    await user.click(screen.getByRole('button', { name: '开始检索' }));
    await waitFor(() => expect(mockedSearch).toHaveBeenCalledWith('p1', '师父'));
  });

  it('回车也能触发检索', async () => {
    mockedSearch.mockResolvedValue(resultStub({ message: '命中 0 条。' }));
    const user = userEvent.setup();
    renderTest();

    await user.type(screen.getByLabelText('检索查询词'), '师父{Enter}');
    await waitFor(() => expect(mockedSearch).toHaveBeenCalled());
  });
});
