import { callSidecar } from '@/services/sidecarClient';

export interface ChapterReference {
  reference_id: string; document_id: string; title: string; excerpt: string;
  state: 'ready' | 'stale' | 'missing'; source_hash: string;
}
const path = (projectId: string, chapterId: string) => `/api/projects/${encodeURIComponent(projectId)}/chapters/${encodeURIComponent(chapterId)}/references`;
export const listChapterReferences = (projectId: string, chapterId: string) => callSidecar<ChapterReference[]>(path(projectId, chapterId));
export const addChapterReference = (projectId: string, chapterId: string, documentId: string, excerpt: string) =>
  callSidecar<ChapterReference>(path(projectId, chapterId), { method: 'POST', body: JSON.stringify({ document_id: documentId, excerpt }) });
export const removeChapterReference = (projectId: string, chapterId: string, referenceId: string) =>
  callSidecar(path(projectId, chapterId) + '/' + encodeURIComponent(referenceId), { method: 'DELETE' });
