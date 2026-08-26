/**
 * 模型设置面板测试。
 *
 * 覆盖三类：
 *   1. 密钥纪律（明文不入 DOM、不入 localStorage、提交后清空）；
 *   2. 本轮重做的模型发现流程（拉列表、选 wire ID、拉失败仍有手动通道）；
 *   3. 五种空态与禁用态，以及 readiness 五态在检查卡上的呈现。
 *
 * 其中第 2、3 类是本轮 503 故障的直接防线：故障根因是 UI 只给了自由文本框，
 * 用户手输了显示名当 wire ID。这里锁住「列表来自上游真实 ID」和
 * 「手填会被标记出来」两件事。
 */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ModelSettingsPanel } from '@/features/settings/ModelSettingsPanel';
import type {
  AgentModelStatus, CapabilitySlot, DiscoveredModel, ModelConfig,
  ProviderView, ReadinessReport,
} from '@/types/models';
import * as modelsClient from '@/services/modelsClient';

vi.mock('@/services/modelsClient', () => ({
  listProviders: vi.fn(), listModels: vi.fn(), listCapabilityBindings: vi.fn(), listAgents: vi.fn(),
  createProvider: vi.fn(), updateProvider: vi.fn(), deleteProvider: vi.fn(), testProvider: vi.fn(),
  createModel: vi.fn(), updateModel: vi.fn(), deleteModel: vi.fn(),
  discoverModels: vi.fn(), listDiscoveredModels: vi.fn(),
  bindCapabilitySlot: vi.fn(), bindAgent: vi.fn(), getReadiness: vi.fn(),
}));

/*
  记忆系统分区自己拉数据。不 mock 它会让本文件的每个用例都多出一条
  「读取记忆系统状态失败」的 alert——那会把本文件真正要断言的那条
  错误提示挤掉（getByRole('alert') 直接报 Found multiple elements）。

  这里给一个「未绑定」的成功响应而不是空对象：未绑定是可选槽位的正常
  状态，用它当默认值，本文件的用例就不必关心记忆系统。
*/
vi.mock('@/services/memoryClient', () => ({
  fetchMemoryStatus: vi.fn(async () => ({
    slot_bound: false,
    embedding_model: null,
    vector_index: {
      is_source_of_truth: false, available: false, backend: 'chroma',
      directory: null, entry_count: null, indexed_dimensions: null,
      pending_outbox_count: 0, failed_outbox_count: 0,
      message: '向量索引还没有建立。',
    },
    semantic_search_enabled: false,
    degraded_reason: '向量检索能力未绑定 embedding 模型，语义检索不可用。标签命中仍然工作。',
    dimension_note: null,
    rebuild_required: false,
    knowledge: [],
    available_models: [],
    message: '还没有可用的 embedding 模型。',
  })),
  bindEmbeddingModel: vi.fn(),
  testEmbeddingModel: vi.fn(),
}));

const client = vi.mocked(modelsClient);
const refreshStudioProvider = vi.fn(async () => {});
const refreshReadiness = vi.fn(async () => {});
const secret = 'plain-secret-for-test';

const readiness: ReadinessReport = {
  ready: false,
  unbound_required_slots: ['setting_structuring'],
  unbound_optional_slots: ['ai_style_detection', 'embedding'],
  blocked_features: ['设定整理'],
  degraded_features: ['AI 味检测仅规则层'],
  provider_issues: [],
};

function providerStub(overrides: Partial<ProviderView> = {}): ProviderView {
  return {
    provider_id: 'p1', display_name: '测试 Provider', provider_type: 'openai_compatible',
    base_url: 'https://example.test', has_api_key: true, api_key_last4: '7890',
    enabled: true, model_count: 1, last_test_success: null, last_tested_at: null,
    ...overrides,
  };
}

function modelStub(overrides: Partial<ModelConfig> = {}): ModelConfig {
  return {
    model_config_id: 'm1', provider_id: 'p1',
    model_name: 'real-wire-id', wire_model_id: 'real-wire-id',
    discovered_from: 'provider_listing', display_name: '正文模型',
    context_window: 200000, max_output_tokens: 8192,
    supports_structured: true, supports_streaming: true,
    supports_embedding: false, embedding_dimensions: null,
    price_input_per_1m: null, price_output_per_1m: null,
    enabled: true, created_at: null, updated_at: null,
    ...overrides,
  };
}

function discoveredStub(wireModelId: string, index: number): DiscoveredModel {
  return {
    wire_model_id: wireModelId, owned_by: 'upstream',
    raw_index: index, already_configured: false,
  };
}

function agentStub(overrides: Partial<AgentModelStatus> = {}): AgentModelStatus {
  return {
    agent_id: 'prose_writer', agent_name: '正文写手', agent_group: 'writing',
    capability_slot: 'creative_longform',
    requires_structured_output: false, requires_streaming: true,
    resolution: null, error: null,
    ...overrides,
  };
}

/** 默认让四个读接口都返回空，个别用例再覆盖。 */
/**
 * 取含指定文字的那一条 alert。
 *
 * 这一屏上同时可能有多条 alert：主区顶部常驻的「就绪自检」，加上当前操作
 * 的失败说明。`findByRole('alert')` 只取第一个，于是断言会拿到自检条——
 * 那不是被测对象。指名内容比按顺序取更能表达意图，也不会因为将来多加
 * 一条提示就整片变红。
 */
async function findAlertContaining(text: string): Promise<HTMLElement> {
  return waitFor(() => {
    const found = screen.getAllByRole('alert').find(
      node => (node.textContent ?? '').includes(text),
    );
    if (found === undefined) {
      throw new Error(`没有找到含「${text}」的 alert。`);
    }
    return found;
  });
}

function baseline(options: {
  providers?: ProviderView[];
  models?: ModelConfig[];
  agents?: AgentModelStatus[];
  discoveredCache?: DiscoveredModel[];
} = {}) {
  client.listProviders.mockResolvedValue(options.providers ?? []);
  client.listModels.mockResolvedValue(options.models ?? []);
  client.listCapabilityBindings.mockResolvedValue([]);
  client.listAgents.mockResolvedValue(options.agents ?? []);
  client.listDiscoveredModels.mockResolvedValue(options.discoveredCache ?? []);
}

function renderPanel(consented = false, overrides: {
  readinessLoading?: boolean;
  readinessError?: string | null;
  readiness?: ReadinessReport | null;
} = {}) {
  return render(<ModelSettingsPanel
    open
    onClose={vi.fn()}
    readiness={overrides.readiness === undefined ? readiness : overrides.readiness}
    readinessLoading={overrides.readinessLoading ?? false}
    readinessError={overrides.readinessError ?? null}
    onRefreshReadiness={refreshReadiness}
    onRefreshStudioProvider={refreshStudioProvider}
    consented={consented}
    onGrantConsent={vi.fn()}
    onRevokeConsent={vi.fn()}
  />);
}

/**
 * 等 Provider 真的落地。
 *
 * 面板首帧就把输入框渲染出来了，只是在没有 Provider 时是 disabled 状态。
 * 直接 findBy* 会在首帧就返回，此时 fireEvent.change 打在 disabled 元素上
 * 不触发 onChange，测试会以「没调接口」的形式失败，很容易误判成产品缺陷。
 * 所以凡是需要已加载 Provider 的用例，先等这一句。
 */
async function ready(name = '测试 Provider') {
  await screen.findByText(name);
}

/** 「该 Provider 下的模型」区域，用来避开 Provider 卡上的同名按钮。 */
function modelsSection(): HTMLElement {
  return screen.getByRole('region', { name: '该 Provider 下的模型' });
}

/**
 * 切到模型中心的某一页。
 *
 * 面板改成七项菜单后，一屏只显示一页（图 2）。改版前所有分段同屏平铺，
 * 于是任何用例都能直接 findBy* 到任何控件；现在必须先导航。
 *
 * 默认页是「模型管理」，所以只有需要别的页的用例才要调这个。
 * 被测行为一条没变，变的只是「先点哪个菜单项」。
 */
async function goToPage(label: string): Promise<void> {
  const item = await screen.findByRole('button', { name: new RegExp(`^${label}`) });
  await act(async () => { item.click(); });
}

/**
 * 等「开始连接测试」真的可点。
 *
 * 按钮在模型列表落地时就渲染出来了，但 `testTargetId` 由后续一个 effect 才填上，
 * 之前这一小段窗口里按钮是 disabled 的。直接 click 会静默无效，
 * 测试表现为「找不到结果卡」，很容易误判成产品缺陷。
 * 全量跑比单文件跑慢，正是这个窗口被放大后暴露出来的。
 */
async function testButtonReady(): Promise<HTMLButtonElement> {
  const button = await screen.findByRole('button', { name: '开始连接测试' }) as HTMLButtonElement;
  await waitFor(() => expect(button.disabled).toBe(false));
  return button;
}

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
});

describe('密钥纪律', () => {
  it('只显示 Key 尾四位，绝不把明文渲染进 DOM', async () => {
    baseline({ providers: [providerStub({ last_test_success: true })] });
    renderPanel();
    await goToPage('API 管理');
    expect(await screen.findByText(/尾四位 7890/)).toBeTruthy();
    expect(screen.queryByText(secret)).toBeNull();
    // 打开面板不应自动发起连接测试：那会在用户没同意前就往上游发请求。
    expect(client.testProvider).not.toHaveBeenCalled();
  });

  it('提交后清除临时明文 Key，且不会写入 localStorage', async () => {
    baseline();
    client.createProvider.mockResolvedValue(providerStub({ display_name: '新 Provider' }));
    renderPanel();
    await goToPage('API 管理');
    const keyInput = await screen.findByLabelText('API Key（仅本次提交）');
    fireEvent.change(screen.getByLabelText('Provider 名称'), { target: { value: '新 Provider' } });
    fireEvent.change(screen.getByLabelText('Base URL'), { target: { value: 'https://example.test' } });
    fireEvent.change(keyInput, { target: { value: secret } });
    fireEvent.submit(keyInput.closest('form')!);
    await waitFor(() => expect(client.createProvider).toHaveBeenCalled());
    await waitFor(() => expect((keyInput as HTMLInputElement).value).toBe(''));
    const stored = [...Array(window.localStorage.length).keys()]
      .map(index => window.localStorage.getItem(window.localStorage.key(index)!))
      .join('');
    expect(stored).not.toContain(secret);
  });

  it('Key 输入框是掩码类型，不回显已保存的 Key', async () => {
    baseline({ providers: [providerStub()] });
    renderPanel();
    await goToPage('API 管理');
    const keyInput = await screen.findByLabelText('API Key（仅本次提交）') as HTMLInputElement;
    expect(keyInput.type).toBe('password');
    expect(keyInput.value).toBe('');
  });
});

describe('Base URL 三种写法的实时说明', () => {
  /**
   * 存在原因：安装态实测中用户连改两次 Base URL 仍然不对，并直接问
   * 「为什么编辑界面就是不显示 /v1」。根因是输入框静默改写他的输入——
   * 后端按规格规范化后回显，用户看到自己填的 /v1 不见了就再补一次。
   * 这里锁住「填什么 → 最终请求什么」在保存前就可见。
   */
  async function typeBaseUrl(value: string): Promise<HTMLElement> {
    baseline();
    renderPanel();
    await goToPage('API 管理');
    const input = await screen.findByLabelText('Base URL');
    fireEvent.change(input, { target: { value } });
    // 实时说明是一个 aria-live 区域，读屏会播报它；测试也用它定位，
    // 避免和分段说明里同样的词撞车。
    return within(screen.getByRole('region', { name: 'Provider 与凭据' }))
      .getByRole('status');
  }

  it('空值时说明只填协议加主机', async () => {
    const hint = await typeBaseUrl('');
    expect(hint.textContent).toContain('只填协议加主机即可');
  });

  it('标准布局说明会补 /v1，并说清尾部路径不用自己填', async () => {
    const hint = await typeBaseUrl('https://relay.example.com');
    expect(hint.textContent).toContain('实际请求 https://relay.example.com/v1/chat/completions');
  });

  it('用户自己填了 /v1 时，明确告知会保存成剥掉的样子', async () => {
    const hint = await typeBaseUrl('https://relay.example.com/v1');
    expect(hint.textContent).toContain('https://relay.example.com');
    expect(hint.textContent).toContain('不需要自己填');
    // 关键：最终请求仍然只有一个 /v1，不会拼成 /v1/v1。
    expect(hint.textContent).toContain('/v1/chat/completions');
    expect(hint.textContent).not.toContain('/v1/v1');
  });

  it('尾斜杠写法说明不插版本号', async () => {
    const hint = await typeBaseUrl('https://relay.example.com/api/openai/');
    expect(hint.textContent).toContain('不插版本号');
    // 断言的是请求 URL 本身不含版本段。说明文案里「API 根不在 /v1 下」
    // 这句合理地含 /v1，不能拿整句去断言。
    expect(hint.textContent).toContain('将请求 https://relay.example.com/api/openai/chat/completions');
    const requested = /将请求 (\S+?)。/.exec(hint.textContent ?? '')?.[1] ?? '';
    expect(requested).not.toContain('/v1');
  });

  it('井号写法说明原样使用，并提醒此时拉不到模型列表', async () => {
    const hint = await typeBaseUrl('https://relay.example.com/weird/hook#');
    expect(hint.textContent).toContain('原样使用');
    expect(hint.textContent).toContain('https://relay.example.com/weird/hook');
    expect(hint.textContent).toContain('手动填写模型 ID');
  });

  it('缺协议头时立刻指出，不等到保存失败', async () => {
    const hint = await typeBaseUrl('relay.example.com');
    expect(hint.textContent).toContain('需要以 http:// 或 https:// 开头');
  });

  it('分段说明里列出三种写法', async () => {
    baseline();
    renderPanel();
    await goToPage('API 管理');
    const section = await screen.findByRole('region', { name: 'Provider 与凭据' });
    expect(section.textContent).toContain('三种写法');
    expect(section.textContent).toContain('不补版本号');
    expect(section.textContent).toContain('原样使用');
  });
});

describe('未实现的 Provider 类型', () => {
  it('给出明确提示且不允许提交', async () => {
    baseline();
    renderPanel();
    await goToPage('API 管理');
    fireEvent.change(await screen.findByLabelText('类型'), { target: { value: 'local' } });
    expect(screen.getByText('该类型尚未实现适配器，不能保存。')).toBeTruthy();
    expect((screen.getByRole('button', { name: '添加 Provider' }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe('模型发现流程', () => {
  it('还没拉过时说明还没拉过，而不是显示成没有模型', async () => {
    baseline({ providers: [providerStub()] });
    renderPanel();
    expect(await screen.findByText(/还没有获取过模型列表/)).toBeTruthy();
    expect(client.discoverModels).not.toHaveBeenCalled();
  });

  it('点获取模型列表后列出上游真实 wire ID，可搜索、可选中', async () => {
    baseline({ providers: [providerStub()] });
    client.discoverModels.mockResolvedValue({
      success: true, provider_id: 'p1',
      models: [discoveredStub('upstream-model-a', 0), discoveredStub('upstream-model-b', 1)],
      request_url: 'https://example.test/v1/models', http_status: 200,
      error_type: null, protocol: 'chat/completions',
      message: '已取回 2 个模型。', fetched_at: 'now',
    });
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: '获取模型列表' }));

    await waitFor(() => expect(client.discoverModels).toHaveBeenCalledWith('p1'));
    expect(await screen.findByText('upstream-model-a')).toBeTruthy();
    expect(screen.getByText('upstream-model-b')).toBeTruthy();

    // 搜索只留匹配项。
    fireEvent.change(screen.getByLabelText('搜索模型 ID'), { target: { value: 'model-b' } });
    expect(screen.queryByText('upstream-model-a')).toBeNull();
    expect(screen.getByText('upstream-model-b')).toBeTruthy();

    // 选中后要把这一串明确显示成会进请求体的值。
    fireEvent.click(screen.getByRole('button', { name: /upstream-model-b/ }));
    expect(screen.getByText(/这一串会原样进请求体的 model 字段/)).toBeTruthy();
  });

  it('选中列表里的模型后提交，wire_model_id 用真实 ID 且来源标记为列表选取', async () => {
    baseline({ providers: [providerStub()] });
    client.discoverModels.mockResolvedValue({
      success: true, provider_id: 'p1', models: [discoveredStub('upstream-model-a', 0)],
      request_url: null, http_status: 200, error_type: null, protocol: null,
      message: '', fetched_at: 'now',
    });
    client.createModel.mockResolvedValue(modelStub());
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: '获取模型列表' }));
    fireEvent.click(await screen.findByRole('button', { name: /upstream-model-a/ }));
    fireEvent.change(screen.getByLabelText('上下文窗口'), { target: { value: '200000' } });
    fireEvent.click(screen.getByRole('button', { name: '添加模型配置' }));

    await waitFor(() => expect(client.createModel).toHaveBeenCalled());
    expect(client.createModel.mock.calls[0]![0]).toMatchObject({
      provider_id: 'p1',
      wire_model_id: 'upstream-model-a',
      discovered_from: 'provider_listing',
    });
  });

  it('拉取失败时显示中文原因与实际请求 URL，并保留手动输入通道', async () => {
    baseline({ providers: [providerStub()] });
    client.discoverModels.mockResolvedValue({
      success: false, provider_id: 'p1', models: [],
      request_url: 'https://example.test/v1/models', http_status: 404,
      error_type: 'not_found', protocol: 'chat/completions',
      message: '上游没有这个路径。请确认 Base URL 是否多带了 /v1。', fetched_at: 'now',
    });
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: '获取模型列表' }));

    /*
     * 按内容取那一条，不用 findByRole('alert') 取第一个。
     *
     * 主区顶部现在常驻一条「就绪自检」（它也是 alert，因为未绑定槽位确实
     * 需要播报）。取第一个会拿到自检条，而这条用例要验的是拉取失败的说明。
     * 同一屏上有多条 alert 是正常的——各说各的事，测试就该指名要哪一条。
     */
    const alert = await findAlertContaining('上游没有这个路径');
    expect(alert.textContent).toContain('上游没有这个路径');
    expect(alert.textContent).toContain('HTTP 404');
    expect(alert.textContent).toContain('https://example.test/v1/models');
    // 关键：失败不等于这个 Provider 用不了，手动通道必须还在。
    expect((screen.getByLabelText('手动填写 wire model ID') as HTMLInputElement).disabled).toBe(false);
  });

  it('手动填写的 wire ID 提交时标记为 manual', async () => {
    baseline({ providers: [providerStub()] });
    client.createModel.mockResolvedValue(modelStub({ discovered_from: 'manual' }));
    renderPanel();
    await ready();
    fireEvent.change(screen.getByLabelText('手动填写 wire model ID'), { target: { value: ' hand-typed-id ' } });
    fireEvent.change(screen.getByLabelText('上下文窗口'), { target: { value: '128000' } });
    fireEvent.click(screen.getByRole('button', { name: '添加模型配置' }));

    await waitFor(() => expect(client.createModel).toHaveBeenCalled());
    expect(client.createModel.mock.calls[0]![0]).toMatchObject({
      wire_model_id: 'hand-typed-id',
      discovered_from: 'manual',
    });
  });

  it('没确定 wire ID 时添加按钮禁用并说明原因', async () => {
    baseline({ providers: [providerStub()] });
    renderPanel();
    const submit = await screen.findByRole('button', { name: '添加模型配置' }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect(screen.getByText('还没有确定 wire model ID，按钮暂不可用。')).toBeTruthy();
  });

  it('没有 Provider 时模型区与连接测试都说明要先选 Provider，不显示成空列表', async () => {
    /*
     * 改版前两处提示同屏，所以一条 getAllByText(...).toHaveLength(2) 就够。
     * 现在分成两页（模型管理 / API 管理），改成逐页断言——被守的东西没变：
     * 两个地方都不能显示成空列表。
     */
    baseline();
    renderPanel();
    expect(await screen.findByText('请先在上一步选择一个 Provider。')).toBeTruthy();
    expect(screen.getByText('请先在左栏供应商列表里选中一个 Provider。')).toBeTruthy();

    await goToPage('API 管理');
    expect(screen.getByText('请先在左栏供应商列表里选中一个 Provider。')).toBeTruthy();
  });
});

describe('一个 Key 下多个模型', () => {
  it('每个模型独立启停，走 PATCH 端点', async () => {
    baseline({
      providers: [providerStub({ model_count: 2 })],
      models: [
        modelStub({ model_config_id: 'm1', wire_model_id: 'wire-a', display_name: 'A' }),
        modelStub({ model_config_id: 'm2', wire_model_id: 'wire-b', display_name: 'B', enabled: false }),
      ],
    });
    client.updateModel.mockResolvedValue(modelStub());
    renderPanel();

    const toggleB = await screen.findByLabelText('启用模型 wire-b') as HTMLInputElement;
    expect(toggleB.checked).toBe(false);
    expect((screen.getByLabelText('启用模型 wire-a') as HTMLInputElement).checked).toBe(true);

    fireEvent.click(toggleB);
    await waitFor(() => expect(client.updateModel).toHaveBeenCalledWith('m2', { enabled: true }));
  });

  it('手填 ID 的模型在列表里被标出来', async () => {
    baseline({
      providers: [providerStub()],
      models: [modelStub({ discovered_from: 'manual', wire_model_id: 'hand-typed' })],
    });
    renderPanel();
    expect(await screen.findByText('手填 ID')).toBeTruthy();
  });

  it('删除模型前要确认，确认后走 DELETE 端点', async () => {
    baseline({ providers: [providerStub()], models: [modelStub()] });
    client.deleteModel.mockResolvedValue({ deleted: true, message: '已删除。' });
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
    renderPanel();
    await ready();

    // 只点模型行上的删除，不要碰 Provider 卡上的同名按钮。
    fireEvent.click(within(modelsSection()).getByRole('button', { name: '删除' }));
    await waitFor(() => expect(client.deleteModel).toHaveBeenCalledWith('m1'));
    expect(confirmSpy.mock.calls[0]![0]).toContain('绑定过它的槽位会变成未绑定');
    confirmSpy.mockRestore();
  });

  it('取消确认时不发删除请求', async () => {
    baseline({ providers: [providerStub()], models: [modelStub()] });
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false);
    renderPanel();
    await ready();
    fireEvent.click(within(modelsSection()).getByRole('button', { name: '删除' }));
    expect(client.deleteModel).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });
});

describe('连接测试', () => {
  it('显式传 model_config_id，并在界面上说明测的是哪个模型', async () => {
    baseline({ providers: [providerStub()], models: [modelStub()] });
    client.testProvider.mockResolvedValue({
      success: true, provider_id: 'p1', model_config_id: 'm1', latency_ms: 412,
      request_url: 'https://example.test/v1/chat/completions', http_status: 200,
      error_type: null, protocol: 'chat/completions',
      message: '上游返回了有内容的响应。', tested_at: '2026-08-19T10:00:00+08:00',
    });
    renderPanel();
    await goToPage('API 管理');

    // 测试前就要能看出会用哪个 wire ID 去测。
    expect(await screen.findByText(/请求体的 model 字段用/)).toBeTruthy();
    fireEvent.click(await testButtonReady());

    await waitFor(() => expect(client.testProvider).toHaveBeenCalledWith('p1', { modelConfigId: 'm1' }));
    expect(await screen.findByText('连接测试成功')).toBeTruthy();
    expect(screen.getByText('上游返回了有内容的响应。')).toBeTruthy();
  });

  it('失败时给出状态码、错误类型、协议、实际请求路径与中文原因', async () => {
    baseline({ providers: [providerStub()], models: [modelStub()] });
    client.testProvider.mockResolvedValue({
      success: false, provider_id: 'p1', model_config_id: 'm1', latency_ms: 903,
      request_url: 'https://www.example.test/v1/chat/completions', http_status: 503,
      error_type: 'upstream_unavailable', protocol: 'chat/completions',
      message: '上游暂时不可用：找不到该模型对应的渠道。请确认模型 ID 是服务商要求的精确值。',
      tested_at: '2026-08-19T10:01:00+08:00',
    });
    renderPanel();
    await goToPage('API 管理');
    fireEvent.click(await testButtonReady());

    const alert = await findAlertContaining('连接测试失败');
    expect(alert.textContent).toContain('连接测试失败');
    expect(alert.textContent).toContain('503');
    // 503 必须归类为 upstream_unavailable，而不是 network。
    expect(alert.textContent).toContain('upstream_unavailable');
    expect(alert.textContent).toContain('chat/completions');
    expect(alert.textContent).toContain('https://www.example.test/v1/chat/completions');
    expect(alert.textContent).toContain('找不到该模型对应的渠道');
  });

  it('没有启用的模型时说明原因，不给一个点了没用的测试按钮', async () => {
    baseline({
      providers: [providerStub({ model_count: 1 })],
      models: [modelStub({ enabled: false })],
    });
    renderPanel();
    await goToPage('API 管理');
    expect(await screen.findByText(/没有已启用的模型配置，无法测试/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: '开始连接测试' })).toBeNull();
  });
});

describe('先验证再保存', () => {
  /**
   * 存在原因：原先必须先把模型配置写进库才能测它，等于要求用户先留下一条
   * 还没验证过的配置。成熟客户端的顺序是「拉列表 → 选一个 → 立刻验证 →
   * 确认能用再留下」。这一组锁住那个顺序真的可用。
   */
  function okResult(overrides: Record<string, unknown> = {}) {
    return {
      success: true, provider_id: 'p1', model_config_id: null, latency_ms: 380,
      request_url: 'https://example.test/v1/chat/completions', http_status: 200,
      error_type: null, protocol: 'chat/completions' as const,
      message: '上游返回了有内容的响应。', tested_at: '2026-08-19T12:00:00+08:00',
      ...overrides,
    };
  }

  async function pickFromList() {
    baseline({ providers: [providerStub()] });
    client.discoverModels.mockResolvedValue({
      success: true, provider_id: 'p1', models: [discoveredStub('upstream-model-a', 0)],
      request_url: null, http_status: 200, error_type: null, protocol: null,
      message: '', fetched_at: 'now',
    });
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: '获取模型列表' }));
    fireEvent.click(await screen.findByRole('button', { name: /upstream-model-a/ }));
  }

  it('选中列表里的模型后可以直接验证，不必先保存', async () => {
    await pickFromList();
    client.testProvider.mockResolvedValue(okResult());

    fireEvent.click(screen.getByRole('button', { name: '先验证这个模型' }));

    // 关键：传的是 wireModelId，不是某个已存配置的 id。
    await waitFor(() => expect(client.testProvider).toHaveBeenCalledWith(
      'p1', { wireModelId: 'upstream-model-a' },
    ));
    expect(await screen.findByText('这个模型可用')).toBeTruthy();
    // 验证过了才提示去保存，顺序不能反。
    expect(screen.getByText(/点「添加模型配置」把它留下来/)).toBeTruthy();
    expect(client.createModel).not.toHaveBeenCalled();
  });

  it('验证失败时就地说明不可用，并给出状态码与实际请求 URL', async () => {
    await pickFromList();
    client.testProvider.mockResolvedValue(okResult({
      success: false, http_status: 503, error_type: 'upstream_unavailable',
      message: '上游暂时不可用：找不到该模型对应的渠道。',
      request_url: 'https://example.test/v1/chat/completions',
    }));

    fireEvent.click(screen.getByRole('button', { name: '先验证这个模型' }));

    const alert = await findAlertContaining('这个模型不可用');
    expect(alert.textContent).toContain('这个模型不可用');
    expect(alert.textContent).toContain('503');
    expect(alert.textContent).toContain('upstream_unavailable');
    expect(alert.textContent).toContain('https://example.test/v1/chat/completions');
    // 不可用时不该提示去保存。
    expect(screen.queryByText(/把它留下来/)).toBeNull();
  });

  it('手动填的 ID 也能先验证', async () => {
    baseline({ providers: [providerStub()] });
    client.testProvider.mockResolvedValue(okResult());
    renderPanel();
    await ready();
    fireEvent.change(screen.getByLabelText('手动填写 wire model ID'), { target: { value: 'hand-typed' } });

    fireEvent.click(screen.getByRole('button', { name: '先验证这个模型' }));

    await waitFor(() => expect(client.testProvider).toHaveBeenCalledWith(
      'p1', { wireModelId: 'hand-typed' },
    ));
  });

  it('没确定 wire ID 时验证按钮禁用', async () => {
    baseline({ providers: [providerStub()] });
    renderPanel();
    await ready();
    expect((screen.getByRole('button', { name: '先验证这个模型' }) as HTMLButtonElement).disabled)
      .toBe(true);
  });
});

describe('槽位与 Agent 绑定矩阵', () => {
  it('九个槽位全部列出，可选槽位标注可留空', async () => {
    baseline();
    renderPanel();
    await goToPage('模型路由');
    const matrix = within(await screen.findByRole('region', { name: '能力槽位与 Agent 绑定' }));
    // 九个，不是别的数。
    expect(matrix.getAllByText(/^[一-龥A-Za-z ]+$/, { selector: '.slot-name' })).toHaveLength(9);
    for (const slot of [
      'conversation_reasoning', 'setting_structuring', 'creative_longform',
      'planning_reasoning', 'review_reasoning', 'extraction_structured',
      'continuity_check', 'ai_style_detection', 'embedding',
    ]) {
      expect(screen.getByLabelText(`${slot} 模型`)).toBeTruthy();
    }
    expect(matrix.getAllByText('可留空')).toHaveLength(2);
    expect(matrix.getByText(/留空时降级为规则层加统计层/)).toBeTruthy();
  });

  it('readiness 报的未绑定必需槽位被标成缺绑定', async () => {
    baseline();
    renderPanel();
    await goToPage('模型路由');
    expect(await screen.findByText('缺绑定')).toBeTruthy();
  });

  it('推荐模板在生成之后、点应用之前不写任何东西', async () => {
    /*
     * 「一键填充」最容易出的错就是直接写库。用户点完只能靠对比九个下拉才知道
     * 发生了什么，而他此刻正是最不熟悉这九个槽位的时候——不然他不会用模板。
     */
    baseline({
      models: [
        modelStub({ model_config_id: 'big', display_name: '大上下文', context_window: 200000, price_input_per_1m: 15 }),
        modelStub({
          model_config_id: 'cheap', display_name: '便宜的',
          wire_model_id: 'real-cheap-id', model_name: 'real-cheap-id',
          context_window: 32000, price_input_per_1m: 0.5,
        }),
      ],
    });
    renderPanel();
    await goToPage('模型路由');

    await act(async () => { screen.getByRole('button', { name: '生成推荐' }).click(); });

    // 预览把「填哪个槽位、填成什么、凭什么」摊开了。
    expect(screen.getByText('这份推荐会怎么填')).toBeTruthy();
    /*
     * 两档各四行，所以每句依据出现四次。断言条数而不是只断言「存在」：
     * 分档表要是漏了一个槽位，这里会从 4 变成 3——而只查「存在」查不出来。
     */
    expect(screen.getAllByText(/上下文最大：200,000/)).toHaveLength(4);
    expect(screen.getAllByText(/单价最低：0.5/)).toHaveLength(4);
    // 但一条都还没写。
    expect(client.bindCapabilitySlot).not.toHaveBeenCalled();
  });

  it('点应用后逐槽位写入，并说清刚填了哪几个、可以改', async () => {
    baseline({
      models: [modelStub({ model_config_id: 'only', display_name: '唯一模型' })],
    });
    client.bindCapabilitySlot.mockResolvedValue({
      slot: 'creative_longform', bound: true, message: '已绑定',
    });
    renderPanel();
    await goToPage('模型路由');
    await act(async () => { screen.getByRole('button', { name: '生成推荐' }).click(); });

    /*
     * 只有一个聊天模型时，八个聊天槽位都拿它，embedding 留空（它没勾
     * 「支持 embedding」，后端两条写入口都会拒绝）。所以应该写 8 条。
     */
    await act(async () => {
      screen.getByRole('button', { name: '应用到 8 个槽位' }).click();
    });

    await waitFor(() => expect(client.bindCapabilitySlot).toHaveBeenCalledTimes(8));
    // embedding 一次都没被写。
    const written = client.bindCapabilitySlot.mock.calls.map(call => call[0]);
    expect(written).not.toContain('embedding');

    // 「这是模板填的、可以改」要说出来，而且不是靠一个会说谎的持久标记。
    expect(await screen.findByText(/随时可以在下面的矩阵里改/)).toBeTruthy();
  });

  it('部分失败时说清成功几条、失败哪几个，不谎称全失败', async () => {
    /*
     * 没有批量端点，写入是九次独立 PUT。中途失败会留下部分填好的状态——
     * 那不是错误路径，是需要如实报告的真实结果。只说「应用失败」会让用户
     * 以为什么都没变，于是他不会去重试那几条，也不知道已经写进去几条。
     */
    baseline({
      models: [modelStub({ model_config_id: 'only', display_name: '唯一模型' })],
    });
    client.bindCapabilitySlot.mockImplementation(async (slot: CapabilitySlot) => {
      if (slot === 'review_reasoning') throw new Error('上游拒绝：模型配置已被删除。');
      return { slot, bound: true, message: '已绑定' };
    });
    renderPanel();
    await goToPage('模型路由');
    await act(async () => { screen.getByRole('button', { name: '生成推荐' }).click(); });
    await act(async () => {
      screen.getByRole('button', { name: '应用到 8 个槽位' }).click();
    });

    expect(await screen.findByText(/7 个槽位已填好，1 个失败/)).toBeTruthy();
    // 失败原因必须原样给出，它是唯一能区分「配置错了」与「临时故障」的线索。
    expect(screen.getByText(/上游拒绝：模型配置已被删除。/)).toBeTruthy();
    // 已填好的不回滚——回滚会把一次部分成功变成一次什么都没做，更难排查。
    expect(screen.getByText(/已填好的不会回滚/)).toBeTruthy();
  });

  it('没有已启用模型时不给按钮，只说去哪儿加', async () => {
    baseline({ models: [modelStub({ model_config_id: 'off', enabled: false })] });
    renderPanel();
    await goToPage('模型路由');

    expect(await screen.findByText(/还没有已启用的模型，模板没有可挑的东西/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: '生成推荐' })).toBeNull();
  });

  it('embedding 槽位的下拉只给 embedding 模型，其余八个不过滤', async () => {
    /*
     * 后端两个写入口都会拒绝把聊天模型绑到 embedding 槽位
     * （`bind_capability_slot` 与 `memory_service.bind_embedding_model`）。
     * 把必然被拒的选项摆在下拉里，等用户选完再读一句错误，是把校验当交互用。
     *
     * 反过来，其余八个槽位**不能**在这里过滤：「够不够格」属于兼容性警告
     * （规格 3.4，警告不阻断运行），在下拉里藏掉一个能用但不理想的模型，
     * 用户会以为它坏了。
     */
    baseline({
      models: [
        modelStub({ model_config_id: 'chat', display_name: '聊天模型', supports_embedding: false }),
        modelStub({
          model_config_id: 'embed', display_name: '向量模型',
          wire_model_id: 'real-embed-id', model_name: 'real-embed-id',
          supports_embedding: true, embedding_dimensions: 1024,
        }),
      ],
    });
    renderPanel();
    await goToPage('模型路由');

    const embeddingSelect = await screen.findByLabelText('embedding 模型');
    const embeddingOptions = [...embeddingSelect.querySelectorAll('option')]
      .map(node => node.textContent);
    expect(embeddingOptions).toEqual(['解除绑定', '向量模型']);

    // 对照组：正文槽位两个都在，说明过滤只作用于 embedding。
    const proseSelect = screen.getByLabelText('creative_longform 模型');
    const proseOptions = [...proseSelect.querySelectorAll('option')]
      .map(node => node.textContent);
    expect(proseOptions).toEqual(['解除绑定', '聊天模型', '向量模型']);
  });

  it('槽位绑定变化后同步刷新 AI Studio 的 provider_type', async () => {
    baseline();
    client.bindCapabilitySlot.mockResolvedValue({
      slot: 'conversation_reasoning', bound: false, message: '已解除绑定',
    });
    renderPanel();
    await goToPage('模型路由');
    fireEvent.change(await screen.findByLabelText('conversation_reasoning 模型'), { target: { value: '' } });
    await waitFor(() => expect(client.bindCapabilitySlot).toHaveBeenCalled());
    await waitFor(() => expect(refreshStudioProvider).toHaveBeenCalled());
  });

  it('Agent 明细默认折叠，展开后能改单独覆盖', async () => {
    baseline({
      providers: [providerStub()],
      models: [modelStub()],
      agents: [agentStub(), agentStub({ agent_id: 'polisher', agent_name: '润色师' })],
    });
    client.bindAgent.mockResolvedValue({ agent_id: 'prose_writer', bound: true, message: '已绑定' });
    renderPanel();
    await goToPage('模型路由');

    const expand = await screen.findByRole('button', { name: '展开 2 个 Agent' });
    expect(screen.queryByLabelText('prose_writer 模型覆盖')).toBeNull();

    fireEvent.click(expand);
    fireEvent.change(screen.getByLabelText('prose_writer 模型覆盖'), { target: { value: 'm1' } });
    await waitFor(() => expect(client.bindAgent).toHaveBeenCalledWith('prose_writer', { model_config_id: 'm1' }));
  });

  it('停用的模型不出现在绑定下拉里', async () => {
    baseline({
      providers: [providerStub()],
      models: [
        modelStub({ model_config_id: 'm1', display_name: '启用的' }),
        modelStub({ model_config_id: 'm2', display_name: '停用的', enabled: false }),
      ],
    });
    renderPanel();
    await goToPage('模型路由');
    const select = await screen.findByLabelText('creative_longform 模型');
    const options = Array.from(select.querySelectorAll('option')).map(node => node.textContent);
    expect(options).toContain('启用的');
    expect(options).not.toContain('停用的');
  });
});

describe('配置检查卡的 readiness 五态', () => {
  it('加载中说明正在读取', async () => {
    baseline();
    renderPanel(false, { readiness: null, readinessLoading: true });
    expect(await screen.findByText('模型状态检查中…')).toBeTruthy();
  });

  it('读取失败时说明是后端问题，绝不显示成未绑定 0 个', async () => {
    baseline();
    renderPanel(false, { readiness: null, readinessError: '调用后端接口 /api/readiness 失败：HTTP 401' });
    expect(await screen.findByText('无法获取模型状态')).toBeTruthy();
    expect(screen.getByText(/这是后端连接问题，不是模型配置问题/)).toBeTruthy();
    expect(screen.queryByText(/未绑定 0 个/)).toBeNull();
  });

  it('无数据与已就绪、未绑定三种状态文案互不相同', async () => {
    baseline();
    const { unmount } = renderPanel(false, { readiness: null });
    expect(await screen.findByText('模型状态未知')).toBeTruthy();
    unmount();

    const ready = renderPanel(false, {
      readiness: {
        ready: true, unbound_required_slots: [], unbound_optional_slots: [],
        blocked_features: [], degraded_features: [], provider_issues: [],
      },
    });
    expect(await screen.findByText('模型已就绪')).toBeTruthy();
    ready.unmount();

    renderPanel();
    expect(await screen.findByText('模型未就绪 · 未绑定 1 个必需槽位')).toBeTruthy();
  });

  it('检查行给出实际值而不是「已填写」，并区分阻断与建议', async () => {
    baseline({
      providers: [providerStub({ last_test_success: true })],
      models: [modelStub({ discovered_from: 'manual', wire_model_id: 'hand-typed' })],
    });
    renderPanel();
    // 阻断项与建议项都必须出现，且视觉分级不同。
    expect(await screen.findByText(/1 个已启用，共 1 个/)).toBeTruthy();
    expect(screen.getByText(/1 个模型的 ID 是手填的/)).toBeTruthy();
    expect(screen.getAllByText('阻断').length).toBeGreaterThan(0);
    expect(screen.getAllByText('建议').length).toBeGreaterThan(0);
    expect(screen.queryByText('已填写')).toBeNull();
  });

  it('一个 Provider 都没有时判为阻断', async () => {
    baseline();
    renderPanel();
    expect(await screen.findByText('还没有添加任何 Provider')).toBeTruthy();
  });
});

describe('云端传输告知', () => {
  it('未同意时给出同意按钮并说明后果', async () => {
    baseline();
    renderPanel(false);
    expect(await screen.findByRole('button', { name: '我已知悉并同意云端传输' })).toBeTruthy();
    expect(screen.getByText(/不会静默发送/)).toBeTruthy();
  });

  it('已同意时给出撤回按钮', async () => {
    baseline();
    renderPanel(true);
    expect(await screen.findByRole('button', { name: '撤回云端传输同意' })).toBeTruthy();
  });
});

describe('读取失败', () => {
  it('读配置失败时显示中文错误，不显示成空配置', async () => {
    client.listProviders.mockRejectedValue(new Error('调用后端接口 /api/providers 失败：HTTP 500'));
    client.listModels.mockResolvedValue([]);
    client.listCapabilityBindings.mockResolvedValue([]);
    client.listAgents.mockResolvedValue([]);
    client.listDiscoveredModels.mockResolvedValue([]);
    renderPanel();
    const alert = await findAlertContaining('HTTP 500');
    expect(alert.textContent).toContain('HTTP 500');
  });
});
