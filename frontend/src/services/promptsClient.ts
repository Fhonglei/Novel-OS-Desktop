import { callSidecar } from '@/services/sidecarClient';
export interface PromptMeta { agent_id: string; current_version: string; versions: string[] | { version: string; created_at?: string; note?: string }[]; [key: string]: unknown; }
export const listPrompts = () => callSidecar<{ agent_id: string; current_version: string }[]>('/api/prompts');
export const getPrompt = (agentId: string) => callSidecar<PromptMeta>(`/api/prompts/${encodeURIComponent(agentId)}`);
export const getVersion = (agentId: string, version: string) => callSidecar<{ content: string }>(`/api/prompts/${encodeURIComponent(agentId)}/versions/${encodeURIComponent(version)}`);
export const createVersion = (agentId: string, version: string, content: string, note: string) => callSidecar(`/api/prompts/${encodeURIComponent(agentId)}/versions`, { method: 'POST', body: JSON.stringify({ version, content, note }) });
export const setCurrentVersion = (agentId: string, version: string) => callSidecar(`/api/prompts/${encodeURIComponent(agentId)}/current-version`, { method: 'PUT', body: JSON.stringify({ version }) });
