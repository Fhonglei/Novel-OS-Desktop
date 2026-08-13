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
    try {
      const health = await fetchHealth();
      set({ status: 'ready', health, errorMessage: null });
    } catch (error) {
      set({
        status: 'error',
        health: null,
        errorMessage:
          error instanceof Error
            ? error.message
            : '连接后端服务失败，原因未知。请查看运行日志。',
      });
    }
  },
}));
