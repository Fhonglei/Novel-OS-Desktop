/**
 * 耗时操作的公共承载（规格 18.6「所有耗时操作必须有进度、可取消、有错误提示」）。
 *
 * 一处集中管理 running / cancelling / error、可取消的 AbortController、
 * 以及底部控制台的运行日志。生成向导直接复用这套外壳，
 * 不要在各自面板里再造一套 busy 布尔量。
 *
 * 取消的语义边界：这里只能中止「前端还在等 fetch」的操作。
 * 后端已经排队的闭环任务不受影响，所以取消后的提示是「已停止等待」，
 * 不会谎称服务端任务已撤销。
 */

import { useCallback, useRef, useState } from 'react';

import type { ConsoleEntry, ConsoleLevel, OperationState } from '@/types/ui';

const IDLE: OperationState = { status: 'idle', label: null, error: null, notice: null, cancellable: false };

/** 控制台日志上限。只留最近的，避免长会话把内存吃满。 */
const MAX_ENTRIES = 200;

export interface OperationController {
  operation: OperationState;
  entries: ConsoleEntry[];
  /** 有操作在跑（含正在取消）。面板据此置灰按钮。 */
  busy: boolean;
  /** 跑一个可取消的操作。task 拿到 signal 后必须透传给 client。 */
  run: <T>(label: string, task: (signal: AbortSignal) => Promise<T>) => Promise<T | undefined>;
  cancel: () => void;
  /** 供尚未接入 signal 的面板（Phase 9 提交流程）上报忙碌状态。可嵌套。 */
  beginBusy: (label: string) => void;
  endBusy: () => void;
  reportNotice: (message: string | null) => void;
  reportError: (message: string | null) => void;
  clearConsole: () => void;
}

export function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : '请求失败，请查看后端日志。';
}

export function useOperation(): OperationController {
  const [operation, setOperation] = useState<OperationState>(IDLE);
  const [entries, setEntries] = useState<ConsoleEntry[]>([]);
  /** 并发深度。嵌套调用（提交后重新读取）时不能被内层的收尾提前清成 idle。 */
  const depth = useRef(0);
  const controller = useRef<AbortController | null>(null);
  /** 递增令牌。旧操作晚返回时不允许覆盖更新的状态。 */
  const token = useRef(0);
  const entryId = useRef(0);

  const pushEntry = useCallback((level: ConsoleLevel, message: string) => {
    entryId.current += 1;
    const entry: ConsoleEntry = {
      id: `log-${entryId.current}`,
      level,
      message,
      time: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
    };
    setEntries(current => [...current, entry].slice(-MAX_ENTRIES));
  }, []);

  /** 深度归零时才落回 idle，否则保持外层操作的 running。 */
  const settle = useCallback((patch: Partial<OperationState>) => {
    setOperation(current => {
      const stillRunning = depth.current > 0;
      return {
        ...current,
        ...patch,
        status: patch.status ?? (stillRunning ? current.status : 'idle'),
        label: stillRunning ? current.label : null,
        cancellable: stillRunning ? current.cancellable : false,
      };
    });
  }, []);

  const run = useCallback(async <T,>(label: string, task: (signal: AbortSignal) => Promise<T>): Promise<T | undefined> => {
    const current = ++token.current;
    const abort = new AbortController();
    controller.current = abort;
    depth.current += 1;
    setOperation({ status: 'running', label, error: null, notice: null, cancellable: true });
    pushEntry('info', `开始：${label}`);

    const release = () => {
      depth.current = Math.max(0, depth.current - 1);
      if (controller.current === abort) {
        controller.current = null;
      }
    };

    try {
      const result = await task(abort.signal);
      release();
      if (current === token.current) {
        settle({ error: null });
      }
      return result;
    } catch (error) {
      release();
      if (current !== token.current) {
        // 已经有更新的操作接手，旧的失败不再打扰用户。
        return undefined;
      }
      if (abort.signal.aborted) {
        settle({ notice: `已停止等待「${label}」。后端可能仍在处理，请稍后重新读取确认结果。`, error: null });
        pushEntry('warn', `已取消等待：${label}`);
        return undefined;
      }
      const message = messageOf(error);
      settle({ status: depth.current > 0 ? 'running' : 'error', error: message, notice: null });
      pushEntry('error', `${label} 失败：${message}`);
      return undefined;
    }
  }, [pushEntry, settle]);

  const cancel = useCallback(() => {
    const abort = controller.current;
    if (!abort || abort.signal.aborted) {
      return;
    }
    setOperation(current => ({ ...current, status: 'cancelling', cancellable: false }));
    abort.abort();
  }, []);

  const beginBusy = useCallback((label: string) => {
    depth.current += 1;
    setOperation({ status: 'running', label, error: null, notice: null, cancellable: false });
  }, []);

  const endBusy = useCallback(() => {
    depth.current = Math.max(0, depth.current - 1);
    settle({});
  }, [settle]);

  const reportNotice = useCallback((message: string | null) => {
    setOperation(current => ({ ...current, notice: message }));
    if (message) {
      pushEntry('info', message);
    }
  }, [pushEntry]);

  const reportError = useCallback((message: string | null) => {
    setOperation(current => ({ ...current, error: message, status: message ? 'error' : current.status }));
    if (message) {
      pushEntry('error', message);
    }
  }, [pushEntry]);

  const clearConsole = useCallback(() => setEntries([]), []);

  return {
    operation,
    entries,
    busy: operation.status === 'running' || operation.status === 'cancelling',
    run,
    cancel,
    beginBusy,
    endBusy,
    reportNotice,
    reportError,
    clearConsole,
  };
}
