/**
 * sidecarClient 错误透出测试。
 *
 * 存在原因：连接测试排障时前端只显示「HTTP 400」，因为后端的
 * `HTTPException(detail={"error": ..., "message": ...})` 是对象形态，
 * 旧代码只认字符串 `detail`，把中文原因整段丢掉（规格 23.1）。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@tauri-apps/api/core', () => ({
  invoke: vi.fn(async () => ({
    host: '127.0.0.1',
    port: 1234,
    token: 'launch-token-for-test',
    pid: 1,
    version: '0.1.0',
  })),
}));

import { callSidecar, resetConnection } from '@/services/sidecarClient';

function jsonResponse(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as unknown as Response;
}

describe('callSidecar 错误透出', () => {
  beforeEach(() => {
    resetConnection();
    vi.stubGlobal('fetch', vi.fn());
  });

  it('对象形态的 detail 也要把中文原因显示出来，而不是只剩 HTTP 400', async () => {
    vi.mocked(fetch).mockResolvedValue(
      jsonResponse(400, {
        detail: { error: 'no_model_config', message: '该 Provider 下没有启用的模型配置，无法做连接测试。' },
      }),
    );

    await expect(callSidecar('/api/providers/p1/test', { method: 'POST' })).rejects.toThrow(
      /该 Provider 下没有启用的模型配置/,
    );
  });

  it('422 字段错误数组也要显示具体中文原因', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse(422, {
      detail: [{ loc: ['body', 'model_name'], msg: '字段不能为空', type: 'value_error' }],
    }));
    await expect(callSidecar('/api/models', { method: 'POST', body: '{}' })).rejects.toThrow('model_name：字段不能为空');
  });
  it('字符串形态的 detail 保持原有行为', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse(400, { detail: 'agent_id 格式不合法' }));

    await expect(callSidecar('/api/prompts/x')).rejects.toThrow(/agent_id 格式不合法/);
  });

  it('响应体不是 JSON 时保留状态码，不吞掉错误', async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: false,
      status: 502,
      json: async () => {
        throw new Error('not json');
      },
    } as unknown as Response);

    await expect(callSidecar('/api/providers')).rejects.toThrow(/HTTP 502/);
  });
});

describe('Content-Type 的补法', () => {
  beforeEach(() => {
    resetConnection();
    vi.stubGlobal('fetch', vi.fn());
  });

  function headersOf(): Headers {
    const call = vi.mocked(fetch).mock.calls[0];
    return new Headers((call?.[1] as RequestInit).headers);
  }

  it('JSON 请求体自动补 application/json', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse(200, {}));
    await callSidecar('/api/providers', { method: 'POST', body: JSON.stringify({ a: 1 }) });
    expect(headersOf().get('Content-Type')).toBe('application/json');
  });

  it('FormData 请求体绝不能被补 Content-Type', async () => {
    /*
     * 这一条守的是知识库导入。
     *
     * FormData 的 Content-Type 形如
     * `multipart/form-data; boundary=----WebKitFormBoundaryXXXX`，
     * 那个 boundary 是浏览器随机生成的、只有它自己知道。我们抢先写成
     * `application/json` 的话，请求体是 multipart 而头声明是 JSON，
     * 后端按 JSON 解析 multipart 正文，报的是一个与真实原因毫无关系的
     * 422 校验错误——排查方向会被完全带偏。
     */
    vi.mocked(fetch).mockResolvedValue(jsonResponse(201, {}));
    const form = new FormData();
    form.append('file', new File(['x'], 'a.txt', { type: 'text/plain' }));

    await callSidecar('/api/knowledge/p1/documents', { method: 'POST', body: form });

    expect(headersOf().get('Content-Type')).toBeNull();
  });

  it('令牌头在两种请求体上都要带', async () => {
    // 漏了令牌是 401，而 401 与「配置错了」在界面上长得一样。
    vi.mocked(fetch).mockResolvedValue(jsonResponse(201, {}));
    await callSidecar('/api/knowledge/p1/documents', {
      method: 'POST', body: new FormData(),
    });
    expect(headersOf().get('X-Novel-OS-Token')).toBe('launch-token-for-test');
  });
});
