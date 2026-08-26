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

import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { KnowledgePanel } from '@/features/knowledge/KnowledgePanel';
import {
  deleteKnowledgeDocument,
  fetchKnowledgeChunks,
  fetchKnowledgeOverview,
  importKnowledgeDocument,
  reindexKnowledgeDocument,
} from '@/services/knowledgeClient';
import type { KnowledgeDocument, KnowledgeOverview } from '@/types/knowledge';

vi.mock('@/services/knowledgeClient', () => ({
  fetchKnowledgeOverview: vi.fn(),
  importKnowledgeDocument: vi.fn(),
  fetchKnowledgeChunks: vi.fn(async () => []),
  reindexKnowledgeDocument: vi.fn(),
  deleteKnowledgeDocument: vi.fn(),
}));

const mocked = {
  overview: vi.mocked(fetchKnowledgeOverview),
  import: vi.mocked(importKnowledgeDocument),
  chunks: vi.mocked(fetchKnowledgeChunks),
  reindex: vi.mocked(reindexKnowledgeDocument),
  remove: vi.mocked(deleteKnowledgeDocument),
};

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

function overviewStub(overrides: Partial<KnowledgeOverview> = {}): KnowledgeOverview {
  return {
    project_id: 'p1',
    documents: [documentStub()],
    categories: [
      { category: 'novel', label: '小说资料', document_count: 1 },
      { category: 'character', label: '人物资料', document_count: 0 },
      { category: 'external', label: '外部资料', document_count: 0 },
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
});

describe('知识库不是设定（最高原则 17）', () => {
  it('边界说明常驻在屏幕上，不只写在文档里', async () => {
    const { container } = render(<KnowledgePanel projectId="p1" />);
    await waitFor(() => expect(screen.getByText(/参考小说、别人的设定集/)).toBeTruthy());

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
    expect(screen.getByText(/docx 与 pdf 需要新增解析依赖/)).toBeTruthy();
  });
});

/**
 * 左栏分类导航（设计稿 `.ov-nav`）。
 *
 * 迁移前这一栏是一列**不可点**的静态计数：用户看得到「人物资料 1」却点不动。
 * 那比不显示更糟——它长得就像个筛选器，点了没反应会被当成坏了。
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

    await user.click(screen.getByRole('button', { name: /人物资料/ }));

    expect(screen.getByText('人物小传.md')).toBeTruthy();
    expect(screen.queryByText('参考小说.txt')).toBeNull();
    // 选中态不能只靠颜色（读屏软件读不出颜色）。
    expect(screen.getByRole('button', { name: /人物资料/ })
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
    }));
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.click(screen.getByRole('button', { name: /人物资料/ }));

    // 空白会被当成「还在加载」，必须说清是筛出来的空。
    expect(screen.getByText(/这一类下还没有资料/)).toBeTruthy();
  });

  it('点「全部资料」回到不筛选', async () => {
    const user = userEvent.setup();
    twoCategories();
    render(<KnowledgePanel projectId="p1" />);
    await screen.findByText('参考小说.txt');

    await user.click(screen.getByRole('button', { name: /人物资料/ }));
    await user.click(screen.getByRole('button', { name: /全部资料/ }));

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
    expect(nav.textContent).toContain('标签 / 条件检索');
    expect(nav.textContent).toContain('语义检索不可用');
    // 底部状态条同时说明降级后还剩什么能力。
    expect(screen.getByText('· 当前仅标签检索')).toBeTruthy();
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
