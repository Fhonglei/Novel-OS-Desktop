/**
 * Phase 0 的验证界面。
 *
 * 这不是最终 UI。规格第 18 章的三栏工作台在 Phase 10 落地，
 * 第 22 章明确「Phase 0 到 9 是后端与流程为主，UI 可以先做能跑通的简易版本」。
 *
 * 这个界面只负责证明 Phase 0 的完成标准：Tauri 窗口能启动并访问
 * sidecar 健康检查，令牌校验生效。
 */

import { useEffect } from 'react';

import { useSidecarStore } from '@/stores/sidecarStore';

export function App() {
  const { status, health, errorMessage, checkHealth } = useSidecarStore();

  useEffect(() => {
    void checkHealth();
  }, [checkHealth]);

  return (
    <main className="phase0-shell">
      <header>
        <h1>Novel OS Desktop</h1>
        <p className="subtitle">Phase 0 技术验证 · 桌面外壳与 sidecar 通信</p>
      </header>

      <section className="panel">
        <h2>后端连接状态</h2>

        {status === 'connecting' && <p className="status status-pending">正在连接后端服务…</p>}

        {status === 'error' && (
          <div className="status status-error">
            <p>{errorMessage}</p>
            <button type="button" onClick={() => void checkHealth()}>
              重试
            </button>
          </div>
        )}

        {status === 'ready' && health && (
          <>
            <p className="status status-ok">后端已连接，启动令牌校验通过。</p>
            <dl className="kv">
              <dt>版本</dt>
              <dd>{health.version}</dd>

              <dt>进程 PID</dt>
              <dd>{health.pid}</dd>

              <dt>启动时间</dt>
              <dd>{new Date(health.started_at).toLocaleString('zh-CN')}</dd>

              <dt>已运行</dt>
              <dd>{health.uptime_seconds.toFixed(1)} 秒</dd>

              <dt>运行数据目录</dt>
              <dd>
                <code>{health.data_dir}</code>
              </dd>
            </dl>

            <h3>遥测状态</h3>
            <p className="hint">
              本项目承诺数据不出本机。CrewAI 与 LangGraph 的云端上报必须全部关闭。
            </p>
            <dl className="kv">
              <dt>CREWAI_DISABLE_TELEMETRY</dt>
              <dd>
                <TelemetryFlag value={health.telemetry.crewai_disabled} />
              </dd>

              <dt>OTEL_SDK_DISABLED</dt>
              <dd>
                <TelemetryFlag value={health.telemetry.otel_sdk_disabled} />
              </dd>

              <dt>CREWAI_DISABLE_TRACKING</dt>
              <dd>
                <TelemetryFlag value={health.telemetry.crewai_tracking_disabled} />
              </dd>
            </dl>

            <button type="button" onClick={() => void checkHealth()}>
              重新检查
            </button>
          </>
        )}
      </section>
    </main>
  );
}

function TelemetryFlag({ value }: { value: string | null }) {
  const disabled = value === 'true';
  return (
    <span className={disabled ? 'flag flag-ok' : 'flag flag-warn'}>
      {disabled ? '已关闭' : `异常：${value ?? '未设置'}`}
    </span>
  );
}
