/**
 * 模型「额外请求参数」文本框的解析。
 *
 * 这一栏的典型用途是关掉服务商默认开启的思考：不关的话思考 token 吃掉输出额度，
 * 上游回空正文，整章生成在中途失败。填错格式必须在提交前说清，不能静默发出去。
 */
import { describe, expect, it } from 'vitest';

import { parseExtraBody } from '@/features/settings/ModelSection';

describe('parseExtraBody', () => {
  it('空白视同未填', () => {
    expect(parseExtraBody('')).toBeNull();
    expect(parseExtraBody('  \n ')).toBeNull();
    expect(parseExtraBody('{}')).toBeNull();
  });

  it('合法对象原样返回', () => {
    expect(parseExtraBody('{"thinking": {"type": "disabled"}}')).toEqual({ thinking: { type: 'disabled' } });
  });

  it('不是 JSON 时给出能照着改的中文提示', () => {
    expect(() => parseExtraBody("{thinking: 'off'}")).toThrow(/不是合法的 JSON/);
  });

  it('数组、字符串、null 都不是对象', () => {
    expect(() => parseExtraBody('["thinking"]')).toThrow(/JSON 对象/);
    expect(() => parseExtraBody('"off"')).toThrow(/JSON 对象/);
    expect(() => parseExtraBody('null')).toThrow(/JSON 对象/);
  });
});
