/**
 * 备用候选客户端（迁移 015）。
 *
 * 每个写操作都返回**整个槽位的配置**，不是被改的那一条：优先级会牵动其余
 * 条目，只更新一条会让界面上的顺序与服务端不一致。
 */

import { callSidecar } from '@/services/sidecarClient';
import type {
  FallbackOffer, FallbackRetryResult, SlotFallbacks,
} from '@/types/fallback';

const q = encodeURIComponent;

export function fetchSlotFallbacks(slot: string): Promise<SlotFallbacks> {
  return callSidecar<SlotFallbacks>(`/api/capability-bindings/${q(slot)}/fallbacks`);
}

export function addFallback(
  slot: string, modelConfigId: string, note?: string,
): Promise<SlotFallbacks> {
  return callSidecar<SlotFallbacks>(`/api/capability-bindings/${q(slot)}/fallbacks`, {
    method: 'POST',
    body: JSON.stringify({ model_config_id: modelConfigId, ...(note ? { note } : {}) }),
  });
}

export function moveFallback(fallbackId: string, priority: number): Promise<SlotFallbacks> {
  return callSidecar<SlotFallbacks>(`/api/fallbacks/${q(fallbackId)}`, {
    method: 'PATCH',
    body: JSON.stringify({ priority }),
  });
}

export function removeFallback(fallbackId: string): Promise<SlotFallbacks> {
  return callSidecar<SlotFallbacks>(`/api/fallbacks/${q(fallbackId)}`, { method: 'DELETE' });
}

// ============================================================================
// 运行时确认闸门
// ============================================================================

/**
 * 这个任务失败了，可以换哪些模型重试。
 *
 * **只是查询。** 读一次不会写任何东西，更不会换模型——后端有一条测试断言
 * 「看过候选不等于用了候选」。
 */
export function fetchFallbackOffer(jobId: string): Promise<FallbackOffer> {
  return callSidecar<FallbackOffer>(`/api/jobs/${q(jobId)}/fallback-offer`);
}

/**
 * 用户选定候选后，改用它重试失败的那个节点。
 *
 * 后端写一条任务级模型覆盖（规格 3.2 第 1 级）再从检查点续跑，
 * 只重跑失败那一个节点。覆盖只作用于这一次任务，不改全局绑定。
 */
export function retryWithFallback(
  jobId: string, fallbackId: string,
): Promise<FallbackRetryResult> {
  return callSidecar<FallbackRetryResult>(`/api/jobs/${q(jobId)}/retry-with-fallback`, {
    method: 'POST',
    body: JSON.stringify({ fallback_id: fallbackId }),
  });
}
