/** 项目级设定检索与候选确认，写入仍走后端原有的确认与历史机制。 */
import { callSidecar } from '@/services/sidecarClient';
import type { AssetView } from '@/types/inspector';

const q = encodeURIComponent;

export function searchBibleAssets(projectId: string, query: string): Promise<AssetView[]> {
  return callSidecar(`/api/projects/${q(projectId)}/bible-search?query=${q(query)}`);
}

export function fetchPendingAssetProposals(projectId: string): Promise<AssetView[]> {
  return callSidecar(`/api/projects/${q(projectId)}/proposals`);
}

export function acceptAssetProposal(
  assetId: string,
  input: { targetStatus: 'canon' | 'plan'; reason?: string },
): Promise<AssetView> {
  return callSidecar(`/api/proposals/${q(assetId)}/accept`, {
    method: 'POST',
    body: JSON.stringify({ target_status: input.targetStatus, reason: input.reason ?? null }),
  });
}

export function rejectAssetProposal(assetId: string, reason: string): Promise<AssetView> {
  return callSidecar(`/api/proposals/${q(assetId)}/reject`, {
    method: 'POST', body: JSON.stringify({ reason }),
  });
}
