/**
 * Sidecar 连接状态。
 *
 * 规格依据：第 25 章选定 Zustand 作为前端状态管理。
 *
 * 注意：这里刻意不存启动令牌。令牌只保留在 services/sidecarClient.ts
 * 的模块闭包里，避免它出现在会被 devtools 检视或序列化的 store 中。
 */

import { create } from 'zustand';

import { fetchHealth } from '@/services/sidecarClient';
import type { HealthResponse } from '@/types/sidecar';

export type SidecarStatus = 'idle' | 'connecting' | 'ready' | 'error';

interface SidecarState {
  status: SidecarStatus;
  health: HealthResponse | null;
  /** 面向用户的中文错误信息（规格 23.1）。 */
  errorMessage: string | null;
  checkHealth: () => Promise<void>;
}

export const useSidecarStore = create<SidecarState>((set) => ({
  status: 'idle',
  health: null,
  errorMessage: null,

  checkHealth: async () => {
    set({ status: 'connecting', errorMessage: null });

    /*
     * 冷启动要重试，不能一次失败就判死。
     *
     * sidecar 的握手行现在发在「端口已 listen 且迁移已跑完」之后
     * （backend/main.py），所以这个窗口本该是空的。这里仍然重试，是因为
     * 「后端刚起来、第一个请求恰好赶在最后一点准备时间里」这件事不该表现为
     * 一屏错误：用户看到的会是「连接后端服务失败」，而实际上再等 200ms 就好了。
     *
     * 只对**连接类**失败重试。HTTP 层面的失败（401/403/500）说明后端已经在
     * 应答了，重试没有意义，而且会把一个明确的错误拖成三倍的等待——
     * 令牌不对就是令牌不对，多试两次不会变对。
     */
    const delays = [150, 400, 900];
    let lastError: unknown = null;

    for (let attempt = 0; attempt <= delays.length; attempt += 1) {
      try {
        const health = await fetchHealth();
        set({ status: 'ready', health, errorMessage: null });
        return;
      } catch (error) {
        lastError = error;
        // 已经收到 HTTP 应答的错误不重试：后端在应答，问题不是「还没起来」。
        const message = error instanceof Error ? error.message : '';
        if (/HTTP \d{3}/.test(message)) break;

        const wait = delays[attempt];
        if (wait === undefined) break;
        await new Promise(resolve => { setTimeout(resolve, wait); });
      }
    }

    set({
      status: 'error',
      health: null,
      errorMessage:
        lastError instanceof Error
          ? lastError.message
          : '连接后端服务失败，原因未知。请查看运行日志。',
    });
  },
}));
