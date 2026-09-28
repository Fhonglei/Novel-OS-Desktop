import { callSidecar } from '@/services/sidecarClient';
import type { GenerationParams } from '@/types/novel';

export interface ProjectSettingsView extends GenerationParams {
  project_id: string;
  title: string;
  genre: string;
  target_total_words: number | null;
  pov_mode: 'third_limited' | 'third_omniscient' | 'first';
  scenes_per_chapter_min: number;
  scenes_per_chapter_max: number;
  hook_required: boolean;
  chapter_count: number;
  committed_word_count: number;
}

export function fetchProjectSettings(projectId: string): Promise<ProjectSettingsView> {
  return callSidecar(`/api/projects/${encodeURIComponent(projectId)}`);
}

export function updateProjectSettings(projectId: string, changes: Record<string, string | number | boolean | null>): Promise<ProjectSettingsView> {
  return callSidecar(`/api/projects/${encodeURIComponent(projectId)}`, { method: 'PUT', body: JSON.stringify(changes) });
}
