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
// 槽位的中文标签从这一份取，不在测试里抄一遍：抄了就会各自漂。
import { SLOT_LABELS } from '@/features/settings/slots';
import type {
  AgentModelStatus, CapabilitySlot, ConnectionTestResult, DiscoveredModel, ModelConfig,
  ProviderView, ReadinessReport,
} from '@/types/models';
import type { SettingsFocus } from '@/types/ui';
import * as modelsClient from '@/services/modelsClient';
import * as inspectorClient from '@/services/inspectorClient';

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
    requires_api_key: true,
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
    price_input_per_1m: null, price_output_per_1m: null, extra_body: null,
    enabled: true, created_at: null, updated_at: null,
    ...overrides,
  };
}

function connectionResult(overrides: Partial<ConnectionTestResult> = {}): ConnectionTestResult {
  return {
    success: true, provider_id: 'p1', model_config_id: null, latency_ms: 25,
    request_url: 'https://example.test/v1/chat/completions', http_status: 200,
    error_type: null, protocol: 'chat/completions', message: '上游返回了有内容的响应。',
    tested_at: '2026-09-11T00:00:00+00:00', ...overrides,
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
    // 出厂值：无成本上限、三次尝试（迁移 001 的列默认值）。
    max_cost: null, max_retries: 3,
    implemented: true,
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

it('助手独立模型选择保存到对话角色并刷新生效状态，也可取消独立绑定', async () => {
  baseline({ providers: [providerStub()], models: [modelStub()], agents: [agentStub({
    agent_id: 'conversation_responder', capability_slot: 'conversation_reasoning',
  })] });
  renderPanel(false, { focus: 'assignment' });
  const select = await screen.findByRole('combobox', { name: '助手使用的模型' });
  await waitFor(() => expect((select as HTMLSelectElement).disabled).toBe(false));
  fireEvent.change(select, { target: { value: 'm1' } });
  await waitFor(() => expect(client.bindAgent).toHaveBeenCalledWith('conversation_responder', { model_config_id: 'm1' }));
  await waitFor(() => expect(refreshStudioProvider).toHaveBeenCalled());
  await waitFor(() => expect((select as HTMLSelectElement).disabled).toBe(false));
  fireEvent.change(select, { target: { value: '' } });
  await waitFor(() => expect(client.bindAgent).toHaveBeenCalledWith('conversation_responder', { model_config_id: null }));
});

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
  /** 红线管理页要项目 id；默认空串＝没选项目，其余页面不受影响。 */
  projectId?: string;
  onOpenBibleRedlines?: () => void;
  /** 打开时要落在哪个控件上（拦截提示的「去设置」带进来的）。 */
  focus?: SettingsFocus | null;
  onGrantConsent?: () => void;
} = {}) {
  /*
    没有 open / onClose 两个 prop：外壳（含关闭键）由 OverlayHost 出，
    这个组件在场就等于它可见。所以这里直接渲染它本身，
    覆盖层外壳的行为归 OverlayHost.test.tsx 管。
  */
  return render(<ModelSettingsPanel
    projectId={overrides.projectId ?? ''}
    onOpenBibleRedlines={overrides.onOpenBibleRedlines ?? vi.fn()}
    readiness={overrides.readiness === undefined ? readiness : overrides.readiness}
    readinessLoading={overrides.readinessLoading ?? false}
    readinessError={overrides.readinessError ?? null}
    onRefreshReadiness={refreshReadiness}
    onRefreshStudioProvider={refreshStudioProvider}
    consented={consented}
    onGrantConsent={overrides.onGrantConsent ?? vi.fn()}
    onRevokeConsent={vi.fn()}
    focus={overrides.focus ?? null}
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
async function openModelForm() {
  fireEvent.click(await screen.findByRole('button', { name: '添加模型' }));
}

async function ready() {
  await openModelForm();
  /*
   * 等的是「输入框不再是 disabled」，而不是「屏幕上出现了 Provider 的名字」。
   *
   * 原来这里等的是名字。那能用，是因为左栏当时列着所有 Provider，
   * 于是名字在任何一页都在屏上。左栏按设计稿收回成八项纯导航后，
   * 名字只出现在「API 管理」页，而这几个用例都停在默认的「模型管理」页——
   * 于是它们全部超时失败，看起来像产品缺陷。
   *
   * 换成直接等这个 helper 本来就要保证的那件事：Provider 落地、
   * 表单可用。这也不再依赖任何一处文案。
   */
  const input = await screen.findByLabelText('手动填写模型 ID') as HTMLInputElement;
  await waitFor(() => {
    if (input.disabled) throw new Error('Provider 还没落地，输入框仍是 disabled。');
  });
}

/**
 * 「聊天模型」区域，用来避开 Provider 卡上的同名按钮。
 *
 * 区域名从「该 Provider 下的模型」改成「聊天模型」：这一页的卡不再按当前
 * Provider 过滤（稿上三张卡分属三个 Provider），而聊天模型与嵌入模型现在是
 * 两个区域——按旧名取会一个都取不到。
 */
function modelsSection(): HTMLElement {
  return screen.getByRole('region', { name: '聊天模型' });
}

/** 「嵌入模型」区域。向量模型的卡在这里，不在聊天模型那一组。 */
function embeddingSection(): HTMLElement {
  return screen.getByRole('region', { name: '嵌入模型' });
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
  const item = await within(screen.getByRole('navigation', { name: '模型配置导航' }))
    .findByRole('button', { name: new RegExp(`^${label}`) });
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
    /*
      Key 那一格现在是设计稿的掩码写法 `••••7890`（稿 2436），
      不再是「尾四位 7890」。守的是同一件事：只有尾四位能出现。
      下一行才是这个用例的红线——明文一个字符都不能进 DOM。
    */
    expect(await screen.findByText(/••••7890/)).toBeTruthy();
    expect(screen.queryByText(secret)).toBeNull();
    // 掩码不能是「假掩码」：整串明文里若含尾四位以外的部分，上一条也会误过。
    expect(document.body.textContent).not.toContain(secret);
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
    fireEvent.click(await screen.findByRole('button', { name: '编辑' }));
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
    return within(screen.getByRole('region', { name: '服务商与凭据' }))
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
    const section = await screen.findByRole('region', { name: '服务商与凭据' });
    expect(section.textContent).toContain('地址格式说明');
    expect(section.textContent).toContain('保留 API 根路径');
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
    await ready();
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
    await ready();
    fireEvent.click(await screen.findByRole('button', { name: '获取模型列表' }));

    await waitFor(() => expect(client.discoverModels).toHaveBeenCalledWith('p1'));
    expect(await screen.findByText('upstream-model-a')).toBeTruthy();
    expect(screen.getByText('upstream-model-b')).toBeTruthy();

    // 搜索只留匹配项。
    fireEvent.change(screen.getByLabelText('搜索模型 ID'), { target: { value: 'model-b' } });
    expect(screen.queryByText('upstream-model-a')).toBeNull();
    expect(screen.getByText('upstream-model-b')).toBeTruthy();

    /*
     * 选中后要把这一串明确显示成会进请求体的值。
     *
     * ID 与「原样进请求体」那句必须在**同一块**里：拆开的话那句话读起来像
     * 一条与当前选择无关的通用说明，而它要说的恰恰是「你刚点的这一串」。
     * 这一串错一个字符上游就 503，是整段表单里唯一错了后面全白填的字段。
     */
    fireEvent.click(screen.getByRole('button', { name: /upstream-model-b/ }));
    const chosen = screen.getByRole('status', { name: '已选 模型 ID' });
    expect(chosen.textContent).toContain('upstream-model-b');
    expect(chosen.textContent).toContain('原样进请求体的 model 字段');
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
    await ready();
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
    await ready();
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
    expect((screen.getByLabelText('手动填写模型 ID') as HTMLInputElement).disabled).toBe(false);
  });

  it('手动填写的 wire ID 提交时标记为 manual', async () => {
    baseline({ providers: [providerStub()] });
    client.createModel.mockResolvedValue(modelStub({ discovered_from: 'manual' }));
    renderPanel();
    await ready();
    fireEvent.change(screen.getByLabelText('手动填写模型 ID'), { target: { value: ' hand-typed-id ' } });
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
    await ready();
    const submit = await screen.findByRole('button', { name: '添加模型配置' }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect(screen.getByText('还没有确定 模型 ID，按钮暂不可用。')).toBeTruthy();
  });

  it('没有 Provider 时模型区与连接测试都说明要先选 Provider，不显示成空列表', async () => {
    /*
     * 改版前两处提示同屏，所以一条 getAllByText(...).toHaveLength(2) 就够。
     * 现在分成两页（模型管理 / API 管理），改成逐页断言——被守的东西没变：
     * 两个地方都不能显示成空列表。
     */
    baseline();
    renderPanel();
    await openModelForm();
    expect(await screen.findByText('请先在上一步选择一个 Provider。')).toBeTruthy();
    /*
     * 两处提示的措辞都跟着改了：以前写「请先在左栏供应商列表里选中一个」，
     * 而左栏已经没有供应商列表了——照着一条不存在的路径指路比不指路更糟。
     * 模型页指向「API 管理」，连接测试段指向同页上方的列表。
     */
    /*
     * 这一档现在是稿 2189-2201 的首次启动态（`StateBlock type="first"`），
     * 不再是一行 `.empty`。措辞跟着换，被守的东西没变：不能显示成空列表，
     * 要说清模型从哪儿来、下一步做什么。
     *
     * 顺带守住 Key 的存放方式那一句——这是用户第一次被要求交出 API Key 的
     * 时刻，也是他唯一会认真读它的时刻。
     */
    expect(screen.getByText('还没有添加模型')).toBeTruthy();
    expect(screen.getByText(/系统不预置任何模型，也不内置默认/)).toBeTruthy();
    expect(screen.getByText(/Key 经 DPAPI 加密存本地，不入库、不进日志、不回传前端/)).toBeTruthy();
    /* 没有 Provider 时不给「添加第一个模型」——点了滚下去也是一片禁用表单。 */
    expect(screen.queryByRole('button', { name: '添加第一个模型' })).toBeNull();
    expect(screen.getByRole('button', { name: '先加 Provider' })).toBeTruthy();

    await goToPage('API 管理');
    expect(screen.getByText('请先在上面的 Provider 列表里选中一个。')).toBeTruthy();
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

    /*
      只点模型卡上的删除，不要碰 Provider 表上的同名按钮。

      按名字取而不是按 `.icon-btn` 的位置取：卡上那一行换成设计稿的三个纯图标钮
      （测试 / 编辑 / 删除）之后，按位置取会在下次调整顺序时静默点到「编辑」上，
      而这条测试仍然通过——它断言的是「没发 DELETE」，编辑也不发 DELETE。
    */
    fireEvent.click(within(modelsSection()).getByRole('button', { name: /^删除模型 / }));
    await waitFor(() => expect(client.deleteModel).toHaveBeenCalledWith('m1'));
    expect(confirmSpy.mock.calls[0]![0]).toContain('绑定过它的槽位会变成未绑定');
    confirmSpy.mockRestore();
  });

  it('取消确认时不发删除请求', async () => {
    baseline({ providers: [providerStub()], models: [modelStub()] });
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false);
    renderPanel();
    await ready();
    fireEvent.click(within(modelsSection()).getByRole('button', { name: /^删除模型 / }));
    expect(client.deleteModel).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  /*
    卡上那三个纯图标钮必须各自有可访问名。

    这一条守的不是「有三个按钮」，而是**分得清是哪三个**：图标钮没有可见文字，
    可访问名是唯一的区分方式。少一个 `aria-label`，读屏会把这一排读成
    三个「按钮」，而其中一个是删除。
  */
  it('模型卡上的三个图标按钮各自带可访问名', async () => {
    baseline({ providers: [providerStub()], models: [modelStub()] });
    renderPanel();
    await ready();
    const section = within(modelsSection());
    expect(section.getByRole('button', { name: '测试模型 real-wire-id 的连接' })).toBeTruthy();
    expect(section.getByRole('button', { name: '编辑模型 real-wire-id' })).toBeTruthy();
    expect(section.getByRole('button', { name: '删除模型 real-wire-id' })).toBeTruthy();
  });

  /*
    ⚙ 要真的把这一条读回表单，而且 wire ID 不能变成可改的输入。

    改 wire ID 等于让已绑定它的槽位在下一次调用时静默指向另一个模型，
    这一屏上没有任何地方会提示那件事发生了。
  */
  it('点编辑把配置读回表单，wire ID 只读', async () => {
    baseline({ providers: [providerStub()], models: [modelStub()] });
    renderPanel();
    await ready();
    fireEvent.click(within(modelsSection()).getByRole('button', { name: '编辑模型 real-wire-id' }));

    expect(await screen.findByText('编辑模型配置')).toBeTruthy();
    expect(screen.getByText('模型 ID（不可改）')).toBeTruthy();
    // 编辑态下没有可输入的 wire ID 字段。
    expect(screen.queryByLabelText('手动填写模型 ID')).toBeNull();
    expect(screen.getByRole('button', { name: '保存修改' })).toBeTruthy();
  });

  /*
    能力那三个开关必须存在，而且保存时真的发出去。

    它们在 state 里、在请求体里躺了很久，但界面上**一个输入都没有**——
    于是每条配置都是三个 false，卡上两行永远显示「不支持」，
    而解析器在需要 JSON 的槽位上对每个模型都挂一条兼容性警告，
    用户没有任何办法把它标成支持。
  */
  it('明确选择 JSON Object 与流式接收并保存', async () => {
    baseline({ providers: [providerStub({ provider_type: 'openai_compatible' })], models: [modelStub()] });
    client.updateModel.mockResolvedValue(modelStub({ structured_output_mode: 'json_object', completion_transport: 'stream' }));
    renderPanel(); await ready();
    fireEvent.click(within(modelsSection()).getByRole('button', { name: '编辑模型 real-wire-id' }));
    fireEvent.change(await screen.findByLabelText('结构化输出格式'), { target: { value: 'json_object' } });
    fireEvent.change(screen.getByLabelText('完整回复接收方式'), { target: { value: 'stream' } });
    fireEvent.click(screen.getByRole('button', { name: '保存修改' }));
    await waitFor(() => expect(client.updateModel).toHaveBeenCalledWith('m1', expect.objectContaining({
      structured_output_mode: 'json_object', completion_transport: 'stream',
    })));
  });

  it('能力开关能勾上并随 PATCH 发出', async () => {
    baseline({
      providers: [providerStub()],
      models: [modelStub({ supports_structured: false })],
    });
    client.updateModel.mockResolvedValue(modelStub({ supports_structured: true }));
    renderPanel();
    await ready();
    fireEvent.click(within(modelsSection()).getByRole('button', { name: '编辑模型 real-wire-id' }));

    fireEvent.click(await screen.findByRole('checkbox', { name: /结构化输出/ }));
    fireEvent.click(screen.getByRole('button', { name: '保存修改' }));

    await waitFor(() => expect(client.updateModel).toHaveBeenCalledWith(
      'm1',
      expect.objectContaining({ supports_structured: true }),
    ));
  });
});

describe('连接测试', () => {
  it('跨服务商模型卡使用模型自身的服务商，并把结果留在对应模型卡上', async () => {
    baseline({
      providers: [providerStub(), providerStub({ provider_id: 'p2', display_name: '另一服务商' })],
      models: [modelStub(), modelStub({ model_config_id: 'm2', provider_id: 'p2', wire_model_id: 'other-wire' })],
    });
    client.testProvider.mockResolvedValue(connectionResult({ provider_id: 'p2', model_config_id: 'm2' }));
    renderPanel(); await ready();
    const button = screen.getByRole('button', { name: '测试模型 other-wire 的连接' });
    fireEvent.click(button);
    await waitFor(() => expect(client.testProvider).toHaveBeenCalledWith('p2', { modelConfigId: 'm2' }));
    const card = within(button.closest('article')!);
    expect(await card.findByText('最近连接测试 · 另一服务商')).toBeTruthy();
    const otherCard = screen.getByRole('button', { name: '测试模型 real-wire-id 的连接' }).closest('article')!;
    expect(within(otherCard).queryByText(/最近连接测试/)).toBeNull();
  });

  it.each(['wire', 'provider'] as const)('迟到的测试结果不沿用到已更换的 %s', async changed => {
    baseline({ providers: [providerStub(), providerStub({ provider_id: 'p2', display_name: '另一服务商' })] });
    let complete!: (result: ConnectionTestResult) => void;
    client.testProvider.mockReturnValue(new Promise(resolve => { complete = resolve; }));
    renderPanel(); await ready();
    fireEvent.change(screen.getByLabelText('手动填写模型 ID'), { target: { value: 'shared-wire' } });
    fireEvent.click(screen.getByRole('button', { name: '先验证这个模型' }));
    await waitFor(() => expect(client.testProvider).toHaveBeenCalledWith('p1', { wireModelId: 'shared-wire' }));
    if (changed === 'provider') {
      fireEvent.change(screen.getByRole('combobox', { name: '选择要往哪个 Provider 里加模型' }), { target: { value: 'p2' } });
      await waitFor(() => expect((screen.getByLabelText('手动填写模型 ID') as HTMLInputElement).value).toBe(''));
    }
    fireEvent.change(screen.getByLabelText('手动填写模型 ID'), { target: { value: changed === 'wire' ? 'another-wire' : 'shared-wire' } });
    await act(async () => { complete(connectionResult()); });
    expect(screen.queryByText('连接通过')).toBeNull();
    expect(screen.queryByText(/接口已响应，可添加模型配置/)).toBeNull();
  });

  it('连接请求失败在当前验证区域保留原因，重新读取配置不会吞掉错误', async () => {
    baseline({ providers: [providerStub()] });
    client.testProvider.mockRejectedValue(new Error('测试网络暂时不可用，请重试。'));
    renderPanel(); await ready();
    fireEvent.change(screen.getByLabelText('手动填写模型 ID'), { target: { value: 'manual-wire' } });
    fireEvent.click(screen.getByRole('button', { name: '先验证这个模型' }));
    await waitFor(() => expect(client.listProviders).toHaveBeenCalledTimes(2));
    expect(await findAlertContaining('测试网络暂时不可用，请重试。')).toBeTruthy();
    expect(screen.queryByText('读不到模型配置')).toBeNull();
  });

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
    await ready();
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
    expect(await screen.findByText('连接通过')).toBeTruthy();
    // 验证过了才提示去保存，顺序不能反。
    expect(screen.getByText(/接口已响应，可添加模型配置/)).toBeTruthy();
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

    const alert = await findAlertContaining('连接失败');
    expect(alert.textContent).toContain('连接失败');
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
    fireEvent.change(screen.getByLabelText('手动填写模型 ID'), { target: { value: 'hand-typed' } });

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
    const region = await screen.findByRole('region', { name: '能力槽位与 Agent 绑定' });
    const matrix = within(region);
    /*
      九个，不是别的数。按 `.rrow.slot` 数行而不是按 `.slot-name` 数文本：
      新表是设计稿的 `.rtbl` 栅格，槽位名在 `<b>` 里，`.slot-name` 那个类
      已经不存在了。数行还更贴题——要守的是「九个槽位都列出来」。

      要排掉 `.head`：表头行也带 `.slot`，那是它与数据行共用同一套
      七列模板的方式（不共用就会错开），不排掉会数出十个。
    */
    expect(region.querySelectorAll('.rrow.slot:not(.head)').length).toBe(9);
    for (const slot of [
      'conversation_reasoning', 'setting_structuring', 'creative_longform',
      'planning_reasoning', 'review_reasoning', 'extraction_structured',
      'continuity_check', 'ai_style_detection', 'embedding',
    ] as const) {
      // 下拉的可访问名现在用中文标签（稿里行首显示的就是它），槽位原名在 `.slug` 里。
      expect(screen.getByLabelText(`${SLOT_LABELS[slot]} 模型`)).toBeTruthy();
      expect(matrix.getByText(slot, { selector: '.slug' })).toBeTruthy();
    }
    expect(matrix.getAllByText('可留空')).toHaveLength(2);
    expect(matrix.getByText(/留空时降级为规则层加统计层/)).toBeTruthy();
  });

  it('readiness 标出缺失槽位，并说明使用时需配置而非全局停用', async () => {
    baseline();
    renderPanel();
    await goToPage('模型路由');
    /*
      保留 readiness 的缺失行标记，方便定位配置；状态文案只说明该能力
      使用时需要模型。Agent 独立绑定及不使用该槽位的操作不能被误报停用。
    */
    const region = await screen.findByRole('region', { name: '能力槽位与 Agent 绑定' });
    const flagged = [...region.querySelectorAll<HTMLElement>('.rrow.slot.is-unbound')];
    expect(flagged.length).toBe(1);
    const [row] = flagged;
    expect(row!.querySelector('.slug')?.textContent).toBe('setting_structuring');
    expect(within(row!).getByText('使用时需配置')).toBeTruthy();
    expect(within(row!).queryByText('功能已停用')).toBeNull();
    expect(row!.querySelector('.route-st.wait')).not.toBeNull();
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
    /*
     * 推荐模板搬到「模型管理」页（稿 2321），而那是默认页——不用导航。
     *
     * 但得先等首屏加载落地，而且这个 `await` 必须在 `act` **外面**：原先那句
     * `goToPage('模型路由')` 自带一次 `await act(...)`，顺带把挂载时的加载
     * flush 了。去掉导航后如果把 `findByRole` 写进 `act` 里，它等的那次
     * 状态更新反而被外层 `act` 挡在后面——面板一直停在「正在读取模型配置」，
     * 按钮永远不出现，看起来像模板区坏了。
     *
     * 不用 `ready()`：那个 helper 等的是手填输入框可用，而它要有 Provider 才
     * 会解禁——这几个用例刻意不给 Provider（模板只看模型，不看 Provider）。
     */
    await screen.findByRole('button', { name: '生成推荐' });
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
    /* 同上：默认页就是模型管理，等加载落地的 await 要在 act 外面。 */
    await screen.findByRole('button', { name: '生成推荐' });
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
    /* 同上：默认页就是模型管理，等加载落地的 await 要在 act 外面。 */
    await screen.findByRole('button', { name: '生成推荐' });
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

    /*
      空值项的文案现在是「未绑定」（照设计稿的 `.pick.unset`），不再是
      「解除绑定」：下拉收起时显示的就是当前选中项，没绑的时候显示
      「解除绑定」会被读成状态。守的是过滤规则，与这四个字无关。
    */
    const embeddingSelect = await screen.findByLabelText(`${SLOT_LABELS.embedding} 模型`);
    const embeddingOptions = [...embeddingSelect.querySelectorAll('option')]
      .map(node => node.textContent);
    expect(embeddingOptions).toEqual(['未绑定', '向量模型']);

    // 对照组：正文槽位两个都在，说明过滤只作用于 embedding。
    const proseSelect = screen.getByLabelText(`${SLOT_LABELS.creative_longform} 模型`);
    const proseOptions = [...proseSelect.querySelectorAll('option')]
      .map(node => node.textContent);
    expect(proseOptions).toEqual(['未绑定', '聊天模型', '向量模型']);
  });

  it('槽位绑定变化后同步刷新 AI Studio 的 provider_type', async () => {
    baseline();
    client.bindCapabilitySlot.mockResolvedValue({
      slot: 'conversation_reasoning', bound: false, message: '已解除绑定',
    });
    renderPanel();
    await goToPage('模型路由');
    fireEvent.change(
      await screen.findByLabelText(`${SLOT_LABELS.conversation_reasoning} 模型`),
      { target: { value: '' } },
    );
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

    /*
      展开钮的可访问名带上了槽位名：九行各有一个钮，光「展开 2 个 Agent」
      在读屏里分不出是哪一行的。
    */
    const expand = await screen.findByRole(
      'button',
      { name: `${SLOT_LABELS.creative_longform}：展开 2 个 Agent` },
    );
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
    const select = await screen.findByLabelText(`${SLOT_LABELS.creative_longform} 模型`);
    const options = Array.from(select.querySelectorAll('option')).map(node => node.textContent);
    expect(options).toContain('启用的');
    expect(options).not.toContain('停用的');
  });
});

/**
 * 聊天模型与嵌入模型分成两组（设计稿 2186 / 2261 是两个 `.sec`）。
 *
 * 这里守四件事：
 *
 * 1. **向量模型不出现在聊天模型那一组里**。它在聊天槽位上根本不能用，混在
 *    一排里会被当成「可以绑给正文生成的模型」。
 * 2. **两组各显示自己那套字段**。判断一个聊天模型看上下文与结构化输出，
 *    判断一个向量模型看维度与最大输入长度。字段错位等于这一页答不了
 *    「这个模型能不能用在这儿」。
 * 3. **卡跨 Provider，且卡上写着是哪个 Provider**。这一页是「我一共配了
 *    哪些模型」的总览；按当前 Provider 过滤会让用户看不到自己刚在另一个
 *    Provider 下加的模型，然后以为没保存成功。
 * 4. **没有向量模型时说的是降级，不是空状态**。embedding 是可选槽位，
 *    一个「还没有向量模型」的空盒子会让人以为知识库坏了。
 */
describe('聊天模型与嵌入模型分组', () => {
  it('向量模型只进嵌入组，不进聊天组', async () => {
    baseline({
      providers: [providerStub()],
      models: [
        modelStub({ model_config_id: 'chat', display_name: '聊天用的' }),
        modelStub({
          model_config_id: 'vec', display_name: '向量用的',
          wire_model_id: 'vec-wire-id', model_name: 'vec-wire-id',
          supports_embedding: true, embedding_dimensions: 1024, context_window: 8192,
        }),
      ],
    });
    renderPanel();
    await ready();

    const chat = within(modelsSection());
    expect(chat.getByText('聊天用的')).toBeTruthy();
    expect(chat.queryByText('向量用的')).toBeNull();

    const embedding = within(embeddingSection());
    expect(embedding.getByText('向量用的')).toBeTruthy();
    expect(embedding.queryByText('聊天用的')).toBeNull();
  });

  it('嵌入卡显示维度与最大输入长度，聊天卡显示上下文与结构化输出', async () => {
    baseline({
      providers: [providerStub()],
      models: [
        modelStub({ model_config_id: 'chat', display_name: '聊天用的', context_window: 200000 }),
        modelStub({
          model_config_id: 'vec', display_name: '向量用的',
          wire_model_id: 'vec-wire-id', model_name: 'vec-wire-id',
          supports_embedding: true, embedding_dimensions: 1024, context_window: 8192,
        }),
      ],
    });
    renderPanel();
    await ready();

    const chat = within(modelsSection());
    expect(chat.getByText('上下文')).toBeTruthy();
    expect(chat.getByText('结构化输出')).toBeTruthy();
    /* 聊天卡上不该有「维度」——那一格对它恒为空。 */
    expect(chat.queryByText('维度')).toBeNull();

    const embedding = within(embeddingSection());
    expect(embedding.getByText('维度')).toBeTruthy();
    expect(embedding.getByText('1,024')).toBeTruthy();
    expect(embedding.getByText('最大输入长度')).toBeTruthy();
    expect(embedding.getByText('8,192')).toBeTruthy();
  });

  it('维度没填时写「未填」，不显示成 0 也不留空', async () => {
    /*
     * 0 维是个不存在的取值，而空着会被读成读取失败。这两种误读都会让用户
     * 去查向量库，而真正要做的是回来把这个数填上——一致性校验要拿它和实测
     * 维度比，没填就永远比不出结果。
     */
    baseline({
      providers: [providerStub()],
      models: [modelStub({
        model_config_id: 'vec', display_name: '向量用的',
        supports_embedding: true, embedding_dimensions: null,
      })],
    });
    renderPanel();
    await ready();

    expect(within(embeddingSection()).getByText('未填')).toBeTruthy();
  });

  it('卡跨 Provider 全部显示，并各自写明提供商', async () => {
    baseline({
      providers: [
        providerStub({ provider_id: 'p1', display_name: '直连的' }),
        providerStub({ provider_id: 'p2', display_name: '走中转的' }),
      ],
      models: [
        modelStub({ model_config_id: 'a', provider_id: 'p1', display_name: '甲' }),
        modelStub({ model_config_id: 'b', provider_id: 'p2', display_name: '乙' }),
      ],
    });
    renderPanel();
    await ready();

    /*
     * 两张卡都在，尽管当前只选中了 p1。
     * 这是这一组最重要的一条：按 Provider 过滤时「乙」会消失，而用户刚刚才
     * 在 p2 下把它加出来。
     */
    const chat = within(modelsSection());
    expect(chat.getByText('甲')).toBeTruthy();
    expect(chat.getByText('乙')).toBeTruthy();
    expect(chat.getByText('直连的')).toBeTruthy();
    expect(chat.getByText('走中转的')).toBeTruthy();
  });

  it('取不到 Provider 名字时退回显示 id，不留空', async () => {
    baseline({
      providers: [providerStub({ provider_id: 'p1', display_name: '直连的' })],
      /* 这条模型挂在一个已经不在清单里的 Provider 上（刚被删）。 */
      models: [modelStub({ model_config_id: 'orphan', provider_id: 'p-gone', display_name: '孤儿' })],
    });
    renderPanel();
    await ready();

    expect(within(modelsSection()).getByText('p-gone')).toBeTruthy();
  });

  it('添加区顶部写明正在往哪个 Provider 里加，并带上它的 Base URL', async () => {
    /*
     * 这一页此前只拿得到 `hasProvider: boolean`——知道「有没有选」，不知道是哪个。
     * 于是「获取模型列表」拉的是谁的模型、下面那些 ID 属于谁、加完挂到哪儿，
     * 都要跳去「API 管理」才看得到。
     *
     * Base URL 一起显示，是因为多一截 `/v1` 会拼出 `/v1/v1/messages`（规格 25.1.1），
     * 而那个 404 通常被误读成「模型不存在」。
     */
    baseline({
      providers: [providerStub({
        provider_id: 'p1', display_name: '直连的', base_url: 'https://direct.example',
      })],
      models: [],
    });
    renderPanel();
    await ready();

    const addArea = within(document.getElementById('model-add')!);
    expect(addArea.getByText('https://direct.example')).toBeTruthy();
    /* 新建态给的是可切换的下拉，不是一行死文字——换 Provider 不必离开这一页。 */
    const pick = addArea.getByLabelText('选择要往哪个 Provider 里加模型') as HTMLSelectElement;
    expect(pick.value).toBe('p1');
  });

  it('编辑跨 Provider 的模型时，上下文写的是那条配置自己的归属', async () => {
    /*
     * 模型卡是跨 Provider 的总览，而 `beginEditModel` 不动 `selectedProviderId`
     * （动了会把用户正要往 A 里加模型的上下文换掉）。所以编辑 B 名下那条时，
     * 当前选中的仍然是 A——这一格必须反查被编辑那条自己的归属。
     *
     * 显示成 A 是最坏的一种错：这一格存在的理由正是回答「我在改哪个 Provider
     * 下的模型」，而错误答案看起来和正确答案一模一样。
     */
    baseline({
      providers: [
        providerStub({ provider_id: 'p1', display_name: '直连的' }),
        providerStub({
          provider_id: 'p2', display_name: '走中转的', base_url: 'https://relay.example',
        }),
      ],
      models: [modelStub({
        model_config_id: 'm2', provider_id: 'p2', wire_model_id: 'relay-model',
      })],
    });
    renderPanel();
    await ready();

    /* 默认选中第一个（p1 直连的），而要编辑的那条属于 p2。 */
    expect((screen.getByLabelText('选择要往哪个 Provider 里加模型') as HTMLSelectElement).value)
      .toBe('p1');

    fireEvent.click(screen.getByLabelText('编辑模型 relay-model'));

    const addArea = within(document.getElementById('model-add')!);
    expect(addArea.getByText('走中转的')).toBeTruthy();
    expect(addArea.queryByText('直连的')).toBeNull();
    /* 编辑态收起下拉：归属是既成事实，给下拉会让人以为能改。 */
    expect(addArea.queryByLabelText('选择要往哪个 Provider 里加模型')).toBeNull();
  });

  it('没有向量模型时说明是可选降级，并给出配置路径', async () => {
    baseline({
      providers: [providerStub()],
      models: [modelStub({ model_config_id: 'chat', display_name: '聊天用的' })],
    });
    renderPanel();
    await ready();

    const embedding = within(embeddingSection());
    /* 说的是「不绑也能用，只是没有语义检索」，不是「还没有向量模型」。 */
    expect(embedding.getByText(/知识库仍可导入并按标签检索/)).toBeTruthy();
    expect(embedding.getByText(/再到「模型路由」把它指给向量检索槽位/)).toBeTruthy();
  });

  it('「添加嵌入模型」会替用户预勾 embedding 能力', async () => {
    /*
     * 预勾那一下是这个入口的全部价值，所以要锁住。
     *
     * `supports_embedding` 决定一条配置能不能绑到向量检索槽位，而它在表单里
     * 只是「模型能力」下的第三个复选框。漏勾会建出一条绑不上槽位的配置，而且
     * 它不会出现在嵌入模型那一组里（那一组按 `supports_embedding` 过滤）——
     * 用户看到的是「我加了却没出现」，没有任何地方提示错在哪一步。
     */
    baseline({
      providers: [providerStub()],
      models: [modelStub({ model_config_id: 'chat', display_name: '聊天用的' })],
    });
    renderPanel();
    await ready();

    const embeddingCap = () => screen.getByLabelText(/embedding（向量化）/) as HTMLInputElement;
    expect(embeddingCap().checked).toBe(false);

    fireEvent.click(within(embeddingSection()).getByRole('button', { name: '添加嵌入模型' }));

    expect(embeddingCap().checked).toBe(true);
  });

  it('嵌入组画出 Embedding 服务对象的流程图，并写明它不是设定本身', async () => {
    /*
     * 这一屏最容易被误解的一处：用户会以为不配 embedding 设定就存不住。
     * 设定是 Canon，直接进上下文，与向量库无关。这个误解会让「语义检索不可用」
     * 被读成「我的设定丢了」。
     */
    baseline({
      providers: [providerStub()],
      models: [modelStub({
        model_config_id: 'vec', display_name: '向量用的', supports_embedding: true,
        embedding_dimensions: 1024,
      })],
    });
    renderPanel();
    await ready();

    const embedding = within(embeddingSection());
    expect(embedding.getByText('Embedding 用于知识库的语义检索，不是小说设定本身。')).toBeTruthy();
    expect(embedding.getByText('知识库资料')).toBeTruthy();
    expect(embedding.getByText('Agent 上下文')).toBeTruthy();
    expect(embedding.getByText(/它是 Canon，直接注入上下文/)).toBeTruthy();
    expect(embedding.getByText('服务：知识库语义检索')).toBeTruthy();
  });

  it('读取失败时先说 Key 没丢，并给重试；不叫用户重新添加', async () => {
    /*
     * 这一档的全部价值在措辞。用户看到「读不到模型配置」的第一反应是
     * 自己的 Key 和配置没了——而真相几乎总是这次请求没成功，本地那份还在。
     * 不先答这个问题，他会去重新添加，于是建出重复项。
     *
     * 所以这里断言的是三句话都在，而不只是「显示了一个错误」。
     */
    client.listProviders.mockRejectedValue(new Error('后端没起来'));
    client.listModels.mockResolvedValue([]);
    client.listCapabilityBindings.mockResolvedValue([]);
    client.listAgents.mockResolvedValue([]);
    client.listDiscoveredModels.mockResolvedValue([]);
    renderPanel();

    const section = within(modelsSection());
    expect(await section.findByText('读不到模型配置')).toBeTruthy();
    expect(section.getByText(/都在本地/)).toBeTruthy();
    expect(section.getByText('没有丢')).toBeTruthy();
    expect(section.getByText(/不要重新添加模型，否则可能建出重复项/)).toBeTruthy();
    /* 死胡同检查：错误态必须有出路。 */
    expect(section.getByRole('button', { name: '重试' })).toBeTruthy();
  });

  it('正在读取时画骨架卡，且骨架对读屏隐藏', async () => {
    /*
     * 骨架而不是一行「正在读取…」：这一区读完是一排卡片，用文字占位会在读完
     * 的瞬间整页重排，用户正要点的东西会在手指落下前移位。
     *
     * 同时骨架必须对读屏隐藏——它没有可读内容，念出来是一串空节点。
     */
    let release: (value: ProviderView[]) => void = () => {};
    client.listProviders.mockReturnValue(new Promise(resolve => { release = resolve; }));
    client.listModels.mockResolvedValue([]);
    client.listCapabilityBindings.mockResolvedValue([]);
    client.listAgents.mockResolvedValue([]);
    client.listDiscoveredModels.mockResolvedValue([]);
    const { container } = renderPanel();

    const skeletons = container.querySelectorAll('.mcard .skel');
    expect(skeletons.length).toBeGreaterThan(0);
    expect(container.querySelector('.mcards')?.getAttribute('aria-hidden')).toBe('true');

    /* 收尾：让挂载时那个请求落地，避免测试结束后还有未处理的状态更新。 */
    await act(async () => { release([]); });
  });

  it('推荐模板在模型管理页，不在模型路由页', async () => {
    /*
     * 稿 2321 把它放在 mpModels 里。位置本身就是内容：加完模型的下一步就是
     * 配槽位，模板正好接在「刚加了模型」后面。
     */
    baseline({
      providers: [providerStub()],
      models: [modelStub({ model_config_id: 'chat', display_name: '聊天用的' })],
    });
    renderPanel();
    await ready();

    expect(screen.getByRole('button', { name: '生成推荐' })).toBeTruthy();

    await goToPage('模型路由');
    expect(screen.queryByRole('button', { name: '生成推荐' })).toBeNull();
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

  /*
   * 主区顶部那条就绪自检抽成了 `ReadinessNote`。它与下面的「配置检查」卡
   * 分工不同：横幅是**告警**（现在能不能用），卡是**诊断**（哪一项不合格）。
   * 这一组守的就是这个分工，以及抽出去换来的三件事。
   */
  describe('顶部生成准备清单', () => {
    it('加载中不画横幅，只有配置检查卡说正在读', async () => {
      baseline();
      renderPanel(false, { readiness: null, readinessLoading: true });
      expect(await screen.findByText('模型状态检查中…')).toBeTruthy();
      /*
        原先 `readiness === null` 与「正在读」不可分，于是每次打开这一页都
        先闪一条横幅再消失——用户学会的是「顶部那条不用看」。
      */
      expect(screen.queryByText(/无法确认就绪状态/)).toBeNull();
    });

    it('读不到状态时只说不要假设正常，失败原因交给配置检查卡', async () => {
      baseline();
      renderPanel(false, { readiness: null, readinessError: 'HTTP 401' });
      expect(await screen.findByText('暂时无法确认生成准备')).toBeTruthy();
      expect(screen.queryByText('生成准备已完成')).toBeNull();
      /*
        同一句话在一屏里出现两遍，用户会去找两者的差别——而并没有差别。
        失败原因归 ConfigCheck 一处，这里只留告警。
      */
      expect(screen.getAllByText(/这是后端连接问题，不是模型配置问题/).length).toBe(1);
    });

    it('绑定问题按错误呈现，与 Provider 问题分开', async () => {
      /*
        「绑定问题」表示界面显示已配置但实际不会生效（例如 embedding 槽位绑着
        一条没勾「支持 embedding」的模型），比「还没配」更需要立刻处理，
        所以用 error-note 而不是 warning。

        与 provider_issues 分开呈现是因为两者要去的页面不同：一个改 Provider
        卡片，一个改槽位下拉。合成一句用户只知道「有问题」。
      */
      baseline();
      renderPanel(false, {
        readiness: {
          ready: true, unbound_required_slots: [], unbound_optional_slots: [],
          blocked_features: [], degraded_features: [], provider_issues: [],
          binding_issues: ['槽位「embedding」绑的模型「some-chat-model」没有勾选「支持 embedding」，向量检索不会生效。'],
        },
      });

      const note = await screen.findByText(/没有勾选「支持 embedding」/);
      expect(note.textContent).toContain('绑定问题');
      expect(note.className).toContain('error-note');
    });

    it('未绑定用途给出数量和可到达的配置入口', async () => {
      baseline({ models: [modelStub()] });
      renderPanel();
      const step = await within(screen.getByRole('region', { name: '生成准备清单' }))
        .findByRole('button', { name: /分配写作用途/ });
      await waitFor(() => expect(step.textContent).toContain('1 项未绑定'));
      fireEvent.click(step);
      expect(await screen.findByRole('heading', { name: '模型路由' })).toBeTruthy();
      expect(screen.getAllByText(SLOT_LABELS.setting_structuring).length).toBeGreaterThan(0);
    });

    it('一个模型都没有时走首次启动那一档', async () => {
      baseline({ models: [] });
      renderPanel();
      /*
        判据是模型数，不是「未绑定数 == 7」：写死那个数字会在槽位数变化时
        变成一条永不出现的分支，而那时它恰恰最该出现。
      */
      expect(await screen.findByText('下一步：连接服务')).toBeTruthy();
      const checklist = within(screen.getByRole('region', { name: '生成准备清单' }));
      expect(checklist.getByRole('button', { name: /选择模型/ }).textContent).toContain('待添加');
      fireEvent.click(checklist.getByRole('button', { name: '继续配置' }));
      expect(await screen.findByLabelText('Provider 名称')).toBeTruthy();
    });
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

  /*
   * 本机无鉴权端点（Ollama / llama.cpp / LM Studio 之类）不需要 API Key。
   * 把它算成待办会让这份清单永远清不空 —— 而清不空的清单等于没有清单，
   * 用户会连真的问题一起忽略。
   *
   * 判据读后端下发的 requires_api_key，前端刻意不照 base_url 自己判：
   * 同一条规则两份实现，分叉那天的表现是「后端放行、前端置灰」。
   */
  it('本机无鉴权 Provider 不算缺 Key', async () => {
    baseline({
      providers: [providerStub({
        base_url: 'http://127.0.0.1:11434',
        has_api_key: false,
        requires_api_key: false,
        last_test_success: true,
      })],
    });
    renderPanel();

    expect(await screen.findByText(/1 个，均已就绪/)).toBeTruthy();
    expect(screen.queryByText(/都没有配置 API Key/)).toBeNull();
  });

  it('需要 Key 却没填的仍然点出来，并指名是哪个', async () => {
    baseline({
      providers: [
        providerStub({
          provider_id: 'p-local', display_name: '本机嵌入',
          base_url: 'http://127.0.0.1:11434',
          has_api_key: false, requires_api_key: false, last_test_success: true,
        }),
        providerStub({
          provider_id: 'p-remote', display_name: '远端站点',
          has_api_key: false, requires_api_key: true,
        }),
      ],
    });
    renderPanel();

    /*
     * 指名是哪个 Provider，而不是只报个数：这一页可以有好几个 Provider，
     * 「1 个还缺 Key」不告诉用户该去点哪一行。
     */
    const row = await screen.findByText(/还缺 API Key/);
    expect(row.textContent).toContain('远端站点');
    expect(row.textContent).not.toContain('本机嵌入');
  });
});

describe('云端传输告知', () => {
  it('未同意时给出同意按钮并说明后果', async () => {
    baseline();
    renderPanel(false);
    await goToPage('云端传输告知');
    expect(await screen.findByRole('button', { name: '我已知悉并同意云端传输' })).toBeTruthy();
    expect(screen.getByText(/不会静默发送/)).toBeTruthy();
  });

  it('已同意时给出撤回按钮', async () => {
    baseline();
    renderPanel(true);
    await goToPage('云端传输告知');
    expect(await screen.findByRole('button', { name: '撤回云端传输同意' })).toBeTruthy();
  });

  /*
    缺陷 B2：把设置打开不等于把用户送到那个控件跟前。

    同意区段常驻在整屏最底部（在当前页内容之下），而面板默认落在模型管理页。
    于是拦截提示说「去设置同意云端传输」，用户点开设置看到的是一屏模型列表，
    那枚同意钮在 2551px 之外——实测要往下滚整整一屏半才看得见。

    所以「带 consent 目标打开」这件事必须落到焦点上：滚动在 jsdom 里没有实现
    （`scrollIntoView` 不存在，所以生产代码用可选调用），但焦点有，而焦点
    恰好是这里更强的那一半——它同时保证了键盘用户不用 Tab 穿过整屏表单。
  */
  it('带 consent 目标打开时，焦点直接落在同意按钮上', async () => {
    baseline();
    renderPanel(false, { focus: 'consent' });

    const grant = await screen.findByRole('button', { name: '我已知悉并同意云端传输' });
    await waitFor(() => expect(document.activeElement).toBe(grant));
  });

  it('已同意时带 consent 目标打开，焦点落在撤回按钮上', async () => {
    baseline();
    renderPanel(true, { focus: 'consent' });

    // 已同意的那一档渲染的是撤回钮。目标是「同意这件事」的控件，不是某个按钮名。
    const revoke = await screen.findByRole('button', { name: '撤回云端传输同意' });
    await waitFor(() => expect(document.activeElement).toBe(revoke));
  });

  it('不带目标打开时不抢焦点，用户在自己浏览设置', async () => {
    baseline();
    renderPanel(false);

    expect(await screen.findByRole('heading', { name: '模型管理' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '我已知悉并同意云端传输' })).toBeNull();
    await goToPage('云端传输告知');
    const grant = await screen.findByRole('button', { name: '我已知悉并同意云端传输' });
    /*
      反向守卫：顶栏那枚齿轮进来的用户没有被任何东西拦住，
      把他的焦点拽到最底部的同意钮上等于替他决定要看哪里。
    */
    expect(document.activeElement).not.toBe(grant);
  });

  it('带 assignment 目标打开时落在模型路由页，不是模型管理页', async () => {
    baseline();
    renderPanel(true, { focus: 'assignment' });

    /*
      槽位未绑定那一档的落点。默认页是模型管理，绑定槽位的控件在模型路由页——
      两页都在设置里，但点「去设置」的人要的是后者。
    */
    expect(await screen.findByRole('heading', { name: '模型路由' })).toBeTruthy();
  });
});

describe('缺价定位', () => {
  it('从调用统计直接打开指定模型价格，保留跨服务商归属并允许明确免费', async () => {
    const missing = modelStub({ model_config_id: 'm2', provider_id: 'p2', display_name: '待补价模型', price_output_per_1m: 2 });
    baseline({
      providers: [providerStub(), providerStub({ provider_id: 'p2', display_name: '另一服务商' })],
      models: [modelStub({ price_input_per_1m: 1, price_output_per_1m: 1 }), missing],
    });
    client.updateModel.mockResolvedValue({ ...missing, price_input_per_1m: 0 });
    const usageSpy = vi.spyOn(inspectorClient, 'fetchUsageSummary').mockResolvedValue({
      project_id: null, run_count: 1, input_tokens: 100, output_tokens: 40, total_tokens: 140,
      cached_tokens: 0, cost: 0, cost_is_partial: true, runs_without_cost: 1,
      retry_count: 0, failed_runs: 0, first_run_at: null, last_run_at: null,
      by_agent: [], by_day: [], recent_runs: [], message: '有一次调用未计价。',
    });
    try {
      renderPanel(true, { focus: 'usage' });
      fireEvent.click(await screen.findByRole('button', { name: '配置 待补价模型 的价格' }));
      const input = await screen.findByRole('spinbutton', { name: '输入价格' });
      await waitFor(() => expect(document.activeElement).toBe(input));
      expect((screen.getByLabelText('显示名称（仅界面显示，不参与请求）') as HTMLInputElement).value).toBe('待补价模型');
      fireEvent.change(input, { target: { value: '0' } });
      fireEvent.click(screen.getByRole('button', { name: '保存修改' }));
      await waitFor(() => expect(client.updateModel).toHaveBeenCalledWith('m2', expect.objectContaining({
        price_input_per_1m: 0, price_output_per_1m: 2,
      })));
      expect(client.createModel).not.toHaveBeenCalled();
    } finally {
      usageSpy.mockRestore();
    }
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

it('同一模型的问题合并后可直达能力字段，勾选前不会取消阻断', async () => {
  baseline({ providers: [providerStub()], models: [modelStub({ supports_structured: false })] });
  const issue = '模型未声明结构化输出支持。';
  const operation = (agent: string) => ({
    ready: false, requires_cloud_consent: true, issues: [issue],
    consumers: [{ agent_id: agent, model_config_id: 'm1', wire_model_id: 'real-wire-id', is_local: false }],
    issue_details: [{ agent_id: agent, model_config_id: 'm1', message: issue }],
  });
  renderPanel(false, { readiness: { ...readiness, operations: {
    chapter_generate: operation('reviewer_editor'), setting_structuring: operation('setting_structurer'),
  } } });
  expect(await screen.findByText('正文模型 · 影响 2 项用途')).toBeTruthy();
  expect(screen.getAllByText(issue)).toHaveLength(1);
  expect(screen.queryByRole('dialog', { name: '模型配置表单' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '检查模型能力' }));
  const checkbox = screen.getByRole<HTMLInputElement>('checkbox', { name: /结构化输出（JSON）/ });
  expect(checkbox.checked).toBe(false);
  expect(document.activeElement).toBe(checkbox);
  expect(client.updateModel).not.toHaveBeenCalled();
});

it('侧栏保存失败保留输入和原因，Escape 只收起表单', async () => {
  baseline({ providers: [providerStub()], models: [modelStub()] });
  client.updateModel.mockRejectedValue(new Error('写入失败，请稍后重试'));
  renderPanel();
  fireEvent.click(await screen.findByRole('button', { name: '编辑模型 real-wire-id' }));
  const dialog = screen.getByRole('dialog', { name: '模型配置表单' });
  const name = within(dialog).getByLabelText('显示名称（仅界面显示，不参与请求）');
  fireEvent.change(name, { target: { value: '保留的模型名称' } });
  fireEvent.click(within(dialog).getByRole('button', { name: '保存修改' }));
  expect(await within(dialog).findByText(/写入失败，请稍后重试/)).toBeTruthy();
  expect((name as HTMLInputElement).value).toBe('保留的模型名称');
  fireEvent.keyDown(dialog, { key: 'Escape' });
  expect(screen.queryByRole('dialog', { name: '模型配置表单' })).toBeNull();
  expect(screen.getByRole('heading', { name: '模型管理' })).toBeTruthy();
});
