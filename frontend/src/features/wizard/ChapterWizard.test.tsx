import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ensureOperationReady, getOperationReadiness } from '@/services/modelsClient';
import { ChapterWizard } from '@/features/wizard/ChapterWizard';
import { fetchAssets } from '@/services/inspectorClient';
import { fetchChapterTargetWords } from '@/services/chapterTargetWordsClient';
import { fetchGenerationParams } from '@/services/novelClient';
import {
  cancelJob, generateBlueprint, generateChapter, getCandidates, getFindings, getJob, getWorkflowState,
  listUnfinishedJobs, pauseJob, rerunNode, resumeJob, resolveHumanReview, saveBlueprint, saveGenerationDefaults, selectCandidate, streamJob,
} from '@/services/wizardClient';
import type { JobView, WorkflowSnapshot } from '@/services/wizardClient';
import type { OperationController } from '@/hooks/useOperation';
import type { ReadinessReport } from '@/types/models';
import type { AssetView } from '@/types/inspector';

vi.mock('@/services/modelsClient', () => ({ ensureOperationReady: vi.fn(), getOperationReadiness: vi.fn() }));
vi.mock('@/services/wizardClient', () => ({
  cancelJob: vi.fn(), generateBlueprint: vi.fn(), generateChapter: vi.fn(), getCandidates: vi.fn(),
  getFindings: vi.fn(), getJob: vi.fn(), getWorkflowState: vi.fn(), listUnfinishedJobs: vi.fn(),
  pauseJob: vi.fn(), rerunNode: vi.fn(), resumeJob: vi.fn(), resolveHumanReview: vi.fn(),
  saveBlueprint: vi.fn(), saveGenerationDefaults: vi.fn(), selectCandidate: vi.fn(), streamJob: vi.fn(),
}));
vi.mock('@/features/phase9/CanonConfirmPanel', () => ({ CanonConfirmPanel: ({ onCommitted }: { onCommitted?: () => void }) =>
  <div>本章确认清单<button onClick={onCommitted}>模拟确认成功</button></div> }));
vi.mock('@/features/wizard/FallbackGate', () => ({ FallbackGate: () => <div>备用方案</div> }));
vi.mock('@/services/inspectorClient', () => ({ fetchAssets: vi.fn() }));
vi.mock('@/services/novelClient', () => ({ fetchGenerationParams: vi.fn() }));
vi.mock('@/services/chapterTargetWordsClient', () => ({ fetchChapterTargetWords: vi.fn() }));

const params = { candidate_count: 3, revision_max_rounds: 2, chapter_token_budget: null, chapter_target_words: 3000, chapter_word_tolerance: 0.2 };
const blueprint = { chapter_goal: '主角进城', key_beats: ['盘查', '脱身'], scene_list: [{ summary: '城门口' }], reader_pull: { hook_type: 'suspense' } };
const operation = { busy: false, run: vi.fn(), reportError: vi.fn(), reportNotice: vi.fn(), beginBusy: vi.fn(), endBusy: vi.fn() } as unknown as OperationController;
const ready: ReadinessReport = { ready: true, unbound_required_slots: [], unbound_optional_slots: [], blocked_features: [], degraded_features: [], provider_issues: [] };
let currentJob: JobView & { updated_at?: string; finished_at?: string | null };
let currentState: WorkflowSnapshot;

function snapshot(overrides: Partial<WorkflowSnapshot> = {}): WorkflowSnapshot {
  return {
    job_id: 'job-1', operation: 'blueprint_generate', instruction: '主角进城', blueprint, blueprint_hash: 'a'.repeat(64),
    blueprint_source_job_id: null, pacing_plan: { tension_curve: [0.2, 0.8], hook: '城门突然关闭' },
    foreshadow_plan: { plant: ['城门钥匙'], payoff: [] }, generation_params: params,
    completed_nodes: ['quality_gate_blueprint'], prose_draft: null, draft_hash: null, selected_candidate_id: null,
    revision_round: 0, human_review_decision: null, awaiting_explicit_commit: false, ...overrides,
  };
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getOperationReadiness).mockResolvedValue({ ready: true, requires_cloud_consent: false, issues: [], consumers: [] });
  currentJob = { job_id: 'job-1', project_id: 'project-1', chapter_id: 'chapter-1', job_type: 'chapter_generate', status: 'completed', current_node: 'quality_gate_blueprint', progress_note: null };
  currentState = snapshot();
  vi.mocked(fetchGenerationParams).mockResolvedValue(params);
  // 默认本章没单独设目标：跟随作品默认，与 params 一致。
  vi.mocked(fetchChapterTargetWords).mockResolvedValue({
    chapter_id: 'chapter-1', target_words: null, default_target_words: 3000,
    effective_target_words: 3000, source: 'project', message: '',
  });
  vi.mocked(fetchAssets).mockResolvedValue([]);
  vi.mocked(listUnfinishedJobs).mockResolvedValue([]);
  vi.mocked(getJob).mockImplementation(async () => currentJob);
  vi.mocked(getWorkflowState).mockImplementation(async () => currentState);
  vi.mocked(getFindings).mockResolvedValue({ items: [] });
  vi.mocked(getCandidates).mockResolvedValue({ items: [], message: null });
  vi.mocked(streamJob).mockImplementation(async () => new Response(': heartbeat\n\n'));
  vi.mocked(generateBlueprint).mockImplementation(async () => ({ job: currentJob, stream_url: '/stream' }));
  vi.mocked(generateChapter).mockImplementation(async () => {
    currentJob = { ...currentJob, job_id: 'generation-2', status: 'running', current_node: 'write_prose' };
    currentState = snapshot({ job_id: 'generation-2', operation: 'chapter_generate', blueprint_source_job_id: 'job-1' });
    return { job: currentJob, stream_url: '/stream' };
  });
  vi.mocked(cancelJob).mockResolvedValue({});
  vi.mocked(rerunNode).mockResolvedValue({});
  vi.mocked(saveGenerationDefaults).mockResolvedValue(params);
});

function renderWizard(readiness = ready, consented = true, extra: {
  initialJobId?: string; onBeforeGenerate?: () => Promise<boolean>;
  onCommitted?: () => void; onEditDraft?: () => void;
  onReviewChanged?: () => void;
} = {}) {
  const onOpenSettings = vi.fn();
  return { ...render(<ChapterWizard chapterId="chapter-1" projectId="project-1" operation={operation}
    readiness={readiness} consented={consented} onOpenSettings={onOpenSettings} {...extra} />), onOpenSettings };
}

function enterBlueprint() {
  fireEvent.change(screen.getByRole('textbox', { name: '章节目标' }), { target: { value: '主角进城' } });
  fireEvent.click(screen.getByRole('button', { name: '确认目标，下一步' }));
}

async function reachParams() {
  enterBlueprint();
  fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
  await waitFor(() => expect((screen.getByRole('button', { name: '确认蓝图，查看计划' }) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole('button', { name: '确认蓝图，查看计划' }));
  expect(screen.getByText('城门突然关闭')).toBeTruthy();
  expect(screen.getByText('城门钥匙')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '确认计划，设置参数' }));
  await screen.findByRole('spinbutton', { name: '单章目标字数' });
}

function restoreReview() {
  currentJob = { ...currentJob, status: 'awaiting_user', current_node: 'human_review_gate' };
  currentState = snapshot({ operation: 'chapter_generate', prose_draft: '这是真正经过修订的当前正文。', draft_hash: 'c'.repeat(64), selected_candidate_id: 'candidate-1', revision_round: 2 });
  vi.mocked(listUnfinishedJobs).mockResolvedValue([currentJob]);
}

/** 通过真实 SSE 回读路径推进状态，不等待轮询，也不伪造正文流。 */
function installJobEvents() {
  let emit: (() => void) | null = null;
  vi.mocked(streamJob).mockImplementation(async (_jobId, signal) => new Response(new ReadableStream<Uint8Array>({
    start(controller) {
      emit = () => controller.enqueue(new TextEncoder().encode('event: status_changed\ndata: {}\n\n'));
      signal?.addEventListener('abort', () => controller.close(), { once: true });
    },
  })));
  return async () => {
    await act(async () => { await Promise.resolve(); });
    if (!emit) throw new Error('任务事件流尚未连接');
    await act(async () => { emit!(); });
  };
}

describe('步骤必须绑定真实产物', () => {
  it('已确认任务重入直接查看确认结果，并可返回正文', async () => {
    currentState = snapshot({ operation: 'chapter_generate', prose_draft: '已确认正文', draft_hash: 'c'.repeat(64),
      prose_committed: true, awaiting_explicit_commit: false });
    const onEditDraft = vi.fn();
    renderWizard(ready, true, { initialJobId: 'job-1', onEditDraft });
    await screen.findByRole('heading', { name: '本轮正文已确认' });
    expect(screen.queryByRole('button', { name: '接受当前稿，进入本章确认' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '返回正文' }));
    expect(onEditDraft).toHaveBeenCalledOnce();
  });

  it('本章确认成功后立即更新步骤并通知外壳刷新', async () => {
    currentState = snapshot({ operation: 'chapter_generate', prose_draft: '待确认正文', draft_hash: 'c'.repeat(64),
      awaiting_explicit_commit: true });
    const onCommitted = vi.fn();
    renderWizard(ready, true, { initialJobId: 'job-1', onCommitted });
    fireEvent.click(await screen.findByRole('button', { name: '模拟确认成功' }));
    await screen.findByRole('heading', { name: '本轮正文已确认' });
    expect(onCommitted).toHaveBeenCalledOnce();
  });

  it('草稿保存失败不启动蓝图，恢复保存后才允许生成', async () => {
    const prepare = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    renderWizard(ready, true, { onBeforeGenerate: prepare });
    enterBlueprint();
    fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
    await screen.findByText('当前草稿未保存成功，请返回正文处理保存失败后再生成。');
    expect(generateBlueprint).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
    await waitFor(() => expect(generateBlueprint).toHaveBeenCalledTimes(1));
  });

  it('确认蓝图后若草稿保存失败，仍不能启动正文生成', async () => {
    const prepare = vi.fn().mockResolvedValueOnce(true).mockResolvedValueOnce(false);
    renderWizard(ready, true, { onBeforeGenerate: prepare });
    await reachParams();
    fireEvent.click(screen.getByRole('button', { name: '确认参数，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '开始生成' }));
    await screen.findByText('当前草稿未保存成功，请返回正文处理保存失败后再生成。');
    expect(generateChapter).not.toHaveBeenCalled();
  });

  it('空目标不能进入下一步，没有产物时不能空点完成七步', () => {
    renderWizard();
    expect((screen.getByRole('button', { name: '确认目标，下一步' }) as HTMLButtonElement).disabled).toBe(true);
    enterBlueprint();
    expect((screen.getByRole('button', { name: '确认蓝图，查看计划' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: '步骤 3' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: '步骤 7' }) as HTMLButtonElement).disabled).toBe(true);
    expect(generateChapter).not.toHaveBeenCalled();
  });

  it('蓝图仍在生成时不会把创建任务当作蓝图已完成', async () => {
    currentJob = { ...currentJob, status: 'running', current_node: 'plan_chapter' };
    currentState = snapshot({ blueprint: null, blueprint_hash: null, pacing_plan: null, foreshadow_plan: null });
    renderWizard(); enterBlueprint();
    fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
    await screen.findByText('规划组正在生成，产物完成后会显示在这里。');
    expect((screen.getByRole('button', { name: '确认蓝图，查看计划' }) as HTMLButtonElement).disabled).toBe(true);
    expect(saveBlueprint).not.toHaveBeenCalled();
  });

  it('正式生成携带确认蓝图的任务和版本、本轮参数，不静默修改作品默认', async () => {
    renderWizard(); await reachParams();
    fireEvent.change(screen.getByRole('spinbutton', { name: '单章目标字数' }), { target: { value: '4200' } });
    fireEvent.change(screen.getByRole('combobox', { name: '候选稿数' }), { target: { value: '2' } });
    fireEvent.click(screen.getByRole('button', { name: '确认参数，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '开始生成' }));
    await waitFor(() => expect(generateChapter).toHaveBeenCalledWith('chapter-1', {
      project_id: 'project-1', instruction: '主角进城', blueprint_job_id: 'job-1', blueprint_hash: 'a'.repeat(64), specialist_checks: [],
      generation_params: { ...params, chapter_target_words: 4200, candidate_count: 2 },
    }));
    expect(saveGenerationDefaults).not.toHaveBeenCalled();
  });

  it('作品默认值由独立按钮明确保存', async () => {
    renderWizard(); await reachParams();
    fireEvent.change(screen.getByRole('spinbutton', { name: '最多修订轮数' }), { target: { value: '4' } });
    fireEvent.click(screen.getByRole('button', { name: '设为作品默认' }));
    await waitFor(() => expect(saveGenerationDefaults).toHaveBeenCalledWith('project-1', { ...params, revision_max_rounds: 4 }));
    expect(generateChapter).not.toHaveBeenCalled();
  });

  it.each([4, 5])('保留作品已有的 %i 稿设置并完整传给生成请求', async count => {
    vi.mocked(fetchGenerationParams).mockResolvedValue({ ...params, candidate_count: count });
    renderWizard(); await reachParams();
    expect((screen.getByRole('combobox', { name: '候选稿数' }) as HTMLSelectElement).value).toBe(String(count));
    fireEvent.click(screen.getByRole('button', { name: '确认参数，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '开始生成' }));
    await waitFor(() => expect(generateChapter).toHaveBeenCalledWith('chapter-1', expect.objectContaining({
      generation_params: { ...params, candidate_count: count },
    })));
    expect(saveGenerationDefaults).not.toHaveBeenCalled();
  });

  it('目标字数从本章的设定起步，不被作品默认盖回去', async () => {
    // 向导提交的是一整套参数、优先级最高：初值若取作品默认 3000，用户在纸上
    // 给这一章定的 1800 就会被悄悄覆盖（迁移 027）。
    vi.mocked(fetchChapterTargetWords).mockResolvedValue({
      chapter_id: 'chapter-1', target_words: 1800, default_target_words: 3000,
      effective_target_words: 1800, source: 'chapter', message: '',
    });
    renderWizard(); await reachParams();
    expect((screen.getByRole('spinbutton', { name: '单章目标字数' }) as HTMLInputElement).value).toBe('1800');
    fireEvent.click(screen.getByRole('button', { name: '确认参数，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '开始生成' }));
    await waitFor(() => expect(generateChapter).toHaveBeenCalledWith('chapter-1', expect.objectContaining({
      generation_params: { ...params, chapter_target_words: 1800 },
    })));
  });

  it('无效参数不能确认，并说明如何修正', async () => {
    renderWizard(); await reachParams();
    fireEvent.change(screen.getByRole('spinbutton', { name: '本章 token 预算' }), { target: { value: '100' } });
    expect((screen.getByRole('button', { name: '确认参数，下一步' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/token 预算至少为 1000/)).toBeTruthy();
  });

  it('编辑蓝图保存失败时保留输入与编辑态', async () => {
    vi.mocked(saveBlueprint).mockRejectedValue(new Error('蓝图保存失败'));
    renderWizard(); enterBlueprint(); fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
    fireEvent.click(await screen.findByRole('button', { name: '编辑目标与节拍' }));
    fireEvent.change(screen.getByRole('textbox', { name: '蓝图章节目标' }), { target: { value: '作者改过的目标' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await screen.findByText('蓝图保存失败');
    expect((screen.getByRole('textbox', { name: '蓝图章节目标' }) as HTMLTextAreaElement).value).toBe('作者改过的目标');
    expect((screen.getByRole('button', { name: '确认蓝图，查看计划' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('保存完整蓝图后让旧配套计划失效', async () => {
    vi.mocked(saveBlueprint).mockImplementation(async (_id, payload) => {
      currentState = snapshot({ blueprint: (payload as { blueprint: typeof blueprint }).blueprint, blueprint_hash: 'b'.repeat(64), pacing_plan: null, foreshadow_plan: null });
      return {};
    });
    renderWizard(); enterBlueprint(); fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
    fireEvent.click(await screen.findByRole('button', { name: '编辑目标与节拍' }));
    fireEvent.change(screen.getByRole('textbox', { name: '一行一条' }), { target: { value: '盘查\n脱身\n入城' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(saveBlueprint).toHaveBeenCalledWith('chapter-1', {
      project_id: 'project-1', job_id: 'job-1', blueprint: { ...blueprint, key_beats: ['盘查', '脱身', '入城'] },
    }));
    await waitFor(() => expect((screen.getByRole('button', { name: '确认蓝图，查看计划' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: '确认蓝图，查看计划' }));
    expect((screen.getByRole('button', { name: '确认计划，设置参数' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByRole('button', { name: '更新节奏与伏笔计划' })).toBeTruthy();
  });
});

describe('模型门禁与失败恢复', () => {
  it('只把作者开启的额外复核传给本轮生成', async () => {
    renderWizard(); await reachParams();
    expect((screen.getByRole('checkbox', { name: '连续性复核' }) as HTMLInputElement).checked).toBe(false);
    fireEvent.click(screen.getByRole('checkbox', { name: '创作红线复核' }));
    fireEvent.click(screen.getByRole('button', { name: '确认参数，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '开始生成' }));
    await waitFor(() => expect(generateChapter).toHaveBeenCalledWith('chapter-1', expect.objectContaining({
      specialist_checks: ['redline'],
    })));
  });

  it('全局槽位未齐时仍可提交蓝图，由后端检查实际规划模型', async () => {
    renderWizard({ ...ready, ready: false, unbound_required_slots: ['planning_reasoning'] });
    enterBlueprint();
    expect((screen.getByRole('button', { name: '生成蓝图' }) as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
    await waitFor(() => expect(generateBlueprint).toHaveBeenCalled());
  });

  it('未同意时设置直达云端传输告知', () => {
    const { onOpenSettings } = renderWizard(ready, false);
    fireEvent.click(screen.getByRole('button', { name: '去设置' }));
    expect(onOpenSettings).toHaveBeenCalledWith('consent');
  });

  it('创建蓝图失败保留目标，显示原错误', async () => {
    vi.mocked(generateBlueprint).mockRejectedValue(new Error('模型服务不可用'));
    renderWizard(); enterBlueprint(); fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
    await screen.findByText('模型服务不可用');
    fireEvent.click(screen.getByRole('button', { name: '步骤 1' }));
    expect((screen.getByRole('textbox', { name: '章节目标' }) as HTMLTextAreaElement).value).toBe('主角进城');
  });

  it('重试使用服务端真实失败节点，不发送 current 字面量', async () => {
    currentJob = { ...currentJob, status: 'failed', current_node: 'write_prose' };
    currentState = snapshot({ operation: 'chapter_generate' });
    vi.mocked(listUnfinishedJobs).mockResolvedValue([currentJob]);
    renderWizard();
    fireEvent.click(await screen.findByRole('button', { name: '重跑失败节点' }));
    await waitFor(() => expect(rerunNode).toHaveBeenCalledWith('job-1', 'write_prose'));
  });

  it('停止响应仍在运行时，界面不提前宣称已停止', async () => {
    currentJob = { ...currentJob, status: 'running', current_node: 'write_prose' };
    currentState = snapshot({ operation: 'chapter_generate' });
    vi.mocked(listUnfinishedJobs).mockResolvedValue([currentJob]);
    renderWizard(); fireEvent.click(await screen.findByRole('button', { name: '停止' }));
    await screen.findByText('已发送停止请求，请以服务端状态为准。');
    expect(cancelJob).toHaveBeenCalledWith('job-1');
    expect(screen.queryByText('已停止')).toBeNull();
  });
});

describe('执行提示随真实状态更新', () => {
  it('蓝图完成后替换生成中提示，不把遗留节点显示为当前步骤', async () => {
    const emit = installJobEvents();
    currentJob = { ...currentJob, status: 'running', current_node: 'plan_chapter' };
    currentState = snapshot({ blueprint: null, blueprint_hash: null, pacing_plan: null, foreshadow_plan: null });
    renderWizard(); enterBlueprint();
    fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
    await screen.findByText('正在生成蓝图与配套计划，完成后可直接核对。');
    currentJob = { ...currentJob, status: 'completed', current_node: 'confirm_intent' };
    currentState = snapshot();
    await emit();
    await screen.findByText('蓝图与配套计划已生成，请核对后继续。');
    expect(screen.queryByText('正在生成蓝图与配套计划，完成后可直接核对。')).toBeNull();
    expect(screen.queryByText(/^当前环节/)).toBeNull();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: '确认蓝图，查看计划' }).disabled).toBe(false);
  });

  it('蓝图失败保留服务端原因，停止显示生成中', async () => {
    const emit = installJobEvents();
    currentJob = { ...currentJob, status: 'running', current_node: 'plan_chapter' };
    currentState = snapshot({ blueprint: null, blueprint_hash: null, pacing_plan: null, foreshadow_plan: null });
    renderWizard(); enterBlueprint();
    fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
    await screen.findByText('正在生成蓝图与配套计划，完成后可直接核对。');
    currentJob = { ...currentJob, status: 'failed', error_detail: '规划模型连接超时' };
    await emit();
    expect(await screen.findByText('规划模型连接超时')).toBeTruthy();
    expect(screen.queryByText('正在生成蓝图与配套计划，完成后可直接核对。')).toBeNull();
    expect(screen.queryByText(/^当前环节/)).toBeNull();
  });

  it.each(['completed', 'failed', 'cancelled'])('停止回读得到 %s 后不再保留停止请求和旧进度', async status => {
    currentJob = { ...currentJob, status: 'running', current_node: 'write_prose', progress_note: '任务已开始执行' };
    currentState = snapshot({ operation: 'chapter_generate' });
    vi.mocked(listUnfinishedJobs).mockResolvedValue([currentJob]);
    vi.mocked(cancelJob).mockImplementation(async () => {
      currentJob = { ...currentJob, status };
      return {};
    });
    renderWizard();
    fireEvent.click(await screen.findByRole('button', { name: '停止' }));
    await waitFor(() => expect(screen.getByRole<HTMLButtonElement>('button', { name: '暂停' }).disabled).toBe(true));
    expect(screen.queryByText('已发送停止请求，请以服务端状态为准。')).toBeNull();
    expect(screen.queryByText('任务已开始执行')).toBeNull();
    expect(screen.queryByText(/^当前环节/)).toBeNull();
    expect(screen.queryByText('正文写手')).toBeNull();
  });

  it('暂停与恢复以确认后的任务状态表达，不继续显示请求中', async () => {
    currentJob = { ...currentJob, status: 'running', current_node: 'write_prose' };
    currentState = snapshot({ operation: 'chapter_generate' });
    vi.mocked(listUnfinishedJobs).mockResolvedValue([currentJob]);
    vi.mocked(pauseJob).mockImplementation(async () => { currentJob = { ...currentJob, status: 'paused' }; return {}; });
    vi.mocked(resumeJob).mockImplementation(async () => { currentJob = { ...currentJob, status: 'running' }; return {}; });
    renderWizard();
    fireEvent.click(await screen.findByRole('button', { name: '暂停' }));
    await screen.findByText('任务已暂停，可从检查点继续。');
    expect(screen.queryByText('已请求暂停，请以任务状态为准。')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '恢复' }));
    await screen.findByText('任务已恢复，正在继续执行。');
    expect(screen.queryByText('已请求恢复任务。')).toBeNull();
  });

  it.each([true, false])('任务回读不覆盖蓝图保存结果（成功=%s）', async saved => {
    const emit = installJobEvents();
    if (saved) {
      vi.mocked(saveBlueprint).mockImplementation(async (_id, payload) => {
        currentState = snapshot({ blueprint: (payload as { blueprint: typeof blueprint }).blueprint,
          blueprint_hash: 'b'.repeat(64), pacing_plan: null, foreshadow_plan: null });
        return {};
      });
    } else vi.mocked(saveBlueprint).mockRejectedValue(new Error('保存蓝图的连接已断开'));
    renderWizard(); enterBlueprint();
    fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
    fireEvent.click(await screen.findByRole('button', { name: '编辑目标与节拍' }));
    fireEvent.change(screen.getByRole('textbox', { name: '蓝图章节目标' }), { target: { value: '保留作者的新目标' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    const message = saved ? '蓝图已保存。请重新确认，并按新蓝图更新节奏与伏笔计划。' : '保存蓝图的连接已断开';
    await screen.findByText(message);
    await emit();
    expect(screen.getByText(message)).toBeTruthy();
    if (!saved) expect(screen.getByRole<HTMLTextAreaElement>('textbox', { name: '蓝图章节目标' }).value).toBe('保留作者的新目标');
  });

  it('已完成节点不冒充当前执行角色', async () => {
    currentJob = { ...currentJob, status: 'running', current_node: 'write_prose' };
    currentState = snapshot({ operation: 'chapter_generate', completed_nodes: ['write_prose'] });
    vi.mocked(listUnfinishedJobs).mockResolvedValue([currentJob]);
    renderWizard();
    await screen.findByRole('button', { name: '停止' });
    expect(screen.queryByText('正文写手')).toBeNull();
    expect(screen.getAllByText('等待任务上报').length).toBe(2);
  });

  it('历时使用真实时间，任务结束后固定在服务端结束时间', async () => {
    const emit = installJobEvents();
    const start = Date.parse('2026-09-11T10:00:00Z');
    const clock = vi.spyOn(Date, 'now').mockReturnValue(start + 65000);
    try {
      currentJob = { ...currentJob, status: 'running', current_node: 'write_prose',
        created_at: '2026-09-11T10:00:00Z', updated_at: '2026-09-11T10:00:10Z' };
      currentState = snapshot({ operation: 'chapter_generate' });
      vi.mocked(listUnfinishedJobs).mockResolvedValue([currentJob]);
      renderWizard();
      await screen.findByText('1 分 5 秒');
      currentJob = { ...currentJob, status: 'completed', finished_at: '2026-09-11T10:01:15Z' };
      clock.mockReturnValue(start + 500000);
      await emit();
      await screen.findByText('1 分 15 秒');
      clock.mockReturnValue(start + 900000);
      await emit();
      expect(screen.getByText('1 分 15 秒')).toBeTruthy();
    } finally { clock.mockRestore(); }
  });

  it('执行页只在服务端返回正文后显示真实内容和字数', async () => {
    const emit = installJobEvents();
    currentJob = { ...currentJob, status: 'running', current_node: 'write_prose' };
    currentState = snapshot({ operation: 'chapter_generate' });
    vi.mocked(listUnfinishedJobs).mockResolvedValue([currentJob]);
    renderWizard();
    await screen.findByText('服务端尚未返回正文，产出后会显示在这里。');
    expect(screen.queryByLabelText('已形成的正文')).toBeNull();
    currentJob = { ...currentJob, current_node: 'review_editorial' };
    currentState = snapshot({ operation: 'chapter_generate', prose_draft: '城门缓缓开启，少年握紧旧钥匙。',
      draft_hash: 'd'.repeat(64), completed_nodes: ['write_prose'], revision_round: 1 });
    await emit();
    const prose = await screen.findByLabelText('已形成的正文');
    expect(prose.textContent).toBe('城门缓缓开启，少年握紧旧钥匙。');
    const progress = document.querySelector('.job-line') as HTMLElement;
    expect(progress.textContent).toContain('当前环节 综合审稿');
    expect(progress.textContent).toContain('执行角色 综合审稿');
    expect(screen.getByText(/字 · 第 1 轮修订/)).toBeTruthy();
    expect(screen.queryByText('服务端尚未返回正文，产出后会显示在这里。')).toBeNull();
  });

  it('计划摘要使用现有契约的中文名称，并明确空文本', async () => {
    currentState = snapshot({ pacing_plan: { tension_curve: [], hook_assessment: {
      hook_text: '', hook_type: 'crisis', strength: 'moderate', reason: null, same_type_streak: 2,
    } } });
    renderWizard(); enterBlueprint();
    fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
    await waitFor(() => expect(screen.getByRole<HTMLButtonElement>('button', { name: '确认蓝图，查看计划' }).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: '确认蓝图，查看计划' }));
    const assessment = screen.getByText(/结尾句：未提供/);
    expect(assessment.textContent).toContain('钩子类型：危机');
    expect(assessment.textContent).toContain('强度：适中');
    expect(assessment.textContent).toContain('理由：无');
    expect(assessment.textContent).not.toContain('hook_text');
    expect(assessment.textContent).not.toContain('moderate');
  });
});

describe('版本绑定的人审闭环', () => {
  it('恢复任务直接展示当前修订正文，description 意见可读且不能跳过人审', async () => {
    restoreReview();
    vi.mocked(getFindings).mockResolvedValue({ items: [{ severity: 'major', description: '主角动机需要补充', message: '旧兼容字段' }] });
    renderWizard();
    expect(await screen.findByText('这是真正经过修订的当前正文。')).toBeTruthy();
    expect(screen.getByText('主角动机需要补充')).toBeTruthy();
    expect(screen.queryByText('旧兼容字段')).toBeNull();
    expect((screen.getByRole('button', { name: '步骤 7' }) as HTMLButtonElement).disabled).toBe(true);
    expect(resolveHumanReview).not.toHaveBeenCalled();
  });

  it('接受当前稿提交候选与正文版本，成功后进入独立本章确认', async () => {
    restoreReview();
    vi.mocked(resolveHumanReview).mockImplementation(async () => {
      currentState = { ...currentState, human_review_decision: 'approved', awaiting_explicit_commit: true };
      currentJob = { ...currentJob, status: 'completed' };
      return { job: currentJob, message: '已接收' };
    });
    renderWizard();
    fireEvent.click(await screen.findByRole('button', { name: '接受当前稿，进入本章确认' }));
    await screen.findByText('本章确认清单');
    expect(resolveHumanReview).toHaveBeenCalledWith('job-1', 'approved', { draft_hash: 'c'.repeat(64), candidate_id: 'candidate-1' });
  });

  it('再改必须有文字意见，失败后保留意见', async () => {
    restoreReview(); vi.mocked(resolveHumanReview).mockRejectedValue(new Error('当前稿已变化'));
    renderWizard();
    const revise = await screen.findByRole('button', { name: '按意见再改' });
    expect((revise as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByRole('textbox', { name: '需要再改的地方' }), { target: { value: '保留冲突，补足动机。' } });
    fireEvent.click(revise); await screen.findByText('当前稿已变化');
    expect(resolveHumanReview).toHaveBeenCalledWith('job-1', 'revise', { draft_hash: 'c'.repeat(64), candidate_id: 'candidate-1', feedback: '保留冲突，补足动机。' });
    expect((screen.getByRole('textbox', { name: '需要再改的地方' }) as HTMLTextAreaElement).value).toBe('保留冲突，补足动机。');
  });

  it('放弃本轮需要确认，保留明确的版本对象', async () => {
    restoreReview(); vi.spyOn(window, 'confirm').mockReturnValue(true);
    vi.mocked(resolveHumanReview).mockResolvedValue({ job: currentJob, message: '已放弃' });
    renderWizard(); fireEvent.click(await screen.findByRole('button', { name: '放弃本轮' }));
    await waitFor(() => expect(resolveHumanReview).toHaveBeenCalledWith('job-1', 'abort', { draft_hash: 'c'.repeat(64), candidate_id: 'candidate-1' }));
  });

  it('读取意见失败不丢当前正文，并提供重读', async () => {
    restoreReview(); vi.mocked(getFindings).mockRejectedValue(new Error('审校读取失败'));
    renderWizard(); await screen.findByText('这是真正经过修订的当前正文。');
    expect(screen.getByText(/审校读取失败/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '重新读取任务' })).toBeTruthy();
  });

  it('换稿后更新当前正文、清除旧稿意见，并锁住重审中的人审', async () => {
    restoreReview();
    const candidate = { candidate_id: 'candidate-2', ordinal: 2, source_node: 'write_prose', content: '第二候选正文', content_hash: 'd'.repeat(64), revision_round: 0, status: 'available', selected: false };
    vi.mocked(getCandidates).mockResolvedValue({ items: [candidate], message: null });
    vi.mocked(getFindings).mockResolvedValue({ items: [{ severity: 'major', description: '旧稿问题' }] });
    vi.mocked(selectCandidate).mockImplementation(async () => {
      currentJob = { ...currentJob, status: 'running', current_node: 'review_editorial' };
      currentState = { ...currentState, prose_draft: candidate.content, draft_hash: candidate.content_hash, selected_candidate_id: candidate.candidate_id };
      vi.mocked(getFindings).mockResolvedValue({ items: [] });
      return { items: [{ ...candidate, selected: true }], message: '正在重审' };
    });
    const onReviewChanged = vi.fn();
    renderWizard(ready, true, { onReviewChanged }); await screen.findByText('旧稿问题');
    const before = onReviewChanged.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: '选用这一稿' }));
    fireEvent.click(screen.getByRole('button', { name: '确认换稿' }));
    await screen.findByText(/已切换候选并启动重新审校/);
    expect(selectCandidate).toHaveBeenCalledWith('job-1', 'candidate-2');
    expect(onReviewChanged.mock.calls.length).toBeGreaterThan(before);
    expect(screen.queryByText('旧稿问题')).toBeNull();
    expect(screen.queryByRole('button', { name: '接受当前稿，进入本章确认' })).toBeNull();
  });
});

describe('已有大纲填入目标', () => {
  it('只取计划层，填入时追加作者已经写下的文字', async () => {
    const plan = { asset_id: 'asset-1', project_id: 'project-1', asset_type: 'outline', name: '第五章计划', summary: null,
      payload: { content: '主角进城，遇到守卫盘查。' }, status: 'plan', lifecycle: 'active', tags: [], allowed_transitions: [], affects_generation: true } as unknown as AssetView;
    vi.mocked(fetchAssets).mockResolvedValue([plan]);
    renderWizard(); fireEvent.change(screen.getByRole('textbox'), { target: { value: '作者自己的目标。' } });
    fireEvent.click(screen.getByRole('button', { name: '引用已有 Plan' }));
    fireEvent.click(await screen.findByRole('button', { name: '填入目标' }));
    expect(fetchAssets).toHaveBeenCalledWith('project-1', 'outline', { status: 'plan' });
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toContain('作者自己的目标。');
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toContain('主角进城，遇到守卫盘查。');
  });
});


it('全本机实际用途可用时不要求云端授权，即使历史槽位不完整', async () => {
  const operationState = { ready: true, requires_cloud_consent: false, issues: [], consumers: [] };
  renderWizard({ ...ready, ready: false, unbound_required_slots: ['continuity_check'], operations: { blueprint_generate: operationState, chapter_generate: operationState } }, false);
  enterBlueprint();
  await waitFor(() => expect((screen.getByRole('button', { name: '生成蓝图' }) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
  await waitFor(() => expect(generateBlueprint).toHaveBeenCalledTimes(1));
  expect(ensureOperationReady).toHaveBeenCalledWith('blueprint_generate', false);
  expect(screen.queryByText(/未同意云端/)).toBeNull();
});

it('专项动作检查失败时不创建生成任务', async () => {
  const operationState = { ready: true, requires_cloud_consent: false, issues: [], consumers: [] };
  vi.mocked(ensureOperationReady).mockRejectedValue(new Error('当前专项模型不可用'));
  renderWizard({ ...ready, operations: { blueprint_generate: operationState } }, false);
  enterBlueprint();
  await waitFor(() => expect((screen.getByRole('button', { name: '生成蓝图' }) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole('button', { name: '生成蓝图' }));
  expect(await screen.findByText('当前专项模型不可用')).toBeTruthy();
  expect(generateBlueprint).not.toHaveBeenCalled();
});
