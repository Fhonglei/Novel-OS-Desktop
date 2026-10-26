/**
 * 模型设置面板。
 *
 * ## 这一屏为什么重做
 *
 * 上一版是一个大弹窗铺满平铺表单：Provider、模型、槽位、Agent 四组表单
 * 并排放着，没有顺序，也没有结论。用户看不出先做哪一步、现在缺什么、
 * 连接测试到底在测哪个模型。本轮的 503 故障有一半来自这个界面：
 *   - 模型 ID 是自由文本框，用户手输了显示名「Claude Opus 5」；
 *   - 连接测试不传 model_config_id，后端取「第一个启用的模型」，
 *     于是「测试通过」和「他要用的那个模型可用」是两件事。
 *
 * 现在按操作顺序分页：
 *   Provider 与凭据 → 获取模型列表并选择 → 该 Provider 下的模型
 *   → 连接测试 → 槽位与 Agent 绑定 → 记忆系统 → 配置检查 → 云端传输告知
 *
 * 记忆系统单独一页而不是并进绑定矩阵：embedding 的判断依据与聊天模型完全
 * 不同（只看维度与最大输入长度），且换模型要重建向量库。
 *
 * ## 外壳与类名一律取设计稿的（`#scrModels`）
 *
 * 此前这一屏自带整套模态外壳：`settings-backdrop` / `settings-panel` /
 * `settings-header` / `settings-scroll` / `settings-actionbar`，且自己
 * `role="dialog" aria-modal`。于是全项目有三套覆盖层外壳——设计稿的
 * `.ov-*`、`OverlayHost` 的一套、还有这一套——三者的标题行高度、底色、
 * 内边距各不相同，切到这一屏时整个头部会跳一下。
 *
 * 现在它只渲染内容，外壳交给 `OverlayHost`（那里已经照 `.ov-h` 搭好了
 * 图标 + 页名 + 竖线 + 工作对象 + 右端状态 + 关闭）。`open` / `onClose`
 * 两个 prop 一并去掉：覆盖层由 `OverlayRouter` 按 view 装卸，组件在场
 * 就等于它可见，再留一个 `open` 只是多一个会和真实显隐不同步的状态。
 *
 * 分段用设计稿的 `.sec` / `.sec-h` / `.sec-desc`，不再用自造的
 * `.section-card` / `.section-head` / `.section-body`。段前的数字圆标
 * （① ② ③）一并去掉：设计稿没有，而且它暗示「必须按序做完」，
 * 实际上这八页是可以任意顺序来回改的。
 *
 * 「添加模型」「测试全部」这类动作放在页标题右侧（设计稿 `.ov-hd .acts`），
 * 不再堆在底部动作条里——底部那条离用户正在看的内容有一整屏远。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';
import { BindingMatrix } from '@/features/settings/BindingMatrix';
import { AssistantModelBinding } from '@/features/settings/AssistantModelBinding';
import { ConfigCheck } from '@/features/settings/ConfigCheck';
import { MemorySection } from '@/features/settings/MemorySection';
import { MemoryModelBindings } from '@/features/settings/MemoryModelBindings';
import { FallbackPage } from '@/features/settings/FallbackPage';
import { ModelCenterRail } from '@/features/settings/ModelCenterRail';
import { ModelSetupChecklist } from '@/features/settings/ModelSetupChecklist';
import { SLOT_ORDER } from '@/features/settings/slots';
import { modelTestKey, type ModelConnectionTest } from '@/features/settings/modelConnectionTests';
import { TemplatePanel } from '@/features/settings/TemplatePanel';
import type { SlotRecommendation } from '@/features/settings/recommendedTemplate';
import {
  DEFAULT_MODEL_CENTER_PAGE, pageMetaOf, type ModelCenterPage,
} from '@/features/settings/modelCenterPages';
import { RedlinePage } from '@/features/settings/RedlinePage';
import { UsagePage } from '@/features/settings/UsagePage';
import { EMPTY_MODEL_FORM, ModelSection, parseExtraBody, type ModelFormState } from '@/features/settings/ModelSection';
import {
  EMPTY_PROVIDER_FORM, IMPLEMENTED_PROVIDER_TYPES, ProviderSection,
  type ProviderFormState,
} from '@/features/settings/ProviderSection';
import {
  bindAgent, bindCapabilitySlot, createModel, createProvider, deleteModel, deleteProvider,
  discoverModels, listAgents, listCapabilityBindings, listDiscoveredModels, listModels,
  listProviders, testProvider, updateModel, updateProvider,
} from '@/services/modelsClient';
import { fetchUsageSummary } from '@/services/inspectorClient';
import type { UsageSummary } from '@/types/inspector';
import type {
  AgentModelStatus, CapabilityBinding, CapabilitySlot, ConnectionTestResult,
  DiscoveredModel, ModelConfig, ProviderView, ReadinessReport,
} from '@/types/models';
import type { SettingsFocus } from '@/types/ui';

import '@/styles/model-setup.css';

interface ModelSettingsPanelProps {
  readiness: ReadinessReport | null;
  readinessLoading?: boolean;
  readinessError?: string | null;
  onRefreshReadiness: () => Promise<void>;
  /** 槽位或 Agent 绑定变化后同步刷新 AI Studio 的 provider_type，避免陈旧值。 */
  onRefreshStudioProvider: () => Promise<void>;
  consented: boolean;
  onGrantConsent: () => void;
  onRevokeConsent: () => void;
  /** 红线管理页要的：红线是项目级 bible 资产，不是全局配置。 */
  projectId: string;
  /** 红线的增删改回设定页做（理由见 RedlinePage.tsx 文件头）。 */
  onOpenBibleRedlines: () => void;
  /**
   * 打开时要落在哪个控件上。`null` = 用户自己进来浏览，不抢焦点。
   *
   * 拦截提示（`InterceptBar`）带进来的。「把设置打开」不等于「把用户送到
   * 那个控件跟前」：云端传输告知那一段常驻在当前页内容的最下面，而面板
   * 默认落在模型管理页——实测那枚同意钮在 y=2551，要往下滚一屏半才看得见。
   * 于是提示说得对、去处也对，用户仍然到不了（缺陷 B2）。
   */
  focus?: SettingsFocus | null;
}

export function ModelSettingsPanel({
  readiness, readinessLoading = false, readinessError = null,
  onRefreshReadiness, onRefreshStudioProvider, consented, onGrantConsent, onRevokeConsent,
  projectId, onOpenBibleRedlines, focus = null,
}: ModelSettingsPanelProps) {
  const [providers, setProviders] = useState<ProviderView[]>([]);
  const [models, setModels] = useState<ModelConfig[]>([]);
  const [bindings, setBindings] = useState<CapabilityBinding[]>([]);
  const [agents, setAgents] = useState<AgentModelStatus[]>([]);
  const [selectedProviderId, setSelectedProviderId] = useState('');

  const [providerForm, setProviderForm] = useState<ProviderFormState>(EMPTY_PROVIDER_FORM);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [providerFormOpen, setProviderFormOpen] = useState(false);
  const [modelForm, setModelForm] = useState<ModelFormState>(EMPTY_MODEL_FORM);
  /**
   * 正在编辑的模型配置 id。`null` = 新建。
   *
   * 与 Provider 那边的 `editingId` 分开存：两段表单在同一屏上可以各自处于
   * 不同状态（改着一个 Provider 的同时点开一个模型来看），共用一个变量
   * 会让点开其中一个把另一个也切进编辑态。
   */
  const [editingModelId, setEditingModelId] = useState<string | null>(null);
  const [modelFormOpen, setModelFormOpen] = useState(false);
  const [priceFocusId, setPriceFocusId] = useState<string | null>(null);
  const [capabilityFocusId, setCapabilityFocusId] = useState<string | null>(null);
  useEffect(() => {
    if (!modelFormOpen || !capabilityFocusId || capabilityFocusId !== editingModelId) return;
    const control = document.getElementById('model-structured-capability');
    control?.scrollIntoView?.({ block: 'center' });
    control?.focus();
  }, [modelFormOpen, capabilityFocusId, editingModelId]);

  const [discovered, setDiscovered] = useState<DiscoveredModel[]>([]);
  const [discoverLoading, setDiscoverLoading] = useState(false);
  const [discoverError, setDiscoverError] = useState<string | null>(null);
  const [discoverFetched, setDiscoverFetched] = useState(false);

  const [testTargetId, setTestTargetId] = useState('');
  const [connectionTests, setConnectionTests] = useState<Record<string, ModelConnectionTest>>({});
  const [testingTarget, setTestingTarget] = useState<{ providerId: string; wireModelId: string } | null>(null);
  const [testing, setTesting] = useState(false);
  const testInProgress = useRef(false);
  const providerConfigVersions = useRef<Record<string, number>>({});

  /**
   * 「测试全部」的进度与逐条结果。
   *
   * 不复用 `testResult`（那是单个模型的结论）：批量测的价值全在「哪几个过了、
   * 哪几个没过」，只留最后一个结果等于把前面几条的答案扔了。
   *
   * `done` 单独记而不是用 `results.length`：一条测完就更新一次，
   * 用户能看着它往前走——串行发 N 次上游请求可能要几十秒，
   * 一个不动的「正在测试…」会让人以为卡死了。
   */
  const [batch, setBatch] = useState<{
    providerId: string;
    providerName: string;
    total: number;
    done: number;
    results: { model: ModelConfig; result: ConnectionTestResult | null; error: string | null }[];
  } | null>(null);

  const [notice, setNotice] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [configurationError, setConfigurationError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [page, setPage] = useState<ModelCenterPage>(DEFAULT_MODEL_CENTER_PAGE);
  /**
   * 同意区段那枚按钮。同意 / 撤回共用同一个 ref：同一时刻只渲染其中一个，
   * 拦截提示要落的是「同意这件事」的控件，不是某个按钮名。
   */
  const consentActionRef = useRef<HTMLButtonElement | null>(null);
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [usageLoading, setUsageLoading] = useState(false);
  const [usageError, setUsageError] = useState<string | null>(null);
  const pageMeta = pageMetaOf(page);

  /**
   * 本月用量。
   *
   * 左栏底部与「调用统计」页共用同一份数据，所以取一次放在这里，
   * 不由两处各取——两份会在刷新时刻不同而显示不同的数字。
   *
   * 不带 project_id：模型中心是全局配置，用量也按全局算。
   */
  const loadUsage = useCallback(async () => {
    setUsageLoading(true);
    try {
      setUsage(await fetchUsageSummary());
      setUsageError(null);
    } catch (error) {
      setUsageError(messageOf(error, '读取用量统计失败。'));
    } finally {
      setUsageLoading(false);
    }
  }, []);

  const bindingsBySlot = useMemo(
    () => new Map(bindings.map(binding => [binding.capability_slot, binding])),
    [bindings],
  );
  const unboundRequired = useMemo(
    () => new Set(readiness?.unbound_required_slots ?? []),
    [readiness],
  );
  /* 未实现的 Agent 不计入「N 个 Agent」：绑了也不会生效，算进来会让人以为漏配了。 */
  const implementedCount = agents.filter(agent => agent.implemented).length;
  const plannedCount = agents.length - implementedCount;
  const providerModels = useMemo(
    () => models.filter(model => model.provider_id === selectedProviderId),
    [models, selectedProviderId],
  );
  const testable = useMemo(
    () => providerModels.filter(model => model.enabled),
    [providerModels],
  );
  const selectedProviderRef = useRef(selectedProviderId);
  selectedProviderRef.current = selectedProviderId;
  /*
    「正在编辑哪条」的同步镜像。除了渲染时跟上 state，进入/退出编辑时也要**当场**写：
    模型列表加载完的那次渲染会排上「切服务商清空表单」的 effect，而 React 处理
    下一次点击前会先跑掉排队的 effect。用户恰在此时点了「配置价格」，effect
    读到的 ref 还是渲染前的 null，就把刚填好的编辑表单清空了（本机约 1/8 复现，
    CI 上随机红过）。只靠渲染时同步，ref 总比 state 慢一拍。
  */
  const editingModelRef = useRef(editingModelId);
  editingModelRef.current = editingModelId;
  function setEditing(id: string | null) {
    editingModelRef.current = id;
    setEditingModelId(id);
  }

  async function reload() {
    setLoading(true);
    try {
      const [nextProviders, nextModels, nextBindings, nextAgents] = await Promise.all([
        listProviders(), listModels(), listCapabilityBindings(), listAgents(),
      ]);
      setProviders(nextProviders);
      setModels(nextModels);
      setBindings(nextBindings);
      setAgents(nextAgents);
      setConfigurationError(null);
      setErrorMessage(null);
      // 没选过就自动选第一个：这一屏所有后续步骤都以「当前 Provider」为轴。
      setSelectedProviderId(current => current
        || (nextProviders.length > 0 ? nextProviders[0]!.provider_id : ''));
    } catch (error) {
      setConfigurationError(messageOf(error, '读取模型设置失败。'));
      setErrorMessage(messageOf(error, '读取模型设置失败。'));
    } finally {
      setLoading(false);
    }
  }

  /*
    挂载即读。以前这里是 `if (open) …`，因为面板常驻在树上、由 open 控制
    显隐；现在覆盖层由 OverlayRouter 按 view 装卸，组件在场就等于它可见，
    再留一个 open 只是多一个可能和真实显隐不同步的状态。
  */
  useEffect(() => { void reload(); }, []);

  /*
    拦截提示带进来的落点。面板默认停在模型管理页，而云端传输告知那一段
    常驻在当前页内容的最下面——只把设置打开，用户看到的是一屏模型列表，
    那枚同意钮在 2551px 之外（缺陷 B2）。

    两档处理：
      - assignment：切到模型路由页。绑定槽位的控件就在那一页顶部，
        切页本身就是落点，不必再抢焦点。
      - consent：切到唯一的云端传输告知页，再把焦点放到同意按钮上。
        滚动在 jsdom 里没有实现（`scrollIntoView`
        不存在），所以可选调用——测试验的是焦点，那才是键盘用户真正
        用得到的一半。
    `null` 表示用户自己进来浏览，不抢任何东西。
  */
  useEffect(() => {
    if (focus === 'assignment' || focus === 'usage' || focus === 'memory' || focus === 'consent') {
      setPage(focus);
    }
  }, [focus]);

  useEffect(() => {
    if (focus !== 'consent' || page !== 'consent') return;
    /*
      OverlayHost 打开时会把焦点移进对话框（`panelRef.current?.focus()`），
      而 React 的 effect 是子先父后——我们这一帧先跑、它后跑，会把刚放上
      同意钮的焦点抢走。microtask 排到这一轮 effect 全部跑完再执行，
      落点才能压过外壳。jsdom 没有 OverlayHost 时 microtask 仍然会落到
      同一枚按钮上，测试不受影响。
    */
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) return;
      const target = consentActionRef.current;
      target?.scrollIntoView?.({ behavior: 'smooth', block: 'center' });
      target?.focus();
    });
    return () => { cancelled = true; };
  }, [focus, page]);

  useEffect(() => {
    if (page !== 'models' || priceFocusId === null || editingModelId !== priceFocusId) return;
    const input = document.getElementById('model-price-input') as HTMLInputElement | null;
    input?.scrollIntoView?.({ block: 'center' });
    input?.focus();
  }, [page, priceFocusId, editingModelId]);

  // 用量与模型配置分开取：它查的是 agent_runs，与 providers/models 无关，
  // 且失败时不该让整屏配置读不出来。
  useEffect(() => { void loadUsage(); }, [loadUsage]);

  // 切服务商时清空发现列表；连接测试结果按对象独立保留。
  useEffect(() => {
    setDiscovered([]);
    setDiscoverLoading(false);
    setDiscoverError(null);
    setDiscoverFetched(false);
    if (editingModelRef.current === null) setModelForm(EMPTY_MODEL_FORM);
    setTestTargetId('');
    if (!selectedProviderId) return;
    let active = true;
    // 读缓存列表，纯读库不发上游请求。有缓存就先让用户能选。
    void listDiscoveredModels(selectedProviderId).then(items => {
      if (!active) return;
      if (items.length > 0) {
        setDiscovered(items);
        setDiscoverFetched(true);
      }
    }).catch(() => {
      // 缓存读不到不是错误路径：用户点「获取模型列表」仍能重新拉。
    });
    return () => { active = false; };
  }, [selectedProviderId]);

  useEffect(() => {
    // 测试目标默认指向第一个启用的模型，但必须显式展示是哪一个。
    setTestTargetId(current => (current && testable.some(item => item.model_config_id === current))
      ? current
      : (testable[0]?.model_config_id ?? ''));
  }, [testable]);

  async function refreshAll() {
    await reload();
    await onRefreshReadiness();
    await onRefreshStudioProvider();
  }

  /** 统一的写操作外壳：置忙、清错、报错、收尾刷新。 */
  async function mutate(label: string, action: () => Promise<string | null>) {
    let saved = false;
    setBusy(true);
    setErrorMessage(null);
    try {
      const message = await action();
      saved = true;
      if (message) setNotice(message);
      await refreshAll();
    } catch (error) {
      setErrorMessage(messageOf(error, `${label}失败。`));
    } finally {
      setBusy(false);
    }
    return saved;
  }

  async function submitProvider(event: React.FormEvent) {
    event.preventDefault();
    if (!IMPLEMENTED_PROVIDER_TYPES.includes(providerForm.providerType)) {
      setErrorMessage('该 Provider 类型尚未实现适配器，无法保存。请选择已支持的类型。');
      return;
    }
    const apiKey = providerForm.apiKey;
    try {
      const saved = await mutate('保存 Provider', async () => {
        if (editingId !== null) {
          await updateProvider(editingId, {
            display_name: providerForm.displayName,
            base_url: providerForm.baseUrl,
            ...(apiKey ? { api_key: apiKey } : {}),
            enabled: providerForm.enabled,
          });
          // 地址或凭据可能已变化，旧的连接测试不能替新配置作结论。
          providerConfigVersions.current[editingId] = (providerConfigVersions.current[editingId] ?? 0) + 1;
          setBatch(current => current?.providerId === editingId ? null : current);
          setConnectionTests(current => Object.fromEntries(Object.entries(current)
            .filter(([, item]) => item.providerId !== editingId)));
          return 'Provider 已保存。';
        }
        const created = await createProvider({
          display_name: providerForm.displayName,
          provider_type: providerForm.providerType,
          base_url: providerForm.baseUrl,
          ...(apiKey ? { api_key: apiKey } : {}),
          enabled: providerForm.enabled,
        });
        setSelectedProviderId(created.provider_id);
        return 'Provider 已添加。接着获取它的模型列表。';
      });
      if (saved) {
        setEditingId(null);
        setProviderForm(EMPTY_PROVIDER_FORM);
        setProviderFormOpen(false);
      }
    } finally {
      // 明文 Key 到达请求体后立即清理，不持久化、不记录、不回显（规格 19.1）。
      setProviderForm(current => ({ ...current, apiKey: '' }));
    }
  }

  async function runDiscover() {
    if (!selectedProviderId) return;
    const providerId = selectedProviderId;
    setDiscoverLoading(true);
    setDiscoverError(null);
    try {
      const result = await discoverModels(providerId);
      if (selectedProviderRef.current !== providerId) return;
      setDiscoverFetched(true);
      setDiscovered(result.models);
      if (result.success) {
        setNotice(`已从上游取回 ${result.models.length} 个可用模型 ID。`);
      } else {
        // 失败返回 200 + success=false，要展示原因并保留手动通道。
        setDiscoverError(describeFailure(result.message, result.http_status, result.request_url));
      }
    } catch (error) {
      if (selectedProviderRef.current !== providerId) return;
      setDiscoverError(messageOf(error, '请求模型列表时出错。'));
    } finally {
      if (selectedProviderRef.current === providerId) setDiscoverLoading(false);
    }
  }

  /**
   * 把一条已保存的配置读回表单。
   *
   * wire ID 放进 `manualWireModelId` 而不是 `wireModelId`：后者的语义是
   * 「从上游列表里选中的那一项」，而列表可能根本没拉过（编辑不需要拉），
   * 塞进去会让选择器显示一个它自己列表里不存在的选中值。
   * 编辑态两个字段都只用于只读显示，放哪个都不会发出去，
   * 但语义得对——下一个人会按语义读它。
   */
  function beginEditModel(model: ModelConfig) {
    setCapabilityFocusId(null);
    setPriceFocusId(null);
    setModelFormOpen(true);
    setEditing(model.model_config_id);
    setModelForm({
      wireModelId: '',
      manualWireModelId: model.wire_model_id,
      displayName: model.display_name ?? '',
      contextWindow: String(model.context_window),
      maxOutputTokens: model.max_output_tokens === null ? '' : String(model.max_output_tokens),
      supportsStructured: model.supports_structured,
      supportsStreaming: model.supports_streaming,
      structuredOutputMode: model.structured_output_mode ?? 'json_schema',
      completionTransport: model.completion_transport ?? 'default',
      supportsEmbedding: model.supports_embedding,
      embeddingDimensions: model.embedding_dimensions === null
        ? '' : String(model.embedding_dimensions),
      priceInput: model.price_input_per_1m === null ? '' : String(model.price_input_per_1m),
      priceOutput: model.price_output_per_1m === null ? '' : String(model.price_output_per_1m),
      extraBody: model.extra_body === null ? '' : JSON.stringify(model.extra_body, null, 2),
    });

  }

  function cancelEditModel() {
    setEditing(null);
    setModelFormOpen(false);
    setModelForm(EMPTY_MODEL_FORM);
    setPriceFocusId(null);
  }

  async function submitModel(event: React.FormEvent) {
    event.preventDefault();
    /*
      编辑态走 PATCH，不走 POST。分支放在这里而不是拆成两个函数：
      表单只有一份，提交路径拆开就会有一边漏掉新加的字段
      （能力那三个开关就是这么漏了很久的——它们在 state 里、在请求体里，
      但界面上一个输入都没有）。
    */
    if (editingModelId !== null) {
      await mutate('保存模型配置', async () => {
        const extraBody = parseExtraBody(modelForm.extraBody);
        await updateModel(editingModelId, {
          display_name: modelForm.displayName || null,
          context_window: Number(modelForm.contextWindow),
          max_output_tokens: modelForm.maxOutputTokens ? Number(modelForm.maxOutputTokens) : null,
          supports_structured: modelForm.supportsStructured,
          supports_streaming: modelForm.supportsStreaming,
          structured_output_mode: modelForm.structuredOutputMode,
          completion_transport: modelForm.completionTransport,
          supports_embedding: modelForm.supportsEmbedding,
          embedding_dimensions: modelForm.embeddingDimensions
            ? Number(modelForm.embeddingDimensions) : null,
          price_input_per_1m: modelForm.priceInput.trim() === '' ? null : Number(modelForm.priceInput),
          price_output_per_1m: modelForm.priceOutput.trim() === '' ? null : Number(modelForm.priceOutput),
          // 总是带上：清空文本框就是要清除，与其它可空字段的写法一致。
          extra_body: extraBody,
        });
        setEditing(null);
        setModelForm(EMPTY_MODEL_FORM);
        setModelFormOpen(false);
        return '模型配置已更新。';
      });
      return;
    }
    const fromList = modelForm.wireModelId !== '';
    const wireModelId = fromList ? modelForm.wireModelId : modelForm.manualWireModelId.trim();
    if (!selectedProviderId || wireModelId === '') return;
    await mutate('添加模型配置', async () => {
      const extraBody = parseExtraBody(modelForm.extraBody);
      await createModel({
        provider_id: selectedProviderId,
        wire_model_id: wireModelId,
        display_name: modelForm.displayName || null,
        discovered_from: fromList ? 'provider_listing' : 'manual',
        context_window: Number(modelForm.contextWindow),
        max_output_tokens: modelForm.maxOutputTokens ? Number(modelForm.maxOutputTokens) : null,
        supports_structured: modelForm.supportsStructured,
        supports_streaming: modelForm.supportsStreaming,
        structured_output_mode: modelForm.structuredOutputMode,
        completion_transport: modelForm.completionTransport,
        supports_embedding: modelForm.supportsEmbedding,
        embedding_dimensions: modelForm.embeddingDimensions ? Number(modelForm.embeddingDimensions) : null,
        price_input_per_1m: modelForm.priceInput.trim() === '' ? null : Number(modelForm.priceInput),
        price_output_per_1m: modelForm.priceOutput.trim() === '' ? null : Number(modelForm.priceOutput),
        enabled: true,
        extra_body: extraBody,
      });
      setModelForm(EMPTY_MODEL_FORM);
      setModelFormOpen(false);
      return `已添加模型 ${wireModelId}。`;
    });
  }

  /**
   * 连接测试。必须明确知道测的是哪个模型。
   *
   * `target` 二选一：已保存配置的 id，或刚从列表里选中的 wire ID。
   * 后者让「选中 → 立刻验证」成为可能，不必先把一条未验证的配置写进库。
   */
  async function runTest(target: { modelConfigId?: string; wireModelId?: string }) {
    if (!target.modelConfigId && !target.wireModelId) return;
    if (testInProgress.current) return;
    const model = target.modelConfigId ? models.find(item => item.model_config_id === target.modelConfigId) : null;
    const providerId = model?.provider_id ?? selectedProviderId;
    const wireModelId = model?.wire_model_id ?? target.wireModelId ?? '';
    if (!providerId || !wireModelId) return;
    const key = modelTestKey(providerId, target.modelConfigId ?? null, wireModelId);
    const configVersion = providerConfigVersions.current[providerId] ?? 0;
    const record: ModelConnectionTest = {
      providerId, providerName: providers.find(provider => provider.provider_id === providerId)?.display_name ?? providerId,
      modelConfigId: target.modelConfigId ?? null, wireModelId, result: null, error: null, testedAt: new Date().toISOString(),
    };
    testInProgress.current = true;
    setTesting(true);
    setTestingTarget({ providerId, wireModelId });
    setErrorMessage(null);
    try {
      const result = await testProvider(providerId, target);
      if ((providerConfigVersions.current[providerId] ?? 0) === configVersion) {
        setConnectionTests(current => ({ ...current, [key]: { ...record, result, testedAt: result.tested_at } }));
      }
    } catch (error) {
      const message = messageOf(error, '连接测试失败。');
      if ((providerConfigVersions.current[providerId] ?? 0) === configVersion) {
        setConnectionTests(current => ({ ...current, [key]: { ...record, error: message } }));
      }
      setErrorMessage(`${record.providerName} · ${wireModelId}：${message}`);
    } finally {
      testInProgress.current = false;
      setTesting(false);
      setTestingTarget(null);
    }
    await onRefreshReadiness().catch(error => setErrorMessage(messageOf(error, '测试已完成，但就绪状态刷新失败。')));
    await reload();
  }

  /**
   * 逐个测当前 Provider 下所有已启用的模型。
   *
   * ## 串行，不并发
   *
   * 每一次都是真发给上游的请求。并发打出去很容易撞上游的速率限制，
   * 于是「测试全部」自己制造一批 429，然后用户以为是模型不可用。
   *
   * ## 一条失败不停整批
   *
   * 失败恰恰是要看的结果。抛出去中断整批，用户只知道「有一个不行」，
   * 不知道剩下几个行不行——还得再点一次，再撞一次同一个失败。
   *
   * 测完统一刷一次 readiness 与列表：每条刷一次会让这一屏闪 N 下。
   */
  async function testAll() {
    if (!selectedProviderId || testable.length === 0 || testInProgress.current) return;
    const targets = [...testable];
    testInProgress.current = true;
    setTesting(true);
    setBatch({ providerId: selectedProviderId,
      providerName: providers.find(provider => provider.provider_id === selectedProviderId)?.display_name ?? selectedProviderId,
      total: targets.length, done: 0, results: [] });
    setErrorMessage(null);
    for (const model of targets) {
      setTestingTarget({ providerId: model.provider_id, wireModelId: model.wire_model_id });
      const configVersion = providerConfigVersions.current[model.provider_id] ?? 0;
      let entry: { model: ModelConfig; result: ConnectionTestResult | null; error: string | null };
      try {
        entry = {
          model,
          result: await testProvider(model.provider_id, { modelConfigId: model.model_config_id }),
          error: null,
        };
      } catch (error) {
        entry = { model, result: null, error: messageOf(error, '请求没有发出或没有响应。') };
      }
      if ((providerConfigVersions.current[model.provider_id] ?? 0) !== configVersion) {
        entry = { model, result: null, error: '测试期间服务商配置已变化，请重新测试当前配置。' };
      }
      if ((providerConfigVersions.current[model.provider_id] ?? 0) === configVersion) setConnectionTests(current => ({ ...current, [modelTestKey(model.provider_id, model.model_config_id, model.wire_model_id)]: {
        providerId: model.provider_id,
        providerName: providers.find(provider => provider.provider_id === model.provider_id)?.display_name ?? model.provider_id,
        modelConfigId: model.model_config_id, wireModelId: model.wire_model_id,
        result: entry.result, error: entry.error, testedAt: entry.result?.tested_at ?? new Date().toISOString(),
      } }));
      setBatch(current => (current === null ? null : {
        ...current,
        done: current.done + 1,
        results: [...current.results, entry],
      }));
    }
    testInProgress.current = false;
    setTesting(false);
    setTestingTarget(null);
    await onRefreshReadiness().catch(error => setErrorMessage(messageOf(error, '测试已完成，但就绪状态刷新失败。')));
    await reload();
  }

  const selectedProvider = providers.find(item => item.provider_id === selectedProviderId) ?? null;
  const testTarget = testable.find(item => item.model_config_id === testTargetId) ?? null;
  const manualWireId = modelForm.wireModelId || modelForm.manualWireModelId.trim();
  const manualTest = connectionTests[modelTestKey(selectedProviderId, null, manualWireId)];
  const selectedTest = testTarget ? connectionTests[modelTestKey(testTarget.provider_id, testTarget.model_config_id, testTarget.wire_model_id)] : undefined;

  /**
   * 把推荐模板逐条写进槽位。
   *
   * ## 为什么不走 `mutate`
   *
   * `mutate` 的语义是「一次写操作，失败就整条报错」。模板是九次独立写入，
   * 中途失败会留下部分填好的状态——那不是错误路径，是需要如实报告的真实结果。
   * 套进 `mutate` 只会显示一句「绑定槽位失败」，而用户以为什么都没变。
   *
   * 所以这里自己收集失败项交回面板，成功几条、失败哪几条分别说清。
   * 每次 PUT 都是幂等的，只重试失败的那几个是安全的。
   *
   * 收尾统一刷新一次，不是每条刷一次：九次全量重读会让这一屏闪九下。
   */
  async function applyTemplate(items: SlotRecommendation[]) {
    const failed: { slot: CapabilitySlot; reason: string }[] = [];
    setBusy(true);
    setErrorMessage(null);
    try {
      for (const item of items) {
        if (item.modelConfigId === null) continue;
        try {
          await bindCapabilitySlot(item.slot, {
            model_config_id: item.modelConfigId,
            // 保留该槽位既有的上下文预算：模板挑的是模型，不是预算。
            context_budget: bindingsBySlot.get(item.slot)?.context_budget ?? null,
          });
        } catch (error) {
          failed.push({ slot: item.slot, reason: messageOf(error, '写入失败。') });
        }
      }
      await refreshAll();
    } finally {
      setBusy(false);
    }
    return failed;
  }

  return <MkScope>
    <div className="ov-split model-center">
      <ModelCenterRail
        page={page}
        onPageChange={setPage}
        /* Set 用 size，不是 length——写成 length 会静默传 undefined。 */
        unboundRequiredCount={unboundRequired.size}
      />

      <div className="ov-main">
        {/*
          页标题 + 该页的主要动作（设计稿 `.ov-hd`）。动作跟着标题走，
          因为它们作用的对象就是这一页；此前它们在整屏底部的动作条上，
          离用户正在看的内容有一整屏远。
        */}
        <div className="ov-hd">
          <div>
            <h1>{pageMeta.label}</h1>
            <p>{pageMeta.hint}</p>
          </div>
          <div className="acts">
            {page === 'models' && <>
              {/* 复用现有表单状态，在侧栏内添加配置。 */}
              <button
                type="button"
                className="btn primary"
                onClick={() => {
                  if (editingModelId !== null) cancelEditModel();
                  setModelFormOpen(true);
                }}
              >
                <Icon name="plus" small />
                添加模型
              </button>
              <button
                type="button"
                className="btn"
                disabled={busy || testing || batch !== null || testable.length === 0}
                title={testable.length === 0
                  ? '这个 Provider 下没有已启用的模型可测'
                  : `会逐个向上游发 ${testable.length} 次最小请求`}
                onClick={() => void testAll()}
              >测试全部</button>
            </>}
            <button
              type="button"
              className="btn"
              disabled={loading || busy}
              onClick={() => void refreshAll()}
            >重新读取</button>
          </div>
        </div>

        {/*
          就绪自检条（设计稿 `.note.red` / `.note.warn`）。放在主区最上方：
          模型配置这一屏最该先回答的问题是「现在到底能不能用」，而不是
          「有哪些模型」。已经在 MkScope 里，不用再各自包一层。

          这一段原先写在这里，现在抽成 `ReadinessNote`。抽出去换到了三件事：

          1. 槽位名从技术名换成「中文标签（技术名）」。原先直接 join 出的是
             `extraction_structured、continuity_check`——用户在这一屏读不懂，
             而他要据此去路由表里找。
          2. 「一个模型都没有」单独一档，判据是模型数而不是「未绑定数 == 7」。
             写死那个数字会在槽位数变化时变成一条永不出现的分支，而那时它
             恰恰最该出现。
          3. 加载中不画。原先 `readiness === null` 与「正在读」不可分，于是
             每次打开这一页都先闪一条横幅——用户学会的是「顶部那条不用看」。
        */}
        {page === 'models' && <p className="hint">批量测试仅针对当前服务商「{selectedProvider?.display_name ?? '未选择'}」的 {testable.length} 个已启用模型，逐个发送真实请求，可能产生费用；结果逐项显示。</p>}
        <ModelSetupChecklist
          providers={providers}
          models={models}
          readiness={readiness}
          loading={readinessLoading || loading}
          error={readinessError ?? configurationError}
          /*
            模型数用来判「首次启动」。传全部模型的长度，不是当前 Provider 那份：
            在另一个 Provider 下加过模型的人不是首次启动。
          */
          consented={consented}
          onGoto={setPage}
          onRecheck={() => void refreshAll()}
          agentNames={Object.fromEntries(agents.map(agent => [agent.agent_id, agent.agent_name]))}
          onEditModel={model => { setPage('models'); beginEditModel(model); setCapabilityFocusId(model.model_config_id); }}
        />

        {loading && <p className="notice" role="status">正在读取模型配置…</p>}
        {errorMessage !== null && !(page === 'models' && modelFormOpen) && <p className="error-note" role="alert">{errorMessage}</p>}
        {notice !== null && <p className="success-note" role="status">{notice}</p>}

        {/*
          未实现的页面只说明为什么还没做，不给任何控件。
          理由逐条写在 modelCenterPages.ts 里——一个没有解释的置灰项，
          用户会当成功能坏了。
        */}
        {pageMeta.pending !== undefined && <p className="note warn">{pageMeta.pending}</p>}

        {page === 'api' && <ProviderSection
          providers={providers}
          selectedProviderId={selectedProviderId}
          form={providerForm}
          editingId={editingId}
          disabled={busy || loading}
          showForm={providerFormOpen || editingId !== null || (providers.length === 0 && !loading && configurationError === null)}
          onAdd={() => { setEditingId(null); setProviderForm(EMPTY_PROVIDER_FORM); setProviderFormOpen(true); }}
          connectionTests={Object.values(connectionTests)}
          testingTarget={testingTarget}
          onFormChange={setProviderForm}
          onSelect={setSelectedProviderId}
          onSubmit={submitProvider}
          onEdit={provider => {
            setEditingId(provider.provider_id);
            setProviderFormOpen(true);
            setSelectedProviderId(provider.provider_id);
            setProviderForm({
              displayName: provider.display_name,
              providerType: provider.provider_type,
              baseUrl: provider.base_url,
              apiKey: '',
              enabled: provider.enabled,
            });
          }}
          onCancelEdit={() => { setEditingId(null); setProviderForm(EMPTY_PROVIDER_FORM); setProviderFormOpen(false); }}
          onDelete={provider => {
            if (!window.confirm(
              `确认删除 Provider「${provider.display_name}」？`
              + '它的模型配置与相关绑定会一起被移除，绑定过它的槽位会变成未绑定。',
            )) return;
            void mutate('删除 Provider', async () => {
              const result = await deleteProvider(provider.provider_id);
              if (provider.provider_id === selectedProviderId) setSelectedProviderId('');
              return result.message;
            });
          }}
          enabledModelCount={providerId => models.filter(
            model => model.provider_id === providerId && model.enabled,
          ).length}
        />}

        {/*
          「测试全部」的逐条结果。排在模型卡片**之前**：批量测完最想知道的是
          「哪几个没过」，而卡片是按配置顺序排的，让用户自己去卡片里找不行。
        */}
        {page === 'models' && batch !== null && <BatchTestResults
          batch={batch}
          onDismiss={() => setBatch(null)}
        />}

        {page === 'models' && <ModelSection
          showForm={modelFormOpen}
          formError={errorMessage}
          onOpenForm={() => setModelFormOpen(true)}
          onCloseForm={() => setModelFormOpen(false)}
          readiness={readiness}
          hasProvider={selectedProviderId !== ''}
          /*
            比 `hasProvider` 多给出「是哪一个」：添加区顶部那条上下文用它显示
            当前 Provider 名与 Base URL，下拉换 Provider 也直接走这里，
            不必再跳去「API 管理」点「选中并操作」。
          */
          selectedProvider={selectedProvider}
          onSelectProvider={setSelectedProviderId}
          discovered={discovered}
          discoverLoading={discoverLoading}
          discoverError={discoverError}
          discoverFetched={discoverFetched}
          onDiscover={() => void runDiscover()}
          form={modelForm}
          onFormChange={setModelForm}
          onSubmit={submitModel}
          disabled={busy}
          testing={testing}
          onVerifyBeforeSave={wireModelId => void runTest({ wireModelId })}
          verifyResult={manualTest?.result ?? null}
          verifyError={manualTest?.error ?? null}
          connectionTests={connectionTests}
          /*
            传全部模型，不是当前 Provider 那一份。
            稿上这一页的三张卡分属「我的 Provider A」「我的 Provider B」「本机」
            （稿 2229/2239/2249）——它是「我一共配了哪些模型」的总览，不是
            某个 Provider 的下级页面。按 Provider 过滤会让用户在这一页看不到
            自己刚在另一个 Provider 下加的模型，然后以为没保存成功。

            下面的添加/编辑表单仍然是 Provider 作用域的（加模型必须选一个
            Provider），两者不矛盾：上面是看全部，下面是往选中的那个里加。
          */
          models={models}
          /* 卡上「提供商」那一行要它把 provider_id 换成名字。 */
          providers={providers}
          /*
            加载与失败态交给卡片区自己画（稿 2202-2224 给这一区画了骨架卡与
            state-box）。页顶那两行 notice/error-note 仍然留着：它们是整屏级的，
            管的是别的页面；这里给的是这一区自己的那一份。
          */
          loading={loading}
          error={configurationError}
          onRetry={() => void reload()}
          onGotoProviders={() => setPage('api')}
          /* 「已绑 N 个槽位 · M 个 Agent」要这两份数据才算得出来。 */
          bindings={bindings}
          agents={agents}
          onToggleEnabled={(model, enabled) => void mutate(
            enabled ? '启用模型' : '停用模型',
            async () => {
              await updateModel(model.model_config_id, { enabled });
              return `模型 ${model.wire_model_id} 已${enabled ? '启用' : '停用'}。`;
            },
          )}
          onDelete={model => {
            if (!window.confirm(
              `确认删除模型配置「${model.wire_model_id}」？绑定过它的槽位会变成未绑定。`,
            )) return;
            void mutate('删除模型配置', async () => {
              const result = await deleteModel(model.model_config_id);
              /*
                删掉的正好是在编辑的那一条时要退出编辑态：否则表单还开着，
                点「保存修改」会对一个已经不存在的 id 发 PATCH，
                拿回一个 404，而用户看到的是「保存失败」——像是他改错了什么。
              */
              if (editingModelId === model.model_config_id) cancelEditModel();
              return result.message;
            });
          }}
          /*
            卡上那个 ↗ 复用面板已有的单模型测试路径，不新写一条：
            `runTest` 里带着刷新 readiness 与重读列表两步，另写一份就会漏掉，
            表现是「测完了但就绪自检还是旧的」。
          */
          onTest={model => void runTest({ modelConfigId: model.model_config_id })}
          onEdit={beginEditModel}
          editingId={editingModelId}
          onCancelEdit={cancelEditModel}
        />}

        {/*
          连接测试归 API 管理：它测的是「这个 Provider 加这条凭据能不能通」。
          但它必须显式说出测的是**哪一条模型配置**——上一轮的 503 故障有一半
          来自「测试通过」与「他要用的那个模型可用」是两件事。
        */}
        {page === 'api' && <TestSection
          provider={selectedProvider}
          testable={testable}
          testTargetId={testTargetId}
          testTarget={testTarget}
          testing={testing && testingTarget?.providerId === selectedProviderId && testingTarget.wireModelId === testTarget?.wire_model_id}
          result={selectedTest ?? null}
          disabled={busy || testing}
          onTargetChange={setTestTargetId}
          onRun={() => void runTest({ modelConfigId: testTargetId })}
        />}

        {/*
          推荐模板在「模型管理」页，不在这一页（稿 2321 就在 mpModels 里）。
          此前放在这里、排在绑定矩阵之前，理由是「用户来这一页时九个槽位全空，
          模板给一个起点」——那个理由本身没错，但稿把它放在模型管理页有更强的
          道理：加完模型的下一步就是配槽位，模板正好接在「刚加了模型」后面，
          而这一页的用途是逐个核对与微调。

          反馈路径也通：应用之后，模型管理页顶部那条就绪自检会跟着变
          （未绑定数减少 / 整条消失），用户不用切页就知道生效了。
        */}

        {page === 'assignment' && <AssistantModelBinding agents={agents} models={models} disabled={busy}
          onBind={modelId => void mutate('更新助手模型', async () => {
            await bindAgent('conversation_responder', { model_config_id: modelId });
            return null;
          })} />}
        {page === 'assignment' && <section className="sec" aria-labelledby="binding-heading">
          <h3 className="sec-h" id="binding-heading">能力槽位与 Agent 绑定</h3>
          <p className="sec-desc">
            {SLOT_ORDER.length} 个能力槽位，{implementedCount} 个 Agent
            {plannedCount > 0 && `（另有 ${plannedCount} 个规划中、尚未实现，绑定不会生效）`}。
            Agent 默认继承所属槽位的模型，需要时可单独覆盖。
            系统不提供任何内置默认模型。
          </p>
          <BindingMatrix
            models={models}
            bindings={bindingsBySlot}
            agents={agents}
            unboundRequired={unboundRequired}
            disabled={busy}
            onBindSlot={(slot, modelConfigId) => void mutate('绑定槽位', async () => {
              await bindCapabilitySlot(slot, {
                model_config_id: modelConfigId,
                context_budget: bindingsBySlot.get(slot)?.context_budget ?? null,
              });
              return null;
            })}
            onBindAgent={(agentId, modelConfigId) => void mutate('更新 Agent 覆盖', async () => {
              await bindAgent(agentId, { model_config_id: modelConfigId });
              return null;
            })}
          />
        </section>}

        {/*
          记忆系统单独一页而不是挤进任务分配：embedding 的判断依据与聊天模型
          完全不同（只看维度与最大输入长度），且换模型要重建向量库。
        */}
        {page === 'memory' && <>
          <MemoryModelBindings
            providers={providers}
            models={models}
            bindings={bindingsBySlot}
            agents={agents}
            disabled={busy || loading || configurationError !== null}
            onBindSlot={(slot, modelConfigId) => void mutate('保存整理模型', async () => {
              await bindCapabilitySlot(slot, {
                model_config_id: modelConfigId,
                context_budget: bindingsBySlot.get(slot)?.context_budget ?? null,
              });
              return '整理模型已保存。';
            })}
            onOpenProviders={() => setPage('api')}
            onOpenAssignment={() => setPage('assignment')}
          />
          <MemorySection disabled={busy} projectId={projectId} />
        </>}

        {page === 'fallback' && <FallbackPage models={models} disabled={busy} />}

        {page === 'usage' && <UsagePage
          usage={usage}
          loading={usageLoading}
          error={usageError}
          onReload={() => void loadUsage()}
          unpricedModels={models.filter(model => model.price_input_per_1m === null || model.price_output_per_1m === null)}
          providers={providers}
          onConfigurePrices={modelId => {
            const model = models.find(item => item.model_config_id === modelId)
              ?? models.find(item => item.price_input_per_1m === null || item.price_output_per_1m === null);
            setPage('models');
            if (model) { beginEditModel(model); setPriceFocusId(model.model_config_id); }
          }}
        />}

        {/*
          红线管理（设计稿左栏第八项）。与设定页的红线分类看同一批数据，
          但这一页回答「机制生不生效」——所以它必须同时显示
          redline_checker 的槽位状态。详见 RedlinePage.tsx 文件头。
        */}
        {page === 'redline' && <RedlinePage
          projectId={projectId}
          readiness={readiness}
          onOpenBibleRedlines={onOpenBibleRedlines}
        />}

        {/*
          逐条配置检查只在**模型管理**页出现，不再每页都挂一份。

          它是这一屏的结论表，而结论已经由顶部那条就绪自检说了；把整张表跟在
          每一页后面，等于在「调用统计」「红线管理」这些无关页面的底部塞进一屏
          长表格，用户以为那是当前页的内容。设计稿也只有顶部那一条。
        */}
        {/*
          推荐模板（稿 2321-2329）。排在添加段之后、配置检查之前：
          它要有模型才有意义（模板给的是「哪个槽位配哪一类模型」），
          所以跟在「加模型」后面；而配置检查是这一页的结论，留在最后。
        */}
        {page === 'models' && <TemplatePanel
          models={models}
          disabled={busy}
          onApply={applyTemplate}
        />}

        {page === 'models' && <ConfigCheck
          readiness={readiness}
          readinessLoading={readinessLoading}
          readinessError={readinessError}
          providers={providers}
          models={models}
          bindings={bindingsBySlot}
        />}

        {page === 'consent' && <section className="sec" aria-labelledby="consent-heading">
          <h3 className="sec-h" id="consent-heading">云端传输告知</h3>
          <p className="sec-desc">
            调用云端模型时，正文与设定内容会发送给该 Provider 的服务商。
            本地数据不会上传到我方任何服务器。
          </p>
          <div className="actions">
            {/*
              这一屏最后一个 `.status-chip` 也换成设计稿的 `.st-txt`。

              未同意用 `.wait`（琥珀）而不是 `.err`（红）：没同意不是错误，
              是一个还没做的选择——而且默认就该是没同意。红色会催着用户点同意，
              这件事上不该催。它也不是 `.none`：需要云端的功能确实处于禁用状态，
              灰色说不出「有东西被拦着」。
            */}
            <span className={`st st-txt ${consented ? 'done' : 'wait'}`}>
              <i className={`dot ${consented ? '' : 'wait'}`} aria-hidden="true" />
              {consented ? '已同意云端传输' : '尚未同意云端传输'}
            </span>
            {consented
              ? <button
                type="button"
                className="btn small"
                ref={consentActionRef}
                onClick={onRevokeConsent}
              >
                撤回云端传输同意
              </button>
              : <button
                type="button"
                className="btn primary small"
                ref={consentActionRef}
                onClick={onGrantConsent}
              >
                我已知悉并同意云端传输
              </button>}
          </div>
          {!consented && <p className="note warn" style={{ marginTop: 10 }}>
            未同意前，需要把内容发给云端服务商的功能会保持禁用，不会静默发送。
          </p>}
        </section>}

        {/*
          「改动即时生效」这句留着，但不再单独占一条底部动作条。
          它是一句一次性的说明，不值得一条常驻的横条；关闭由标题行的
          × 负责（设计稿 `.ov-h` 右端那一枚）。
        */}
        <p className="note" style={{ marginTop: 4 }}>
          表单点击保存后生效；模型启停、用途绑定与云端同意在操作后立即生效。
        </p>
      </div>
    </div>
  </MkScope>;
}

/**
 * 「测试全部」的逐条结果。
 *
 * ## 为什么一条一行，而不是一句「N 个通过」
 *
 * 「7 个通过、2 个失败」这句话对用户没有用：他要修的是那两个，而这句话
 * 不说是哪两个。所以每个模型一行，wire ID 原样写出来（原则 15、16），
 * 失败的那行直接带上原因。
 *
 * 进度也照实显示。串行发 N 次上游请求可能要几十秒，一个不动的
 * 「正在测试…」会让人以为卡死了。
 */
function BatchTestResults({ batch, onDismiss }: {
  batch: {
    providerId: string;
    providerName: string;
    total: number;
    done: number;
    results: { model: ModelConfig; result: ConnectionTestResult | null; error: string | null }[];
  };
  onDismiss: () => void;
}) {
  const running = batch.done < batch.total;
  const failed = batch.results.filter(item => item.result?.success !== true).length;

  return <section className="sec" aria-labelledby="batch-test-heading">
    <h3 className="sec-h" id="batch-test-heading">
      连接测试结果
      <span className="slug">{batch.providerName}</span>
      {running
        ? <span className="count amber">{batch.done}/{batch.total}</span>
        : <span className={failed > 0 ? 'count red' : 'count'}>
          {failed > 0 ? `${failed} 个失败` : '全部通过'}
        </span>}
      {!running && <button type="button" className="btn small" onClick={onDismiss}>收起</button>}
    </h3>

    {running && <p className="sec-desc" role="status">
      正在逐个向上游发最小请求，第 {batch.done + 1} / {batch.total} 个。
      串行发送以免撞上游的速率限制。
    </p>}

    <ul className="batch-test-list">
      {batch.results.map(item => {
        const ok = item.result?.success === true;
        /* 没拿到 result 说明请求本身没发出去，与「上游拒绝」不是一回事。 */
        const reason = item.error ?? item.result?.message ?? '';
        return <li key={item.model.model_config_id} className={ok ? '' : 'is-bad'}>
          <span className={`st st-txt ${ok ? 'done' : 'err'}`}>
            <i className={`dot ${ok ? '' : 'err'}`} aria-hidden="true" />
            {ok ? '通过' : '失败'}
          </span>
          <code className="wire">{item.model.wire_model_id}</code>
          {item.result?.latency_ms !== null && item.result !== null
            && <span className="tag num">{item.result.latency_ms}ms</span>}
          {!ok && <span className="batch-test-why">{reason}</span>}
        </li>;
      })}
    </ul>
  </section>;
}

/**
 * 连接测试段。
 *
 * 必须让用户明确知道在测哪个模型：一个 Key 下配了多个模型时，
 * 「测试通过」不代表他要用的那个模型可用。
 */
function TestSection({
  provider, testable, testTargetId, testTarget, testing, result, disabled, onTargetChange, onRun,
}: {
  provider: ProviderView | null;
  testable: ModelConfig[];
  testTargetId: string;
  testTarget: ModelConfig | null;
  testing: boolean;
  result: ModelConnectionTest | null;
  disabled: boolean;
  onTargetChange: (value: string) => void;
  onRun: () => void;
}) {
  return <section className="sec" aria-labelledby="test-heading">
    <h3 className="sec-h" id="test-heading">连接测试</h3>
    <p className="sec-desc">
      真发一次最小请求并检查响应有内容，不只探测主机可达。测的是下面选中的这一个模型。
    </p>

    <div className="section-body">
      {provider === null
        /* 「左栏供应商列表」已经不存在了：Provider 选择就在这一页上方。 */
        ? <p className="empty">请先在上面的 Provider 列表里选中一个。</p>
        : testable.length === 0
          ? <p className="empty">这个 Provider 下没有已启用的模型配置，无法测试。先到「模型管理」添加一个。</p>
          : <>
            <div className="picker-input-row">
              <label>要测试的模型
                <select
                  aria-label="要测试的模型"
                  value={testTargetId}
                  disabled={disabled || testing}
                  onChange={event => onTargetChange(event.target.value)}
                >
                  {testable.map(model => <option key={model.model_config_id} value={model.model_config_id}>
                    {model.display_name ?? model.wire_model_id}（{model.wire_model_id}）
                  </option>)}
                </select>
              </label>
              <button
                type="button"
                className="btn primary"
                style={{ alignSelf: 'end' }}
                disabled={disabled || testing || testTargetId === ''}
                onClick={onRun}
              >
                {testing ? '正在测试…' : '开始连接测试'}
              </button>
            </div>

            {testTarget && <p className="hint">
              将向 <code>{provider.base_url}</code> 发送一次最小请求，
              请求体的 model 字段用 <code>{testTarget.wire_model_id}</code>。
            </p>}

            {testing && <p className="notice" role="status">正在发送最小请求并等待上游响应……</p>}

            {result && !testing && <div className="connection-test-detail">
              <p className="hint">最近测试：{result.providerName} · <code>{result.wireModelId}</code></p>
              {result.result && <TestResultCard result={result.result} />}
              {result.error && <p role="alert" className="warning">{result.error}</p>}
            </div>}
          </>}
    </div>
  </section>;
}

function TestResultCard({ result }: { result: ConnectionTestResult }) {
  return <div
    className={`test-result ${result.success ? 'is-ok' : 'is-bad'}`}
    role={result.success ? 'status' : 'alert'}
  >
    <p className="test-verdict">
      <span aria-hidden="true">{result.success ? '✓' : '✕'}</span>
      连接测试{result.success ? '成功' : '失败'}
      {/* 同 ModelSection：.red 给颜色，.tag-mono 给等宽，两边各管一半。 */}
      {result.error_type && <span className="tag red tag-mono">{result.error_type}</span>}
      {result.latency_ms !== null && <span className="tag num">{result.latency_ms}ms</span>}
    </p>

    <p className="test-reason">{result.message}</p>

    {/* 这五项是排障时逐条要核对的东西，所以定宽两列铺开，不写成一段话。 */}
    <dl className="test-facts">
      <dt>HTTP 状态码</dt>
      <dd>{result.http_status ?? '没有拿到响应状态'}</dd>
      <dt>错误类型</dt>
      <dd>{result.error_type ?? (result.success ? '无' : '未分类')}</dd>
      <dt>协议</dt>
      <dd>{result.protocol ?? '未确定'}</dd>
      <dt>实际请求 URL</dt>
      <dd>{result.request_url ?? '未记录'}</dd>
      <dt>模型配置</dt>
      <dd>{result.model_config_id ?? '未指定'}</dd>
      <dt>测试时间</dt>
      <dd>{result.tested_at}</dd>
    </dl>
  </div>;
}

function messageOf(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

/** 把失败结果拼成一句用户能据此动手的中文。 */
function describeFailure(
  message: string,
  httpStatus: number | null,
  requestUrl: string | null,
): string {
  const parts = [message];
  if (httpStatus !== null) parts.push(`HTTP ${httpStatus}`);
  if (requestUrl !== null) parts.push(`实际请求 ${requestUrl}`);
  return parts.join('　');
}
