/** API 使用 Python Unicode 码点；浏览器与 CodeMirror 使用 UTF-16 码元。 */
export function utf16ToCodePointOffset(text: string, offset: number): number | null {
  if (!Number.isInteger(offset) || offset < 0 || offset > text.length) return null;
  // 拒绝把一个补充平面字符拆成两半，不能悄悄扩大或缩小作者的选区。
  if (offset > 0 && offset < text.length
    && text.charCodeAt(offset - 1) >= 0xd800 && text.charCodeAt(offset - 1) <= 0xdbff
    && text.charCodeAt(offset) >= 0xdc00 && text.charCodeAt(offset) <= 0xdfff) return null;
  return Array.from(text.slice(0, offset)).length;
}

/** 把服务端区间转回编辑器区间；越界拒绝定位，零宽插入位置允许保留。 */
export function codePointRangeToUtf16(text: string, start: number, end: number): {
  from: number; to: number;
} | null {
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end < start) return null;
  const offsets = [0];
  let offset = 0;
  for (const point of text) offsets.push(offset += point.length);
  const from = offsets[start], to = offsets[end];
  return from === undefined || to === undefined ? null : { from, to };
}
