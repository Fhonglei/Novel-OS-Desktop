/** 服务端时间保留时区语义；显示本地时间，原串用于精确复制与诊断。 */
export function displayTime(value: string | null | undefined, full = false): string {
  if (!value) return '时间未记录';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '时间格式无效';
  return date.toLocaleString('zh-CN', { ...(full ? { year: 'numeric' } : {}),
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', ...(full ? { second: '2-digit' } : {}), hour12: false });
}
