import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { ChapterWizard } from '@/features/wizard/ChapterWizard';
import {
  cancelJob, generateBlueprint, generateChapter, getCandidates, getFindings,
  listUnfinishedJobs, rerunNode, saveBlueprint, selectCandidate, streamJob,
} from '@/services/wizardClient';
import type { OperationController } from '@/hooks/useOperation';
import type { ReadinessReport } from '@/types/models';

vi.mock('@/services/wizardClient', () => ({
  cancelJob: vi.fn(async () => ({})), generateBlueprint: vi.fn(), generateChapter: vi.fn(),
  getCandidates: vi.fn(async () => ({ items: [], message: null })), getFindings: vi.fn(async () => ({ items: [] })),
  getJob: vi.fn(async () => ({ job_id: 'job-1', status: 'running' })), listUnfinishedJobs: vi.fn(async () => []), pauseJob: vi.fn(), rerunNode: vi.fn(),
  resumeJob: vi.fn(), saveBlueprint: vi.fn(), selectCandidate: vi.fn(), streamJob: vi.fn(),
}));
vi.mock('@/features/phase9/CanonConfirmPanel', () => ({ CanonConfirmPanel: () => <div>Canon 面板</div> }));

const operation = { busy: false, run: vi.fn(), reportError: vi.fn(), reportNotice: vi.fn(), operation: { status: 'idle', label: null, error: null, notice: null, cancellable: false }, entries: [], cancel: vi.fn(), beginBusy: vi.fn(), endBusy: vi.fn(), clearConsole: vi.fn() } as unknown as OperationController;
const ready: ReadinessReport = { ready: true, unbound_required_slots: [], unbound_optional_slots: [], blocked_features: [], degraded_features: [], provider_issues: [] };

function renderWizard(readiness = ready, consented = true) {
  return render(<ChapterWizard chapterId="chapter-1" projectId="project-1" operation={operation} readiness={readiness} consented={consented} />);
}

describe('ChapterWizard 步骤纪律', () => {
  it('前四步未完成时不能跳到步骤 5 生成', () => {
    renderWizard();
    const step5 = screen.getByRole('button', { name: '步骤 5' });
    expect((step5 as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(step5);
    expect(screen.queryByRole('button', { name: '开始生成' })).toBeNull();
    expect(generateChapter).not.toHaveBeenCalled();
  });

  it('未绑定槽位时生成按钮置灰且不会调用生成接口', () => {
    renderWizard({ ...ready, ready: false, unbound_required_slots: ['creative_longform'] }, true);
    fireEvent.click(screen.getByRole('button', { name: '确认目标，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '完成 Blueprint，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '完成计划查看，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认选项，下一步' }));
    const generate = screen.getByRole('button', { name: '开始生成' });
    expect((generate as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(generate);
    expect(generateChapter).not.toHaveBeenCalled();
  });

  it('未绑定槽位时 Blueprint 置灰、显示中文提示且不会调用生成接口', () => {
    renderWizard({ ...ready, ready: false, unbound_required_slots: ['planning_reasoning'] }, true);
    fireEvent.click(screen.getByRole('button', { name: '确认目标，下一步' }));
    const blueprint = screen.getByRole('button', { name: '生成 Blueprint' }) as HTMLButtonElement;
    expect(blueprint.disabled).toBe(true);
    expect(screen.getByText(/生成前需绑定必需槽位/)).toBeTruthy();
    fireEvent.click(blueprint);
    expect(generateBlueprint).not.toHaveBeenCalled();
  });

  it('绑定并同意后 Blueprint 恢复可用且只发起一次请求', async () => {
    vi.mocked(generateBlueprint).mockResolvedValue({ job: { job_id: 'blueprint-1' }, stream_url: '/api/jobs/blueprint-1/stream' } as never);
    renderWizard(ready, true);
    fireEvent.click(screen.getByRole('button', { name: '确认目标，下一步' }));
    const blueprint = screen.getByRole('button', { name: '生成 Blueprint' }) as HTMLButtonElement;
    expect(blueprint.disabled).toBe(false);
    fireEvent.click(blueprint);
    await vi.waitFor(() => expect(generateBlueprint).toHaveBeenCalledTimes(1));
    expect(generateBlueprint).toHaveBeenCalledWith('chapter-1', { project_id: 'project-1', instruction: null });
  });
  it('生成 Blueprint 失败时显示错误且不产生未处理 rejection', async () => {
    vi.mocked(generateBlueprint).mockRejectedValue(new Error('模型服务不可用'));
    renderWizard();
    fireEvent.click(screen.getByRole('button', { name: '确认目标，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '生成 Blueprint' }));
    expect(await screen.findByText('模型服务不可用')).toBeTruthy();
  });

  it('Blueprint 尚无可编辑产物时禁用保存且不会发送错误契约', async () => {
    vi.mocked(generateBlueprint).mockResolvedValue({ job: { job_id: 'blueprint-1' }, stream_url: '/api/jobs/blueprint-1/stream' } as never);
    renderWizard();
    fireEvent.click(screen.getByRole('button', { name: '确认目标，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '生成 Blueprint' }));
    await vi.waitFor(() => expect((screen.getByRole('button', { name: '保存调整' }) as HTMLButtonElement).disabled).toBe(true));
    fireEvent.click(screen.getByRole('button', { name: '保存调整' }));
    expect(saveBlueprint).not.toHaveBeenCalled();
  });

  it('读取 Findings 失败时显示错误', async () => {
    vi.mocked(listUnfinishedJobs).mockResolvedValue([
      { job_id: 'job-1', project_id: 'project-1', chapter_id: 'chapter-1', status: 'running', current_node: null, progress_note: null },
    ]);
    vi.mocked(getFindings).mockRejectedValue(new Error('读取审校结果失败'));
    vi.mocked(getCandidates).mockResolvedValue({ items: [], message: null });
    renderWizard();
    await screen.findByRole('button', { name: '步骤 6' });
    fireEvent.click(screen.getByRole('button', { name: '步骤 6' }));
    fireEvent.click(screen.getByRole('button', { name: '读取 Findings 与候选' }));
    expect(await screen.findByText('读取审校结果失败')).toBeTruthy();
  });

  it('步骤 6 用三卡并排呈现候选，正文直接可读', async () => {
    vi.mocked(listUnfinishedJobs).mockResolvedValue([
      { job_id: 'job-1', project_id: 'project-1', chapter_id: 'chapter-1', status: 'running', current_node: null, progress_note: null },
    ]);
    vi.mocked(getFindings).mockResolvedValue({ items: [] });
    vi.mocked(getCandidates).mockResolvedValue({
      items: [
        { candidate_id: 'c-1', ordinal: 1, source_node: 'write_prose', content: '第一稿的正文', content_hash: 'a'.repeat(64), revision_round: 0, status: 'available', selected: false },
        { candidate_id: 'c-2', ordinal: 2, source_node: 'write_prose', content: '第二稿的正文', content_hash: 'b'.repeat(64), revision_round: 0, status: 'available', selected: false },
      ],
      message: null,
    });
    renderWizard();
    await screen.findByRole('button', { name: '步骤 6' });
    fireEvent.click(screen.getByRole('button', { name: '步骤 6' }));
    fireEvent.click(screen.getByRole('button', { name: '读取 Findings 与候选' }));

    expect(await screen.findByText(/第一稿的正文/)).toBeTruthy();
    expect(screen.getByText(/第二稿的正文/)).toBeTruthy();
    // 回归锁：不再是一串 radio。
    expect(screen.queryAllByRole('radio')).toHaveLength(0);
  });

  it('换稿后重取 Findings，界面上不留旧稿的审校结论', async () => {
    /*
     * 后端 select_candidate 会把 findings 清空（审校结论绑定在某一稿的
     * 内容哈希上）。界面上留着旧的，用户会以为那些问题是针对新稿说的。
     */
    vi.mocked(listUnfinishedJobs).mockResolvedValue([
      { job_id: 'job-1', project_id: 'project-1', chapter_id: 'chapter-1', status: 'running', current_node: null, progress_note: null },
    ]);
    vi.mocked(getFindings).mockResolvedValue({
      items: [{ severity: 'major', message: '旧稿的问题' }],
    });
    const candidates = {
      items: [
        { candidate_id: 'c-1', ordinal: 1, source_node: 'write_prose', content: '第一稿', content_hash: 'a'.repeat(64), revision_round: 0, status: 'available', selected: false },
      ],
      message: null,
    };
    vi.mocked(getCandidates).mockResolvedValue(candidates);
    vi.mocked(selectCandidate).mockResolvedValue({
      items: [{ ...candidates.items[0]!, selected: true, status: 'selected' }],
      message: '已切换候选，正在重新审校。',
    });
    renderWizard();
    await screen.findByRole('button', { name: '步骤 6' });
    fireEvent.click(screen.getByRole('button', { name: '步骤 6' }));
    fireEvent.click(screen.getByRole('button', { name: '读取 Findings 与候选' }));
    expect(await screen.findByText('旧稿的问题')).toBeTruthy();

    // 有审校结论，所以要先确认。
    fireEvent.click(screen.getByRole('button', { name: '选用这一稿' }));
    vi.mocked(getFindings).mockResolvedValue({ items: [] });
    fireEvent.click(screen.getByRole('button', { name: '确认换稿' }));

    expect(await screen.findByText(/审校结论已重置/)).toBeTruthy();
    expect(screen.queryByText('旧稿的问题')).toBeNull();
    expect(selectCandidate).toHaveBeenCalledWith('job-1', 'c-1');
  });

  it('已有任务但槽位被解绑时：重跑节点置灰，取消仍然可点', async () => {
    /*
     * 这一条守的是一条真实可达的路径，首次启动状态看不出来：
     * 绑好槽位 → 生成过一次 → 回设置里解绑 → 回向导点「重跑节点」。
     * jobId 还在，所以原先只判 `!jobId` 的按钮是亮的，点下去在服务端才失败。
     *
     * 反面那半同样要钉住：暂停 / 恢复 / 取消**不受**这道门禁。它们是控制
     * 操作而不是模型调用，而未就绪时用户恰恰更需要能把那个任务停掉——
     * 一并灰掉的话，界面上会出现一个停不下来的任务。
     */
    vi.mocked(listUnfinishedJobs).mockResolvedValue([
      { job_id: 'job-1', project_id: 'project-1', chapter_id: 'chapter-1', status: 'running', current_node: null, progress_note: null },
    ]);
    renderWizard({ ...ready, ready: false, unbound_required_slots: ['creative_longform'] }, true);
    await screen.findByRole('button', { name: '步骤 6' });

    const rerun = screen.getByRole('button', { name: '重跑节点' }) as HTMLButtonElement;
    expect(rerun.disabled).toBe(true);
    // 原因要挂上去，否则用户看到的是一个没有解释的灰按钮（规格 23.1）。
    expect(rerun.title).toMatch(/生成前需绑定必需槽位/);
    fireEvent.click(rerun);
    expect(rerunNode).not.toHaveBeenCalled();

    expect((screen.getByRole('button', { name: '取消' }) as HTMLButtonElement).disabled)
      .toBe(false);
    expect((screen.getByRole('button', { name: '暂停' }) as HTMLButtonElement).disabled)
      .toBe(false);
  });

  it('取消后服务端未确认前只显示已发送取消请求', async () => {
    vi.mocked(generateChapter).mockResolvedValue({ job: { job_id: 'job-1', project_id: 'project-1', chapter_id: 'chapter-1', status: 'running', current_node: null, progress_note: null }, stream_url: '/api/jobs/job-1/stream' });
    vi.mocked(streamJob).mockResolvedValue(new Response(': heartbeat\n\n'));
    renderWizard();
    fireEvent.click(screen.getByRole('button', { name: '确认目标，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '完成 Blueprint，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '完成计划查看，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认选项，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '开始生成' }));
    await screen.findByRole('button', { name: '取消' });
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(await screen.findByText('已发送取消请求，等待服务端确认。')).toBeTruthy();
    expect(cancelJob).toHaveBeenCalledWith('job-1');
    expect(screen.queryByText('已取消。')).toBeNull();
  });
});
