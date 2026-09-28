import type { ContextPacketDetail } from '@/features/context/contextTypes';

/** 同一来源的裁剪记录和保留片段会同时存在，数量按来源合并，token 按实际丢弃记录累加。 */
export function contextTruncation(packet: ContextPacketDetail) {
  const key = (source: { source_type: string; source_id: string | null }) =>
    JSON.stringify([source.source_type, source.source_id]);
  const dropped = new Set(packet.truncated_sources.filter(item => item.dropped_entirely).map(key));
  const partial = new Set([
    ...packet.truncated_sources.filter(item => !item.dropped_entirely).map(key),
    ...packet.sections.filter(item => item.truncated).map(key),
  ]);
  // 某来源先被截尾、再因总预算整条丢弃，最终按整条丢弃呈现。
  for (const source of dropped) partial.delete(source);
  return {
    count: dropped.size + partial.size,
    droppedEntirely: dropped.size,
    partialCount: partial.size,
    droppedTokens: packet.truncated_sources.reduce((total, item) => total + item.dropped_tokens, 0),
  };
}
