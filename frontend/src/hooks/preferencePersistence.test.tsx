import { act, renderHook } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { persistPreference, usePreferencePersistence } from './preferencePersistence';
import { useTheme, THEME_STORAGE_KEY } from './useTheme';

afterEach(() => vi.restoreAllMocks());

it('存储失败保留已选择的主题，重试后才清除失败状态', () => {
  const storage = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('空间不足'); });
  const { result } = renderHook(() => ({ theme: useTheme(), persistence: usePreferencePersistence() }));
  act(() => result.current.theme.setTheme('light'));
  expect(result.current.theme.mode).toBe('light');
  expect(result.current.persistence.error).toContain('主题');
  storage.mockRestore();
  act(() => result.current.persistence.retry());
  expect(result.current.persistence.error).toBe('');
  expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('light');
});

it('一组保存成功不会掩盖另一组的保存失败', () => {
  const storage = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('写入失败'); });
  const { result } = renderHook(usePreferencePersistence);
  act(() => persistPreference('test-prose', '18', '正文排版'));
  storage.mockRestore();
  act(() => persistPreference('test-display', 'true', '编辑器显示'));
  expect(result.current.error).toBe('正文排版');
  act(() => result.current.retry());
  expect(localStorage.getItem('test-prose')).toBe('18');
  expect(result.current.error).toBe('');
});
