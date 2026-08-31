import { callSidecar } from '@/services/sidecarClient';
import type { EditorialStatus } from '@/types/editorial';

/** AI 编辑部状态：31 个 Agent 的实时快照（规格第 7 章、18.1）。 */
export const fetchEditorialStatus = (projectId?: string) =>
  callSidecar<EditorialStatus>(
    projectId ? `/api/editorial/status?project_id=${encodeURIComponent(projectId)}` : '/api/editorial/status',
  );
