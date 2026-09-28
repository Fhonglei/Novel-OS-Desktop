/**
 * 回收站界面测试（K-3）。
 *
 * ## 要守的三件事
 *
 * 1. **读取失败不能显示成「回收站是空的」。** 那是在陈述一个错误的事实——
 *    用户会以为自己没删过东西，而实际上删掉的几章正躺在里面。
 * 2. **恢复成功后要通知外层重取卷章树。** 不重取的话用户看到「已恢复」，
 *    但树上没有那一章。
 * 3. **删除原因要显示。** 几天后回头判断该不该恢复时，那句话是唯一线索。
 */

import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { RecycleBin } from '@/features/browser/RecycleBin';
import { listRecycleBin, restoreChapter } from '@/services/novelClient';
import type { RecycledChapter } from '@/types/novel';

vi.mock('@/services/novelClient', () => ({
  listRecycleBin: vi.fn(),
  restoreChapter: vi.fn(),
}));

const mockedList = vi.mocked(listRecycleBin);
const mockedRestore = vi.mocked(restoreChapter);

function recycled(overrides: Partial<RecycledChapter> = {}): RecycledChapter {
  return {
    chapter_id: 'c1',
    volume_id: 'v1',
    chapter_number: 3,
    title: '写废了的一章',
    word_count: 1200,
    status: 'drafting',
    reason: null,
    changed_at: new Date().toISOString(),
    ...overrides,
  };
}

beforeEach(() => {
  mockedList.mockReset();
  mockedRestore.mockReset();
  mockedList.mockResolvedValue({
    project_id: 'p1', items: [], message: '回收站是空的。',
  });
});

function renderBin(onRestored = vi.fn()) {
  return { onRestored, ...render(<RecycleBin projectId="p1" onRestored={onRestored} />) };
}

describe('列表与空态', () => {
  it('列出被删章节，带字数与删除原因', async () => {
    mockedList.mockResolvedValue({
      project_id: 'p1',
      items: [recycled({ reason: '节奏塌了，重写' })],
      message: '回收站里有 1 章，恢复后会回到原来的位置。',
    });
    renderBin();

    expect(await screen.findByText(/第 3 章 写废了的一章/)).toBeTruthy();
    expect(screen.getByText(/1200 字/)).toBeTruthy();
    // 几天后判断该不该恢复时，这句话是唯一线索。
    expect(screen.getByText('节奏塌了，重写')).toBeTruthy();
  });

  it('没有原因时不显示空的原因行', async () => {
    mockedList.mockResolvedValue({
      project_id: 'p1', items: [recycled({ reason: null })], message: '回收站里有 1 章。',
    });
    const { container } = renderBin();
    await screen.findByText(/写废了的一章/);
    expect(container.querySelector('.recycle-item-reason')).toBeNull();
  });

  it('空回收站说清是空的', async () => {
    renderBin();
    expect(await screen.findByText('回收站是空的。')).toBeTruthy();
  });

  it('读取失败给原因，不显示成「回收站是空的」', async () => {
    /*
     * 把读取失败显示成空列表是在陈述一个错误的事实：用户会以为自己没删过东西，
     * 而删掉的几章正躺在里面。与卷章树四种空态同一条原则。
     */
    mockedList.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    renderBin();
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('HTTP 500'));
    expect(screen.queryByText('回收站是空的。')).toBeNull();
  });

  it('没有项目时不发请求', async () => {
    render(<RecycleBin projectId="" onRestored={vi.fn()} />);
    await waitFor(() => expect(screen.getByText(/请先在顶栏选择项目/)).toBeTruthy());
    expect(mockedList).not.toHaveBeenCalled();
  });

  it('说清恢复的落点与章节号仍被占用', async () => {
    /*
     * 用户最关心「恢复之后它在哪」。章节号一直被占着，所以它回到原来的位置，
     * 不会插到末尾——这件事不说，用户会担心恢复会打乱顺序。
     */
    mockedList.mockResolvedValue({
      project_id: 'p1', items: [recycled()], message: '回收站里有 1 章。',
    });
    renderBin();
    await screen.findByText(/写废了的一章/);
    expect(screen.getByText(/回到原来的章节号位置/)).toBeTruthy();
    expect(screen.getByText(/仍然占着章节号/)).toBeTruthy();
  });
});

describe('恢复', () => {
  it('恢复完成后定位到该章节，同时保留打开入口', async () => {
    mockedList.mockResolvedValueOnce({ project_id: 'p1', items: [recycled()], message: '回收站里有 1 章。' })
      .mockResolvedValueOnce({ project_id: 'p1', items: [], message: '回收站是空的。' });
    mockedRestore.mockResolvedValue({ chapter_id: 'c1', message: '已恢复' });
    const onRestored = vi.fn();
    const onOpenChapter = vi.fn();
    render(<RecycleBin projectId="p1" onRestored={onRestored} onOpenChapter={onOpenChapter} />);
    await userEvent.click(await screen.findByRole('button', { name: '恢复第 3 章' }));
    await waitFor(() => expect(onOpenChapter).toHaveBeenCalledWith('c1'));
    expect(onRestored).toHaveBeenCalledWith('c1');
    expect(screen.getByRole('status').textContent).toContain('回到原卷的第 3 章');
    expect(screen.getByRole('button', { name: '打开已恢复章节' })).toBeTruthy();
  });

  it('切换作品后忽略旧作品延迟返回的回收站', async () => {
    const pending: { resolve?: (value: Awaited<ReturnType<typeof listRecycleBin>>) => void } = {};
    mockedList.mockImplementation(projectId => projectId === 'p1'
      ? new Promise(resolve => { pending.resolve = resolve; })
      : Promise.resolve({ project_id: 'p2', items: [recycled({ chapter_id: 'c2', title: '另一部作品' })], message: '回收站里有 1 章。' }));
    const props = { onRestored: vi.fn() };
    const view = render(<RecycleBin projectId="p1" {...props} />);
    view.rerender(<RecycleBin projectId="p2" {...props} />);
    await screen.findByText(/另一部作品/);
    await act(async () => {
      pending.resolve?.({ project_id: 'p1', items: [recycled()], message: '旧作品回收站' });
      await Promise.resolve();
    });
    expect(screen.queryByText(/写废了的一章/)).toBeNull();
    expect(screen.getByText(/另一部作品/)).toBeTruthy();
  });

  it('恢复成功后重取列表并通知外层', async () => {
    // 不通知外层的话用户看到「已恢复」，但卷章树上没有那一章。
    mockedList.mockResolvedValue({
      project_id: 'p1', items: [recycled()], message: '回收站里有 1 章。',
    });
    mockedRestore.mockResolvedValue({ chapter_id: 'c1', message: '已恢复' });
    const { onRestored } = renderBin();
    await screen.findByText(/写废了的一章/);

    await userEvent.click(screen.getByRole('button', { name: '恢复第 3 章' }));

    await waitFor(() => expect(mockedRestore).toHaveBeenCalledWith('c1'));
    expect(mockedList).toHaveBeenCalledTimes(2);
    expect(onRestored).toHaveBeenCalledTimes(1);
  });

  it('恢复失败说出原因，且不通知外层', async () => {
    mockedList.mockResolvedValue({
      project_id: 'p1', items: [recycled()], message: '回收站里有 1 章。',
    });
    mockedRestore.mockRejectedValue(new Error('调用后端接口失败：HTTP 409'));
    const { onRestored } = renderBin();
    await screen.findByText(/写废了的一章/);

    await userEvent.click(screen.getByRole('button', { name: '恢复第 3 章' }));

    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('HTTP 409'));
    // 失败时不该通知外层重取树：那会让人以为恢复成功了。
    expect(onRestored).not.toHaveBeenCalled();
  });

  it('恢复期间禁用按钮，避免连点两次', async () => {
    mockedList.mockResolvedValue({
      project_id: 'p1',
      items: [recycled(), recycled({ chapter_id: 'c2', chapter_number: 4, title: '另一章' })],
      message: '回收站里有 2 章。',
    });
    // 装进对象是为了绕开 TS 的控制流窄化：直接用 `let release: (() => void) | null`
    // 时，赋值发生在回调里，TS 在下面那句仍把它窄化成 null 而报「不可调用」。
    const gate: { release: (() => void) | null } = { release: null };
    mockedRestore.mockImplementation(
      () => new Promise(resolve => {
        gate.release = () => resolve({ chapter_id: 'c1', message: '已恢复' });
      }),
    );
    renderBin();
    await screen.findByText(/写废了的一章/);

    await userEvent.click(screen.getByRole('button', { name: '恢复第 3 章' }));
    // 两个按钮都禁用：并发恢复两章会让列表重取时序错乱。
    // 这个项目没装 jest-dom，所以读 disabled 属性而不是用 toBeDisabled。
    expect(
      screen.getByRole('button', { name: '恢复第 4 章' }).hasAttribute('disabled'),
    ).toBe(true);
    expect(screen.getByText('恢复中…')).toBeTruthy();
    gate.release?.();
  });
});
