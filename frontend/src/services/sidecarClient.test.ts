/**
 * sidecarClient 错误透出测试。
 *
 * 存在原因：连接测试排障时前端只显示「HTTP 400」，因为后端的
 * `HTTPException(detail={"error": ..., "message": ...})` 是对象形态，
 * 旧代码只认字符串 `detail`，把中文原因整段丢掉（规格 23.1）。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { invoke } from '@tauri-apps/api/core';

vi.mock('@tauri-apps/api/core', () => ({
  invoke: vi.fn(async () => ({
    host: '127.0.0.1',
    port: 1234,
    token: 'launch-token-for-test',
    pid: 1,
    version: '0.1.0',
  })),
}));

import { callSidecar, callSidecarStream, connectToSidecar, downloadFile, resetConnection } from '@/services/sidecarClient';

/** 与 backend/web_main.py 的 CONN_GLOBAL 一致。 */
const INJECTED_KEY = '__NOVEL_OS_CONN__';

function injectConnection(value: unknown): void {
  (window as unknown as Record<string, unknown>)[INJECTED_KEY] = value;
}

function clearInjectedConnection(): void {
  delete (window as unknown as Record<string, unknown>)[INJECTED_KEY];
}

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

describe('callSidecarStream 错误透出', () => {
  beforeEach(() => {
    resetConnection();
    vi.stubGlobal('fetch', vi.fn());
  });

  it('流开始前的 4xx 也要把中文原因显示出来，而不是只剩 HTTP 404', async () => {
    /*
     * 对话流是 POST .../stream。会话不存在、选区不合法这类错误在构造
     * StreamingResponse **之前**就定了状态码，响应体是 JSON 不是 SSE。
     * 只拼状态码的话，对话坞里只剩「HTTP 404」，规格 23.1 要求的原因全丢。
     */
    vi.mocked(fetch).mockResolvedValue(jsonResponse(404, { detail: '会话不存在' }));

    await expect(callSidecarStream('/api/chat/sessions/s1/stream', undefined, { content: '你好' }))
      .rejects.toThrow(/会话不存在/);
    await expect(callSidecarStream('/api/chat/sessions/s1/stream', undefined, { content: '你好' }))
      .rejects.not.toThrow(/HTTP 404$/);
  });

  it('对象形态的 detail 同样透出', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse(422, {
      detail: { error: 'span_invalid', message: '选区必须同时给出起始与结束位置，只给一个无法定位。' },
    }));

    await expect(callSidecarStream('/api/chat/sessions/s1/stream', undefined, { content: '你好' }))
      .rejects.toThrow(/选区必须同时给出起始与结束位置/);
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

/**
 * 浏览器模式的连接来源。
 *
 * 后端 web_main.py 在返回 index.html 时注入 window.__NOVEL_OS_CONN__。
 * 这一组守的是「两条路都活着」：注入存在时用注入，不存在时回落到 Tauri。
 * 任何一边断掉，对应的运行方式就整体起不来，而现象都是白屏。
 */
describe('连接来源：浏览器模式注入优先，Tauri 回落', () => {
  beforeEach(() => {
    resetConnection();
    vi.mocked(invoke).mockClear();
  });

  afterEach(() => {
    clearInjectedConnection();
  });

  it('有注入时用注入的连接信息，不调 Tauri 的 invoke', async () => {
    injectConnection({
      host: '127.0.0.1', port: 8760, token: 'injected-token', pid: 42, version: '0.1.0',
    });

    const conn = await connectToSidecar();

    expect(conn.port).toBe(8760);
    expect(conn.token).toBe('injected-token');
    // 浏览器里 invoke 会抛错。若还去调它，控制台会多一条与真实原因无关的报错。
    expect(invoke).not.toHaveBeenCalled();
  });

  it('没有注入时回落到 Tauri 的 invoke（桌面模式那条路不能断）', async () => {
    const conn = await connectToSidecar();

    expect(invoke).toHaveBeenCalledWith('get_sidecar_connection');
    expect(conn.port).toBe(1234);
  });

  it('注入对象缺字段时回落到 invoke，不拼出 undefined 的地址', async () => {
    /*
     * 守的是排障方向。
     *
     * 残缺的注入（index.html 模板被改、构建产物过期）若被直接采用，
     * buildUrl 会拼出 `http://undefined:undefined/api/...`，
     * 报错指向一个完全不存在的地址——排查会被带到网络配置上去，
     * 而真实原因在构建产物。
     */
    injectConnection({ host: '127.0.0.1' });

    const conn = await connectToSidecar();

    expect(invoke).toHaveBeenCalled();
    expect(conn.port).toBe(1234);
  });

  it('注入的令牌真的会被用在请求头上', async () => {
    injectConnection({
      host: '127.0.0.1', port: 8760, token: 'injected-token', pid: 42, version: '0.1.0',
    });
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(200, {})));

    await callSidecar('/api/projects');

    const call = vi.mocked(fetch).mock.calls[0];
    expect(call?.[0]).toBe('http://127.0.0.1:8760/api/projects');
    expect(new Headers((call?.[1] as RequestInit).headers).get('X-Novel-OS-Token'))
      .toBe('injected-token');
  });
});

/**
 * 后端进程不在时的报错（规格 23.1：说明发生了什么、可以怎么做）。
 *
 * 浏览器模式下这个场景很常见：服务器窗口是用户自己开的，关掉它而页面还开着
 * 是很自然的事。裸的 `TypeError: Failed to fetch` 既不说明原因也不说明下一步。
 */
describe('后端掉线时的中文报错', () => {
  beforeEach(() => {
    resetConnection();
  });

  afterEach(() => {
    clearInjectedConnection();
  });

  it('传输层失败翻译成中文，并说明怎么办', async () => {
    // fetch 规范：网络失败一律抛 TypeError。
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));

    await expect(callSidecar('/api/projects')).rejects.toThrow(/连不上后端服务/);
    await expect(callSidecar('/api/projects')).rejects.toThrow(/serve-web\.ps1/);
  });

  it('中文提示里不残留英文原文', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));

    await expect(callSidecar('/api/projects')).rejects.not.toThrow(/Failed to fetch/);
  });

  it('HTTP 层的错误不能被掉线提示盖掉', async () => {
    /*
     * 401 说明后端还在应答，只是令牌不对。若被翻译成「连不上后端」，
     * 「令牌错了」和「后端没开」在界面上就长得一样，排查方向被带偏。
     */
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
      jsonResponse(401, { error: 'missing_launch_token', message: '请求缺少启动令牌请求头。' }),
    ));

    await expect(callSidecar('/api/projects')).rejects.toThrow(/请求缺少启动令牌/);
    await expect(callSidecar('/api/projects')).rejects.not.toThrow(/连不上后端服务/);
  });

  it('主动取消（AbortError）不得被当成掉线', async () => {
    // 流式请求取消走的是这条。翻译成「连不上」会让用户以为服务挂了。
    const aborted = new Error('The operation was aborted.');
    aborted.name = 'AbortError';
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(aborted));

    await expect(callSidecar('/api/jobs/j1')).rejects.toThrow(/aborted/);
    await expect(callSidecar('/api/jobs/j1')).rejects.not.toThrow(/连不上后端服务/);
  });
});

/**
 * 文件下载。
 *
 * 这里守两件事，都属于「不做就静默出错」的类型：
 *
 * 1. **必须带令牌头。** 下载最自然的写法是 `<a href>`，但那样浏览器发的是
 *    导航请求，不带自定义头，后端一律 401（`PUBLIC_PATHS` 是空集，
 *    下载路由不为此破例）。所以只能 fetch 带头取 blob。
 * 2. **中文文件名要从 RFC 5987 的 `filename*=` 解出来。** 项目名是中文，
 *    HTTP 头只能放 ASCII，后端因此输出百分号编码。不解码的话用户存下来的
 *    文件名是一串 `%E4%B8%AD`。
 */
describe('downloadFile', () => {
  const anchors: HTMLAnchorElement[] = [];
  let created: string[] = [];
  let revoked: string[] = [];

  beforeEach(() => {
    resetConnection();
    injectConnection({
      host: '127.0.0.1', port: 8791, token: 'launch-token-for-test', pid: 1, version: '0.1.0',
    });
    anchors.length = 0;
    created = [];
    revoked = [];

    // jsdom 没有实现这两个，且我们要断言 revoke 真的被调用。
    vi.stubGlobal('URL', {
      ...URL,
      createObjectURL: vi.fn((_blob: Blob) => {
        const url = `blob:mock/${created.length}`;
        created.push(url);
        return url;
      }),
      revokeObjectURL: vi.fn((url: string) => { revoked.push(url); }),
    });

    // 截住 anchor.click()，否则 jsdom 会尝试真的导航。
    const realCreate = document.createElement.bind(document);
    vi.spyOn(document, 'createElement').mockImplementation((tag: string) => {
      const element = realCreate(tag) as HTMLElement;
      if (tag === 'a') {
        const anchor = element as HTMLAnchorElement;
        anchor.click = vi.fn();
        anchors.push(anchor);
      }
      return element;
    });
  });

  afterEach(() => {
    clearInjectedConnection();
    vi.restoreAllMocks();
  });

  function fileResponse(disposition: string | null): Response {
    return {
      ok: true,
      status: 200,
      headers: { get: (name: string) => name.toLowerCase() === 'content-disposition' ? disposition : null },
      blob: async () => new Blob(['PK']),
    } as unknown as Response;
  }

  it('带上启动令牌请求头', async () => {
    const fetchMock = vi.fn().mockResolvedValue(fileResponse('attachment; filename="x.zip"'));
    vi.stubGlobal('fetch', fetchMock);

    await downloadFile('/api/exports/abc/download', 'fallback.zip');

    const call = fetchMock.mock.calls[0];
    expect(call).toBeDefined();
    const init = call?.[1] as RequestInit;
    expect((init.headers as Headers).get('X-Novel-OS-Token')).toBe('launch-token-for-test');
  });

  it('从 RFC 5987 的 filename* 解出中文名', async () => {
    const encoded = encodeURIComponent('我的小说-a1b2c3d4.novel-os-export.zip');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
      fileResponse(`attachment; filename*=utf-8''${encoded}`),
    ));

    const name = await downloadFile('/api/exports/abc/download', 'fallback.zip');

    expect(name).toBe('我的小说-a1b2c3d4.novel-os-export.zip');
    // 断言 anchor 上真的写了这个名字：只看返回值的话，返回对了但没写进
    // anchor.download 时，浏览器存下来的仍是 URL 末段。
    expect(anchors[0]?.download).toBe('我的小说-a1b2c3d4.novel-os-export.zip');
  });

  it('filename* 与 filename 同时存在时取前者', async () => {
    /*
     * 两者并存时 `filename=` 往往是 ASCII 降级版（中文被换成下划线）。
     * 取它文件名就丢字了，而下载依然「成功」——用户只有去下载目录时
     * 才发现名字认不出来。
     */
    const encoded = encodeURIComponent('长夜.zip');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
      fileResponse(`attachment; filename="__.zip"; filename*=utf-8''${encoded}`),
    ));

    expect(await downloadFile('/api/exports/abc/download', 'fallback.zip')).toBe('长夜.zip');
  });

  it('没有 Content-Disposition 时用兜底名，不抛错', async () => {
    // 文件已经下来了，为一个名字让整次下载失败不值得。
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(fileResponse(null)));

    expect(await downloadFile('/api/exports/abc/download', 'fallback.zip')).toBe('fallback.zip');
  });

  it('回收 object URL，不泄漏内存', async () => {
    // 导出件动辄几十 MB，不 revoke 的话连点几次就很可观。
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(fileResponse('attachment; filename="x.zip"')));

    await downloadFile('/api/exports/abc/download', 'fallback.zip');

    expect(created).toHaveLength(1);
    expect(revoked).toEqual(created);
  });

  it('失败时透出后端的中文原因', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false,
      status: 404,
      json: async () => ({ detail: { error: 'archive_not_found', message: '找不到这个导出件。重新导出一次即可。' } }),
    } as unknown as Response));

    await expect(downloadFile('/api/exports/abc/download', 'f.zip'))
      .rejects.toThrow(/重新导出一次即可/);
  });

  it('后端没开时说的是「连不上」，不是一句英文', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));

    await expect(downloadFile('/api/exports/abc/download', 'f.zip'))
      .rejects.toThrow(/连不上后端服务/);
  });
});
