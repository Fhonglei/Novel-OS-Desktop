/**
 * 中栏候选条测试。
 *
 * ## 这里守的五件事
 *
 * 1. **没有真数据就整条不渲染**。这一条当初被暂缓的理由就是「放上去是个
 *    永远空的壳」；解除暂缓的前提是壳只在有活跃任务且有候选时出现。
 * 2. **任务匹配按 project + chapter + 活跃状态**，别的章节的任务不认。
 * 3. **换稿丢审校结论要先确认**（与向导三卡同一条规矩），没有结论不多问。
 * 4. **文案说清「不直接替换正文」**——select_candidate 改的是进入审校的稿，
 *    不动 chapters.draft_content，用户点完纸面不变不是坏了。
 * 5. **任务跑完要通知中栏重载**。后端在人审批准后把定稿写进
 *    `chapters.draft_content`，而这条候选条在同一刻就卸掉了；不回调的话
 *    用户看到进度走完、条消失、纸面全白，只能切走再切回来。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { CandBar } from '@/features/manuscript/CandBar';
import type { Candidate } from '@/types/candidate';

const listUnfinishedJobs = vi.fn();
const getCandidates = vi.fn();
const getFindings = vi.fn();
const selectCandidate = vi.fn();

vi.mock('@/services/wizardClient', () => ({
  listUnfinishedJobs: (...args: unknown[]) => listUnfinishedJobs(...args),
  getCandidates: (...args: unknown[]) => getCandidates(...args),
  getFindings: (...args: unknown[]) => getFindings(...args),
  selectCandidate: (...args: unknown[]) => selectCandidate(...args),
}));

function jobStub(overrides: Record<string, unknown> = {}) {
  return {
    job_id: 'job-1',
    project_id: 'p1',
    chapter_id: 'c1',
    status: 'awaiting_user',
    current_node: null,
    progress_note: null,
    ...overrides,
  };
}

function candidateStub(overrides: Partial<Candidate> = {}): Candidate {
  return {
    candidate_id: overrides.candidate_id ?? 'cand-1',
    ordinal: 1,
    source_node: 'write_prose',
    content: '血月当空，苏尘握紧断剑。',
    content_hash: 'hash-1',
    revision_round: 0,
    status: 'available',
    selected: false,
    ...overrides,
  };
}

function renderBar(props: Partial<Parameters<typeof CandBar>[0]> = {}) {
  // onJobFinished 用展开而不是直接传：`exactOptionalPropertyTypes` 下
  // 显式传 undefined 与不传是两回事，前者不符合可选属性的类型。
  const optional = props.onJobFinished ? { onJobFinished: props.onJobFinished } : {};
  return render(<CandBar
    projectId={props.projectId ?? 'p1'}
    chapterId={props.chapterId ?? 'c1'}
    readOnly={props.readOnly ?? false}
    {...optional}
  />);
}

beforeEach(() => {
  vi.clearAllMocks();
  listUnfinishedJobs.mockResolvedValue([]);
  getCandidates.mockResolvedValue({ items: [], message: null });
  getFindings.mockResolvedValue({ items: [] });
  selectCandidate.mockResolvedValue({ items: [], message: null });
});

describe('没有真数据就整条不渲染', () => {
  it('没有任何未完成任务 → 不渲染', async () => {
    renderBar();
    await waitFor(() => expect(listUnfinishedJobs).toHaveBeenCalled());
    expect(document.querySelector('.cand-bar')).toBeNull();
  });

  it('有任务但还没产出候选 → 不渲染（不放空壳）', async () => {
    listUnfinishedJobs.mockResolvedValue([jobStub({ status: 'running' })]);
    getCandidates.mockResolvedValue({ items: [], message: '当前任务尚未生成可选草稿候选。' });
    renderBar();
    await waitFor(() => expect(getCandidates).toHaveBeenCalledWith('job-1'));
    expect(document.querySelector('.cand-bar')).toBeNull();
  });

  it('任务属于别的章节 → 不认，不渲染也不取候选', async () => {
    listUnfinishedJobs.mockResolvedValue([jobStub({ chapter_id: 'other-chapter' })]);
    renderBar();
    await waitFor(() => expect(listUnfinishedJobs).toHaveBeenCalled());
    expect(getCandidates).not.toHaveBeenCalled();
    expect(document.querySelector('.cand-bar')).toBeNull();
  });

  it('只读模式（看历史版本）→ 不渲染', async () => {
    listUnfinishedJobs.mockResolvedValue([jobStub()]);
    getCandidates.mockResolvedValue({ items: [candidateStub()], message: null });
    renderBar({ readOnly: true });
    // 只读下即便有数据也不出现。
    await waitFor(() => expect(listUnfinishedJobs).toHaveBeenCalled());
    expect(document.querySelector('.cand-bar')).toBeNull();
  });
});

describe('候选按钮显示真实数据', () => {
  it('字数从 content 真实计算，选中态用设计稿的 .on', async () => {
    listUnfinishedJobs.mockResolvedValue([jobStub()]);
    getCandidates.mockResolvedValue({
      items: [
        candidateStub({ candidate_id: 'a', ordinal: 1, content: '一二三四五', selected: true, status: 'selected' }),
        candidateStub({ candidate_id: 'b', ordinal: 2, content: '一二三 四五六七' }),
        candidateStub({ candidate_id: 'c', ordinal: 3, content: '他说：“走。”\t然后转身——离开了。' }),
      ],
      message: null,
    });
    renderBar();

    const first = await screen.findByRole('button', { name: '方案 A · 5 字' });
    expect(first.className).toContain('on');
    // 空白不计入（与 CandidateCards / countWords 同口径）。
    const second = screen.getByRole('button', { name: '方案 B · 7 字' });
    expect(second.className).not.toContain('on');
    // 标点也不计入。旧的私有 countWords 会把这一条算成 17。
    expect(screen.getByRole('button', { name: '方案 C · 10 字' })).toBeTruthy();
  });

  it('已失效的候选禁用并写明，不让用户点了才被拒绝', async () => {
    listUnfinishedJobs.mockResolvedValue([jobStub()]);
    getCandidates.mockResolvedValue({
      items: [candidateStub({ status: 'stale' })],
      message: null,
    });
    renderBar();

    const stale = await screen.findByRole('button', { name: '方案 A · 已失效' });
    expect((stale as HTMLButtonElement).disabled).toBe(true);
  });

  it('等处理状态下说明「不直接替换正文」，运行中说明候选可能增加', async () => {
    listUnfinishedJobs.mockResolvedValue([jobStub({ status: 'awaiting_user' })]);
    getCandidates.mockResolvedValue({ items: [candidateStub()], message: null });
    const { unmount } = renderBar();
    expect(await screen.findByText(/不直接替换这里的正文/)).not.toBeNull();
    unmount();

    listUnfinishedJobs.mockResolvedValue([jobStub({ status: 'running' })]);
    renderBar();
    expect(await screen.findByText(/候选可能继续增加/)).not.toBeNull();
  });
});

describe('换稿的确认规矩', () => {
  it('没有审校结论时直接换，不多问一步', async () => {
    listUnfinishedJobs.mockResolvedValue([jobStub()]);
    getCandidates.mockResolvedValue({ items: [candidateStub()], message: null });
    getFindings.mockResolvedValue({ items: [] });
    renderBar();

    await userEvent.click(await screen.findByRole('button', { name: /方案 A/ }));
    await waitFor(() => expect(selectCandidate).toHaveBeenCalledWith('job-1', 'cand-1'));
    expect(screen.queryByText(/换稿会丢掉/)).toBeNull();
  });

  it('有审校结论时先确认（说明丢几条），确认后才真的换', async () => {
    listUnfinishedJobs.mockResolvedValue([jobStub()]);
    getCandidates.mockResolvedValue({ items: [candidateStub()], message: null });
    getFindings.mockResolvedValue({ items: [{}, {}, {}] });
    renderBar();

    await userEvent.click(await screen.findByRole('button', { name: /方案 A/ }));
    expect(await screen.findByText(/换稿会丢掉当前这 3 条审校问题/)).not.toBeNull();
    expect(selectCandidate).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole('button', { name: '确认换稿' }));
    await waitFor(() => expect(selectCandidate).toHaveBeenCalledWith('job-1', 'cand-1'));
  });

  it('取消确认就什么都不发生', async () => {
    listUnfinishedJobs.mockResolvedValue([jobStub()]);
    getCandidates.mockResolvedValue({ items: [candidateStub()], message: null });
    getFindings.mockResolvedValue({ items: [{}] });
    renderBar();

    await userEvent.click(await screen.findByRole('button', { name: /方案 A/ }));
    await userEvent.click(await screen.findByRole('button', { name: '取消' }));
    expect(selectCandidate).not.toHaveBeenCalled();
    expect(screen.queryByText(/换稿会丢掉/)).toBeNull();
  });

  it('点已选中的那一稿不发请求（没有可换的）', async () => {
    listUnfinishedJobs.mockResolvedValue([jobStub()]);
    getCandidates.mockResolvedValue({
      items: [candidateStub({ selected: true, status: 'selected' })],
      message: null,
    });
    renderBar();

    await userEvent.click(await screen.findByRole('button', { name: /方案 A/ }));
    expect(getFindings).not.toHaveBeenCalled();
    expect(selectCandidate).not.toHaveBeenCalled();
  });

  it('换稿失败要说出来——那是用户的操作丢了，不能静默', async () => {
    listUnfinishedJobs.mockResolvedValue([jobStub()]);
    getCandidates.mockResolvedValue({ items: [candidateStub()], message: null });
    getFindings.mockResolvedValue({ items: [] });
    selectCandidate.mockRejectedValue(new Error('该候选已失效，不能选择。'));
    renderBar();

    await userEvent.click(await screen.findByRole('button', { name: /方案 A/ }));
    expect(await screen.findByRole('alert')).not.toBeNull();
    expect(screen.getByText(/该候选已失效/)).not.toBeNull();
  });
});

describe('任务跑完要通知中栏重载', () => {
  /*
   * 判据是「上一轮见过活跃任务，这一轮没了」。`listUnfinishedJobs` 只列未完成
   * 任务，所以「跑完了」与「压根没有过任务」在返回值上完全一样——不记住上一轮
   * 就分不开，而分不开的代价是每次切章都白重载一次。
   */
  it('活跃任务从未完成列表里消失 → 回调一次', async () => {
    const onJobFinished = vi.fn();
    listUnfinishedJobs.mockResolvedValue([jobStub({ status: 'running' })]);
    getCandidates.mockResolvedValue({ items: [candidateStub()], message: null });
    renderBar({ onJobFinished });

    await screen.findByRole('button', { name: /方案 A/ });
    expect(onJobFinished).not.toHaveBeenCalled();

    // 任务完成：它不再出现在未完成列表里。
    listUnfinishedJobs.mockResolvedValue([]);
    await waitFor(() => expect(onJobFinished).toHaveBeenCalledTimes(1), { timeout: 8000 });
    expect(document.querySelector('.cand-bar')).toBeNull();
  }, 12000);

  it('一直没有任务时不回调——否则每次切章都白重载一次', async () => {
    const onJobFinished = vi.fn();
    listUnfinishedJobs.mockResolvedValue([]);
    renderBar({ onJobFinished });

    await waitFor(() => expect(listUnfinishedJobs).toHaveBeenCalled());
    expect(onJobFinished).not.toHaveBeenCalled();
  });

  it('不传回调也不报错（中栏之外的调用方可以不关心）', async () => {
    listUnfinishedJobs.mockResolvedValue([jobStub({ status: 'running' })]);
    getCandidates.mockResolvedValue({ items: [candidateStub()], message: null });
    renderBar();
    await screen.findByRole('button', { name: /方案 A/ });

    listUnfinishedJobs.mockResolvedValue([]);
    await waitFor(() => expect(document.querySelector('.cand-bar')).toBeNull(),
      { timeout: 8000 });
  }, 12000);
});
