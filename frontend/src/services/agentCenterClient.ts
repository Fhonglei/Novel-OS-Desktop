import { callSidecar } from '@/services/sidecarClient';
import type { JobView } from '@/types/inspector';

export interface CollaborationItem {
  kind: 'job' | 'postcommit' | 'delegation';
  id: string; chapter_id: string | null; chapter_title: string | null; chapter_number: number | null;
  status: string; created_at: string; updated_at: string;
  job: JobView | null; audit_count: number | null; actions: Array<'pause' | 'resume' | 'cancel'>;
  delegation: null | {
    session_id: string; session_title: string; turn_id: string; step_id: string;
    agent_id: string; instruction: string; blueprint_job_id: string | null;
  };
}
export interface CollaborationResponse {
  items: CollaborationItem[]; history_total: number; limit: number; offset: number;
  plans: Record<string, { explanation: string; steps: Array<{ title: string; status: string }> }>;
}
export const fetchCollaborations = (projectId: string, offset = 0) =>
  callSidecar<CollaborationResponse>(`/api/projects/${encodeURIComponent(projectId)}/agent-center?offset=${offset}`);
