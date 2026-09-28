/** 候选选择保留原有确认规则；任务完成必须核实终态、产物及章节归属。 */
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { CandBar } from '@/features/manuscript/CandBar';
import type { JobView, WorkflowSnapshot } from '@/services/wizardClient';
import type { Candidate } from '@/types/candidate';

const mocks = vi.hoisted(() => ({
  latest: vi.fn(), job: vi.fn(), state: vi.fn(), candidates: vi.fn(), findings: vi.fn(), select: vi.fn(),
  poll: null as (() => void) | null,
}));
vi.mock('@/services/chapterTaskClient', () => ({ findLatestChapterTask: mocks.latest }));
vi.mock('@/services/wizardClient', () => ({
  getJob: mocks.job, getWorkflowState: mocks.state, getCandidates: mocks.candidates,
  getFindings: mocks.findings, selectCandidate: mocks.select,
}));
vi.mock('@/hooks/useVisiblePolling', () => ({
  useVisiblePolling: (callback: () => void) => { mocks.poll = callback; },
}));

function jobStub(overrides: Partial<JobView> = {}): JobView {
  return { job_id: 'job-1', project_id: 'p1', chapter_id: 'c1', status: 'awaiting_user',
    current_node: null, progress_note: null, job_type: 'chapter_generate', ...overrides };
}

function stateStub(overrides: Partial<WorkflowSnapshot> = {}): WorkflowSnapshot {
  return {
    job_id: 'job-1', operation: 'chapter_generate', instruction: null, blueprint: null,
    blueprint_hash: null, blueprint_source_job_id: null, pacing_plan: null, foreshadow_plan: null,
    generation_params: {}, completed_nodes: [], prose_draft: null, draft_hash: null,
    selected_candidate_id: null, revision_round: 0, human_review_decision: null,
    awaiting_explicit_commit: false, ...overrides,
  };
}

function candidateStub(overrides: Partial<Candidate> = {}): Candidate {
  return {
    candidate_id: 'cand-1', ordinal: 1, source_node: 'write_prose', content: '血月当空，苏尘握紧断剑。',
    content_hash: 'hash-1', revision_round: 0, status: 'available', selected: false, ...overrides,
  };
}

function setTask(overrides: Partial<JobView> = {}, snapshot: Partial<WorkflowSnapshot> = {}) {
  const job = jobStub(overrides);
  mocks.latest.mockResolvedValue(job);
  mocks.job.mockResolvedValue(job);
  mocks.state.mockResolvedValue(stateStub({ job_id: job.job_id, ...snapshot }));
  return job;
}

function renderBar(props: Partial<Parameters<typeof CandBar>[0]> = {}) {
  return render(<CandBar projectId="p1" chapterId="c1" readOnly={false} {...props} />);
}

async function poll() {
  await act(async () => { mocks.poll?.(); });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

beforeEach(() => {
  vi.resetAllMocks();
  mocks.poll = null;
  mocks.latest.mockResolvedValue(null);
  mocks.job.mockResolvedValue(jobStub());
  mocks.state.mockResolvedValue(stateStub());
  mocks.candidates.mockResolvedValue({ items: [], message: null });
  mocks.findings.mockResolvedValue({ items: [] });
  mocks.select.mockResolvedValue({ items: [], message: null });
});

describe('任务入口反映当前章节的真实状态', () => {
  it('已确认任务显示结果入口，不继续催促确认正文', async () => {
    setTask({ status: 'completed' }, { prose_draft: '已确认正文', draft_hash: 'hash', prose_committed: true });
    const onOpenWorkflow = vi.fn();
    renderBar({ onOpenWorkflow });
    await screen.findByText('本轮正文已确认');
    expect(screen.queryByRole('button', { name: '继续确认本章' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '查看确认结果' }));
    expect(onOpenWorkflow).toHaveBeenCalledWith('job-1');
  });

  it('没有任务不渲染候选空壳，也不触发正文刷新', async () => {
    const onJobFinished = vi.fn();
    renderBar({ onJobFinished });
    await waitFor(() => expect(mocks.latest).toHaveBeenCalledWith('p1', 'c1', expect.any(AbortSignal)));
    expect(document.querySelector('.cand-bar')).toBeNull();
    expect(screen.queryByRole('group', { name: '本章最近一次任务' })).toBeNull();
    expect(onJobFinished).not.toHaveBeenCalled();
  });

  it('尚未产出候选仍可继续当前任务', async () => {
    setTask({ status: 'pending' });
    const onOpenWorkflow = vi.fn();
    renderBar({ onOpenWorkflow });
    expect(await screen.findByText('等待开始')).not.toBeNull();
    expect(document.querySelector('.cand-bar')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '继续当前任务' }));
    expect(onOpenWorkflow).toHaveBeenCalledWith('job-1');
  });

  it('只读历史版本不取任务、不展示操作', () => {
    renderBar({ readOnly: true });
    expect(mocks.latest).not.toHaveBeenCalled();
    expect(document.querySelector('.cand-bar')).toBeNull();
  });

  it('列表为空后仍会发现新任务', async () => {
    renderBar();
    await waitFor(() => expect(mocks.latest).toHaveBeenCalledTimes(1));
    setTask({ status: 'running', progress_note: '正在规划节奏' });
    await poll();
    expect(await screen.findByText('正在规划节奏')).not.toBeNull();
  });

  it('任务详情归属不符时不能读取或操作其他章节的候选', async () => {
    setTask({ chapter_id: 'other-chapter' });
    renderBar();
    expect(await screen.findByText('任务与当前章节不匹配，请刷新后重试。')).not.toBeNull();
    expect(mocks.candidates).not.toHaveBeenCalled();
    expect(document.querySelector('.cand-bar')).toBeNull();
  });

  it('失败呈现真实错误，不能继续展示旧进度为成功', async () => {
    setTask({ status: 'failed', progress_note: '任务已开始执行', error_detail: '上游请求超时，可重试。' });
    const onOpenWorkflow = vi.fn();
    renderBar({ onOpenWorkflow });
    expect(await screen.findByText('执行失败')).not.toBeNull();
    expect(screen.getByText('上游请求超时，可重试。')).not.toBeNull();
    expect(screen.queryByText('任务已开始执行')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '查看任务' }));
    expect(onOpenWorkflow).toHaveBeenCalledWith('job-1');
  });
});

describe('候选数据及换稿确认', () => {
  beforeEach(() => {
    setTask();
    mocks.candidates.mockResolvedValue({ items: [candidateStub()], message: null });
  });

  it('字数、已选状态、候选四五份均来自真实数据', async () => {
    mocks.candidates.mockResolvedValue({ items: [
      candidateStub({ candidate_id: 'a', content: '一二三四五', selected: true, status: 'selected' }),
      candidateStub({ candidate_id: 'b', ordinal: 2, content: '一二三 四五六七' }),
      candidateStub({ candidate_id: 'c', ordinal: 3, content: '他说：“走。” 然后转身——离开了。' }),
      candidateStub({ candidate_id: 'd', ordinal: 4, content: '第四稿' }),
      candidateStub({ candidate_id: 'e', ordinal: 5, content: '第五稿' }),
    ], message: null });
    renderBar();
    expect((await screen.findByRole('button', { name: '方案 A · 5 字' })).className).toContain('on');
    expect(screen.getByRole('button', { name: '方案 B · 7 字' }).className).not.toContain('on');
    expect(screen.getByRole('button', { name: '方案 C · 10 字' })).not.toBeNull();
    expect(screen.getByRole('button', { name: '方案 D · 3 字' })).not.toBeNull();
    expect(screen.getByRole('button', { name: '方案 E · 3 字' })).not.toBeNull();
  });

  it('失效候选禁用，已选候选不请求换稿', async () => {
    mocks.candidates.mockResolvedValue({ items: [
      candidateStub({ selected: true, status: 'selected' }),
      candidateStub({ candidate_id: 'stale', ordinal: 2, status: 'stale' }),
    ] });
    renderBar();
    await userEvent.click(await screen.findByRole('button', { name: /方案 A/ }));
    expect((screen.getByRole('button', { name: '方案 B · 已失效' }) as HTMLButtonElement).disabled).toBe(true);
    expect(mocks.findings).not.toHaveBeenCalled();
    expect(mocks.select).not.toHaveBeenCalled();
  });

  it('等待处理时说明不直接替换正文，运行时说明候选可能增加', async () => {
    renderBar();
    expect(await screen.findByText(/不直接替换这里的正文/)).not.toBeNull();
    setTask({ status: 'running' });
    await poll();
    expect(await screen.findByText(/候选可能继续增加/)).not.toBeNull();
  });

  it('没有结论直接换稿，并重新读取任务状态', async () => {
    renderBar();
    await userEvent.click(await screen.findByRole('button', { name: /方案 A/ }));
    await waitFor(() => expect(mocks.select).toHaveBeenCalledWith('job-1', 'cand-1'));
    await waitFor(() => expect(mocks.job.mock.calls.length).toBeGreaterThan(1));
    expect(screen.queryByRole('group', { name: '确认换稿' })).toBeNull();
  });

  it('已有结论先说明影响，确认后才换稿', async () => {
    mocks.findings.mockResolvedValue({ items: [{}, {}, {}] });
    renderBar();
    await userEvent.click(await screen.findByRole('button', { name: /方案 A/ }));
    expect(await screen.findByText(/当前这 3 条审校结论不再适用于新稿/)).not.toBeNull();
    expect(mocks.select).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: '确认换稿' }));
    await waitFor(() => expect(mocks.select).toHaveBeenCalledWith('job-1', 'cand-1'));
  });

  it('取消确认不发换稿请求', async () => {
    mocks.findings.mockResolvedValue({ items: [{}] });
    renderBar();
    await userEvent.click(await screen.findByRole('button', { name: /方案 A/ }));
    await userEvent.click(await screen.findByRole('button', { name: '取消' }));
    expect(mocks.select).not.toHaveBeenCalled();
    expect(screen.queryByRole('group', { name: '确认换稿' })).toBeNull();
  });

  it('换稿失败保留错误提示', async () => {
    mocks.select.mockRejectedValue(new Error('该候选已失效，不能选择。'));
    renderBar();
    await userEvent.click(await screen.findByRole('button', { name: /方案 A/ }));
    expect((await screen.findByRole('alert')).textContent).toContain('该候选已失效');
  });
});

describe('只在草稿已落库后通知正文刷新', () => {
  it.each([
    ['failed', '执行失败'], ['cancelled', '已停止'], ['completed', '任务已结束'],
  ])('任务从列表消失并转为 %s，不凭消失判成功', async (status, label) => {
    setTask({ status: 'running' });
    const onJobFinished = vi.fn();
    renderBar({ onJobFinished });
    await screen.findByText('正在执行');
    mocks.latest.mockResolvedValue(null);
    mocks.job.mockResolvedValue(jobStub({ status }));
    await poll();
    expect(await screen.findByText(label)).not.toBeNull();
    expect(mocks.job).toHaveBeenLastCalledWith('job-1');
    expect(onJobFinished).not.toHaveBeenCalled();
  });

  it('仅蓝图完成保留生成正文的下一步，不刷新正文', async () => {
    setTask({ status: 'running' });
    const onJobFinished = vi.fn();
    renderBar({ onJobFinished, onOpenWorkflow: vi.fn() });
    await screen.findByText('正在执行');
    setTask({ status: 'completed' }, { operation: 'blueprint_generate', blueprint: {
      chapter_goal: '雪夜追踪', key_beats: ['发现线索'], scene_list: [{}], reader_pull: {},
    } });
    await poll();
    expect(await screen.findByText('蓝图已生成')).not.toBeNull();
    expect(screen.getByRole('button', { name: '继续生成本章' })).not.toBeNull();
    expect(onJobFinished).not.toHaveBeenCalled();
  });

  it('核实完成状态及落库节点后仅回调一次，并保留确认入口', async () => {
    setTask({ status: 'running' });
    const onJobFinished = vi.fn();
    renderBar({ onJobFinished, onOpenWorkflow: vi.fn() });
    await screen.findByText('正在执行');
    setTask({ status: 'completed' }, { prose_draft: '已通过人审的正文', draft_hash: 'draft-hash',
      completed_nodes: ['prepare_canon_proposals'], awaiting_explicit_commit: true });
    await poll();
    expect(await screen.findByText('草稿已准备好')).not.toBeNull();
    expect(screen.getByRole('button', { name: '继续确认本章' })).not.toBeNull();
    expect(onJobFinished).toHaveBeenCalledTimes(1);
    await poll();
    expect(onJobFinished).toHaveBeenCalledTimes(1);
  });

  it('初次打开已完成任务不白重载；缺正文也不能声称已生成', async () => {
    const onJobFinished = vi.fn();
    setTask({ status: 'completed' }, { awaiting_explicit_commit: true, completed_nodes: ['prepare_canon_proposals'] });
    renderBar({ onJobFinished });
    await screen.findByText('任务已结束');
    expect(screen.queryByText('草稿已准备好')).toBeNull();
    expect(onJobFinished).not.toHaveBeenCalled();
  });

  it('终态产物请求失败时保留重试入口，重试核实后才刷新', async () => {
    setTask({ status: 'running' });
    const onJobFinished = vi.fn();
    renderBar({ onJobFinished });
    await screen.findByText('正在执行');
    setTask({ status: 'completed' }, { prose_draft: '确认稿', draft_hash: 'h', awaiting_explicit_commit: true });
    mocks.state.mockRejectedValueOnce(new Error('网络断开'));
    await poll();
    expect(await screen.findByText(/任务产物暂未读到/)).not.toBeNull();
    expect(onJobFinished).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: '刷新任务' }));
    await waitFor(() => expect(onJobFinished).toHaveBeenCalledTimes(1));
  });
});

describe('换作品、换章与卸载隔离迟到响应', () => {
  it('旧章节的列表迟到，不覆盖新章节也不继续拉旧任务', async () => {
    const oldList = deferred<JobView | null>();
    mocks.latest.mockReturnValueOnce(oldList.promise);
    const view = renderBar();
    setTask({ project_id: 'p2', chapter_id: 'c2', job_id: 'new-job', status: 'paused' });
    view.rerender(<CandBar projectId="p2" chapterId="c2" readOnly={false} />);
    await screen.findByText('已暂停');
    await act(async () => { oldList.resolve(jobStub()); });
    expect(mocks.job).not.toHaveBeenCalledWith('job-1');
    expect(screen.queryByText('等待你处理')).toBeNull();
  });

  it('旧章候选迟到时，新章首帧也不显示旧候选', async () => {
    const oldCandidates = deferred<{ items: Candidate[]; message: null }>();
    setTask();
    mocks.candidates.mockReturnValueOnce(oldCandidates.promise);
    const view = renderBar();
    await waitFor(() => expect(mocks.candidates).toHaveBeenCalled());
    mocks.latest.mockResolvedValue(null);
    view.rerender(<CandBar projectId="p1" chapterId="c2" readOnly={false} />);
    expect(screen.queryByRole('group', { name: '本章最近一次任务' })).toBeNull();
    await act(async () => { oldCandidates.resolve({ items: [candidateStub()], message: null }); });
    expect(screen.queryByRole('button', { name: /方案 A/ })).toBeNull();
  });

  it('查结论期间换章，不把旧章的选择继续提交', async () => {
    const oldFindings = deferred<{ items: unknown[] }>();
    setTask();
    mocks.candidates.mockResolvedValue({ items: [candidateStub()], message: null });
    mocks.findings.mockReturnValueOnce(oldFindings.promise);
    const view = renderBar();
    await userEvent.click(await screen.findByRole('button', { name: /方案 A/ }));
    mocks.latest.mockResolvedValue(null);
    view.rerender(<CandBar projectId="p1" chapterId="c2" readOnly={false} />);
    await act(async () => { oldFindings.resolve({ items: [] }); });
    expect(mocks.select).not.toHaveBeenCalled();
  });

  it('卸载后不再触发完成回调', async () => {
    setTask({ status: 'running' });
    const onJobFinished = vi.fn();
    const view = renderBar({ onJobFinished });
    await screen.findByText('正在执行');
    const terminalState = deferred<WorkflowSnapshot>();
    setTask({ status: 'completed' });
    mocks.state.mockReturnValueOnce(terminalState.promise);
    await poll();
    view.unmount();
    await act(async () => { terminalState.resolve(stateStub({
      prose_draft: '确认稿', completed_nodes: ['prepare_canon_proposals'], awaiting_explicit_commit: true,
    })); });
    expect(onJobFinished).not.toHaveBeenCalled();
  });
});
