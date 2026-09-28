/**
 * CopyableCode 的行为测试。
 *
 * 重点不在「按钮点得动」，而在**复制不了的时候用户知不知道**：
 * clipboard 要求安全上下文，反向代理或局域网 IP 下就没有。静默失败时
 * 用户点了没反应，会以为软件坏了而不是「换手选」。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { CopyableCode, COPY_FEEDBACK_MS } from '@/components/CopyableCode';

const ID = 'a1b2c3d4e5f60718293a4b5c6d7e8f90';

/** 原始描述符，每个用例结束后还回去，避免污染同文件其他用例。 */
let originalClipboard: PropertyDescriptor | undefined;

beforeEach(() => {
  originalClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
});

afterEach(() => {
  if (originalClipboard) Object.defineProperty(navigator, 'clipboard', originalClipboard);
  else Reflect.deleteProperty(navigator as unknown as Record<string, unknown>, 'clipboard');
  vi.restoreAllMocks();
  vi.useRealTimers();
});

function stubClipboard(writeText: (value: string) => Promise<void>) {
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true, value: { writeText },
  });
}

describe('CopyableCode', () => {
  it('把值写进剪贴板，并说一声已复制', async () => {
    const writeText = vi.fn(async () => {});
    stubClipboard(writeText);
    render(<CopyableCode label="任务 ID" value={ID} />);

    await userEvent.click(screen.getByRole('button', { name: '复制任务 ID' }));

    expect(writeText).toHaveBeenCalledWith(ID);
    // 提示必须是文字而不只是图标变化：读屏用户看不到勾。
    expect((await screen.findByRole('status')).textContent).toBe('已复制');
  });

  it('clipboard 不可用时退到 execCommand，仍然报成功', async () => {
    /*
     * 非安全上下文下 `navigator.clipboard` 整个不存在。此时不能什么都不做。
     */
    Reflect.deleteProperty(navigator as unknown as Record<string, unknown>, 'clipboard');
    const exec = vi.fn(() => true);
    // execCommand 在 jsdom 里没有实现，必须显式挂上。
    Object.defineProperty(document, 'execCommand', { configurable: true, value: exec });

    render(<CopyableCode label="执行线程" value={ID} />);
    await userEvent.click(screen.getByRole('button', { name: '复制执行线程' }));

    expect(exec).toHaveBeenCalledWith('copy');
    expect((await screen.findByRole('status')).textContent).toBe('已复制');
  });

  it('两条路都不行时明说「请手动选中」，而不是静默失败', async () => {
    stubClipboard(async () => { throw new Error('权限被拒'); });
    Object.defineProperty(document, 'execCommand', {
      configurable: true, value: vi.fn(() => false),
    });

    render(<CopyableCode label="任务 ID" value={ID} />);
    await userEvent.click(screen.getByRole('button', { name: '复制任务 ID' }));

    const note = await screen.findByRole('status');
    expect(note.textContent).toContain('手动选中');
  });

  it('失败提示不自动消失——它要求用户改用手选，收掉等于没说', async () => {
    stubClipboard(async () => { throw new Error('权限被拒'); });
    Object.defineProperty(document, 'execCommand', {
      configurable: true, value: vi.fn(() => false),
    });

    render(<CopyableCode label="任务 ID" value={ID} />);
    await userEvent.click(screen.getByRole('button', { name: '复制任务 ID' }));
    await screen.findByRole('status');

    // 点完之后才切假时钟：userEvent 内部用真实时钟推进。
    vi.useFakeTimers();
    vi.advanceTimersByTime(COPY_FEEDBACK_MS + 400);
    expect(screen.getByRole('status').textContent).toContain('手动选中');
    vi.useRealTimers();
  });

  it('成功提示会自己收掉，不长期占着一行', async () => {
    stubClipboard(async () => {});
    render(<CopyableCode label="任务 ID" value={ID} />);
    await userEvent.click(screen.getByRole('button', { name: '复制任务 ID' }));
    await screen.findByRole('status');

    await waitFor(
      () => expect(screen.queryByRole('status')).toBeNull(),
      { timeout: COPY_FEEDBACK_MS + 400 },
    );
  });

  it('占位值不给复制钮', () => {
    /*
     * 「未关联章节」复制走对谁都没用，而多一个钮会让用户以为这里有东西可拿。
     */
    render(<CopyableCode label="章节 ID" value="未关联章节" placeholder />);
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.getByText('未关联章节')).toBeTruthy();
  });
});
