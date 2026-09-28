/**
 * 草稿候选三卡并排。
 *
 * ## 本文件要守的两件事
 *
 * 1. **屏幕上要有稿子的内容。** 改版前是一串 radio，用户只能靠序号盲选。
 *    所以断言落在「正文出现在界面上」，而不是「渲染了 N 个可点元素」。
 * 2. **换稿会丢掉审校结论，必须先说。** 后端 `select_candidate` 把 findings
 *    置换、`revision_patch` 清空（`services/jobs_service.py`）。用户以为
 *    「换一稿看看」无代价的话，会白扔掉刚跑完的一轮审校。
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { CandidateCards } from '@/features/wizard/CandidateCards';
import type { Candidate } from '@/types/candidate';

function candidate(overrides: Partial<Candidate> = {}): Candidate {
  return {
    candidate_id: 'c-1',
    ordinal: 1,
    source_node: 'write_prose',
    content: '他握着剑站在城墙上。',
    content_hash: 'a'.repeat(64),
    revision_round: 0,
    status: 'available',
    selected: false,
    ...overrides,
  };
}

const THREE: Candidate[] = [
  candidate({ candidate_id: 'c-1', ordinal: 1, content: '第一稿：他握着剑站在城墙上。' }),
  candidate({ candidate_id: 'c-2', ordinal: 2, content: '第二稿：城墙上的人握紧了剑。' }),
  candidate({
    candidate_id: 'c-3', ordinal: 3, content: '第三稿：剑在他手里发烫。', selected: true,
    status: 'selected',
  }),
];

describe('并排呈现', () => {
  it('三稿的正文都直接显示在界面上，不必逐个展开', () => {
    // 这是「抽卡」功能存在的意义：比较。看不到内容就只能盲选。
    render(<CandidateCards
      candidates={THREE} findingCount={0} selecting={false} onSelect={vi.fn()}
    />);
    expect(screen.getByText(/第一稿：他握着剑站在城墙上。/)).toBeTruthy();
    expect(screen.getByText(/第二稿：城墙上的人握紧了剑。/)).toBeTruthy();
    expect(screen.getByText(/第三稿：剑在他手里发烫。/)).toBeTruthy();
    // 回归锁：不再是 radio。
    expect(screen.queryAllByRole('radio')).toHaveLength(0);
  });

  it('每张卡给字数，口径与规格 29.3 一致', () => {
    render(<CandidateCards
      candidates={[candidate({ content: '他说：“走。”\t然后转身——离开了。' })]}
      findingCount={0} selecting={false} onSelect={vi.fn()}
    />);
    // 裸串长 18、只去空白 17、权威口径 10。旧的私有 countWords 会显示 17。
    expect(screen.getByText('10 字')).toBeTruthy();
  });

  it('多段正文按段落渲染，不塌成一行', () => {
    const { container } = render(<CandidateCards
      candidates={[candidate({ content: '第一段\n第二段\n第三段' })]}
      findingCount={0} selecting={false} onSelect={vi.fn()}
    />);
    expect(container.querySelectorAll('.candidate-body p')).toHaveLength(3);
  });

  it('空稿明说是空的，而不是给一张空白卡', () => {
    render(<CandidateCards
      candidates={[candidate({ content: '' })]}
      findingCount={0} selecting={false} onSelect={vi.fn()}
    />);
    expect(screen.getByText('这一稿是空的。')).toBeTruthy();
  });

  it('没有候选时不渲染任何东西', () => {
    const { container } = render(<CandidateCards
      candidates={[]} findingCount={0} selecting={false} onSelect={vi.fn()}
    />);
    expect(container.querySelector('.candidate-deck')).toBeNull();
  });

  it('已选用的那一稿标出来，且不给重复选用的按钮', () => {
    render(<CandidateCards
      candidates={THREE} findingCount={0} selecting={false} onSelect={vi.fn()}
    />);
    expect(screen.getByText('已选用')).toBeTruthy();
    // 三稿里只有两张卡能点选用。
    expect(screen.getAllByRole('button', { name: '选用这一稿' })).toHaveLength(2);
  });

  it('修订轮次有值时显示出来', () => {
    render(<CandidateCards
      candidates={[candidate({ revision_round: 2 })]}
      findingCount={0} selecting={false} onSelect={vi.fn()}
    />);
    expect(screen.getByText(/第 2 轮修订/)).toBeTruthy();
  });
});

describe('失效的稿子', () => {
  it('标成已失效并禁用选用，不让用户点了才被后端拒绝', () => {
    // 后端 select_candidate 对 stale 候选直接返回 409。
    render(<CandidateCards
      candidates={[candidate({ status: 'stale' })]}
      findingCount={0} selecting={false} onSelect={vi.fn()}
    />);
    expect(screen.getByText('已失效')).toBeTruthy();
    expect((screen.getByRole('button', { name: '选用这一稿' }) as HTMLButtonElement).disabled)
      .toBe(true);
  });

  it('失效的稿子内容仍然可读', () => {
    // 用户可能要先知道它写了什么才决定下一步。
    render(<CandidateCards
      candidates={[candidate({ status: 'stale', content: '失效稿的正文' })]}
      findingCount={0} selecting={false} onSelect={vi.fn()}
    />);
    expect(screen.getByText(/失效稿的正文/)).toBeTruthy();
  });
});

describe('换稿使旧稿审校结论失效', () => {
  it('已有审校问题时先确认，并说明旧意见的范围与历史保留', async () => {
    const onSelect = vi.fn();
    render(<CandidateCards
      candidates={THREE} findingCount={5} selecting={false} onSelect={onSelect}
    />);

    await userEvent.click(screen.getAllByRole('button', { name: '选用这一稿' })[0]!);

    expect(screen.getByText(/当前这 5 条审校问题与修订补丁不再适用于新稿/)).toBeTruthy();
    expect(screen.getByText(/历史记录仍会保留/)).toBeTruthy();
    // 说明接下来的真实流程，不只提示旧结果失效。
    expect(screen.getByText(/换稿后将重新审校，再由你决定是否接受/)).toBeTruthy();
    // 没确认之前不该真的换。
    expect(onSelect).not.toHaveBeenCalled();
  });

  it('确认后才真的换稿', async () => {
    const onSelect = vi.fn();
    render(<CandidateCards
      candidates={THREE} findingCount={5} selecting={false} onSelect={onSelect}
    />);
    await userEvent.click(screen.getAllByRole('button', { name: '选用这一稿' })[0]!);
    await userEvent.click(screen.getByRole('button', { name: '确认换稿' }));

    expect(onSelect).toHaveBeenCalledWith('c-1');
  });

  it('取消后什么也不做', async () => {
    const onSelect = vi.fn();
    render(<CandidateCards
      candidates={THREE} findingCount={5} selecting={false} onSelect={onSelect}
    />);
    await userEvent.click(screen.getAllByRole('button', { name: '选用这一稿' })[0]!);
    await userEvent.click(screen.getByRole('button', { name: '取消' }));

    expect(onSelect).not.toHaveBeenCalled();
    expect(screen.queryByText(/不再适用于新稿/)).toBeNull();
  });

  it('没有审校结论可丢时不多问一步', async () => {
    /*
     * 与上面三条成对。无代价时还弹确认框是纯粹的摩擦——
     * 而且会训练用户无脑点「确认」，等真有代价时也不看。
     */
    const onSelect = vi.fn();
    render(<CandidateCards
      candidates={THREE} findingCount={0} selecting={false} onSelect={onSelect}
    />);
    await userEvent.click(screen.getAllByRole('button', { name: '选用这一稿' })[0]!);

    expect(onSelect).toHaveBeenCalledWith('c-1');
    expect(screen.queryByText(/不再适用于新稿/)).toBeNull();
  });
});

describe('切换进行中', () => {
  it('按钮拦住重复点击并说明在做什么', () => {
    render(<CandidateCards
      candidates={THREE} findingCount={0} selecting onSelect={vi.fn()}
    />);
    const buttons = screen.getAllByRole('button', { name: '切换中……' });
    expect(buttons).toHaveLength(2);
    expect((buttons[0] as HTMLButtonElement).disabled).toBe(true);
  });
});
