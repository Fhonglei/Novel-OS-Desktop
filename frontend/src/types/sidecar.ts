/**
 * Sidecar 相关类型定义。
 *
 * 规格依据：第 19.2 节（随机端口 + 启动令牌）、第 26.1 节（/health 接口）。
 */

/** Rust 侧通过 Tauri command 返回的 sidecar 连接信息。 */
export interface SidecarConnection {
  host: string;
  port: number;
  token: string;
  pid: number;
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
  database: {
    status: string;
    path: string;
  };
  telemetry: {
    crewai_disabled: string | null;
    otel_sdk_disabled: string | null;
    crewai_tracking_disabled: string | null;
  };
}

/** 后端错误体。FastAPI 422 的 detail 可能是字段错误数组。 */
export interface ApiErrorBody {
  error?: string;
  message?: string;
  detail?: string | { error?: string; message?: string } | Array<{
    loc?: Array<string | number>;
    msg?: string;
    type?: string;
  }>;
}
