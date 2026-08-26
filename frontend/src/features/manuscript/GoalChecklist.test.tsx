/**
 * 章节目标勾选清单测试。
 *
 * ## 本文件要守的三件事
 *
 * 1. **勾选只由用户点。** 界面上不出现任何「AI 认为已完成」的暗示，
 *    也不存在自动勾选的通路。
 * 2. **自由文本不被静默拆开。** 拆分是显式按钮，且文案说清原文会保留——
 *    不说的话用户不敢点。
 * 3. **默认收起且记住选择。** 纸是用来写字的；用户收起来是希望它一直收着，
 *    不是只收这一次。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { GoalChecklist } from '@/features/manuscript/GoalChecklist';
import type { ChapterGoal, GoalItem } from '@/types/chapterGoal';

const fetchChapterGoal = vi.fn();
const addGoalItem = vi.fn();
const updateGoalItem = vi.fn();
const deleteGoalItem = vi.fn();
const splitGoalText = vi.fn();
vi.mock('@/services/chapterGoalClient', () => ({
  fetchChapterGoal: (...args: unknown[]) => fetchChapterGoal(...args),
  addGoalItem: (...args: unknown[]) => addGoalItem(...args),
  updateGoalItem: (...args: unknown[]) => updateGoalItem(...args),
  deleteGoalItem: (...args: unknown[]) => deleteGoalItem(...args),
  splitGoalText: (...args: unknown[]) => splitGoalText(...args),
}));

function item(overrides: Partial<GoalItem> = {}): GoalItem {
  return {
    item_id: 'g1',
    chapter_id: 'c1',
    position: 0,
    text: '主角进入魔域',
    done: false,
    done_at: null,
    created_at: '2026-08-21T13:00:00',
    updated_at: '2026-08-21T13:00:00',
    ...overrides,
  };
}

function goal(overrides: Partial<ChapterGoal> = {}): ChapterGoal {
  const items = overrides.items ?? [item()];
  const done = items.filter(one => one.done).length;
  return {
    chapter_id: 'c1',
    goal_text: null,
    items,
    done_count: done,
    total_count: items.length,
    can_split_text: false,
    message: `${items.length} 条目标，已勾 ${done} 条。`,
    ...overrides,
  };
}

/** 展开面板。默认是收起的。 */
async function expand() {
  await userEvent.click(screen.getByRole('button', { name: /章节目标/ }));
}

beforeEach(() => {
  fetchChapterGoal.mockReset();
  fetchChapterGoal.mockResolvedValue(goal());
  addGoalItem.mockReset();
  updateGoalItem.mockReset();
  deleteGoalItem.mockReset();
  splitGoalText.mockReset();
});

describe('折叠与展开', () => {
  it('默认收起，只显示标题与进度', async () => {
    fetchChapterGoal.mockResolvedValue(goal({
      items: [item({ done: true }), item({ item_id: 'g2', text: '遇见姬夜璃' })],
    }));
    render(<GoalChecklist chapterId="c1" />);

    // 折叠态唯一的信息量。不展开就想知道的就是这个进度。
    expect(await screen.findByText('1/2')).toBeTruthy();
    expect(screen.queryByRole('checkbox')).toBeNull();
  });

  it('没有条目时不显示 0/0', async () => {
    // 「0/0」读起来像「一条都没完成」，而实际是「还没有目标」。
    fetchChapterGoal.mockResolvedValue(goal({ items: [] }));
    render(<GoalChecklist chapterId="c1" />);
    await waitFor(() => expect(fetchChapterGoal).toHaveBeenCalled());
    expect(screen.queryByText('0/0')).toBeNull();
  });

  it('展开状态记在 localStorage，重新挂载后保持', async () => {
    const { unmount } = render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();
    expect(await screen.findByRole('checkbox')).toBeTruthy();
    unmount();

    // 用户收起来是希望它一直收着，展开同理——这是界面记不记事的差别。
    render(<GoalChecklist chapterId="c1" />);
    expect(await screen.findByRole('checkbox')).toBeTruthy();
  });

  it('没选章节时整块不渲染，也不发请求', () => {
    render(<GoalChecklist chapterId="" />);
    expect(fetchChapterGoal).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: /章节目标/ })).toBeNull();
  });
});

describe('勾选', () => {
  it('用真的 checkbox，读屏与键盘都能用', async () => {
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    // 用 div + 图标的话读屏软件念不出「复选框，已选中」，空格键也用不了。
    const box = await screen.findByRole('checkbox', { name: '目标：主角进入魔域' });
    expect(box).toBeTruthy();
  });

  it('点一下发出 done 切换', async () => {
    updateGoalItem.mockResolvedValue(goal({ items: [item({ done: true })] }));
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    await userEvent.click(await screen.findByRole('checkbox'));
    expect(updateGoalItem).toHaveBeenCalledWith('g1', { done: true });
  });

  it('已勾选的条目带删除线，不只是压暗', async () => {
    // 只压暗的话，浅色纸面上「已完成」与「次要文字」看起来一样。
    fetchChapterGoal.mockResolvedValue(goal({ items: [item({ done: true })] }));
    const { container } = render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    await waitFor(() => expect(container.querySelector('.goal-item.is-done')).toBeTruthy());
  });

  it('界面上没有任何 AI 自动判定的暗示', async () => {
    /*
     * 「这条写到了没有」是判断而不是确定性计算。一旦界面上出现
     * 「AI 认为已完成」这类字样，用户就会据此不再检查。
     */
    fetchChapterGoal.mockResolvedValue(goal({ items: [item({ done: true })] }));
    const { container } = render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();
    await waitFor(() => expect(screen.getByRole('checkbox')).toBeTruthy());

    const text = container.textContent ?? '';
    expect(text).not.toMatch(/AI\s*(认为|判定|检测)/);
    expect(text).not.toMatch(/自动(勾选|完成|判定)/);
  });
});

describe('增删改与排序', () => {
  it('回车添加一条', async () => {
    addGoalItem.mockResolvedValue(goal({
      items: [item(), item({ item_id: 'g2', text: '遇见姬夜璃', position: 1 })],
    }));
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    const box = await screen.findByLabelText('新目标');
    await userEvent.type(box, '遇见姬夜璃{Enter}');
    expect(addGoalItem).toHaveBeenCalledWith('c1', '遇见姬夜璃');
    // 提交后输入框清空，否则下一条会接在上一条后面。
    await waitFor(() => expect((box as HTMLInputElement).value).toBe(''));
  });

  it('空内容不发请求', async () => {
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    const box = await screen.findByLabelText('新目标');
    await userEvent.type(box, '   {Enter}');
    expect(addGoalItem).not.toHaveBeenCalled();
  });

  it('双击就地改文字，失焦提交', async () => {
    updateGoalItem.mockResolvedValue(goal({ items: [item({ text: '改过的目标' })] }));
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    await userEvent.dblClick(await screen.findByText('主角进入魔域'));
    const edit = screen.getByLabelText('修改目标：主角进入魔域') as HTMLInputElement;
    await userEvent.clear(edit);
    await userEvent.type(edit, '改过的目标');
    await userEvent.tab();

    expect(updateGoalItem).toHaveBeenCalledWith('g1', { text: '改过的目标' });
  });

  it('Esc 放弃修改', async () => {
    // 没有退路的就地编辑会让人不敢点。
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    await userEvent.dblClick(await screen.findByText('主角进入魔域'));
    const edit = screen.getByLabelText('修改目标：主角进入魔域');
    await userEvent.clear(edit);
    await userEvent.type(edit, '不该被保存的内容{Escape}');

    expect(updateGoalItem).not.toHaveBeenCalled();
    expect(await screen.findByText('主角进入魔域')).toBeTruthy();
  });

  it('清空文字不发请求，也不留空白行', async () => {
    // 清空一条目标应该走删除，而不是留一条读不出内容的空行。
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    await userEvent.dblClick(await screen.findByText('主角进入魔域'));
    await userEvent.clear(screen.getByLabelText('修改目标：主角进入魔域'));
    await userEvent.tab();

    expect(updateGoalItem).not.toHaveBeenCalled();
    expect(await screen.findByText('主角进入魔域')).toBeTruthy();
  });

  it('删除一条', async () => {
    deleteGoalItem.mockResolvedValue(goal({ items: [] }));
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    await userEvent.click(await screen.findByLabelText('删除：主角进入魔域'));
    expect(deleteGoalItem).toHaveBeenCalledWith('g1');
  });

  it('上下移动按位置发请求，首尾两端各自禁用一个方向', async () => {
    fetchChapterGoal.mockResolvedValue(goal({
      items: [
        item({ item_id: 'g1', text: '甲', position: 0 }),
        item({ item_id: 'g2', text: '乙', position: 1 }),
      ],
    }));
    updateGoalItem.mockResolvedValue(goal());
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    await waitFor(() => expect(screen.getByLabelText('上移：乙')).toBeTruthy());
    // 第一条不能上移，最后一条不能下移——给个能点但没效果的按钮更糟。
    expect((screen.getByLabelText('上移：甲') as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByLabelText('下移：乙') as HTMLButtonElement).disabled).toBe(true);

    await userEvent.click(screen.getByLabelText('上移：乙'));
    expect(updateGoalItem).toHaveBeenCalledWith('g2', { position: 0 });
  });
});

describe('自由文本拆分', () => {
  it('可拆时给按钮，并说清原文会保留', async () => {
    // 不说的话用户不敢点——他担心的正是「我写的东西会不会被弄乱」。
    fetchChapterGoal.mockResolvedValue(goal({
      items: [], goal_text: '主角进入魔域\n遇见姬夜璃', can_split_text: true,
      message: '这一章的目标是一段文字，还没有可勾选的条目。',
    }));
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    expect(await screen.findByText(/原文会保留/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '拆成清单项' })).toBeTruthy();
  });

  it('点了才拆，不在打开时自动拆', async () => {
    splitGoalText.mockResolvedValue(goal({
      items: [item({ text: '主角进入魔域' })], goal_text: '主角进入魔域',
    }));
    fetchChapterGoal.mockResolvedValue(goal({
      items: [], goal_text: '主角进入魔域', can_split_text: true, message: '还没有条目。',
    }));
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    await screen.findByRole('button', { name: '拆成清单项' });
    // 展开这个动作本身不该改数据。
    expect(splitGoalText).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole('button', { name: '拆成清单项' }));
    expect(splitGoalText).toHaveBeenCalledWith('c1');
  });

  it('已有条目时不给拆分入口', async () => {
    // 再拆一次会产生重复项，后端也会 409。不给按钮比让他点了再报错好。
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();
    await waitFor(() => expect(screen.getByRole('checkbox')).toBeTruthy());
    expect(screen.queryByRole('button', { name: '拆成清单项' })).toBeNull();
  });
});

describe('只读态', () => {
  it('预览别的章节时不给任何写操作', async () => {
    fetchChapterGoal.mockResolvedValue(goal({
      items: [item({ done: true })], goal_text: '一段文字', can_split_text: false,
    }));
    render(<GoalChecklist chapterId="c1" readOnly />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    const box = await screen.findByRole('checkbox');
    expect((box as HTMLInputElement).disabled).toBe(true);
    expect(screen.queryByLabelText('新目标')).toBeNull();
    expect(screen.queryByLabelText('删除：主角进入魔域')).toBeNull();
  });
});

describe('失败路径', () => {
  it('读取失败时说出原因', async () => {
    fetchChapterGoal.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<GoalChecklist chapterId="c1" />);
    await expand();
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByText(/HTTP 500/)).toBeTruthy();
  });

  it('写操作失败时说出原因，且不清空已有清单', async () => {
    updateGoalItem.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<GoalChecklist chapterId="c1" />);
    await screen.findByRole('button', { name: /章节目标/ });
    await expand();

    await userEvent.click(await screen.findByRole('checkbox'));
    expect(await screen.findByText(/HTTP 500/)).toBeTruthy();
    // 一次失败不该把整块清单清空——那会让用户以为目标丢了。
    expect(screen.getByText('主角进入魔域')).toBeTruthy();
  });
});
