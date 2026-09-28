import { callSidecar } from '@/services/sidecarClient';

export interface OutlineDraft {
  level: 'volume' | 'near_term' | 'chapter';
  name: string;
  content: string;
  covers_from: number | null;
  covers_to: number | null;
  volume_id: string | null;
  volume_number: number | null;
  beats: string[];
  narrative_lines: Array<{ line_asset_id: string; role: string }>;
}
export interface OutlineEditProposal {
  request_id: string;
  status: 'pending';
  summary: string;
  patch: {
    project_id: string;
    request_id: string;
    items: Array<{ asset_id: string; expected_revision: number; operation: 'update'; draft: OutlineDraft }>;
  };
}
export function isOutlineEditProposal(value: unknown): value is OutlineEditProposal {
  if (!value || typeof value !== 'object') return false;
  const proposal = value as Partial<OutlineEditProposal>;
  const patch = proposal.patch;
  const item = Array.isArray(patch?.items) ? patch.items[0] : null;
  return typeof proposal.request_id === 'string' && proposal.request_id.length > 0
    && typeof proposal.summary === 'string' && typeof patch?.project_id === 'string'
    && patch.request_id === proposal.request_id && patch.items.length === 1
    && typeof item?.asset_id === 'string' && Number.isInteger(item.expected_revision)
    && item.operation === 'update' && typeof item.draft?.name === 'string' && typeof item.draft.content === 'string';
}
export const proposeOutlineEdit = (assetId: string, draft: OutlineDraft, revision: number, reason: string) =>
  callSidecar<OutlineEditProposal>(`/api/outline/${encodeURIComponent(assetId)}`, {
    method: 'PUT', body: JSON.stringify({ draft, expected_revision: revision, reason, target_status: 'plan' }),
  });
export const applyOutlineEdit = (requestId: string) =>
  callSidecar<{ request_id: string; asset_ids: string[]; message: string }>(`/api/outline/proposals/${encodeURIComponent(requestId)}/apply`, { method: 'POST' });
