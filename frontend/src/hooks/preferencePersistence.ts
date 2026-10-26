import { useSyncExternalStore } from 'react';

const pending = new Map<string, { value: string; label: string }>();
const listeners = new Set<() => void>();
let errorSnapshot = '';
function publish() {
  errorSnapshot = [...pending.values()].map(item => item.label).join('、');
  listeners.forEach(listener => listener());
}

/** 失败时保留待写入值；界面仍可使用本次选择并重试保存。 */
export function persistPreference(key: string, value: string, label: string) {
  try {
    window.localStorage.setItem(key, value);
    pending.delete(key);
  } catch {
    pending.set(key, { value, label });
  }
  publish();
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
};

export function usePreferencePersistence() {
  const error = useSyncExternalStore(subscribe, () => errorSnapshot);
  return {
    error,
    retry: () => {
      for (const [key, item] of [...pending]) persistPreference(key, item.value, item.label);
    },
  };
}
