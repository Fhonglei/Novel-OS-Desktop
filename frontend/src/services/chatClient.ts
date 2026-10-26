import { callSidecar, callSidecarStream } from '@/services/sidecarClient';
import { consumeSse } from '@/services/sseClient';
import type { AgenticMessageOptions, AgenticMessageResponse, ChatMessage, ChatMode, ChatSession, MessageSendResponse, MessageStructureResponse } from '@/types/chat';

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

/**
 * 把一条 AI 回复整理成待确认的设定提案卡。
 *
 * 不是直接保存：后端只新增一条 assistant 产物消息及其卡片；用户仍须先批准
 * 卡片，再在设定库中批准 candidate，才可能成为 Canon（最高原则 17）。
 */
export function structureMessage(messageId: string): Promise<MessageStructureResponse> {
  return callSidecar(`/api/chat/messages/${encodeURIComponent(messageId)}/structure`, {
    method: 'POST',
  });
}
/**
 * 发一句话。
 *
 * `focus` 带上「用户此刻在看哪一章、选了哪一段」。后端造操作卡时需要它：
 * 审校卡、润色/重写卡、Canon 确认卡的契约都要求 `chapter_id`（`min_length=1`），
 * 选区两张还要 `span_start`/`span_end`。不带的话后端只能造出违反自身契约的
 * 空 payload，确认后执行必然失败。
 *
 * 刻意不塞进 `tags`：tags 进 ContextPacket 参与检索（规格 11.2），
 * 而章节与选区是「这次请求的对象」，不是检索线索。混进去会污染上下文。
 *
 * `requestedAction` 是输入框旁边的档位（「回答」/「派活」），同理单列一个
 * 字段。它原先也塞在 `tags` 里发成 `intent:prose` —— 那条通路的终点是
 * Lorebook 按标签检索，档位到不了意图分发那一层，于是那个下拉其实决定不了
 * 任何事。后端把它当强先验交给意图分发，仍以用户这句话为判据。
 */
export function sendMessage(
  sessionId: string,
  content: string,
  tags: string[],
  focus?: { chapter_id?: string; span_start?: number; span_end?: number },
  requestedAction?: 'answer' | 'prose',
): Promise<MessageSendResponse> {
  return callSidecar(`/api/chat/sessions/${encodeURIComponent(sessionId)}/messages`, {
    method: 'POST',
    body: JSON.stringify({
      content, tags,
      ...(requestedAction ? { requested_action: requestedAction } : {}),
      ...(focus ?? {}),
    }),
  });
}
/**
 * 发一句话，让 AI 自己查设定、提问、提交提案（规格 4.2、4.3）。
 *
 * ## 与 `sendMessage` 的区别
 *
 * `sendMessage` 那条路先分类，再由后端按意图挑一条分支——模型拿不到项目
 * 数据，也没法说「我想先看看现有设定再决定」。这条路让模型自己决定读什么、
 * 什么时候该问作者、什么时候把整理好的设定提交上来。
 *
 * ## 闸门没有变松
 *
 * 写操作仍然只产出待确认卡；用户确认后落成 candidate，还要在设定库里再批
 * 一次才成为 Canon（最高原则 13、17）。变的只是「谁决定调什么」。
 *
 * ## 调用方要按 `stop_reason` 分派
 *
 * 四种停止原因对应四种界面反应，见 `ToolStopReason`。特别是 `max_rounds`：
 * 那种情况的答复基于不完整的信息，界面**必须**明示，否则用户会把它当成
 * 完整答案——而正文本身读起来是完整的。
 */
export function sendMessageAgentic(
  sessionId: string,
  content: string,
  options: AgenticMessageOptions = {},
): Promise<AgenticMessageResponse> {
  const { signal, ...context } = options;
  return callSidecar(`/api/chat/sessions/${encodeURIComponent(sessionId)}/agentic`, {
    method: 'POST',
    body: JSON.stringify({ content, ...context }),
    ...(signal ? { signal } : {}),
  });
}

/** 服务端协作停止：收到 cancelling 时，仍须等待本轮响应确认 cancelled。 */
export function cancelAgenticMessage(sessionId: string, turnId: string): Promise<{ status: 'cancelling' | 'completed' }> {
  return callSidecar(`/api/chat/sessions/${encodeURIComponent(sessionId)}/agentic/${encodeURIComponent(turnId)}/cancel`, { method: 'POST' });
}

export function editAction(requestId: string, changes: Record<string, unknown>): Promise<{ ok: boolean; status: string }> {
  return callSidecar(`/api/chat/actions/${encodeURIComponent(requestId)}`, {
    method: 'PATCH', body: JSON.stringify({ changes }),
  });
}

/** 流式回复的一次事件。`done` 的载荷与 `sendMessage` 的响应同构。 */
export type ChatStreamEvent =
  | { type: 'delta'; text: string }
  | { type: 'done'; result: MessageSendResponse }
  | { type: 'error'; error: string };

/**
 * 发一句话并逐段接收回复。
 *
 * ## 为什么是 POST 而不是订阅
 *
 * 原先 `GET .../stream` 重播的是**已经落库**的最后一条 assistant 消息
 * （按空格切片，中文根本切不开）。那个重播直接导致了审计 P0-1：本函数的
 * 调用方先 `listMessages()` 拿到那条回复，又把重播的内容累加一遍，
 * 于是每条回复在界面上显示两次。
 *
 * 现在一次请求里完成「收下这句话 → 判意图 → 边生成边推」。
 *
 * ## 调用方仍然必须以持久化历史为唯一来源
 *
 * `delta` 只用于**显示中**的那个气泡。收到 `done` 之后要丢掉这个临时气泡、
 * 重新 `listMessages()` 整体替换 —— 不能把攒下来的文本追加进消息列表，
 * 那就又回到「同一条回复渲染两次」。
 *
 * 收到 `error` 时后端没有落 assistant 消息，所以临时气泡也要丢掉。
 */
export async function streamMessage(
  sessionId: string,
  content: string,
  tags: string[],
  onEvent: (event: ChatStreamEvent) => void,
  focus?: { chapter_id?: string; span_start?: number; span_end?: number },
  requestedAction?: 'answer' | 'prose',
  signal?: AbortSignal,
): Promise<void> {
  const response = await callSidecarStream(
    `/api/chat/sessions/${encodeURIComponent(sessionId)}/stream`,
    signal,
    {
      content, tags,
      ...(requestedAction ? { requested_action: requestedAction } : {}),
      ...(focus ?? {}),
    },
  );
  await consumeSse(response, ({ event, data }) => {
    /*
     * 单条事件解析失败不该让整条流断掉：后面的段落可能是好的，而且
     * `done` 还没到。所以解析不了就当没这一段，交给流末尾去收尾。
     */
    let payload: Record<string, unknown>;
    try {
      payload = JSON.parse(data) as Record<string, unknown>;
    } catch {
      return;
    }
    if (event === 'delta') {
      onEvent({ type: 'delta', text: String(payload.text ?? '') });
    } else if (event === 'done') {
      onEvent({ type: 'done', result: payload as unknown as MessageSendResponse });
    } else if (event === 'error') {
      onEvent({ type: 'error', error: String(payload.error ?? '生成失败') });
    }
  });
}
export function confirmAction(requestId: string, selection?: import('@/types/chat').BatchApproval): Promise<{ ok: boolean; status: string }> {
  return callSidecar(`/api/chat/actions/${encodeURIComponent(requestId)}/confirm`, { method: 'POST', ...(selection ? { body: JSON.stringify(selection) } : {}) });
}
export function rejectAction(requestId: string): Promise<{ ok: boolean; status: string }> {
  return callSidecar(`/api/chat/actions/${encodeURIComponent(requestId)}/reject`, { method: 'POST', body: JSON.stringify({ reason: '用户拒绝' }) });
}
export function executeAction(request_id: string): Promise<{ status: string; result?: unknown; error?: string }> {
  return callSidecar('/api/chat/actions/execute', { method: 'POST', body: JSON.stringify({ request_id }) });
}
