/**
 * Sidecar 相关类型定义。
 *
 * 规格依据：第 19.2 节（随机端口 + 启动令牌）、第 26.1 节（/health 接口）。
 */

/** Rust 侧通过 Tauri command 返回的 sidecar 连接信息。 */
export interface SidecarConnection {
  /** 只会是 127.0.0.1（规格 19.2）。 */
  host: string;
  /** 每次启动由系统分配的随机端口。 */
  port: number;
  /**
   * 本次启动的令牌。
   *
   * 注意：这是访问后端的凭据，但不是 API Key。规格 19.1 禁止前端持有
   * 明文 API Key；启动令牌是本机进程间的握手凭据，只在内存中传递，
   * 不落盘、不写日志、不出本机。
   */
  token: string;
  /** sidecar 进程 PID，便于排错。 */
  pid: number;
  /** sidecar 版本号。 */
  version: string;
}

/** `GET /health` 的响应体。 */
export interface HealthResponse {
  status: 'ok';
  version: string;
  pid: number;
  started_at: string;
  uptime_seconds: number;
  data_dir: string;
  telemetry: {
    crewai_disabled: string | null;
    otel_sdk_disabled: string | null;
    crewai_tracking_disabled: string | null;
  };
}

/** 后端返回的错误体（规格 23.1：面向用户的错误信息必须是中文）。 */
export interface ApiErrorBody {
  error: string;
  message: string;
}
