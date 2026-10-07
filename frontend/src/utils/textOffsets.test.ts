import { describe, expect, it } from 'vitest';
import { codePointRangeToUtf16, utf16ToCodePointOffset } from './textOffsets';

describe('正文坐标边界', () => {
  const text = '甲😀𠮷乙e\u0301';

  it('表情和扩展汉字各占一个 API 字符，组合重音不被当作单个码点', () => {
    expect(utf16ToCodePointOffset(text, 3)).toBe(2);
    expect(utf16ToCodePointOffset(text, 6)).toBe(4);
    expect(utf16ToCodePointOffset(text, 8)).toBe(6);
    expect(codePointRangeToUtf16(text, 2, 4)).toEqual({ from: 3, to: 6 });
    expect(codePointRangeToUtf16(text, 4, 6)).toEqual({ from: 6, to: 8 });
  });

  it('拒绝半个代理对及越界坐标，不能把错误选区截断成合法选区', () => {
    expect(utf16ToCodePointOffset(text, 2)).toBeNull();
    expect(utf16ToCodePointOffset(text, 4)).toBeNull();
    expect(utf16ToCodePointOffset(text, 99)).toBeNull();
    expect(codePointRangeToUtf16(text, 0, 7)).toBeNull();
    expect(codePointRangeToUtf16(text, 4, 2)).toBeNull();
    expect(codePointRangeToUtf16(text, 0.5, 2)).toBeNull();
  });

  it('空文档与文末零宽插入位置保持精确', () => {
    expect(codePointRangeToUtf16('', 0, 0)).toEqual({ from: 0, to: 0 });
    expect(codePointRangeToUtf16(text, 6, 6)).toEqual({ from: 8, to: 8 });
    expect(utf16ToCodePointOffset('', 0)).toBe(0);
  });
});
