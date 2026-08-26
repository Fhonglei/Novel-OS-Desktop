import { callSidecar, callSidecarStream } from '@/services/sidecarClient';
import type { ChatMessage, ChatMode, ChatSession, MessageSendResponse } from '@/types/chat';

export function listSessions(projectId: string, mode: ChatMode): Promise<ChatSession[]> {
  return callSidecar(`/api/chat/sessions?project_id=${encodeURIComponent(projectId)}&mode=${mode}`);
}
export function createSession(project_id: string, mode: ChatMode): Promise<ChatSession> {
  return callSidecar('/api/chat/sessions', { method: 'POST', body: JSON.stringify({ project_id, mode }) });
}
export function deleteSession(sessionId: string): Promise<{ ok: boolean }> {
  return callSidecar(`/api/chat/sessions/${encodeURIComponent(sessionId)}`, { method: 'DELETE' });
}
export function listMessages(sessionId: string): Promise<ChatMessage[]> {
  return callSidecar(`/api/chat/sessions/${encodeURIComponent(sessionId)}/messages`);
}
export function sendMessage(sessionId: string, content: string, tags: string[]): Promise<MessageSendResponse> {
  return callSidecar(`/api/chat/sessions/${encodeURIComponent(sessionId)}/messages`, { method: 'POST', body: JSON.stringify({ content, tags }) });
}
export function streamMessages(sessionId: string, signal?: AbortSignal): Promise<Response> {
  return callSidecarStream(`/api/chat/sessions/${encodeURIComponent(sessionId)}/stream`, signal);
}
export function confirmAction(requestId: string): Promise<{ ok: boolean; status: string }> {
  return callSidecar(`/api/chat/actions/${encodeURIComponent(requestId)}/confirm`, { method: 'POST' });
}
export function rejectAction(requestId: string): Promise<{ ok: boolean; status: string }> {
  return callSidecar(`/api/chat/actions/${encodeURIComponent(requestId)}/reject`, { method: 'POST', body: JSON.stringify({ reason: '用户拒绝' }) });
}
export function executeAction(request_id: string): Promise<{ status: string; result?: unknown; error?: string }> {
  return callSidecar('/api/chat/actions/execute', { method: 'POST', body: JSON.stringify({ request_id }) });
}
