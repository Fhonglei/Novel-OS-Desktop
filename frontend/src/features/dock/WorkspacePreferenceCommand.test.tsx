import { beforeEach, expect, it, vi } from 'vitest';
import { applyPreferenceCommand, type PreferenceCommand } from './WorkspacePreferenceCommand';
import { DEFAULT_PROSE, PROSE_STORAGE_KEY, parseProse } from '@/hooks/useProsePreferences';
import { THEME_STORAGE_KEY } from '@/hooks/useTheme';

const command: PreferenceCommand = { revision: 1, command_hash: 'same-command', preferences: { theme: 'light', font_size: null, font_size_delta: 1 } };

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  Object.defineProperty(navigator, 'locks', { configurable: true, value: { request: async (_name: string, callback: () => unknown) => callback() } });
  localStorage.setItem(PROSE_STORAGE_KEY, JSON.stringify(DEFAULT_PROSE));
});

it('回执丢失后重试增量命令不会重复调大字号', async () => {
  const first = await applyPreferenceCommand('step', command, () => true);
  const replay = await applyPreferenceCommand('step', command, () => true);
  expect(replay).toEqual(first);
  expect(parseProse(localStorage.getItem(PROSE_STORAGE_KEY)).fontSize).toBe(16);
  expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('light');
});

it('部分落盘失败保留绝对目标，重试后才返回成功回执', async () => {
  const original = Storage.prototype.setItem;
  let fail = true;
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key, value) {
    if (key === PROSE_STORAGE_KEY && fail) throw new Error('模拟磁盘配额不足');
    original.call(this, key, value);
  });
  await expect(applyPreferenceCommand('step', command, () => true)).rejects.toThrow('配额');
  expect(parseProse(localStorage.getItem(PROSE_STORAGE_KEY)).fontSize).toBe(15);
  fail = false;
  const result = await applyPreferenceCommand('step', command, () => true);
  expect(result.font_size).toBe(16);
});

it('旧会话等待锁期间失效时不应用命令', async () => {
  await expect(applyPreferenceCommand('step', command, () => false)).rejects.toThrow('会话已切换');
  expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
});

it('只补交丢失回执，不用旧命令覆盖作者后来的手动设置', async () => {
  await applyPreferenceCommand('step', command, () => true);
  localStorage.setItem(THEME_STORAGE_KEY, 'dark');
  const prose = parseProse(localStorage.getItem(PROSE_STORAGE_KEY));
  localStorage.setItem(PROSE_STORAGE_KEY, JSON.stringify({ ...prose, fontSize: 21 }));
  const receipt = await applyPreferenceCommand('step', command, () => true);
  expect(receipt.font_size).toBe(16);
  expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('dark');
  expect(parseProse(localStorage.getItem(PROSE_STORAGE_KEY)).fontSize).toBe(21);
});
