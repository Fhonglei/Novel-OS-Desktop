import { callSidecar } from '@/services/sidecarClient';
import type { ChatMessageFocus } from '@/types/chat';

export interface AssistantTask {
  task_id: string;
  session_id: string;
  revision: number;
  status: string;
  message: string | null;
  original_request: string;
  final_message_id: string | null;
  usage: { calls?: number; tokens?: number; cost?: number; cost_unknown?: boolean };
  budget: { max_calls: number };
  children?: { job_id: string; status: string; chapter_id: string | null; progress_note: string | null }[];
  control_pending?: boolean;
  waiting_kind?: string | null;
  pending_question?: string | null;
  pending_options?: { label: string; fills: string; description?: string | null }[];
  configuration_change?: { hash: string; previous_model: string; current_model: string; changes: string[] } | null;
}

export interface AssistantTaskPage { items: AssistantTask[]; next_cursor: number | null }

export interface AssistantTaskDetails {
  goals: string[];
  prohibitions: string[];
  acceptance: { item_id: string; chapter_id: string; chapter_label: string; field?: string; passed: boolean }[];
  revisions: { revision: number; content: string; created_at: string }[];
  next_revision_cursor: number | null;
}

const prefix = (sessionId: string) => `/api/chat/sessions/${encodeURIComponent(sessionId)}/tasks`;
export function listAssistantTasks(sessionId: string): Promise<AssistantTask[]> {
  return callSidecar(prefix(sessionId));
}
export function listAssistantTaskHistory(sessionId: string, before?: number): Promise<AssistantTaskPage> {
  return callSidecar(`${prefix(sessionId)}/history${before === undefined ? '' : `?before=${before}`}`);
}
export function getAssistantTask(sessionId: string, taskId: string): Promise<AssistantTask> {
  return callSidecar(`${prefix(sessionId)}/${encodeURIComponent(taskId)}`);
}
export function getAssistantTaskDetails(sessionId: string, taskId: string, beforeRevision?: number): Promise<AssistantTask & { details: AssistantTaskDetails }> {
  return callSidecar(`${prefix(sessionId)}/${encodeURIComponent(taskId)}?details=true${beforeRevision === undefined ? '' : `&before_revision=${beforeRevision}`}`);
}
export function createAssistantTask(sessionId: string, requestId: string, content: string, tags: string[], focus: ChatMessageFocus): Promise<AssistantTask> {
  return callSidecar(prefix(sessionId), { method: 'POST', body: JSON.stringify({ request_id: requestId, content, tags, ...focus, requested_action: 'execute' }) });
}
export function controlAssistantTask(sessionId: string, taskId: string, action: 'resume' | 'pause' | 'cancel', configurationHash?: string): Promise<AssistantTask> {
  return callSidecar(`${prefix(sessionId)}/${encodeURIComponent(taskId)}/${action}`, {
    method: 'POST', ...(action === 'cancel' ? { body: JSON.stringify({ include_children: true }) }
      : configurationHash ? { body: JSON.stringify({ adopt_configuration_hash: configurationHash }) } : {}),
  });
}
export function reviseAssistantTask(sessionId: string, taskId: string, content: string, requestId: string): Promise<AssistantTask> {
  return callSidecar(`${prefix(sessionId)}/${encodeURIComponent(taskId)}/revisions`, { method: 'POST', body: JSON.stringify({ content, request_id: requestId }) });
}
