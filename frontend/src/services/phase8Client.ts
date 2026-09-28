import type { RevisionPatch, RevisionPatchListResponse } from '@/types/phase8';
import type { CraftReferenceResponse, StyleProfileResponse, StyleProfileVersionsResponse } from '@/types/phase8';
import { callSidecar } from '@/services/sidecarClient';

/**
 * 可选的取消信号（规格 18.6「所有耗时操作必须有进度、可取消」）。
 *
 * 只在 signal 存在时才写进 RequestInit：tsconfig 开了
 * exactOptionalPropertyTypes，显式传 undefined 会被判为类型错误。
 */
function withSignal(init: RequestInit, signal?: AbortSignal): RequestInit {
  return signal ? { ...init, signal } : init;
}

export function fetchCraftReference(projectId: string, signal?: AbortSignal): Promise<CraftReferenceResponse | null> {
  return callSidecar<CraftReferenceResponse | null>(`/api/projects/${encodeURIComponent(projectId)}/craft-reference`, withSignal({}, signal));
}

export function saveCraftReference(projectId: string, craftReference: CraftReferenceResponse['craft_reference'], signal?: AbortSignal): Promise<CraftReferenceResponse> {
  return callSidecar<CraftReferenceResponse>(`/api/projects/${encodeURIComponent(projectId)}/craft-reference`, withSignal({
    method: 'PUT', body: JSON.stringify({ craft_reference: craftReference }),
  }, signal));
}

export function fetchStyleProfile(projectId: string, signal?: AbortSignal): Promise<StyleProfileResponse> {
  return callSidecar<StyleProfileResponse>(`/api/projects/${encodeURIComponent(projectId)}/style-profile`, withSignal({}, signal));
}

export function fetchStyleProfileVersions(projectId: string, signal?: AbortSignal): Promise<StyleProfileVersionsResponse> {
  return callSidecar<StyleProfileVersionsResponse>(`/api/projects/${encodeURIComponent(projectId)}/style-profile/versions`, withSignal({}, signal));
}

export function previewStyleProfile(projectId: string, sampleText: string, sourceNote: string, signal?: AbortSignal): Promise<StyleProfileResponse> {
  return callSidecar<StyleProfileResponse>(`/api/projects/${encodeURIComponent(projectId)}/style-profile/preview`, withSignal({
    method: 'POST', body: JSON.stringify({ source_type: 'self_written', sample_text: sampleText, source_note: sourceNote.trim() || null }),
  }, signal));
}

export function distillStyleProfile(projectId: string, sampleText: string, signal?: AbortSignal, sourceNote = ''): Promise<StyleProfileResponse> {
  return callSidecar<StyleProfileResponse>(`/api/projects/${encodeURIComponent(projectId)}/style-profile/distill`, withSignal({
    method: 'POST', body: JSON.stringify({ source_type: 'self_written', sample_text: sampleText, source_note: sourceNote.trim() || null }),
  }, signal));
}

export function fetchRevisionPatches(chapterId: string, signal?: AbortSignal): Promise<RevisionPatchListResponse> {
  return callSidecar<RevisionPatchListResponse>(`/api/chapters/${encodeURIComponent(chapterId)}/revision-patches`, withSignal({}, signal));
}

export function confirmRevisionPatch(patchId: string, signal?: AbortSignal): Promise<RevisionPatch> {
  return callSidecar<RevisionPatch>(`/api/revision-patches/${encodeURIComponent(patchId)}/confirm`, withSignal({ method: 'POST' }, signal));
}

export function rejectRevisionPatch(patchId: string, reason: string, signal?: AbortSignal): Promise<RevisionPatch> {
  return callSidecar<RevisionPatch>(`/api/revision-patches/${encodeURIComponent(patchId)}/reject`, withSignal({
    method: 'POST', body: JSON.stringify({ reason }),
  }, signal));
}
