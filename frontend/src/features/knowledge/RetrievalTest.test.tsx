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
import type { KnowledgeLibrary, KnowledgeSearchResult } from '@/types/knowledge';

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
    // 默认给五个内置库：后端在没有显式范围时用各库的检索开关，
    // 而五个内置库默认都是开着的。
    searched_library_ids: ['novel', 'character', 'worldbuilding', 'chapter', 'external'],
    excluded_library_names: [],
    message: '',
    ...overrides,
  };
}

/** 一个命名知识库（迁移 021）。默认开着检索、里面有资料。 */
function libraryStub(overrides: Partial<KnowledgeLibrary> = {}): KnowledgeLibrary {
  return {
    library_id: 'novel',
    project_id: 'p1',
    name: '小说资料',
    description: '',
    retrieval_enabled: true,
    document_count: 2,
    chunk_count: 12,
    indexed_chunk_count: 12,
    sort_order: 0,
    is_builtin: true,
    embedding_model_config_id: null,
    embedding_wire_model_id: null,
    embedding_display_name: null,
    embedding_stale: false,
    created_at: '2026-08-21T10:00:00',
    updated_at: '2026-08-21T10:00:00',
    ...overrides,
  };
}

function renderTest(options: {
  semanticEnabled?: boolean;
  degradedReason?: string | null;
  libraries?: KnowledgeLibrary[];
  onOpenModelSettings?: () => void;
} = {}) {
  return render(<RetrievalTest
    projectId="p1"
    semanticEnabled={options.semanticEnabled ?? true}
    degradedReason={options.degradedReason ?? null}
    libraries={options.libraries}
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
    expect(screen.getByText(/仍可导入、按分类浏览和打开原文/)).toBeTruthy();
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
  it('命中后能打开原文，引用传递真实片段及出处', async () => {
    const user = userEvent.setup();
    const onOpenDocument = vi.fn();
    const onReference = vi.fn();
    const hit = {
      source_type: 'knowledge_chunk', source_id: 'chunk-7', document_id: 'doc-2',
      title: '山门志.md', library_name: '外部资料', chunk_seq: 2,
      snippet: '山门只在清晨开启。', distance: 0.1, relevance: 0.9,
      source_url: 'https://example.com/gate',
    };
    mockedSearch.mockResolvedValue(resultStub({ hits: [hit], message: '命中 1 条。' }));
    render(<RetrievalTest projectId="p1" semanticEnabled degradedReason={null}
      onOpenDocument={onOpenDocument} onReference={onReference} canReferenceChapter />);
    await user.type(screen.getByLabelText('检索查询词'), '山门{Enter}');
    await user.click(await screen.findByRole('button', { name: '打开原文' }));
    expect(onOpenDocument).toHaveBeenCalledWith(hit);
    await user.click(screen.getByRole('button', { name: '引用到对话' }));
    expect(onReference).toHaveBeenCalledWith({ title: hit.title, text: hit.snippet,
      source_type: hit.source_type, source_id: hit.source_id, document_id: hit.document_id,
      source_url: hit.source_url }, 'chat');
  });

  it('命中后展示真实片段，排序数值不包装成准确率', async () => {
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
    expect(screen.queryByText(/相关度 \d+%/)).toBeNull();
    await user.click(screen.getByText('检索细节'));
    expect(screen.getByText(/排序参考值 0.922/)).toBeTruthy();
    expect(screen.getByText(/云长老是苏尘的授业恩师/)).toBeTruthy();
    // 原始距离挂在 title 上供排查——相关度是加工后的数。
    expect(screen.getByTitle('原始距离 0.0842')).toBeTruthy();
  });

  /*
   * 后端真会发的五种 source_type 都要有中文名。
   *
   * 原先那张表的键是 `chapter_summary` / `volume_summary` / `chapter_content`
   * —— 后端一个都不发；而后端真发的四种一个条目都没有。表现是类型标签显示成
   * 英文标识符，又正好被「未知值原样显示」那条兜底盖住，看起来像是故意的。
   *
   * 所以这里按值逐一钉住。这五个值来自 `vector_outbox` 的 CHECK 加知识库
   * 自己的 `knowledge_chunk`，后端加第六种时这条会漏掉它 —— 那种漏检只能
   * 靠改 CHECK 时同步改这里，无法在前端测出来，故在注释里点明。
   */
  it.each([
    ['knowledge_chunk', '知识库切块'],
    ['chapter', '章节正文'],
    ['summary', '章节摘要'],
    ['bible_asset', '设定'],
    ['lorebook', 'Lorebook'],
  ])('%s 显示成中文「%s」，不是英文标识符', async (sourceType, label) => {
    mockedSearch.mockResolvedValue(resultStub({
      hits: [{
        source_type: sourceType,
        source_id: 's-1',
        snippet: '片段。',
        distance: 0.1,
        relevance: 0.9,
      }],
      message: '命中 1 条。',
    }));
    const user = userEvent.setup();
    renderTest();

    await user.type(screen.getByLabelText('检索查询词'), '查询');
    await user.click(screen.getByRole('button', { name: '开始检索' }));

    await waitFor(() => expect(screen.getByText(label)).toBeTruthy());
    // 兜底那条路径不该被走到：原样显示英文说明这个键没配上。
    expect(screen.queryByText(sourceType)).toBeNull();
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
    // 第四个参数是分域范围。这里没传 libraries，所以没有范围可选，应当是
    // undefined —— 而不是空数组：空数组在后端的含义是「一个库都不检索」。
    await waitFor(() => expect(mockedSearch).toHaveBeenCalledWith('p1', '师父', 5, undefined));
  });

  it('回车也能触发检索', async () => {
    mockedSearch.mockResolvedValue(resultStub({ message: '命中 0 条。' }));
    const user = userEvent.setup();
    renderTest();

    await user.type(screen.getByLabelText('检索查询词'), '师父{Enter}');
    await waitFor(() => expect(mockedSearch).toHaveBeenCalled());
  });
});

/**
 * 分域检索（迁移 021）。
 *
 * 这一组守的是：**范围必须看得见**。检索测试的用途是回答「这个库的资料能不能
 * 被检索到」，而「这次到底搜了哪些库」是那个答案的前提。看不见范围时，
 * 零命中会被解读成「资料没进索引」——一个完全错误的排查方向。
 */
describe('检索范围', () => {
  const twoLibraries = [
    libraryStub({ library_id: 'novel', name: '小说资料' }),
    libraryStub({ library_id: 'character', name: '人物资料' }),
  ];

  it('只有一个库时不出现范围下拉', () => {
    renderTest({ libraries: [libraryStub()] });

    // 只有一个选项的下拉是噪音：点开只能选到已经选中的那一项。
    expect(screen.queryByLabelText('检索范围')).toBeNull();
  });

  it('默认是「按各库的检索开关」，不传范围参数', async () => {
    mockedSearch.mockResolvedValue(resultStub({ message: '命中 0 条。' }));
    const user = userEvent.setup();
    renderTest({ libraries: twoLibraries });

    expect((screen.getByLabelText('检索范围') as HTMLSelectElement).value).toBe('');
    await user.type(screen.getByLabelText('检索查询词'), '师父{Enter}');

    // undefined 而不是空数组：空数组在后端的含义是「一个库都不搜」，
    // 会直接返回「没有任何知识库参与检索」。
    await waitFor(() => expect(mockedSearch).toHaveBeenCalledWith('p1', '师父', 5, undefined));
  });

  it('选定一个库后只把那一个 id 发出去', async () => {
    mockedSearch.mockResolvedValue(resultStub({ message: '命中 0 条。' }));
    const user = userEvent.setup();
    renderTest({ libraries: twoLibraries });

    await user.selectOptions(screen.getByLabelText('检索范围'), 'character');
    await user.type(screen.getByLabelText('检索查询词'), '师父{Enter}');

    await waitFor(() => expect(mockedSearch)
      .toHaveBeenCalledWith('p1', '师父', 5, ['character']));
  });

  it('指定一个关着开关的库时说明这次照样会搜它', async () => {
    const user = userEvent.setup();
    renderTest({
      libraries: [
        libraryStub({ library_id: 'novel', name: '小说资料' }),
        libraryStub({ library_id: 'character', name: '人物资料', retrieval_enabled: false }),
      ],
    });

    await user.selectOptions(screen.getByLabelText('检索范围'), 'character');

    /*
     * 不说的话用户会以为「开关是关的所以这次也搜不到」，于是把零命中解读成
     * 「资料没进索引」，跑去重建索引——而问题根本不在那里。
     */
    expect(screen.getByText(/开关是关着的/)).toBeTruthy();
    expect(screen.getByText(/所以这次/).textContent).toContain('会');
  });

  it('结果里写出这次覆盖了哪几个库，用库名不用 id', async () => {
    mockedSearch.mockResolvedValue(resultStub({
      searched_library_ids: ['novel', 'character'],
      message: '命中 0 条。',
    }));
    const user = userEvent.setup();
    renderTest({ libraries: twoLibraries });

    await user.type(screen.getByLabelText('检索查询词'), '师父{Enter}');

    // 零命中时这一行是最有用的信息。库 id 对用户没有意义，要换成他起的名字。
    const line = await screen.findByText(/这次检索覆盖了/);
    expect(line.textContent).toContain('2 个库');
    expect(line.textContent).toContain('小说资料、人物资料');
  });

  it('没传 libraries 时覆盖行降级成 id，但冒号不能丢', async () => {
    mockedSearch.mockResolvedValue(resultStub({
      searched_library_ids: ['novel'],
      message: '命中 0 条。',
    }));
    const user = userEvent.setup();
    renderTest();

    await user.type(screen.getByLabelText('检索查询词'), '师父{Enter}');

    // 「1 个库novel」这种拼法看起来像文案写坏了，用户会怀疑整段信息的可信度。
    const line = await screen.findByText(/这次检索覆盖了/);
    expect(line.textContent).toContain('1 个库：novel');
  });
});
