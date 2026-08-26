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
 * 现在按操作顺序编号分段：
 *   1 Provider 与凭据 → 2 获取模型列表并选择 → 3 该 Provider 下的模型
 *   → 4 连接测试 → 5 槽位与 Agent 绑定 → 6 记忆系统 → 配置检查
 *   → 8 云端传输告知
 * 编号是真序号：配置检查卡会指回前面每一项的实际值。
 *
 * 记忆系统单独占第 6 步而不是并进第 5 步的绑定矩阵：embedding 的判断依据
 * 与聊天模型完全不同（只看维度与最大输入长度），且换模型要重建向量库。
 */

import { useCallback, useEffect, useMemo, useState } from 'react';

import { MkScope } from '@/components/MkScope';
import { BindingMatrix } from '@/features/settings/BindingMatrix';
import { ConfigCheck } from '@/features/settings/ConfigCheck';
import { MemorySection } from '@/features/settings/MemorySection';
import { FallbackPage } from '@/features/settings/FallbackPage';
import { ModelCenterRail } from '@/features/settings/ModelCenterRail';
import { TemplatePanel } from '@/features/settings/TemplatePanel';
import type { SlotRecommendation } from '@/features/settings/recommendedTemplate';
import {
  DEFAULT_MODEL_CENTER_PAGE, pageMetaOf, type ModelCenterPage,
} from '@/features/settings/modelCenterPages';
import { UsagePage } from '@/features/settings/UsagePage';
import { EMPTY_MODEL_FORM, ModelSection, type ModelFormState } from '@/features/settings/ModelSection';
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

interface ModelSettingsPanelProps {
  open: boolean;
  onClose: () => void;
  readiness: ReadinessReport | null;
  readinessLoading?: boolean;
  readinessError?: string | null;
  onRefreshReadiness: () => Promise<void>;
  /** 槽位或 Agent 绑定变化后同步刷新 AI Studio 的 provider_type，避免陈旧值。 */
  onRefreshStudioProvider: () => Promise<void>;
  consented: boolean;
  onGrantConsent: () => void;
  onRevokeConsent: () => void;
}

export function ModelSettingsPanel({
  open, onClose, readiness, readinessLoading = false, readinessError = null,
  onRefreshReadiness, onRefreshStudioProvider, consented, onGrantConsent, onRevokeConsent,
}: ModelSettingsPanelProps) {
  const [providers, setProviders] = useState<ProviderView[]>([]);
  const [models, setModels] = useState<ModelConfig[]>([]);
  const [bindings, setBindings] = useState<CapabilityBinding[]>([]);
  const [agents, setAgents] = useState<AgentModelStatus[]>([]);
  const [selectedProviderId, setSelectedProviderId] = useState('');

  const [providerForm, setProviderForm] = useState<ProviderFormState>(EMPTY_PROVIDER_FORM);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [modelForm, setModelForm] = useState<ModelFormState>(EMPTY_MODEL_FORM);

  const [discovered, setDiscovered] = useState<DiscoveredModel[]>([]);
  const [discoverLoading, setDiscoverLoading] = useState(false);
  const [discoverError, setDiscoverError] = useState<string | null>(null);
  const [discoverFetched, setDiscoverFetched] = useState(false);

  const [testTargetId, setTestTargetId] = useState('');
  const [testResult, setTestResult] = useState<ConnectionTestResult | null>(null);
  const [testing, setTesting] = useState(false);

  const [notice, setNotice] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);

  const [page, setPage] = useState<ModelCenterPage>(DEFAULT_MODEL_CENTER_PAGE);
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
  const providerModels = useMemo(
    () => models.filter(model => model.provider_id === selectedProviderId),
    [models, selectedProviderId],
  );
  const testable = useMemo(
    () => providerModels.filter(model => model.enabled),
    [providerModels],
  );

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
      setErrorMessage(null);
      // 没选过就自动选第一个：这一屏所有后续步骤都以「当前 Provider」为轴。
      setSelectedProviderId(current => current
        || (nextProviders.length > 0 ? nextProviders[0]!.provider_id : ''));
    } catch (error) {
      setErrorMessage(messageOf(error, '读取模型设置失败。'));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { if (open) void reload(); }, [open]);

  // 用量与模型配置分开取：它查的是 agent_runs，与 providers/models 无关，
  // 且失败时不该让整屏配置读不出来。
  useEffect(() => { if (open) void loadUsage(); }, [open, loadUsage]);

  // 切 Provider 时清掉上一个 Provider 的列表与测试结果，
  // 留着会让用户以为当前 Provider 已经拉过、已经测过。
  useEffect(() => {
    setDiscovered([]);
    setDiscoverError(null);
    setDiscoverFetched(false);
    setModelForm(EMPTY_MODEL_FORM);
    setTestResult(null);
    setTestTargetId('');
    if (!open || !selectedProviderId) return;
    // 读缓存列表，纯读库不发上游请求。有缓存就先让用户能选。
    void listDiscoveredModels(selectedProviderId).then(items => {
      if (items.length > 0) {
        setDiscovered(items);
        setDiscoverFetched(true);
      }
    }).catch(() => {
      // 缓存读不到不是错误路径：用户点「获取模型列表」仍能重新拉。
    });
  }, [open, selectedProviderId]);

  useEffect(() => {
    // 测试目标默认指向第一个启用的模型，但必须显式展示是哪一个。
    setTestTargetId(current => (current && testable.some(item => item.model_config_id === current))
      ? current
      : (testable[0]?.model_config_id ?? ''));
  }, [testable]);

  if (!open) return null;

  async function refreshAll() {
    await reload();
    await onRefreshReadiness();
    await onRefreshStudioProvider();
  }

  /** 统一的写操作外壳：置忙、清错、报错、收尾刷新。 */
  async function mutate(label: string, action: () => Promise<string | null>) {
    setBusy(true);
    setErrorMessage(null);
    try {
      const message = await action();
      if (message) setNotice(message);
      await refreshAll();
    } catch (error) {
      setErrorMessage(messageOf(error, `${label}失败。`));
    } finally {
      setBusy(false);
    }
  }

  async function submitProvider(event: React.FormEvent) {
    event.preventDefault();
    if (!IMPLEMENTED_PROVIDER_TYPES.includes(providerForm.providerType)) {
      setErrorMessage('该 Provider 类型尚未实现适配器，无法保存。请选择已支持的类型。');
      return;
    }
    const apiKey = providerForm.apiKey;
    try {
      await mutate('保存 Provider', async () => {
        if (editingId !== null) {
          await updateProvider(editingId, {
            display_name: providerForm.displayName,
            base_url: providerForm.baseUrl,
            ...(apiKey ? { api_key: apiKey } : {}),
            enabled: providerForm.enabled,
          });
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
      setEditingId(null);
      setProviderForm(EMPTY_PROVIDER_FORM);
    } finally {
      // 明文 Key 到达请求体后立即清理，不持久化、不记录、不回显（规格 19.1）。
      setProviderForm(current => ({ ...current, apiKey: '' }));
    }
  }

  async function runDiscover() {
    if (!selectedProviderId) return;
    setDiscoverLoading(true);
    setDiscoverError(null);
    try {
      const result = await discoverModels(selectedProviderId);
      setDiscoverFetched(true);
      setDiscovered(result.models);
      if (result.success) {
        setNotice(`已从上游取回 ${result.models.length} 个可用模型 ID。`);
      } else {
        // 失败返回 200 + success=false，要展示原因并保留手动通道。
        setDiscoverError(describeFailure(result.message, result.http_status, result.request_url));
      }
    } catch (error) {
      setDiscoverError(messageOf(error, '请求模型列表时出错。'));
    } finally {
      setDiscoverLoading(false);
    }
  }

  async function submitModel(event: React.FormEvent) {
    event.preventDefault();
    const fromList = modelForm.wireModelId !== '';
    const wireModelId = fromList ? modelForm.wireModelId : modelForm.manualWireModelId.trim();
    if (!selectedProviderId || wireModelId === '') return;
    await mutate('添加模型配置', async () => {
      await createModel({
        provider_id: selectedProviderId,
        wire_model_id: wireModelId,
        display_name: modelForm.displayName || null,
        discovered_from: fromList ? 'provider_listing' : 'manual',
        context_window: Number(modelForm.contextWindow),
        max_output_tokens: modelForm.maxOutputTokens ? Number(modelForm.maxOutputTokens) : null,
        supports_structured: modelForm.supportsStructured,
        supports_streaming: modelForm.supportsStreaming,
        supports_embedding: modelForm.supportsEmbedding,
        embedding_dimensions: modelForm.embeddingDimensions ? Number(modelForm.embeddingDimensions) : null,
        enabled: true,
      });
      setModelForm(EMPTY_MODEL_FORM);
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
    if (!selectedProviderId) return;
    if (!target.modelConfigId && !target.wireModelId) return;
    setTesting(true);
    setErrorMessage(null);
    try {
      setTestResult(await testProvider(selectedProviderId, target));
      await onRefreshReadiness();
      await reload();
    } catch (error) {
      setErrorMessage(messageOf(error, '连接测试失败。'));
    } finally {
      setTesting(false);
    }
  }

  const selectedProvider = providers.find(item => item.provider_id === selectedProviderId) ?? null;
  const testTarget = testable.find(item => item.model_config_id === testTargetId) ?? null;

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

  return <div className="settings-backdrop" role="presentation">
    <section className="settings-panel" role="dialog" aria-modal="true" aria-label="模型设置">
      <header className="settings-header">
        <div className="settings-title">
          <h2>模型设置</h2>
          <span className="hint">左栏选一项来配置。底部的配置检查会逐条给出结论。</span>
        </div>
        <button type="button" onClick={onClose}>关闭设置</button>
      </header>

      <div className="settings-scroll mc-layout">
        <ModelCenterRail
          page={page}
          onPageChange={setPage}
          providers={providers}
          selectedProviderId={selectedProviderId}
          onSelectProvider={setSelectedProviderId}
          enabledModelCount={providerId => models.filter(
            model => model.provider_id === providerId && model.enabled,
          ).length}
          usage={usage}
        />

        <div className="settings-column settings-wide">
          {/*
            就绪自检条（设计稿 `.note.red` / `.note.warn`，`mk` 是设计稿样式的
            作用域标记）。放在主区最上方：模型配置这一屏最该先回答的问题是
            「现在到底能不能用」，而不是「有哪些模型」。

            三种严重度对应三种处境，文案各说各的下一步：
              · 读不到 readiness → 不能假设 AI 功能正常（最危险，因为看起来没事）
              · 全部未绑定 → 新装状态，引导去绑
              · 部分未绑定 → 指名哪几个槽位、哪些功能已停用
          */}
          {readinessError !== null
            ? <MkScope><p className="note warn" role="alert">
                <b>无法确认就绪状态。</b>
                读不到槽位绑定，因此不能判断哪些功能可用。在确认之前，不要假设 AI 功能正常。
              </p></MkScope>
            : readiness !== null && !readiness.ready && <MkScope><p className="note red" role="alert">
                <b>就绪自检：{readiness.unbound_required_slots.length} 个必需槽位未绑定。</b>
                {readiness.unbound_required_slots.join('、')} 没有绑定模型
                {readiness.blocked_features.length > 0
                  && <>，「{readiness.blocked_features.join('」「')}」已停用</>}。
                系统不会替你选模型，也不回退到任何内置模型。
                <button
                  type="button"
                  className="btn small"
                  style={{ marginLeft: 8 }}
                  onClick={() => setPage('assignment')}
                >前往模型路由</button>
              </p></MkScope>}

          {loading && <p className="notice" role="status">正在读取模型配置…</p>}
          {errorMessage !== null && <p className="error-note" role="alert">{errorMessage}</p>}
          {notice !== null && <p className="success-note" role="status">{notice}</p>}

          {/*
            未实现的页面只说明为什么还没做，不给任何控件。
            理由逐条写在 modelCenterPages.ts 里——一个没有解释的置灰项，
            用户会当成功能坏了。
          */}
          {pageMeta.pending !== undefined && <section className="section-card">
            <div className="section-head">
              <h3>{pageMeta.label}</h3>
            </div>
            <div className="section-body">
              <p className="warning">{pageMeta.pending}</p>
            </div>
          </section>}

          {page === 'api' && <ProviderSection
            providers={providers}
            selectedProviderId={selectedProviderId}
            form={providerForm}
            editingId={editingId}
            disabled={busy}
            onFormChange={setProviderForm}
            onSelect={setSelectedProviderId}
            onSubmit={submitProvider}
            onEdit={provider => {
              setEditingId(provider.provider_id);
              setSelectedProviderId(provider.provider_id);
              setProviderForm({
                displayName: provider.display_name,
                providerType: provider.provider_type,
                baseUrl: provider.base_url,
                apiKey: '',
                enabled: provider.enabled,
              });
            }}
            onCancelEdit={() => { setEditingId(null); setProviderForm(EMPTY_PROVIDER_FORM); }}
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

          {page === 'models' && <ModelSection
            hasProvider={selectedProviderId !== ''}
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
            verifyResult={testResult}
            models={providerModels}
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
                return result.message;
              });
            }}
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
            testing={testing}
            result={testResult}
            disabled={busy}
            onTargetChange={setTestTargetId}
            onRun={() => void runTest({ modelConfigId: testTargetId })}
          />}

          {/*
            推荐模板排在绑定矩阵**之前**：用户来这一页最可能的状态是九个槽位
            全空，而九行下拉是让他做九个还不理解的决定。模板给一个可检查、
            可改的起点。它自己带预览，不会直接写库。
          */}
          {page === 'assignment' && <TemplatePanel
            models={models}
            disabled={busy}
            onApply={applyTemplate}
          />}

          {page === 'assignment' && <section className="section-card" aria-labelledby="binding-heading">
            <div className="section-head">
              <span className="section-badge">5</span>
              <h3 id="binding-heading">能力槽位与 Agent 绑定</h3>
              <p className="section-desc">
                九个能力槽位，三十个 Agent。Agent 默认继承所属槽位的模型，需要时可单独覆盖。
                系统不提供任何内置默认模型。
              </p>
            </div>
            <div className="section-body">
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
            </div>
          </section>}

          {/*
            记忆系统单独一页而不是挤进任务分配：embedding 的判断依据与聊天模型
            完全不同（只看维度与最大输入长度），且换模型要重建向量库。
          */}
          {page === 'memory' && <MemorySection disabled={busy} />}

          {page === 'fallback' && <FallbackPage models={models} disabled={busy} />}

          {page === 'usage' && <UsagePage
            usage={usage}
            loading={usageLoading}
            error={usageError}
            onReload={() => void loadUsage()}
          />}

          {/*
            配置检查与云端传输告知不属于任何一页——它们是整屏的结论与前置条件。
            常驻在内容区底部：藏进某一页会让用户在别的页面上看不到
            「现在还缺什么」，而那正是他最需要知道的事。
          */}
          <ConfigCheck
            readiness={readiness}
            readinessLoading={readinessLoading}
            readinessError={readinessError}
            providers={providers}
            models={models}
            bindings={bindingsBySlot}
          />

          <section className="section-card" aria-labelledby="consent-heading">
            <div className="section-head">
              <h3 id="consent-heading">云端传输告知</h3>
              <p className="section-desc">
                调用云端模型时，正文与设定内容会发送给该 Provider 的服务商。
                本地数据不会上传到我方任何服务器。
              </p>
            </div>
            <div className="section-body">
              <div className="actions">
                <span className={`status-chip ${consented ? 'status-ready' : 'status-connecting'}`}>
                  {consented ? '已同意云端传输' : '尚未同意云端传输'}
                </span>
                {consented
                  ? <button type="button" onClick={onRevokeConsent}>撤回云端传输同意</button>
                  : <button type="button" className="btn-primary" onClick={onGrantConsent}>
                    我已知悉并同意云端传输
                  </button>}
              </div>
              {!consented && <p className="warning">
                未同意前，需要把内容发给云端服务商的功能会保持禁用，不会静默发送。
              </p>}
            </div>
          </section>
        </div>
      </div>

      <div className="settings-actionbar">
        <span className="hint">改动即时生效并已写入本地数据库，不需要额外保存。</span>
        <span className="spacer" />
        <button type="button" disabled={loading || busy} onClick={() => void refreshAll()}>
          重新读取配置
        </button>
        <button type="button" className="btn-primary" onClick={onClose}>完成</button>
      </div>
    </section>
  </div>;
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
  result: ConnectionTestResult | null;
  disabled: boolean;
  onTargetChange: (value: string) => void;
  onRun: () => void;
}) {
  return <section className="section-card" aria-labelledby="test-heading">
    <div className="section-head">
      <span className="section-badge">4</span>
      <h3 id="test-heading">连接测试</h3>
      <p className="section-desc">
        真发一次最小请求并检查响应有内容，不只探测主机可达。测的是下面选中的这一个模型。
      </p>
    </div>

    <div className="section-body">
      {provider === null
        ? <p className="empty">请先在左栏供应商列表里选中一个 Provider。</p>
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
                className="btn-primary"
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

            {result && !testing && <TestResultCard result={result} />}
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
      {result.error_type && <span className="tag tag-bad">{result.error_type}</span>}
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
