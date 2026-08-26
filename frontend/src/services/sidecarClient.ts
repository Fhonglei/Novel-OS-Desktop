/**
 * Sidecar HTTP 客户端。
 *
 * 规格依据：第 19.2 节「前端所有请求必须携带该令牌」、
 * 第 19.1 节「React 前端任何时候都不得持有明文密钥，调用一律经由后端」。
 *
 * 设计要点：连接信息只存在这个模块的闭包里，不进 localStorage、
 * 不进 URL、不进任何会被持久化或打日志的地方。
 */

import { invoke } from '@tauri-apps/api/core';

import type { ApiErrorBody, HealthResponse, SidecarConnection } from '@/types/sidecar';

/** 令牌请求头名。必须与后端 utils/auth.py 的 TOKEN_HEADER 一致。 */
const TOKEN_HEADER = 'X-Novel-OS-Token';

let connection: SidecarConnection | null = null;

/**
 * 从 Rust 侧取得 sidecar 连接信息。
 *
 * Rust 在启动 sidecar 时读取它 stdout 的握手行，拿到端口与令牌后
 * 保存在 Rust 进程内存中。前端通过这个 command 取用。
 */
export async function connectToSidecar(): Promise<SidecarConnection> {
  if (connection) {
    return connection;
  }
  connection = await invoke<SidecarConnection>('get_sidecar_connection');
  return connection;
}

/** 供测试或重连场景清空缓存。 */
export function resetConnection(): void {
  connection = null;
}

/** 拼出 sidecar 的完整请求地址。 */
function buildUrl(conn: SidecarConnection, path: string): string {
  const normalized = path.startsWith('/') ? path : `/${path}`;
  return `http://${conn.host}:${conn.port}${normalized}`;
}

function formatApiError(body: ApiErrorBody | null): string | null {
  if (body?.message) return body.message;
  if (typeof body?.detail === 'string') return body.detail;
  if (body?.detail && !Array.isArray(body.detail) && body.detail.message) return body.detail.message;
  if (Array.isArray(body?.detail)) {
    const messages = body.detail
      .map(item => {
        const location = item.loc?.filter(part => part !== 'body').join('.') ?? '';
        return location && item.msg ? `${location}：${item.msg}` : item.msg ?? '';
      })
      .filter(Boolean);
    if (messages.length > 0) return messages.join('；');
  }
  return null;
}

/**
 * 调用 sidecar 接口。自动附带启动令牌。
 *
 * 所有后端调用都必须走这个函数，不要在别处手写 fetch，
 * 否则容易漏掉令牌，或者把令牌复制到多个地方。
 */
export async function callSidecar<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const conn = await connectToSidecar();
  const url = buildUrl(conn, path);

  const headers = new Headers(init.headers);
  headers.set(TOKEN_HEADER, conn.token);
  /*
   * FormData 必须由浏览器自己写 Content-Type。
   *
   * 它的值形如 `multipart/form-data; boundary=----WebKitFormBoundaryXXXX`，
   * 那个 boundary 是浏览器随机生成的、只有它自己知道。我们抢先写成
   * `application/json` 的话，请求体是 multipart 而头声明是 JSON，
   * 后端按 JSON 解析 multipart 正文，报的是一个与真实原因毫无关系的
   * 422 校验错误。
   *
   * 所以这里只对非 FormData 的 body 补 JSON 头。知识库导入走的就是这条。
   */
  const isFormData = typeof FormData !== 'undefined' && init.body instanceof FormData;
  if (init.body !== undefined && !isFormData && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const response = await fetch(url, { ...init, headers });

  if (!response.ok) {
    // 后端的错误体是中文的，直接透出给用户（规格 23.1）。
    let detail = `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as ApiErrorBody;
      detail = formatApiError(body) ?? detail;
    } catch {
      // 响应体不是 JSON 时保留状态码信息，不要吞掉错误。
    }
    throw new Error(`调用后端接口 ${path} 失败：${detail}`);
  }

  return (await response.json()) as T;
}

export async function callSidecarStream(path: string, signal?: AbortSignal): Promise<Response> {
  const conn = await connectToSidecar();
  const normalized = path.startsWith('/') ? path : `/${path}`;
  const headers = new Headers({ [TOKEN_HEADER]: conn.token });
  const init: RequestInit = { headers };
  if (signal) init.signal = signal;
  const response = await fetch(`http://${conn.host}:${conn.port}${normalized}`, init);
  if (!response.ok) {
    throw new Error(`流式请求 ${path} 失败：HTTP ${response.status}`);
  }
  if (!response.body) {
    throw new Error(`流式请求 ${path} 未返回响应流。`);
  }
  return response;
}

/** 健康检查（规格 26.1）。 */
export function fetchHealth(): Promise<HealthResponse> {
  return callSidecar<HealthResponse>('/health');
}
