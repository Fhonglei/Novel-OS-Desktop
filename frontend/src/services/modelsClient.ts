import { callSidecar } from '@/services/sidecarClient';
import type {
  AgentBindingRequest,
  AgentLimitsRequest,
  AgentLimitsView,
  AgentModelStatus,
  CapabilityBinding,
  CapabilityBindingRequest,
  CapabilitySlot,
  ConnectionTestResult,
  DiscoveredModel,
  ModelConfig,
  ModelConfigCreateRequest,
  ModelConfigUpdateRequest,
  ModelDiscoveryResult,
  ProviderCreateRequest,
  ProviderUpdateRequest,
  ProviderView,
  ReadinessReport,
  OperationReadiness,
} from '@/types/models';

export function listProviders(): Promise<ProviderView[]> {
  return callSidecar<ProviderView[]>('/api/providers');
}

export function createProvider(payload: ProviderCreateRequest): Promise<ProviderView> {
  return callSidecar<ProviderView>('/api/providers', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updateProvider(providerId: string, payload: ProviderUpdateRequest): Promise<ProviderView> {
  return callSidecar<ProviderView>(`/api/providers/${encodeURIComponent(providerId)}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
}

export function deleteProvider(providerId: string): Promise<{ deleted: boolean; message: string }> {
  return callSidecar<{ deleted: boolean; message: string }>(
    `/api/providers/${encodeURIComponent(providerId)}`,
    { method: 'DELETE' },
  );
}

/**
 * 连接测试。`modelConfigId` 必填。
 *
 * 后端原先允许缺省并「取该 Provider 下第一个启用的模型」，而这里从不传参——
 * 于是用户根本不知道测的是哪个模型。一个 Key 下配了多个模型时，
 * 「测试通过」不代表他要用的那个模型可用。这是 503 误诊链条的一环。
 */
/**
 * 连接测试。必须明确指定测哪个模型。
 *
 * 两种指定方式，`wireModelId` 优先：
 * - `wireModelId`：刚从模型列表里选中、还没保存配置就想验证。
 *   这是成熟客户端的顺序——先确认能用，再决定要不要留。
 * - `modelConfigId`：测一条已保存的配置。
 *
 * 参数走 JSON body，不走查询串。这一点是有来由的：安装态实测中，
 * 只带查询串、没有 body 的 POST 会在 WebView 层直接 `Failed to fetch`，
 * 而同一个 sidecar 上带 body 的 POST 一直正常。统一成带 body 的形态，
 * 消掉这个差异面。
 */
export function testProvider(
  providerId: string,
  target: { modelConfigId?: string; wireModelId?: string },
): Promise<ConnectionTestResult> {
  return callSidecar<ConnectionTestResult>(
    `/api/providers/${encodeURIComponent(providerId)}/test`,
    {
      method: 'POST',
      body: JSON.stringify({
        ...(target.wireModelId ? { wire_model_id: target.wireModelId } : {}),
        ...(target.modelConfigId ? { model_config_id: target.modelConfigId } : {}),
      }),
    },
  );
}

/**
 * 拉取该 Provider 上游真实可用的模型 ID 列表。
 *
 * `apiKey` 是可选的临时 Key：用户填了但还没保存就想拉列表。它只作为一次性
 * 提交值发给本机 sidecar，不写入任何前端状态。
 *
 * 失败时返回 success=false 而非抛错——前端要展示原因并保留手动输入通道。
 */
export function discoverModels(providerId: string, apiKey?: string): Promise<ModelDiscoveryResult> {
  const query = apiKey ? `?api_key=${encodeURIComponent(apiKey)}` : '';
  return callSidecar<ModelDiscoveryResult>(
    `/api/providers/${encodeURIComponent(providerId)}/models/discover${query}`,
    { method: 'POST' },
  );
}

/** 读上次拉取的模型列表缓存。纯读库，不发上游请求。 */
export function listDiscoveredModels(providerId: string): Promise<DiscoveredModel[]> {
  return callSidecar<DiscoveredModel[]>(
    `/api/providers/${encodeURIComponent(providerId)}/models/discovered`,
  );
}

export function listModels(providerId?: string): Promise<ModelConfig[]> {
  const query = providerId ? `?provider_id=${encodeURIComponent(providerId)}` : '';
  return callSidecar<ModelConfig[]>(`/api/models${query}`);
}

export function createModel(payload: ModelConfigCreateRequest): Promise<ModelConfig> {
  return callSidecar<ModelConfig>('/api/models', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

/** 改模型配置。「一个 Key 下多个模型独立启停」靠这个端点的 enabled 实现。 */
export function updateModel(
  modelConfigId: string,
  payload: ModelConfigUpdateRequest,
): Promise<ModelConfig> {
  return callSidecar<ModelConfig>(`/api/models/${encodeURIComponent(modelConfigId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export function deleteModel(modelConfigId: string): Promise<{ deleted: boolean; message: string }> {
  return callSidecar<{ deleted: boolean; message: string }>(
    `/api/models/${encodeURIComponent(modelConfigId)}`,
    { method: 'DELETE' },
  );
}

export function listCapabilityBindings(): Promise<CapabilityBinding[]> {
  return callSidecar<CapabilityBinding[]>('/api/capability-bindings');
}

export function bindCapabilitySlot(
  slot: CapabilitySlot,
  payload: CapabilityBindingRequest,
): Promise<{ slot: CapabilitySlot; bound: boolean; message: string }> {
  return callSidecar<{ slot: CapabilitySlot; bound: boolean; message: string }>(
    `/api/capability-bindings/${encodeURIComponent(slot)}`,
    { method: 'PUT', body: JSON.stringify(payload) },
  );
}

export function listAgents(): Promise<AgentModelStatus[]> {
  return callSidecar<AgentModelStatus[]>('/api/agents');
}

export function bindAgent(
  agentId: string,
  payload: AgentBindingRequest,
): Promise<{ agent_id: string; bound: boolean; message: string }> {
  return callSidecar<{ agent_id: string; bound: boolean; message: string }>(
    `/api/agents/${encodeURIComponent(agentId)}/binding`,
    { method: 'PUT', body: JSON.stringify(payload) },
  );
}

export function updateAgentLimits(
  agentId: string,
  payload: AgentLimitsRequest,
): Promise<AgentLimitsView> {
  return callSidecar<AgentLimitsView>(
    `/api/agents/${encodeURIComponent(agentId)}/limits`,
    { method: 'PATCH', body: JSON.stringify(payload) },
  );
}

export function getReadiness(): Promise<ReadinessReport> {
  return callSidecar<ReadinessReport>('/api/readiness');
}

/** 动作前按本次专项与修订预算检查；不将全局槽位完整度当作门禁。 */
export function getOperationReadiness(operation: string, checks: string[] = [], revisionMaxRounds = 3): Promise<OperationReadiness> {
  const query = new URLSearchParams({ specialist_checks: checks.join(','), revision_max_rounds: String(revisionMaxRounds) });
  return callSidecar<OperationReadiness>(`/api/readiness/operations/${encodeURIComponent(operation)}?${query}`);
}

export async function ensureOperationReady(operation: string, consented: boolean, checks: string[] = [], revisionMaxRounds = 3): Promise<void> {
  const result = await getOperationReadiness(operation, checks, revisionMaxRounds);
  if (!result.ready) throw new Error(result.issues.join(' ') || '本次操作的模型尚不可用，请检查用途配置。');
  if (result.requires_cloud_consent && !consented) throw new Error('本次操作使用云端模型，请先确认云端传输告知。');
}
