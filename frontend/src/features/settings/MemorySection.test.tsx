/**
 * 记忆系统测试。
 *
 * ## 核心断言：区分「已绑定」与「在工作」
 *
 * 改版前 embedding 槽位是空转的——绑定成功、界面显示已绑定，但后端一个向量
 * 都不产生。所以这里钉住的是：`slot_bound=true` 而 `semantic_search_enabled=false`
 * 时，界面必须显示「未启用」并说明卡在哪一步，不能显示成已启用。
 *
 * 另外两条：
 * - 下拉框里不能出现聊天模型（后端已过滤，这里锁住 UI 不自己加回来）；
 * - 实测维度与配置不一致时用告警样式，因为那需要用户动手改配置。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { MemorySection } from '@/features/settings/MemorySection';
import {
  bindEmbeddingModel, fetchMemoryStatus, testEmbeddingModel,
} from '@/services/memoryClient';
import type {
  EmbeddingModelView, EmbeddingTestResult, MemorySystemStatus,
} from '@/types/memory';

vi.mock('@/services/memoryClient', () => ({
  fetchMemoryStatus: vi.fn(),
  bindEmbeddingModel: vi.fn(),
  testEmbeddingModel: vi.fn(),
}));

const mocked = {
  fetchMemoryStatus: vi.mocked(fetchMemoryStatus),
  bindEmbeddingModel: vi.mocked(bindEmbeddingModel),
  testEmbeddingModel: vi.mocked(testEmbeddingModel),
};

function modelStub(overrides: Partial<EmbeddingModelView> = {}): EmbeddingModelView {
  return {
    model_config_id: 'm-embed',
    wire_model_id: 'qwen3-embedding',
    display_name: 'Qwen3 Embedding',
    provider_id: 'p1',
    provider_display_name: '本地网关',
    provider_type: 'openai_compatible',
    embedding_dimensions: 1024,
    max_input_tokens: 8192,
    price_input_per_1m: 0.15,
    supports_embedding: true,
    ...overrides,
  };
}

function statusStub(overrides: Partial<MemorySystemStatus> = {}): MemorySystemStatus {
  return {
    slot_bound: true,
    embedding_model: modelStub(),
    vector_index: {
      is_source_of_truth: false,
      available: true,
      backend: 'chroma',
      directory: 'D:/Novel-OS-Desktop-Data/indexes/chroma',
      entry_count: 12_842,
      indexed_dimensions: 1024,
      pending_outbox_count: 0,
      failed_outbox_count: 0,
      message: '索引已就绪，12842 条条目。',
    },
    semantic_search_enabled: true,
    degraded_reason: null,
    dimension_note: null,
    rebuild_required: false,
    knowledge: [
      { key: 'character', label: '人物', count: 42 },
      { key: 'chapter_summary', label: '章节摘要', count: 35 },
    ],
    available_models: [modelStub()],
    message: '语义检索已启用，使用 qwen3-embedding。',
    ...overrides,
  };
}

function renderSection(status: MemorySystemStatus) {
  mocked.fetchMemoryStatus.mockResolvedValue(status);
  return render(<MemorySection />);
}

beforeEach(() => {
  mocked.fetchMemoryStatus.mockReset();
  mocked.bindEmbeddingModel.mockReset();
  mocked.testEmbeddingModel.mockReset();
});

describe('MemorySection', () => {
  it('启用时显示已启用与所用模型', async () => {
    renderSection(statusStub());

    expect(await screen.findByText('语义检索已启用')).toBeTruthy();
    expect(screen.getByText('qwen3-embedding')).toBeTruthy();
    expect(screen.getByText('1024 维')).toBeTruthy();
  });

  it('已绑定但索引未建立时显示未启用，并说明卡在哪一步', async () => {
    // 这是最关键的一条：绑定成功 ≠ 语义检索在工作。
    renderSection(statusStub({
      semantic_search_enabled: false,
      degraded_reason: '向量索引还没有建立，语义检索暂不可用。提交章节后会自动写入索引。',
      vector_index: {
        is_source_of_truth: false,
        available: false,
        backend: 'chroma',
        directory: 'D:/Novel-OS-Desktop-Data/indexes/chroma',
        entry_count: null,
        indexed_dimensions: null,
        pending_outbox_count: 3,
        failed_outbox_count: 0,
        message: '向量索引还没有建立。',
      },
    }));

    expect(await screen.findByText('语义检索未启用')).toBeTruthy();
    // 结论行里必须带上原因，而不是只说「未启用」。
    // （同一句话在下面的向量库分区也会出现，所以限定在结论行里找。）
    expect(document.querySelector('.memory-verdict')?.textContent)
      .toContain('向量索引还没有建立');
    // 已绑定的模型仍要显示出来，否则用户不知道绑的是哪个。
    expect(screen.getByText('qwen3-embedding')).toBeTruthy();
  });

  it('未绑定时说明标签检索仍然工作，不把它说成故障', async () => {
    renderSection(statusStub({
      slot_bound: false,
      embedding_model: null,
      semantic_search_enabled: false,
      degraded_reason: '向量检索能力未绑定 embedding 模型，语义检索不可用。'
        + '标签命中与全文检索仍然工作，所以这不阻塞写作。',
    }));

    expect(await screen.findByText('语义检索未启用')).toBeTruthy();
    expect(screen.getByText(/不阻塞写作/)).toBeTruthy();
  });

  it('没有可用 embedding 模型时指出下一步去哪加', async () => {
    renderSection(statusStub({
      slot_bound: false,
      embedding_model: null,
      semantic_search_enabled: false,
      degraded_reason: '向量检索能力未绑定 embedding 模型。',
      available_models: [],
    }));

    await screen.findByText('语义检索未启用');
    expect(screen.getByText(/勾上「支持 embedding」/)).toBeTruthy();
    // 没有可选模型时不该出现下拉框。
    expect(screen.queryByLabelText(/选择 embedding 模型/)).toBeNull();
  });

  it('下拉框只列 embedding 模型，且带维度便于分辨', async () => {
    renderSection(statusStub({
      available_models: [
        modelStub(),
        modelStub({
          model_config_id: 'm-embed-2',
          wire_model_id: 'bge-large-zh',
          embedding_dimensions: 1024,
        }),
      ],
    }));

    await screen.findByText('语义检索已启用');
    const options = Array.from(document.querySelectorAll('option'));
    const labels = options.map(item => item.textContent ?? '');
    // 第一项是「不使用」，其余是 embedding 模型。
    expect(labels[0]).toContain('不使用语义检索');
    expect(labels.some(text => text.includes('qwen3-embedding') && text.includes('1024 维')))
      .toBe(true);
    expect(labels.some(text => text.includes('bge-large-zh'))).toBe(true);
  });

  it('选模型会调用绑定接口并重新读状态', async () => {
    renderSection(statusStub({
      slot_bound: false,
      embedding_model: null,
      semantic_search_enabled: false,
      degraded_reason: '未绑定。',
    }));
    mocked.bindEmbeddingModel.mockResolvedValue(statusStub());

    const select = await screen.findByLabelText(/选择 embedding 模型/) as HTMLSelectElement;
    fireEvent.change(select, { target: { value: 'm-embed' } });

    await waitFor(() => expect(mocked.bindEmbeddingModel).toHaveBeenCalledWith('m-embed'));
    // 绑完要提示去实测维度：填错维度是这一页最常见的配置错误。
    await waitFor(() => expect(screen.getByText(/建议点「测试」/)).toBeTruthy());
  });

  it('选「不使用」会解绑并说明标签检索仍然工作', async () => {
    renderSection(statusStub());
    mocked.bindEmbeddingModel.mockResolvedValue(statusStub({
      slot_bound: false, embedding_model: null, semantic_search_enabled: false,
      degraded_reason: '未绑定。',
    }));

    const select = await screen.findByLabelText(/选择 embedding 模型/) as HTMLSelectElement;
    fireEvent.change(select, { target: { value: '' } });

    await waitFor(() => expect(mocked.bindEmbeddingModel).toHaveBeenCalledWith(null));
    await waitFor(() => expect(screen.getByText(/标签检索仍然工作/)).toBeTruthy());
  });

  it('实测维度与配置一致时显示成功', async () => {
    renderSection(statusStub());
    const result: EmbeddingTestResult = {
      success: true,
      model_config_id: 'm-embed',
      wire_model_id: 'qwen3-embedding',
      actual_dimensions: 1024,
      configured_dimensions: 1024,
      dimensions_match: true,
      latency_ms: 142,
      request_url: null,
      error_type: null,
      message: '调用成功，1024 维，与配置一致。',
      tested_at: '2026-08-20T13:45:00+00:00',
    };
    mocked.testEmbeddingModel.mockResolvedValue(result);

    fireEvent.click(await screen.findByRole('button', { name: '测试' }));
    await waitFor(() => expect(screen.getByText(/与配置一致/)).toBeTruthy());
    expect(screen.getByText(/142 ms/)).toBeTruthy();
  });

  it('实测维度与配置不一致时用告警样式并要求改配置', async () => {
    renderSection(statusStub({ embedding_model: modelStub({ embedding_dimensions: 768 }) }));
    mocked.testEmbeddingModel.mockResolvedValue({
      success: true,
      model_config_id: 'm-embed',
      wire_model_id: 'qwen3-embedding',
      actual_dimensions: 1024,
      configured_dimensions: 768,
      dimensions_match: false,
      latency_ms: 130,
      request_url: null,
      error_type: null,
      message: '调用成功，实测 1024 维，但模型配置里填的是 768 维。请把配置改成实测值。',
      tested_at: '2026-08-20T13:45:00+00:00',
    });

    fireEvent.click(await screen.findByRole('button', { name: '测试' }));
    // 用 error-note 而不是 success-note：这需要用户动手。
    await waitFor(() => expect(
      document.querySelector('.error-note')?.textContent,
    ).toContain('请把配置改成实测值'));
  });

  it('测试失败时显示实际请求地址', async () => {
    renderSection(statusStub());
    mocked.testEmbeddingModel.mockResolvedValue({
      success: false,
      model_config_id: 'm-embed',
      wire_model_id: 'qwen3-embedding',
      actual_dimensions: null,
      configured_dimensions: 1024,
      dimensions_match: null,
      latency_ms: 88,
      request_url: 'https://gateway.example.com/v1/embeddings',
      error_type: 'not_found',
      message: '上游返回 404。',
      tested_at: '2026-08-20T13:45:00+00:00',
    });

    fireEvent.click(await screen.findByRole('button', { name: '测试' }));
    // 404 最常见的误诊是「模型不存在」，实际是 URL 拼错，所以必须给出 URL。
    await waitFor(() => expect(
      screen.getByText('https://gateway.example.com/v1/embeddings'),
    ).toBeTruthy());
  });

  it('索引条目数为 null 时显示读不到，不显示 0', async () => {
    renderSection(statusStub({
      vector_index: {
        is_source_of_truth: false,
        available: true,
        backend: 'chroma',
        directory: 'D:/x/chroma',
        entry_count: null,
        indexed_dimensions: 1024,
        pending_outbox_count: 0,
        failed_outbox_count: 0,
        message: '索引目录存在，但条目数读不出来。',
      },
    }));

    await screen.findByText('语义检索已启用');
    expect(screen.getByText('读不到')).toBeTruthy();
  });

  it('常驻说明向量库可重建，不是事实源', async () => {
    renderSection(statusStub());
    await screen.findByText('语义检索已启用');
    // 这句必须常驻：用户会以为删了向量库就丢数据。
    expect(screen.getByText(/删掉它不会丢任何设定或正文/)).toBeTruthy();
  });

  it('这一块只统计已确认设定，且标题不叫「知识库」', async () => {
    renderSection(statusStub());
    await screen.findByText('语义检索已启用');
    expect(screen.getByText(/只统计已确认的设定/)).toBeTruthy();
    expect(screen.getByText('人物')).toBeTruthy();
    expect(screen.getByText('42')).toBeTruthy();

    /*
     * 标题不能叫「知识库」。
     *
     * 这一块数的是 Canon `bible_assets`，也就是**设定**。顶栏的「知识库」是
     * 另一件事：用户导进来的外部资料，独立的表、独立的确认闸门（迁移 016）。
     * 同一个词指两件事，用户会以为导进去的参考小说已经成了自己的设定——
     * 那正是这条信息架构决定要消除的混淆。
     */
    expect(screen.getByText('可检索的设定')).toBeTruthy();
    const titles = screen
      .getAllByText((_, node) => node?.className === 'memory-block-title')
      .map(node => node.textContent);
    expect(titles).not.toContain('知识库');
  });

  it('维度未填时给出补救说明', async () => {
    renderSection(statusStub({
      embedding_model: modelStub({ embedding_dimensions: null }),
      dimension_note: '这个模型配置没填向量维度，因此无法校验索引一致性。',
    }));

    await screen.findByText('语义检索已启用');
    expect(screen.getByText(/无法校验索引一致性/)).toBeTruthy();
  });

  it('读取失败时给出错误与重试', async () => {
    mocked.fetchMemoryStatus.mockRejectedValue(new Error('后端未启动'));
    render(<MemorySection />);

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('后端未启动');
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
  });
});
