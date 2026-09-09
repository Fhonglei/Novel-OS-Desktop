/**
 * Sidecar HTTP 客户端。
 *
 * 规格依据：第 19.2 节「前端所有请求必须携带该令牌」、
 * 第 19.1 节「React 前端任何时候都不得持有明文密钥，调用一律经由后端」。
 *
 * 设计要点：连接信息只存在这个模块的闭包里，不进 localStorage、
 * 不进 URL、不进任何会被持久化或打日志的地方。
 *
 * 两种运行方式共用这个模块（见 connectToSidecar 的说明）：Tauri 桌面壳，
 * 与浏览器直接打开 http://127.0.0.1:8760（后端 web_main.py 把前端一起端出去）。
 */

import { invoke } from '@tauri-apps/api/core';

import type { ApiErrorBody, HealthResponse, SidecarConnection } from '@/types/sidecar';

/** 令牌请求头名。必须与后端 utils/auth.py 的 TOKEN_HEADER 一致。 */
const TOKEN_HEADER = 'X-Novel-OS-Token';

/**
 * 浏览器模式下后端注入的全局变量名。
 * 必须与 backend/web_main.py 的 CONN_GLOBAL 一致，改名要同步改两边。
 */
const INJECTED_CONN_KEY = '__NOVEL_OS_CONN__';

let connection: SidecarConnection | null = null;

/**
 * 取得 sidecar 连接信息。两条路，按「注入优先」判断。
 *
 * **浏览器模式**：后端 web_main.py 在返回 index.html 时往 `</head>` 前插一行
 * `window.__NOVEL_OS_CONN__={…}`。令牌只存在于那张页面里，不落盘、不进 URL、
 * 不进 localStorage，与本文件顶部的约定一致。
 *
 * **Tauri 桌面模式**：Rust 在启动 sidecar 时读它 stdout 的握手行，拿到端口与
 * 令牌存在 Rust 进程内存里，前端通过这个 command 取用。
 *
 * 顺序为什么是「注入优先」：`__NOVEL_OS_CONN__` 只在浏览器模式存在，Tauri 里
 * 它是 undefined，自然落到 invoke。反过来先试 invoke 的话，浏览器里那次调用
 * 会抛错，得靠 try/catch 兜——把正常路径写成异常路径，且错误信息会污染控制台。
 */
export async function connectToSidecar(): Promise<SidecarConnection> {
  if (connection) {
    return connection;
  }

  const injected = readInjectedConnection();
  if (injected) {
    connection = injected;
    return connection;
  }

  try {
    connection = await invoke<SidecarConnection>('get_sidecar_connection');
    return connection;
  } catch (error) {
    // 第三条路，只在开发构建里存在：vite dev server（HMR 联调，
    // scripts\dev-web.ps1 起的那条）。那里既没有注入（页面由 vite 端出，
    // 不经 web_main 渲染），也没有 Tauri（invoke 在浏览器里抛错落到这里）。
    const dev = devProxyConnection();
    if (dev) {
      connection = dev;
      return connection;
    }
    throw error;
  }
}

/**
 * vite dev 联调的连接信息（import.meta.env.DEV 为 false 时整段被摇树掉）。
 *
 * host/port 取页面自己的地址：请求发回 vite dev server，由它的 proxy 转给
 * 后端。token 是**占位符**——真令牌由 vite 代理从环境变量 NOVEL_OS_DEV_TOKEN
 * 注进每个转发请求（见 vite.config.ts），从头到尾不进浏览器。这让文件头
 * 「连接信息不进任何会被持久化的地方」的约定在联调路径上以更强的形式成立。
 */
function devProxyConnection(): SidecarConnection | null {
  if (!import.meta.env.DEV) return null;
  if (typeof window === 'undefined' || !window.location.port) return null;
  return {
    host: window.location.hostname,
    port: Number(window.location.port),
    token: 'dev-proxy-token-injected-upstream',
    pid: 0,
    version: 'dev',
  };
}

/**
 * 读取并校验注入的连接信息。
 *
 * 校验三个必需字段而不是拿到就用：注入失败时（index.html 模板被改、
 * 构建产物过期）留下的可能是一个残缺对象，直接用会在 buildUrl 里拼出
 * `http://undefined:undefined/api/...`，报错指向一个完全无关的地址。
 * 在这里判掉，落回 invoke 分支，错误信息才指得准。
 */
function readInjectedConnection(): SidecarConnection | null {
  if (typeof window === 'undefined') return null;
  const raw = (window as unknown as Record<string, unknown>)[INJECTED_CONN_KEY];
  if (!raw || typeof raw !== 'object') return null;
  const candidate = raw as Partial<SidecarConnection>;
  if (typeof candidate.host !== 'string' || !candidate.host) return null;
  if (typeof candidate.port !== 'number') return null;
  if (typeof candidate.token !== 'string' || !candidate.token) return null;
  return candidate as SidecarConnection;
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

/**
 * 后端进程不在时的中文提示（规格 23.1：说明发生了什么、可以怎么做）。
 *
 * 为什么需要单独处理：后端关掉之后 `fetch` 抛的是 `TypeError: Failed to fetch`。
 * 它在 `response.ok` 判断**之前**就抛出，走不到下面那段读中文错误体的逻辑，
 * 于是一路冒到 sidecarStore 的 errorMessage，用户看到的是一句英文
 * ——既不说明原因，也不说明下一步。
 *
 * 浏览器模式下这个场景比桌面模式常见得多：桌面模式后端随窗口一起起停，
 * 而浏览器模式的服务器窗口是用户自己开的，关掉它页面却还开着是很自然的事。
 *
 * 注意区分：这里只翻译**传输层**失败。HTTP 层的失败（401/403/500）说明后端
 * 还在应答，那些错误体本来就是中文的，直接透出即可，不能被这段话盖掉——
 * 盖掉的后果是「令牌不对」和「后端没开」在界面上长得一样。
 */
const OFFLINE_MESSAGE =
  '连不上后端服务，页面上的操作都不会生效。'
  + '多半是提供服务的窗口被关掉了：请重新运行 scripts\\serve-web.ps1，'
  + '等终端出现访问地址后刷新本页。'
  + '（桌面版则是退出后重新打开应用。）';

/**
 * 发请求并把传输层失败翻译成中文。
 *
 * 只认 `TypeError`：按 fetch 规范，网络失败一律是 `TypeError`。用它做判据
 * 而不是匹配 `Failed to fetch` 这句话——那句文案各浏览器不同（Firefox 是
 * `NetworkError when attempting to fetch resource`），匹配文案会漏。
 *
 * `AbortError` 必须原样抛出：那是我们自己调 `AbortController.abort()` 的结果
 * （流式请求取消），不是后端掉线，翻译成「连不上」会误导。
 */
async function fetchOrExplain(url: string, init: RequestInit): Promise<Response> {
  try {
    return await fetch(url, init);
  } catch (error) {
    if (error instanceof Error && error.name === 'AbortError') throw error;
    if (error instanceof TypeError) throw new Error(OFFLINE_MESSAGE);
    throw error;
  }
}

/**
 * 结构化的接口错误。
 *
 * 为什么需要它：`message` 是给人看的，但有些调用方需要**程序**分辨失败的
 * 种类——令牌失效要弹全局横幅，草稿保存撞上并发冲突（409）要走冲突处理
 * 而不是普通的「保存失败」。让调用方去 match 中文文案是最脆的做法，
 * 文案一改判断就断，而且断得毫无声响。
 *
 * 仍继承 Error 且 message 形状不变（「调用后端接口 X 失败：原因」），
 * 所以既有的 `instanceof Error` 与文案断言全部照旧成立。
 */
export class ApiError extends Error {
  /** HTTP 状态码。 */
  readonly status: number;
  /** 后端错误体的 `error` 字段（如 `invalid_launch_token`）；后端没给则 null。 */
  readonly code: string | null;

  constructor(message: string, status: number, code: string | null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

/** 令牌失效的两种成因，与 backend/utils/auth.py 的错误码一一对应。 */
export type AuthLostCode = 'missing_launch_token' | 'invalid_launch_token';

type AuthLostListener = (code: AuthLostCode) => void;

const authLostListeners = new Set<AuthLostListener>();

/**
 * 订阅「启动令牌已失效」。返回取消订阅的函数。
 *
 * 为什么是全局广播而不是让各调用点自己处理：令牌失效不是某一次调用的失败，
 * 是**整个页面的连接作废了**——服务重启过而标签页还开着（令牌每次启动都换），
 * 此后每个请求都会 403。失败散在各处的局部错误里，用户看到的是「到处都坏了」，
 * 其实一次刷新就能修好。把它收拢成一个事件，顶层横幅统一说清成因与动作。
 */
export function onAuthLost(listener: AuthLostListener): () => void {
  authLostListeners.add(listener);
  return () => {
    authLostListeners.delete(listener);
  };
}

function isAuthLost(status: number, code: string | null): code is AuthLostCode {
  // 状态码与错误码都要对上：别的接口也可能用 401/403 表达业务拒绝，
  // 只有 auth.py 的这两种组合才意味着「连接凭证作废」。
  return (
    (status === 401 && code === 'missing_launch_token')
    || (status === 403 && code === 'invalid_launch_token')
  );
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
 * 从失败响应里取出中文原因与错误码。
 *
 * `callSidecar` / `callSidecarStream` / `downloadFile` 三条出口共用：
 * 流式那条曾经只拼 `HTTP ${status}`，会话不存在、选区不合法这类 4xx
 * 在对话坞里就只剩状态码，规格 23.1 要求的「发生了什么、可以怎么做」全丢了。
 *
 * 这里带一个刻意的副作用：识别到令牌失效就广播 onAuthLost。放在这个汇聚点
 * 而不是各出口，是因为令牌失效对**任何**请求都成立，漏掉一条出口就漏掉
 * 一类入口（比如只在 callSidecar 里判，流式对话先撞上 403 时横幅就不出现）。
 */
async function apiFailureFrom(
  response: Response,
  fallback: string,
): Promise<{ detail: string; code: string | null }> {
  let body: ApiErrorBody | null = null;
  try {
    body = (await response.json()) as ApiErrorBody;
  } catch {
    // 响应体不是 JSON（网关错误页之类）：没有错误码可言，保底文案交给调用方。
  }
  // 错误码有两个可能的位置：中间件直接回 {error, message}（auth.py），
  // 业务路由回 {detail: {error, message}}（HTTPException 的对象 detail）。
  const code = typeof body?.error === 'string'
    ? body.error
    : (body?.detail && typeof body.detail === 'object' && !Array.isArray(body.detail)
      && typeof body.detail.error === 'string' ? body.detail.error : null);
  if (isAuthLost(response.status, code)) {
    for (const listener of authLostListeners) listener(code);
  }
  return { detail: formatApiError(body) ?? fallback, code };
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

  const response = await fetchOrExplain(url, { ...init, headers });

  if (!response.ok) {
    const { detail, code } = await apiFailureFrom(response, `HTTP ${response.status}`);
    throw new ApiError(`调用后端接口 ${path} 失败：${detail}`, response.status, code);
  }

  return (await response.json()) as T;
}

/**
 * 取一个流式响应（SSE）。
 *
 * `body` 用于 POST 型流式接口：对话的流式回复是 `POST .../stream`，因为
 * 流的产物**只在这次请求期间存在** —— 先 POST 再 GET 订阅的话，中间那段
 * 增量文本没有任何地方存着。
 *
 * 这里不走 `callSidecar`：那个函数会 `await response.json()`，等于把整个流
 * 读完再交付，逐字显示就没了。
 */
export async function callSidecarStream(
  path: string,
  signal?: AbortSignal,
  body?: unknown,
): Promise<Response> {
  const conn = await connectToSidecar();
  const normalized = path.startsWith('/') ? path : `/${path}`;
  const headers = new Headers({ [TOKEN_HEADER]: conn.token });
  const init: RequestInit = { headers };
  if (body !== undefined) {
    init.method = 'POST';
    init.body = JSON.stringify(body);
    headers.set('Content-Type', 'application/json');
  }
  if (signal) init.signal = signal;
  const response = await fetchOrExplain(`http://${conn.host}:${conn.port}${normalized}`, init);
  if (!response.ok) {
    /*
     * 4xx/5xx 在流开始之前就定了状态码（会话 404、选区 422、鉴权 401）。
     * 这些响应体是 JSON，不是 SSE。只报状态码的话，对话坞里只剩
     * 「流式请求 … 失败：HTTP 404」，中文原因全丢。
     */
    const { detail, code } = await apiFailureFrom(response, `HTTP ${response.status}`);
    throw new ApiError(`流式请求 ${path} 失败：${detail}`, response.status, code);
  }
  if (!response.body) {
    throw new Error(`流式请求 ${path} 未返回响应流。`);
  }
  return response;
}

/**
 * 下载一个文件，交给浏览器保存。
 *
 * ## 为什么不能用 `<a href>` 或 `window.open`
 *
 * 那两种方式由浏览器直接发导航请求，**不会带自定义请求头**，于是没有
 * `X-Novel-OS-Token`，后端一律 401。而 `PUBLIC_PATHS` 是空集合，下载路由
 * 不为此破例（放宽它等于把项目全量数据开成免鉴权）。所以只能 fetch 带头
 * 取回 blob，再用一个临时 object URL 触发保存。
 *
 * ## 文件名从响应头取
 *
 * 后端按 RFC 5987 写 `Content-Disposition: attachment; filename*=utf-8''...`，
 * 因为文件名含中文。不解析它就得让调用方自己猜文件名，猜错了用户存下来的
 * 名字与导出目录里的对不上。解析失败时用调用方给的兜底名，不抛错——
 * 文件已经下来了，为一个名字让整次下载失败不值得。
 *
 * ## object URL 必须回收
 *
 * 不 `revokeObjectURL` 的话，这份 blob 会一直留在内存里直到页面关闭。
 * 导出件是整个项目的数据，几十 MB 很正常，连点几次就很可观。
 */
export async function downloadFile(path: string, fallbackName: string): Promise<string> {
  const conn = await connectToSidecar();
  const headers = new Headers({ [TOKEN_HEADER]: conn.token });
  const response = await fetchOrExplain(buildUrl(conn, path), { headers });

  if (!response.ok) {
    const { detail, code } = await apiFailureFrom(response, `HTTP ${response.status}`);
    throw new ApiError(`下载失败：${detail}`, response.status, code);
  }

  const name = filenameFromDisposition(response.headers.get('Content-Disposition'))
    ?? fallbackName;
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = name;
    anchor.click();
  } finally {
    URL.revokeObjectURL(url);
  }
  return name;
}

/**
 * 从 `Content-Disposition` 里取文件名。
 *
 * 先看 `filename*=`（RFC 5987，带字符集，中文名走这条），再退回 `filename=`。
 * 顺序不能反：两者同时存在时 `filename=` 往往是 ASCII 降级版，取它会丢字。
 */
function filenameFromDisposition(header: string | null): string | null {
  if (header === null) return null;

  const extended = /filename\*=(?:UTF-8|utf-8)''([^;]+)/i.exec(header);
  if (extended?.[1]) {
    try {
      return decodeURIComponent(extended[1].trim());
    } catch {
      // 编码坏了就当没有，落到下面的普通 filename。
    }
  }

  const plain = /filename="?([^";]+)"?/i.exec(header);
  return plain?.[1]?.trim() ?? null;
}

/** 健康检查（规格 26.1）。 */
export function fetchHealth(): Promise<HealthResponse> {
  return callSidecar<HealthResponse>('/health');
}
