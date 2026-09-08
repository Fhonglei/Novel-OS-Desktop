import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ChapterWizard } from '@/features/wizard/ChapterWizard';
import { fetchAssets } from '@/services/inspectorClient';
import type { AssetView } from '@/types/inspector';
import {
  cancelJob, generateBlueprint, generateChapter, getBlueprint, getCandidates, getFindings,
  listUnfinishedJobs, rerunNode, saveBlueprint, selectCandidate, streamJob,
} from '@/services/wizardClient';
import type { OperationController } from '@/hooks/useOperation';
import type { ReadinessReport } from '@/types/models';

vi.mock('@/services/wizardClient', () => ({
  getBlueprint: vi.fn(async () => ({ blueprint: null, message: '任务还没有检查点。' })),
  cancelJob: vi.fn(async () => ({})), generateBlueprint: vi.fn(), generateChapter: vi.fn(),
  getCandidates: vi.fn(async () => ({ items: [], message: null })), getFindings: vi.fn(async () => ({ items: [] })),
  getJob: vi.fn(async () => ({ job_id: 'job-1', status: 'running' })), listUnfinishedJobs: vi.fn(async () => []), pauseJob: vi.fn(), rerunNode: vi.fn(),
  resumeJob: vi.fn(), saveBlueprint: vi.fn(), selectCandidate: vi.fn(), streamJob: vi.fn(),
}));
vi.mock('@/features/phase9/CanonConfirmPanel', () => ({ CanonConfirmPanel: () => <div>Canon 面板</div> }));
// 第 1 步的 PlanPicker 会拉 plan 层大纲资产。不 mock 的话它走真 fetch，
// 失败态还会在面板里渲染一条 role="alert"，把别的用例的断言搅乱。
vi.mock('@/services/inspectorClient', () => ({ fetchAssets: vi.fn(async () => []) }));
// 第 4 步进入时自动拉项目参数。不 mock 会走真 fetch，失败后弹一条 role="alert"。
vi.mock('@/services/novelClient', () => ({
  fetchGenerationParams: vi.fn(async () => ({
    candidate_count: 3, revision_max_rounds: 2, chapter_token_budget: null,
    chapter_target_words: 3000, chapter_word_tolerance: 0.2,
  })),
}));

const operation = { busy: false, run: vi.fn(), reportError: vi.fn(), reportNotice: vi.fn(), operation: { status: 'idle', label: null, error: null, notice: null, cancellable: false }, entries: [], cancel: vi.fn(), beginBusy: vi.fn(), endBusy: vi.fn(), clearConsole: vi.fn() } as unknown as OperationController;
const ready: ReadinessReport = { ready: true, unbound_required_slots: [], unbound_optional_slots: [], blocked_features: [], degraded_features: [], provider_issues: [] };

function renderWizard(readiness = ready, consented = true, onOpenSettings = vi.fn()) {
  const result = render(<ChapterWizard chapterId="chapter-1" projectId="project-1" operation={operation} readiness={readiness} consented={consented} onOpenSettings={onOpenSettings} />);
  return { ...result, onOpenSettings };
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
    fireEvent.click(screen.getByRole('button', { name: '完成核对，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认参数，下一步' }));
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

  /*
    拦截提示必须给得出去处（缺陷 B1）。

    原先这里只有一行 `<p class="warning">` 干说原因：向导七步里每一个生成钮
    都是灰的，用户读到「请先在设置中同意云端传输告知」却没有任何可点的东西——
    向导是覆盖层，设置也是覆盖层，他得先关掉向导、再想起设置在顶栏那枚齿轮里。

    比「没有按钮」更关键的是**落点**：设置面板的同意区段在整屏最底部
    （模型管理页之下，实测 y=2551），只把设置打开等于把用户丢在模型管理页，
    他仍然找不到那个同意按钮。所以这里断言的是「带着 consent 这个目标打开」，
    而不只是「onOpenSettings 被调过」。
  */
  it('未同意云端传输时，拦截提示旁边的「去设置」直接指向同意区段', () => {
    const { onOpenSettings } = renderWizard(ready, false);

    expect(screen.getByText('请先在设置中同意云端传输告知。')).toBeTruthy();
    const go = screen.getByRole('button', { name: '去设置' }) as HTMLButtonElement;
    // 死按钮的第一个特征：可点、不禁用，看起来完全正常。
    expect(go.disabled).toBe(false);

    fireEvent.click(go);

    expect(onOpenSettings).toHaveBeenCalledWith('consent');
  });

  it('槽位未绑定时同样给得出去处，且落点是模型路由不是同意区段', () => {
    const { onOpenSettings } = renderWizard(
      { ...ready, ready: false, unbound_required_slots: ['creative_longform'] }, true,
    );

    fireEvent.click(screen.getByRole('button', { name: '去设置' }));

    /*
      两种拦截成因的去处不同：缺绑定要去模型路由页绑槽位，缺授权要去同意区段。
      合成一个「打开设置」的话，缺绑定的用户会被送到一个与他的问题无关的地方。
    */
    expect(onOpenSettings).toHaveBeenCalledWith('assignment');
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

  it('没有蓝图产物时根本不给保存入口，也不会发出非法契约', async () => {
    /*
      原先这条测的是第 2 步那个「保存调整」按钮永久置灰。
      那个按钮已经拆掉——它判的是 `!jobId || !blueprint`，而 `blueprint`
      在当时没有任何地方写过值，所以谁也点不开，处理函数也只是弹一句
      「暂不可用」。

      它守的不变量仍然有效：没有蓝图时不能向 PUT 发出残缺的 ChapterBlueprint。
      但现在这个保证是结构性的——保存按钮只存在于 BlueprintView 内部，
      而它只在 blueprint 非 null 时渲染。所以改成验这一点。
    */
    vi.mocked(generateBlueprint).mockResolvedValue({ job: { job_id: 'blueprint-1' }, stream_url: '/api/jobs/blueprint-1/stream' } as never);
    vi.mocked(getBlueprint).mockResolvedValue({ blueprint: null, message: '检查点里还没有章节蓝图（当前节点：build_context）。' });
    renderWizard();
    fireEvent.click(screen.getByRole('button', { name: '确认目标，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '生成 Blueprint' }));
    await vi.waitFor(() => expect(generateBlueprint).toHaveBeenCalled());
    expect(screen.queryByRole('button', { name: '保存' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '完成 Blueprint，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '读取蓝图' }));
    // 后端说清了为什么没有，界面就得把这句话显出来，而不是留一句「无此产物」。
    expect(await screen.findByText(/还没有章节蓝图/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: '编辑目标与节拍' })).toBeNull();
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
    fireEvent.click(screen.getByRole('button', { name: '完成核对，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '确认参数，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '开始生成' }));
    await screen.findByRole('button', { name: '取消' });
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(await screen.findByText('已发送取消请求，等待服务端确认。')).toBeTruthy();
    expect(cancelJob).toHaveBeenCalledWith('job-1');
    expect(screen.queryByText('已取消。')).toBeNull();
  });
});

describe('第 1 步引用已有 Plan', () => {
  /*
    必须自己复位 listUnfinishedJobs。
    setup.ts 里的 `vi.restoreAllMocks()` 只还原 spy，对 `vi.mock` 工厂里的
    `vi.fn()` 不清 mockResolvedValue——上面「发现未完成任务」那几条用例设过的
    返回值会漏到这里，让向导挂载时直接跳到第 5 步。那时第 1 步根本没渲染，
    失败信息却是「找不到 引用已有 Plan 按钮」，看上去像组件没写对。
  */
  beforeEach(() => {
    vi.mocked(listUnfinishedJobs).mockResolvedValue([]);
  });

  const plan: AssetView = {
    asset_id: 'asset-1', project_id: 'project-1', asset_type: 'outline',
    name: '第五章计划', summary: '主角进城', payload: { content: '主角进城，遇到守卫盘查。' },
    status: 'plan', lifecycle: 'active', proposed_by_agent: null, proposed_in_run: null,
    canon_since_chapter: null, tags: [], created_at: null, updated_at: null,
    allowed_transitions: [], affects_generation: true,
  };

  it('只取 plan 层的 outline 资产', async () => {
    vi.mocked(fetchAssets).mockResolvedValue([plan]);
    renderWizard();
    fireEvent.click(screen.getByRole('button', { name: '引用已有 Plan' }));
    await screen.findByText('第五章计划');
    // candidate 混进这个列表等于把未确认设定摆在生成入口上（最高原则 17）。
    expect(fetchAssets).toHaveBeenCalledWith('project-1', 'outline', { status: 'plan' });
  });

  it('填入时追加而不是清掉用户已经写的内容', async () => {
    vi.mocked(fetchAssets).mockResolvedValue([plan]);
    renderWizard();
    const textarea = screen.getByRole('textbox');
    fireEvent.change(textarea, { target: { value: '先写一句我自己的' } });
    fireEvent.click(screen.getByRole('button', { name: '引用已有 Plan' }));
    fireEvent.click(await screen.findByRole('button', { name: '填入目标' }));
    const value = (textarea as HTMLTextAreaElement).value;
    expect(value).toContain('先写一句我自己的');
    expect(value).toContain('主角进城，遇到守卫盘查。');
  });

  it('没有 plan 资产时说清楚怎么才能有', async () => {
    vi.mocked(fetchAssets).mockResolvedValue([]);
    renderWizard();
    fireEvent.click(screen.getByRole('button', { name: '引用已有 Plan' }));
    expect(await screen.findByText(/还没有 plan 层的大纲资产/)).toBeTruthy();
  });

  it('第 3 步显示蓝图内容而不是任务状态对象', async () => {
    vi.mocked(listUnfinishedJobs).mockResolvedValue([
      { job_id: 'job-1', project_id: 'project-1', chapter_id: 'chapter-1', status: 'running', current_node: null, progress_note: null },
    ]);
    vi.mocked(getBlueprint).mockResolvedValue({
      blueprint: {
        chapter_goal: '主角进城', key_beats: ['盘查', '脱身'],
        scene_list: [{ summary: '城门口' }], reader_pull: { hook_type: 'cliffhanger' },
      },
      message: null,
    });
    renderWizard();
    await screen.findByRole('button', { name: '步骤 6' });
    fireEvent.click(screen.getByRole('button', { name: '步骤 3' }));
    fireEvent.click(screen.getByRole('button', { name: '读取蓝图' }));
    // 这三样原先在第 3 步一个都看不到：那里显示的是 JobView，产物字段全无。
    expect(await screen.findByText('主角进城')).toBeTruthy();
    expect(screen.getByText('盘查')).toBeTruthy();
    expect(screen.getByText('城门口')).toBeTruthy();
  });

  it('保存蓝图时把未编辑的字段原样带上', async () => {
    vi.mocked(listUnfinishedJobs).mockResolvedValue([
      { job_id: 'job-1', project_id: 'project-1', chapter_id: 'chapter-1', status: 'running', current_node: null, progress_note: null },
    ]);
    const scene_list = [{ summary: '城门口', mood: '紧张' }];
    const reader_pull = { hook_type: 'cliffhanger' };
    vi.mocked(getBlueprint).mockResolvedValue({
      blueprint: { chapter_goal: '主角进城', key_beats: ['盘查'], scene_list, reader_pull },
      message: null,
    });
    vi.mocked(saveBlueprint).mockResolvedValue({} as never);
    renderWizard();
    await screen.findByRole('button', { name: '步骤 6' });
    fireEvent.click(screen.getByRole('button', { name: '步骤 3' }));
    fireEvent.click(screen.getByRole('button', { name: '读取蓝图' }));
    fireEvent.click(await screen.findByRole('button', { name: '编辑目标与节拍' }));
    fireEvent.change(screen.getByRole('textbox', { name: '一行一条' }), {
      target: { value: '盘查\n脱身\n入城' },
    });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await vi.waitFor(() => expect(saveBlueprint).toHaveBeenCalled());
    const [, payload] = vi.mocked(saveBlueprint).mock.calls[0] as [string, Record<string, unknown>];
    const sent = payload.blueprint as Record<string, unknown>;
    expect(sent.key_beats).toEqual(['盘查', '脱身', '入城']);
    // PUT 收的是整份 ChapterBlueprint，漏传这两项会被 Schema 拒。
    expect(sent.scene_list).toEqual(scene_list);
    expect(sent.reader_pull).toEqual(reader_pull);
  });

  it('第 4 步显示真正会生效的参数值', async () => {
    renderWizard();
    fireEvent.click(screen.getByRole('button', { name: '确认目标，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '完成 Blueprint，下一步' }));
    fireEvent.click(screen.getByRole('button', { name: '完成核对，下一步' }));
    // 原先这一步只说「候选数量只读来自项目设置」，却一个数字都不显示。
    expect(await screen.findByText('3')).toBeTruthy();
    expect(screen.getByText(/3000（允许偏差 ±20%）/)).toBeTruthy();
    expect(screen.getByText('不限')).toBeTruthy();
  });

  it('正文为空的 Plan 不给点，且说明原因', async () => {
    vi.mocked(fetchAssets).mockResolvedValue([
      { ...plan, payload: {}, summary: null },
    ]);
    renderWizard();
    fireEvent.click(screen.getByRole('button', { name: '引用已有 Plan' }));
    const fill = await screen.findByRole('button', { name: '填入目标' }) as HTMLButtonElement;
    expect(fill.disabled).toBe(true);
    expect(fill.title).toBe('这条 Plan 没有可填充的正文');
  });
});
