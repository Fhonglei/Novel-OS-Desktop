import { callSidecar } from '@/services/sidecarClient';
import type { ProjectSummary, ChapterSummary, VolumeSummary } from '@/types/novel';

export interface ManagedProject extends ProjectSummary { is_hidden: boolean }

export const listManagedProjects = () => callSidecar<ManagedProject[]>('/api/projects?include_hidden=true');

export const setProjectHidden = (id: string, isHidden: boolean) =>
  callSidecar<ManagedProject>(`/api/projects/${encodeURIComponent(id)}/visibility`, {
    method: 'PUT', body: JSON.stringify({ is_hidden: isHidden }),
  });

export const renameVolume = (id: string, title: string) =>
  callSidecar<VolumeSummary>(`/api/volumes/${encodeURIComponent(id)}`, {
    method: 'PUT', body: JSON.stringify({ title }),
  });

export const moveChapter = (id: string, from: string, to: string) =>
  callSidecar<ChapterSummary>(`/api/chapters/${encodeURIComponent(id)}/move`, {
    method: 'POST', body: JSON.stringify({ expected_volume_id: from, volume_id: to }),
  });
