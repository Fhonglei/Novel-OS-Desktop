/**
 * 知识库面板测试。
 *
 * ## 这里守的三件事
 *
 * 1. **「知识库不是设定」这句话必须在屏幕上**（最高原则 17）。用户导入参考
 *    小说时最容易产生的误解就是「这些设定现在成了我的设定」。这句话在文档
 *    里不算，要在他看得见的地方。
 * 2. **「已导入」与「能检索到」是两件事**，且未就绪时要说出去哪里配。
 * 3. **上传不能带手写的 Content-Type**。boundary 由浏览器生成，手写会让后端
 *    按错误的类型解析 multipart 正文，报一个与真实原因无关的 422。
 */

import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { KnowledgePanel } from '@/features/knowledge/KnowledgePanel';
import {
  createKnowledgeLibrary,
  deleteKnowledgeDocument,
  deleteKnowledgeLibrary,
  fetchKnowledgeChunks,
  fetchKnowledgeDocumentContent,
  fetchKnowledgeOverview,
  importKnowledgeDocument,
  importKnowledgeFromUrl,
  reindexKnowledgeDocument,
  updateKnowledgeLibrary,
} from '@/services/knowledgeClient';
import type {
  KnowledgeChunk,
  KnowledgeDocument,
  KnowledgeLibrary,
  KnowledgeOverview,
} from '@/types/knowledge';

// 库与 embedding 相关的六个也要 mock：`vi.mock` 用工厂时整个模块被替换，
// 漏一个的话面板里那次调用拿到 undefined，报的是「不是函数」——
// 与真实原因（忘了在这里列出来）毫无关系。
vi.mock('@/services/knowledgeClient', () => ({
  fetchKnowledgeOverview: vi.fn(),
  importKnowledgeDocument: vi.fn(),
  importKnowledgeFromUrl: vi.fn(),
  fetchKnowledgeChunks: vi.fn(async () => []),
  fetchKnowledgeDocumentContent: vi.fn(),
  reindexKnowledgeDocument: vi.fn(),
  deleteKnowledgeDocument: vi.fn(),
  fetchKnowledgeLibraries: vi.fn(async () => []),
  createKnowledgeLibrary: vi.fn(),
  updateKnowledgeLibrary: vi.fn(),
  deleteKnowledgeLibrary: vi.fn(),
  fetchEmbeddingOptions: vi.fn(async () => []),
  setLibraryEmbedding: vi.fn(),
}));

const mocked = {
  overview: vi.mocked(fetchKnowledgeOverview),
  import: vi.mocked(importKnowledgeDocument),
  chunks: vi.mocked(fetchKnowledgeChunks),
  content: vi.mocked(fetchKnowledgeDocumentContent),
  reindex: vi.mocked(reindexKnowledgeDocument),
  remove: vi.mocked(deleteKnowledgeDocument),
  createLibrary: vi.mocked(createKnowledgeLibrary),
  updateLibrary: vi.mocked(updateKnowledgeLibrary),
  deleteLibrary: vi.mocked(deleteKnowledgeLibrary),
  fromUrl: vi.mocked(importKnowledgeFromUrl),
};

function pendingResult<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((done, failed) => { resolve = done; reject = failed; });
  return { promise, resolve, reject };
}

function documentStub(overrides: Partial<KnowledgeDocument> = {}): KnowledgeDocument {
  return {
    document_id: 'doc-1',
    project_id: 'p1',
    category: 'novel',
    title: '参考小说.txt',
    source_format: 'txt',
    byte_size: 4096,
    char_count: 2048,
    parse_status: 'parsed',
    parse_error: null,
    chunk_count: 8,
    indexed_chunk_count: 8,
    failed_chunk_count: 0,
    created_at: '2026-08-21T10:00:00',
    updated_at: '2026-08-21T10:00:00',
    ...overrides,
  };
}

/** 一个命名知识库。默认是内置库、开着检索、里面没有资料。 */
function libraryStub(overrides: Partial<KnowledgeLibrary> = {}): KnowledgeLibrary {
  return {
    library_id: 'external',
    project_id: 'p1',
    name: '外部资料',
    description: '',
    retrieval_enabled: true,
    document_count: 0,
    chunk_count: 0,
    indexed_chunk_count: 0,
    sort_order: 40,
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

function overviewStub(overrides: Partial<KnowledgeOverview> = {}): KnowledgeOverview {
  return {
    project_id: 'p1',
    documents: [documentStub()],
    categories: [
      { category: 'novel', label: '小说资料', document_count: 1 },
      { category: 'character', label: '人物资料', document_count: 0 },
      { category: 'external', label: '外部资料', document_count: 0 },
    ],
    libraries: [
      libraryStub({ library_id: 'novel', name: '小说资料', document_count: 1 }),
      libraryStub({ library_id: 'character', name: '人物资料' }),
      libraryStub({ library_id: 'external', name: '外部资料' }),
    ],
    embedding_wire_model_id: 'some-embedding-wire-id',
    semantic_search_enabled: true,
    degraded_reason: null,
    max_input_tokens: 8192,
    max_input_tokens_is_default: false,
    message: '1 份资料、8 块，全部可检索。',
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mocked.overview.mockResolvedValue(overviewStub());
  mocked.chunks.mockResolvedValue([]);
  mocked.content.mockResolvedValue({ document_id: 'doc-1', project_id: 'p1', title: '参考小说.txt', text: '资料的完整正文。', source_url: null });
});

describe('知识库异步请求按作品与资料隔离', () => {
  it('助手定位实际资料并加载原文，后续渲染不会抢走作者的手动选择', async () => {
    const documents = [documentStub(), documentStub({ document_id: 'doc-2', title: '航海资料.txt' })];
    mocked.overview.mockResolvedValue(overviewStub({ documents }));
    mocked.content.mockImplementation(async (projectId, documentId) => ({
      project_id: projectId, document_id: documentId, title: documentId === 'doc-2' ? '航海资料.txt' : '参考小说.txt',
      text: documentId === 'doc-2' ? '核定载重吨位三千吨。' : '作者手动查看的资料。', source_url: null,
    }));
    const view = render(<KnowledgePanel projectId="p1" initialDocumentId="doc-2" />);
    await screen.findByText('核定载重吨位三千吨。');
    expect(screen.getByRole('button', { name: '航海资料.txt' }).getAttribute('aria-pressed')).toBe('true');
    expect(mocked.content).toHaveBeenCalledWith('p1', 'doc-2');
    await userEvent.click(screen.getByRole('button', { name: '参考小说.txt' }));
    await screen.findByText('作者手动查看的资料。');
    view.rerender(<KnowledgePanel projectId="p1" initialDocumentId="doc-2" />);
    expect(screen.getByRole('button', { name: '参考小说.txt' }).getAttribute('aria-pressed')).toBe('true');
    expect(mocked.content).toHaveBeenCalledTimes(2);
  });

  it('新定位目标清除标题筛选，不允许借旧作品的文档 ID 加载原文', async () => {
    mocked.overview.mockResolvedValue(overviewStub({ documents: [
      documentStub(), documentStub({ document_id: 'doc-2', title: '航海资料.txt' }),
    ] }));
    const view = render(<KnowledgePanel projectId="p1" />);
    await screen.findByRole('button', { name: '参考小说.txt' });
    await userEvent.type(screen.getByLabelText('按标题筛选资料'), '参考小说');
    expect(screen.queryByRole('button', { name: '航海资料.txt' })).toBeNull();
    view.rerender(<KnowledgePanel projectId="p1" initialDocumentId="doc-2" />);
    await waitFor(() => expect(mocked.content).toHaveBeenCalledWith('p1', 'doc-2'));
    expect((screen.getByLabelText('按标题筛选资料') as HTMLInputElement).value).toBe('');
    expect(screen.getByRole('button', { name: '航海资料.txt' }).getAttribute('aria-pressed')).toBe('true');
    mocked.overview.mockResolvedValue(overviewStub({ project_id: 'p2', documents: [] }));
    view.rerender(<KnowledgePanel projectId="p2" initialDocumentId="doc-2" />);
    await screen.findByText('要打开的资料已不在当前作品中，请刷新后重新选择。');
    expect(mocked.content).not.toHaveBeenCalledWith('p2', 'doc-2');
    expect(screen.queryByRole('button', { name: '航海资料.txt' })).toBeNull();
  });

  it('旧作品概览迟到时不能覆盖新作品', async () => {
    const oldOverview = pendingResult<KnowledgeOverview>();
    mocked.overview.mockReturnValueOnce(oldOverview.promise);
    const view = render(<KnowledgePanel projectId="p1" />);
    await waitFor(() => expect(mocked.overview).toHaveBeenCalledWith('p1'));
    mocked.overview.mockResolvedValue(overviewStub({
      project_id: 'p2', documents: [documentStub({ project_id: 'p2', title: '新作品资料.txt' })],
    }));
    view.rerender(<KnowledgePanel projectId="p2" />);
    await screen.findByText('新作品资料.txt');
    await act(async () => { oldOverview.resolve(overviewStub()); });
    expect(screen.queryByText('参考小说.txt')).toBeNull();
    expect(screen.getByText('新作品资料.txt')).not.toBeNull();
  });

  it('换作品首帧清除旧列表，旧请求错误不覆盖新作品状态', async () => {
    const oldOverview = pendingResult<KnowledgeOverview>();
    mocked.overview.mockReturnValueOnce(oldOverview.promise);
    const view = render(<KnowledgePanel projectId="p1" />);
    view.rerender(<KnowledgePanel projectId="" />);
    await act(async () => { oldOverview.reject(new Error('旧作品请求失败')); });
    expect(screen.queryByText('旧作品请求失败')).toBeNull();
    expect(screen.queryByText('参考小说.txt')).toBeNull();
    expect(screen.getByText(/按项目隔离/)).not.toBeNull();
  });

  it('已加载作品切换后，等待期间也不显示旧资料', async () => {
    const view = render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');
    const nextOverview = pendingResult<KnowledgeOverview>();
    mocked.overview.mockReturnValueOnce(nextOverview.promise);
    view.rerender(<KnowledgePanel projectId="p2" />);
    expect(screen.queryByText('参考小说.txt')).toBeNull();
    await act(async () => { nextOverview.resolve(overviewStub({ project_id: 'p2', documents: [] })); });
    expect(screen.queryByText('参考小说.txt')).toBeNull();
  });

  it('快速切换资料时，旧切块响应不能替换新详情', async () => {
    const oldChunks = pendingResult<KnowledgeChunk[]>();
    mocked.overview.mockResolvedValue(overviewStub({ documents: [
      documentStub({ document_id: 'doc-a', title: '甲资料.txt', chunk_count: 1 }),
      documentStub({ document_id: 'doc-b', title: '乙资料.txt', chunk_count: 1 }),
    ] }));
    mocked.chunks.mockReturnValueOnce(oldChunks.promise).mockResolvedValueOnce([{
      chunk_id: 'new-chunk', seq: 2, char_count: 25, estimated_tokens: 30,
      index_status: 'failed', index_error: '乙资料当前错误',
    }]);
    render(<KnowledgePanel projectId="p1" />);
    await userEvent.click(await screen.findByText('甲资料.txt'));
    await userEvent.click(screen.getByRole('button', { name: '预览 1 个切片' }));
    await userEvent.click(screen.getByText('乙资料.txt'));
    await userEvent.click(screen.getByRole('button', { name: '预览 1 个切片' }));
    await screen.findByText('乙资料当前错误');
    await act(async () => { oldChunks.resolve([{
      chunk_id: 'old-chunk', seq: 1, char_count: 20, estimated_tokens: 24,
      index_status: 'failed', index_error: '甲资料过期错误',
    }]); });
    expect(screen.queryByText('甲资料过期错误')).toBeNull();
    expect(screen.getByText('乙资料当前错误')).not.toBeNull();
    expect(mocked.chunks).toHaveBeenNthCalledWith(1, 'doc-a');
    expect(mocked.chunks).toHaveBeenNthCalledWith(2, 'doc-b');
  });

  it('收起后重开同一份资料，旧请求失败也不能污染新结果', async () => {
    const oldChunks = pendingResult<KnowledgeChunk[]>();
    mocked.chunks.mockReturnValueOnce(oldChunks.promise).mockResolvedValueOnce([{
      chunk_id: 'fresh', seq: 3, char_count: 30, estimated_tokens: 40,
      index_status: 'failed', index_error: '本次切块状态',
    }]);
    render(<KnowledgePanel projectId="p1" />);
    await userEvent.click(await screen.findByText('参考小说.txt'));
    await userEvent.click(screen.getByRole('button', { name: '预览 8 个切片' }));
    await userEvent.click(screen.getByRole('button', { name: '收起切片' }));
    await userEvent.click(screen.getByRole('button', { name: '预览 8 个切片' }));
    await screen.findByText('本次切块状态');
    await act(async () => { oldChunks.reject(new Error('已失效的请求错误')); });
    expect(screen.queryByText('已失效的请求错误')).toBeNull();
    expect(screen.getByText('本次切块状态')).not.toBeNull();
  });
});

describe('知识库不是设定（最高原则 17）', () => {
  it('边界说明常驻在屏幕上，不只写在文档里', async () => {
    const { container } = render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('语义检索已启用');

    /*
     * 断言限定在那一段里，不用 getByText('外部资料')。
     *
     * 「外部资料」同时是分类下拉里的一个选项（category=external 的标签），
     * 全局查会命中两个节点然后报「found multiple elements」——那时失败信息
     * 指向的是查询写法，而不是「这句话在不在」。
     */
    const boundary = container.querySelector('.kb-boundary');
    expect(boundary).not.toBeNull();
    // 必须说清两件事：这里放什么，以及它不会变成设定。
    expect(boundary?.textContent).toContain('外部资料');
    expect(boundary?.textContent).toContain('不会成为本作的设定');
  });

  it('未选项目时说明知识库按项目隔离', () => {
    render(<KnowledgePanel projectId="" />);
    expect(screen.getByText(/按项目隔离/)).toBeTruthy();
    expect(mocked.overview).not.toHaveBeenCalled();
  });
});

describe('「已导入」与「能检索到」分开说', () => {
  it('语义检索可用时给出肯定结论', async () => {
    render(<KnowledgePanel projectId="p1" />);
    expect(await screen.findByText('语义检索已启用')).toBeTruthy();
    expect(screen.getByText(/全部可检索/)).toBeTruthy();
  });

  it('不可用时说出原因并指向记忆系统，不含糊说「失败」', async () => {
    mocked.overview.mockResolvedValue(overviewStub({
      semantic_search_enabled: false,
      embedding_wire_model_id: null,
      degraded_reason: '向量检索能力还没绑定 embedding 模型。到「模型与设置 → 记忆系统」选一个。',
      documents: [documentStub({ indexed_chunk_count: 0 })],
    }));
    render(<KnowledgePanel projectId="p1" />);

    expect(await screen.findByText('语义检索未启用')).toBeTruthy();
    /*
     * 「记忆系统」现在会出现两次：结论行的 degraded_reason，以及检索测试
     * 未启用时的降级说明（阶段 6）。两处都该有，所以用 getAllByText——
     * 收窄成 getByText 会在「说明更充分了」的时候变红。
     */
    expect(screen.getAllByText(/记忆系统/).length).toBeGreaterThanOrEqual(1);
  });

  it('三档索引状态各给一句中文，不合成「就绪/未就绪」', async () => {
    mocked.overview.mockResolvedValue(overviewStub({
      documents: [
        documentStub({ document_id: 'a', title: '全好.txt', chunk_count: 4, indexed_chunk_count: 4 }),
        documentStub({ document_id: 'b', title: '未建.txt', chunk_count: 4, indexed_chunk_count: 0 }),
        documentStub({
          document_id: 'c', title: '部分失败.txt',
          chunk_count: 4, indexed_chunk_count: 3, failed_chunk_count: 1,
        }),
      ],
    }));
    render(<KnowledgePanel projectId="p1" />);

    // 三种下一步动作完全不同（什么都不用做 / 去绑模型 / 可以重试），
    // 所以三句话必须互不相同。
    expect(await screen.findByText('全部 4 块可检索。')).toBeTruthy();
    expect(screen.getByText(/还没建索引（4 块待处理）/)).toBeTruthy();
    expect(screen.getByText(/3 \/ 4 块可检索/)).toBeTruthy();
  });

  it('全部索引好时不显示「建立索引」按钮', async () => {
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('语义检索已启用');
    // 点了必然返回 0/0，看起来像坏了。
    expect(screen.queryByRole('button', { name: '建立索引' })).toBeNull();
  });
});

describe('导入', () => {
  it('把文件与分类交给 client，并显示解析处理说明', async () => {
    const user = userEvent.setup();
    mocked.import.mockResolvedValue({
      document: documentStub(),
      chunk_count: 8,
      notes: ['已把 CRLF 换行统一为 LF。', '按 gb18030 解码（文件不是 UTF-8）。'],
      message: '已导入并切成 8 块，全部建好索引，现在可以被检索到。',
    });
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('语义检索已启用');

    const file = new File(['内容'], '设定.txt', { type: 'text/plain' });
    await user.upload(screen.getByLabelText('选择要导入的文件'), file);

    await waitFor(() => expect(mocked.import).toHaveBeenCalledWith('p1', file, 'external'));
    // 解析做了什么处理要说出来：猜错编码的结果是乱码被安静地建进索引。
    expect(await screen.findByText('按 gb18030 解码（文件不是 UTF-8）。')).toBeTruthy();
    expect(screen.getByText(/全部建好索引/)).toBeTruthy();
  });

  it('导入失败时显示中文原因，不吞掉', async () => {
    const user = userEvent.setup();
    mocked.import.mockRejectedValue(new Error('暂不支持 .pdf 格式。当前可导入：.txt、.md。'));
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('语义检索已启用');

    await user.upload(
      screen.getByLabelText('选择要导入的文件'),
      new File(['x'], 'a.txt', { type: 'text/plain' }),
    );

    // 项目里没装 jest-dom，断言文本走 .textContent).toContain。
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('暂不支持 .pdf');
  });

  it('切分上限用兜底默认值时明示', async () => {
    mocked.overview.mockResolvedValue(overviewStub({
      max_input_tokens: null, max_input_tokens_is_default: true,
    }));
    render(<KnowledgePanel projectId="p1" />);
    expect(await screen.findByText(/保守默认值/)).toBeTruthy();
  });

  it('只声明支持 .txt 与 .md，并说明为什么没有 docx/pdf', async () => {
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('语义检索已启用');
    const input = screen.getByLabelText('选择要导入的文件');
    expect(input.getAttribute('accept')).toBe('.txt,.md');
    expect(screen.getByText(/请将 docx 与 pdf 转为 TXT 或 MD 后导入/)).toBeTruthy();
  });
});

/**
 * 左栏分类导航（设计稿 `.ov-nav`）。
 *
 * 迁移前这一栏是一列**不可点**的静态计数：用户看得到「人物资料 1」却点不动。
 * 那比不显示更糟——它长得就像个筛选器，点了没反应会被当成坏了。
 */
/*
 * 左栏的库行按钮要用 `/^名字/` 锚定着找。
 *
 * 迁移 021 之后同一行上有两个按钮的可访问名里都带库名：库行本身（名字 + 计数），
 * 以及「重命名「人物资料」」——后者必须带库名，否则读屏读出来的是一串
 * 分不清对象的「改名」。所以不锚定就是 Found multiple elements，
 * 而报错信息看起来像「界面上多了个莫名其妙的按钮」。
 */
describe('分类筛选', () => {
  function twoCategories() {
    mocked.overview.mockResolvedValue(overviewStub({
      documents: [
        documentStub({ document_id: 'd1', category: 'novel', title: '参考小说.txt' }),
        documentStub({ document_id: 'd2', category: 'character', title: '人物小传.md' }),
      ],
      categories: [
        { category: 'novel', label: '小说资料', document_count: 1 },
        { category: 'character', label: '人物资料', document_count: 1 },
      ],
      // 库行上的计数要与 documents 对得上。差一位不会让断言变红，但会让
      // 后来的人对着「人物资料 0」下面那一份资料怀疑筛选逻辑。
      libraries: [
        libraryStub({ library_id: 'novel', name: '小说资料', document_count: 1 }),
        libraryStub({ library_id: 'character', name: '人物资料', document_count: 1 }),
      ],
    }));
  }

  it('默认显示全部资料', async () => {
    twoCategories();
    render(<KnowledgePanel projectId="p1" />);
    expect(await screen.findByText('参考小说.txt')).toBeTruthy();
    expect(screen.getByText('人物小传.md')).toBeTruthy();
  });

  it('点某一类只留那一类，且当前项用 aria-current 标出', async () => {
    const user = userEvent.setup();
    twoCategories();
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.click(screen.getByRole('button', { name: /^人物资料/ }));

    expect(screen.getByText('人物小传.md')).toBeTruthy();
    expect(screen.queryByText('参考小说.txt')).toBeNull();
    // 选中态不能只靠颜色（读屏软件读不出颜色）。
    expect(screen.getByRole('button', { name: /^人物资料/ })
      .getAttribute('aria-current')).toBe('true');
  });

  it('筛完为空时给一句话说明，不留空白', async () => {
    const user = userEvent.setup();
    mocked.overview.mockResolvedValue(overviewStub({
      documents: [documentStub({ category: 'novel' })],
      categories: [
        { category: 'novel', label: '小说资料', document_count: 1 },
        // 计数为 0 的类别照样列出：用户要能看到「这一类是空的」。
        { category: 'character', label: '人物资料', document_count: 0 },
      ],
      libraries: [
        libraryStub({ library_id: 'novel', name: '小说资料', document_count: 1 }),
        libraryStub({ library_id: 'character', name: '人物资料' }),
      ],
    }));
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.click(screen.getByRole('button', { name: /^人物资料/ }));

    // 空白会被当成「还在加载」，必须说清是筛出来的空。
    expect(screen.getByText(/这一类下还没有资料/)).toBeTruthy();
  });

  it('点「全部资料」回到不筛选', async () => {
    const user = userEvent.setup();
    twoCategories();
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.click(screen.getByRole('button', { name: /^人物资料/ }));
    await user.click(screen.getByRole('button', { name: /^全部资料/ }));

    expect(screen.getByText('参考小说.txt')).toBeTruthy();
    expect(screen.getByText('人物小传.md')).toBeTruthy();
  });
});

describe('切块与删除', () => {
  it('展开切块后失败原因不折叠', async () => {
    const user = userEvent.setup();
    mocked.overview.mockResolvedValue(overviewStub({
      documents: [documentStub({ chunk_count: 2, indexed_chunk_count: 1, failed_chunk_count: 1 })],
    }));
    mocked.chunks.mockResolvedValue([
      { chunk_id: 'c0', seq: 0, char_count: 300, estimated_tokens: 480, index_status: 'indexed', index_error: null },
      {
        chunk_id: 'c1', seq: 1, char_count: 300, estimated_tokens: 480,
        index_status: 'failed',
        index_error: '上游返回 413：单条输入超过模型的最大输入长度。',
      },
    ]);
    render(<KnowledgePanel projectId="p1" />);
    /*
     * 切片预览在右栏详情里（设计稿 `.dfoot` 的「预览切片」），所以要先在
     * 中栏选中一份资料。三栏形态下这是必经的一步——右栏的内容属于选中项。
     */
    await user.click(await screen.findByText('参考小说.txt'));
    await user.click(await screen.findByRole('button', { name: /预览 2 个切片/ }));

    // 413 是判断「要调小切分」还是「模型配置写错了」的唯一线索，不能藏。
    expect(await screen.findByText(/上游返回 413/)).toBeTruthy();
  });

  it('删除走内联二次确认，不用 window.confirm', async () => {
    const user = userEvent.setup();
    const confirmSpy = vi.spyOn(window, 'confirm');
    mocked.remove.mockResolvedValue({
      document_id: 'doc-1', removed_chunks: 8, removed_file: true,
      message: '已删除「参考小说.txt」及它的 8 个切块。',
    });
    render(<KnowledgePanel projectId="p1" />);
    // 删除也在右栏详情里，先选中那一份。
    await user.click(await screen.findByText('参考小说.txt'));

    await user.click(screen.getByRole('button', { name: '删除' }));
    // 先说后果再给确认按钮。
    expect(screen.getByText(/不可恢复/)).toBeTruthy();
    expect(mocked.remove).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: '确认删除' }));
    await waitFor(() => expect(mocked.remove).toHaveBeenCalledWith('doc-1'));
    // window.confirm 在 Tauri 里会阻塞整个 webview。
    expect(confirmSpy).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  it('三栏形态下按格式筛选，与分类筛选可分别使用', async () => {
    const user = userEvent.setup();
    mocked.overview.mockResolvedValue(overviewStub({
      documents: [
        documentStub({ document_id: 'd1', title: '甲.txt', source_format: 'txt' }),
        documentStub({ document_id: 'd2', title: '乙.md', source_format: 'md' }),
      ],
    }));
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('甲.txt');

    /*
     * 查询限定在左栏里。资料行本身也带一个「MD」角标（`.kb-ico`），
     * 全局按名字找按钮会同时命中那一行。
     */
    const nav = screen.getByLabelText('资料分类');
    await user.click(within(nav).getByRole('button', { name: /^MD/ }));
    expect(screen.getByText('乙.md')).toBeTruthy();
    expect(screen.queryByText('甲.txt')).toBeNull();
  });

  it('检索能力分两项列，不合成一个「知识库可用 / 不可用」', async () => {
    /*
     * embedding 是**可选**槽位（规格 3.1）。未绑定时标签检索照常工作，
     * 只有语义检索没有——把两项合成一个「知识库不可用」会让用户以为
     * 整个知识库废了，于是连导入都不做了。
     */
    mocked.overview.mockResolvedValue(overviewStub({
      semantic_search_enabled: false,
      embedding_wire_model_id: null,
      degraded_reason: '未绑定 embedding 模型。',
    }));
    render(<KnowledgePanel projectId="p1" />);

    const nav = await screen.findByLabelText('资料分类');
    // 标签检索永远可用，这一点要明说。
    expect(nav.textContent).toContain('分类 / 标题浏览');
    expect(nav.textContent).toContain('语义检索不可用');
    // 底部状态条同时说明降级后还剩什么能力。
    expect(screen.getByText('· 仍可浏览资料原文')).toBeTruthy();
  });
});

/**
 * 按后端真实能力偏离设计稿的三处，逐条钉住。
 *
 * 这三处设计稿都画了，但后端没有对应数据。照抄的结果是一屏看起来可信的
 * 假数字——而「不编造」是交接文档 3.3 的硬约束。下一轮改版很容易「照着
 * 设计稿补齐」，所以用测试留住这三个决定与它们的理由。
 */
describe('不编造后端没有的数据', () => {
  it('处理管道是三段而不是设计稿的五段', async () => {
    const user = userEvent.setup();
    mocked.overview.mockResolvedValue(overviewStub({
      documents: [documentStub({ chunk_count: 4, indexed_chunk_count: 4 })],
    }));
    render(<KnowledgePanel projectId="p1" />);
    await user.click(await screen.findByText('参考小说.txt'));

    /*
     * 断言限定在管道那一行（`.pipe` 的子段），不看整栏文字：
     * 「入库」「维度」这些词会出现在旁边解释为什么是三段的说明里，
     * 拿整栏 textContent 判断会把解释本身当成违规。
     */
    const stages = [...screen.getByLabelText('资料详情').querySelectorAll('.pipe-s')]
      .map(node => node.textContent);
    expect(stages).toEqual(['解析', '切分', '向量化与建索引']);
  });

  it('不显示向量维度与向量库名——契约里没有这两个字段', async () => {
    const user = userEvent.setup();
    render(<KnowledgePanel projectId="p1" />);
    await user.click(await screen.findByText('参考小说.txt'));

    /*
     * 设计稿写的「1024」「Chroma 已连接」是稿子里的假数据。
     * 断言看的是键值行的**键**，不是整栏文字——「换 embedding 模型或改维度
     * 之后要重建索引」那句提示是真的、该留着，它含「维度」二字。
     */
    const keys = [...screen.getByLabelText('资料详情').querySelectorAll('.kv > span')]
      .map(node => node.textContent);
    expect(keys).not.toContain('维度');
    expect(keys).not.toContain('向量库');
    expect(screen.queryByText(/Chroma/)).toBeNull();
  });

  it('不显示「来源：Canon」派生条目——没有这种来源标记，也没有自动同步', async () => {
    render(<KnowledgePanel projectId="p1" />);
    /*
     * 设计稿画了「姬夜璃 · 人物资料（检索副本）· 来源：Canon · 自动同步」。
     * 后端的 `category` 只是导入时选的分类，没有「这一份是 Canon 副本」这种
     * 标记，也没有同步机制。照抄会让用户以为设定已经自动进了知识库——
     * 而那正好与最高原则 17 相反。
     */
    await screen.findByText('参考小说.txt');
    expect(screen.queryByText(/来源：Canon/)).toBeNull();
    expect(screen.queryByText(/自动同步/)).toBeNull();
  });
});

describe('索引动作', () => {
  it('重建索引只在还有未索引块时可点', async () => {
    const user = userEvent.setup();
    mocked.overview.mockResolvedValue(overviewStub({
      documents: [documentStub({ chunk_count: 4, indexed_chunk_count: 0 })],
    }));
    mocked.reindex.mockResolvedValue({ indexed: 4, failed: 0, message: '已索引 4 块，现在可以被检索到。' });
    render(<KnowledgePanel projectId="p1" />);
    // 建索引按钮在右栏详情的动作条里，先选中那一份资料。
    await user.click(await screen.findByText('参考小说.txt'));

    await user.click(await screen.findByRole('button', { name: '建立索引' }));
    await waitFor(() => expect(mocked.reindex).toHaveBeenCalledWith('doc-1'));
    expect(await screen.findByText(/已索引 4 块/)).toBeTruthy();
  });
});

/**
 * 命名知识库在面板这一层的接线（迁移 021）。
 *
 * `LibraryNav.test.tsx` 管那个组件自己的交互；这一组管的是它看不到的状态复位：
 * 新建之后导入分类要跟着切，删掉之后筛选与导入分类不能还指着一个没了的库。
 * 这两件事错了都不会报错——表现是「中栏空白」或者「导入打到不存在的分类上」。
 */
describe('库操作在面板里的接线', () => {
  it('新建之后导入分类切到新库，且它立刻可选', async () => {
    const user = userEvent.setup();
    mocked.createLibrary.mockResolvedValue(
      libraryStub({ library_id: 'lib-x', name: '别人的小说', is_builtin: false }),
    );
    // 第二次 overview 才带上新库：真实时序就是这样（先建、再重新拉一次）。
    mocked.overview
      .mockResolvedValueOnce(overviewStub())
      .mockResolvedValue(overviewStub({
        libraries: [
          libraryStub({ library_id: 'novel', name: '小说资料', document_count: 1 }),
          libraryStub({ library_id: 'lib-x', name: '别人的小说', is_builtin: false }),
        ],
      }));
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.click(screen.getByRole('button', { name: '新建' }));
    await user.type(screen.getByLabelText('新知识库的名字'), '别人的小说{Enter}');

    await waitFor(() => expect(mocked.createLibrary).toHaveBeenCalledWith('p1', '别人的小说'));
    /*
     * 下拉的选项来自 libraries 而不是 categories：一个刚建好、还没有资料的库
     * 不在 categories 里，而「往里导东西」正是用户新建之后第一件想做的事。
     */
    await waitFor(() => expect(
      (screen.getByLabelText('导入分类') as HTMLSelectElement).value,
    ).toBe('lib-x'));
  });

  it('关掉检索走 PATCH，只改开关不动名字', async () => {
    const user = userEvent.setup();
    mocked.updateLibrary.mockResolvedValue(
      libraryStub({ library_id: 'novel', name: '小说资料', retrieval_enabled: false, document_count: 1 }),
    );
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.click(screen.getByLabelText('「小说资料」库设置'));
    await user.click(screen.getByRole('checkbox', { name: '「小说资料」参与检索' }));

    // 只发 retrieval_enabled。带上 name 的话一个「翻开关」的动作会顺手覆盖
    // 用户在别处刚改的名字（后端把 None 当作「不改」，正是为了这个）。
    await waitFor(() => expect(mocked.updateLibrary)
      .toHaveBeenCalledWith('p1', 'novel', { retrieval_enabled: false }));
    // 提示里要说清资料没丢，否则用户会以为关开关等于删索引。
    expect(await screen.findByText(/索引都还在/)).toBeTruthy();
  });

  it('删掉当前筛选的库之后回到「全部资料」，导入分类退回外部资料', async () => {
    const user = userEvent.setup();
    // 资料的标题刻意与库名不同：中栏表格里的名字现在也是一个按钮，
    // 与库行同名时 `getByRole` 会撞上两个（而报错看起来像界面多了个按钮）。
    const withCustom = overviewStub({
      documents: [documentStub({ document_id: 'd1', category: 'lib-x', title: '参考章节.txt' })],
      libraries: [
        libraryStub({ library_id: 'external', name: '外部资料' }),
        libraryStub({
          library_id: 'lib-x', name: '别人的小说', is_builtin: false, document_count: 1,
        }),
      ],
    });
    mocked.overview.mockResolvedValue(withCustom);
    mocked.deleteLibrary.mockResolvedValue({
      library_id: 'lib-x',
      moved_documents: 1,
      message: '已删掉「别人的小说」。里面的 1 份资料移到了「外部资料」，没有被删。',
    });
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考章节.txt');

    // 先筛到它、把导入分类也切过去，制造出「两处都指着这个库」的状态。
    await user.click(screen.getByRole('button', { name: /^别人的小说/ }));
    await user.selectOptions(screen.getByLabelText('导入分类'), 'lib-x');

    await user.click(screen.getByLabelText('「别人的小说」库设置'));
    await user.click(screen.getByRole('button', { name: '删除「别人的小说」' }));
    await user.click(screen.getByRole('button', { name: '确认' }));

    await waitFor(() => expect(mocked.deleteLibrary).toHaveBeenCalledWith('p1', 'lib-x'));
    // 不复位的话中栏会一直空着（筛的是一个不存在的库），
    // 而下一次导入会打到一个已经没了的 category 上。
    await waitFor(() => expect(
      (screen.getByLabelText('导入分类') as HTMLSelectElement).value,
    ).toBe('external'));
    expect(screen.getByRole('button', { name: /^全部资料/ })
      .getAttribute('aria-current')).toBe('true');
  });

  it('库操作失败时说出原因，不静默回到原样', async () => {
    const user = userEvent.setup();
    mocked.createLibrary.mockRejectedValue(new Error('已经有一个叫「小说资料」的知识库了。'));
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.click(screen.getByRole('button', { name: '新建' }));
    await user.type(screen.getByLabelText('新知识库的名字'), '小说资料{Enter}');

    // 撞名是最常见的失败。静默失败的话用户会以为建好了，然后在左栏里
    // 找一个不存在的库。
    expect(await screen.findByText(/已经有一个叫/)).toBeTruthy();
  });
});

/**
 * 中栏表格（名称 / 类型 / 状态 / 更新时间）。
 *
 * 换成真 `<table>` 的理由是读屏要靠 `<th scope>` 才念得出「状态：3 块失败」
 * 这种搭配。所以这一组断言的是**表格语义还在**，不只是「看起来像表格」——
 * 用 div 网格做出同样的外观、丢掉列头关联，是这一处最容易发生的退化。
 */
describe('中栏表格', () => {
  it('四个列头都在，且是真正的列头', async () => {
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    const table = screen.getByRole('table', { name: '已导入的资料' });
    const heads = within(table).getAllByRole('columnheader').map(cell => cell.textContent);
    expect(heads).toEqual(['名称', '类型', '状态', '更新时间']);
  });

  it('每行的名字是行头，且它自己是可点的按钮', async () => {
    const user = userEvent.setup();
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    // 可点的是名字按钮而不是整行 `<tr>`：给 tr 挂 onClick 键盘走不到，
    // 补 tabIndex 又会让读屏把整行念成一个控件。
    const row = screen.getByRole('rowheader');
    const button = within(row).getByRole('button', { name: '参考小说.txt' });
    await user.click(button);

    // 选中态用 aria-pressed，不只靠底色。
    expect(button.getAttribute('aria-pressed')).toBe('true');
  });

  it('类型列显示所属库，状态列显示可检索的块数', async () => {
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    const rows = screen.getAllByRole('row');
    // 第一行是表头。
    const body = rows[1];
    expect(body?.textContent).toContain('小说资料');
    expect(body?.textContent).toContain('全部 8 块可检索');
  });
});

/**
 * 四种数据源在面板这一层的接线。
 *
 * `SourceMenu.test.tsx` 管那个组件自己的交互；这一组管的是它交回来的东西
 * 变成了什么请求，以及批量导入时**一份失败不拖垮其余几十份**。
 */
describe('数据源接线', () => {
  function file(name: string, body = '正文内容'): File {
    return new File([body], name, { type: 'text/plain' });
  }

  it('单份文件走原来那条路，解析说明照样展示', async () => {
    const user = userEvent.setup();
    mocked.import.mockResolvedValue({
      document: documentStub(),
      chunk_count: 8,
      notes: ['按 gb18030 解码（文件不是 UTF-8）。'],
      message: '已导入并切成 8 块，全部建好索引。',
    });
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.upload(screen.getByLabelText('选择要导入的文件'), file('设定.txt'));

    await waitFor(() => expect(mocked.import).toHaveBeenCalledTimes(1));
    // 猜错编码的结果是一堆乱码被安静地建进索引，所以这句必须显示出来。
    expect(await screen.findByText(/gb18030/)).toBeTruthy();
  });

  it('多份文件逐个发，一份失败不影响其余', async () => {
    const user = userEvent.setup();
    mocked.import
      .mockResolvedValueOnce({
        document: documentStub({ document_id: 'a' }),
        chunk_count: 3, notes: [], message: '已导入。',
      })
      .mockRejectedValueOnce(new Error('这份资料已经导入过了。'))
      .mockResolvedValueOnce({
        document: documentStub({ document_id: 'c' }),
        chunk_count: 5, notes: [], message: '已导入。',
      });
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.upload(screen.getByLabelText('选择要导入的文件'), [
      file('01.txt'), file('02.txt', '重复的'), file('03.txt', '第三份'),
    ]);

    await waitFor(() => expect(mocked.import).toHaveBeenCalledTimes(3));
    /*
     * 撞上第一个重复就停的话，后面那些新文件永远进不来——而「选一个目录再导
     * 一次、补进新增的几份」是完全正常的用法。
     */
    expect(await screen.findByText(/2 份导入成功、1 份没有导入/)).toBeTruthy();
    // 逐份原因要带文件名：一批几十份时不说是哪一份，用户没法核对。
    expect(await screen.findByText(/02\.txt：这份资料已经导入过了。/)).toBeTruthy();
  });

  it('笔记存成 .md，标题留空时用时间兜底', async () => {
    const user = userEvent.setup();
    mocked.import.mockResolvedValue({
      document: documentStub(), chunk_count: 1, notes: [], message: '已导入。',
    });
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.click(screen.getByRole('button', { name: '粘贴笔记' }));
    await user.type(screen.getByLabelText('笔记正文'), '师父有三个版本。');
    await user.click(screen.getByRole('button', { name: '存为资料' }));

    await waitFor(() => expect(mocked.import).toHaveBeenCalledTimes(1));
    const sent = mocked.import.mock.calls[0]?.[1] as File;
    // 后缀必须是后端支持的两种之一（它按扩展名判格式）。
    expect(sent.name.endsWith('.md')).toBe(true);
    // 文件名里出现一串随机 id 的话，用户在列表里认不出这是哪一条笔记。
    expect(sent.name).toContain('笔记');
    expect(await sent.text()).toBe('师父有三个版本。');
  });

  it('笔记标题里的非法文件名字符被替换掉', async () => {
    const user = userEvent.setup();
    mocked.import.mockResolvedValue({
      document: documentStub(), chunk_count: 1, notes: [], message: '已导入。',
    });
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.click(screen.getByRole('button', { name: '粘贴笔记' }));
    await user.type(screen.getByLabelText('笔记标题'), 'A/B:第?章');
    await user.type(screen.getByLabelText('笔记正文'), '内容');
    await user.click(screen.getByRole('button', { name: '存为资料' }));

    await waitFor(() => expect(mocked.import).toHaveBeenCalledTimes(1));
    const sent = mocked.import.mock.calls[0]?.[1] as File;
    // 后端也会清洗一遍（`_store_file`），但让它带着一串非法字符走一趟
    // 意味着列表里的标题与落盘的文件名不一致，排查时对不上。
    expect(sent.name).toBe('A_B_第_章.md');
  });

  it('链接走 from-url 端点，跳转说明要展示出来', async () => {
    const user = userEvent.setup();
    mocked.fromUrl.mockResolvedValue({
      document: documentStub({ title: '第三章 · 群星' }),
      chunk_count: 4,
      notes: ['跟随跳转到 https://example.com/final。', '已去掉 HTML 标签、脚本与样式，只留正文。'],
      message: '已导入并切成 4 块，全部建好索引。',
    });
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.click(screen.getByRole('button', { name: '添加链接' }));
    await user.type(screen.getByLabelText('要导入的网址'), 'https://example.com/a{Enter}');

    await waitFor(() => expect(mocked.fromUrl)
      .toHaveBeenCalledWith('p1', 'https://example.com/a', 'external'));
    // 「跟随跳转到 X」意味着导进来的不是用户以为的那一页。这条必须看得见。
    expect(await screen.findByText(/跟随跳转到/)).toBeTruthy();
  });

  it('链接失败时说出后端给的原因，并保留在界面上', async () => {
    const user = userEvent.setup();
    mocked.fromUrl.mockRejectedValue(new Error(
      '「10.0.0.5」指向内网地址，不能作为导入来源。',
    ));
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.click(screen.getByRole('button', { name: '添加链接' }));
    await user.type(screen.getByLabelText('要导入的网址'), 'http://10.0.0.5/x{Enter}');

    // 后端的地址校验消息是可以照着改的（说了是哪一类地址）。吞掉它换成
    // 一句「导入失败」，用户就只能猜。
    expect(await screen.findByText(/指向内网地址/)).toBeTruthy();
    expect((screen.getByLabelText('要导入的网址') as HTMLInputElement).value).toBe('http://10.0.0.5/x');
  });

  it('导入按当前选的分类归库', async () => {
    const user = userEvent.setup();
    mocked.import.mockResolvedValue({
      document: documentStub(), chunk_count: 2, notes: [], message: '已导入。',
    });
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.selectOptions(screen.getByLabelText('导入分类'), 'character');
    await user.upload(screen.getByLabelText('选择要导入的文件'), file('小传.txt'));

    // 分类下拉对四种来源都生效，所以它留在工具行上而不是进每个面板里各写一份。
    await waitFor(() => expect(mocked.import)
      .toHaveBeenCalledWith('p1', expect.any(File), 'character'));
  });
});
