/**
 * 上下文明细的调用。
 *
 * 串两个现成接口：先取该章最新 packet，再取它的 breakdown 与详情。
 * 前端不重算任何聚合——重算出来的第二份口径迟早与后端对不上。
 */

import { callSidecar } from '@/services/sidecarClient';
import type {
  ContextPacketDetail, SourceTypeBreakdownEntry,
} from '@/features/context/contextTypes';

const q = encodeURIComponent;

export interface ContextPacketBundle {
  packet: ContextPacketDetail;
  breakdown: SourceTypeBreakdownEntry[];
}

/**
 * 某章最近一次组装的上下文全貌。
 *
 * 返回 null 表示这一章还没组装过上下文——与「组装过但十类都是 0」
 * 是两件不同的事，不能混成一句「暂无数据」。
 */
export async function fetchLatestContextPacket(
  chapterId: string,
  signal?: AbortSignal,
): Promise<ContextPacketBundle | null> {
  const init = signal ? { signal } : {};
  const summaries = await callSidecar<{ packet_id: string }[]>(
    `/api/chapters/${q(chapterId)}/context-packets?limit=1`,
    init,
  );
  const first = summaries[0];
  if (first === undefined) return null;
  const [packet, breakdown] = await Promise.all([
    callSidecar<ContextPacketDetail>(`/api/context-packets/${q(first.packet_id)}`, init),
    callSidecar<SourceTypeBreakdownEntry[]>(
      `/api/context-packets/${q(first.packet_id)}/breakdown`,
      init,
    ),
  ]);
  return { packet, breakdown };
}
