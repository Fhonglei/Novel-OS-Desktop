/**
 * 首页驾驶舱测试（设计稿 #placeHome 的四个状态）。
 *
 * ## 这组测试钉住的东西
 *
 * 1. **null 与 0 必须显示成不同的东西。** 今日产出 null 是「算不出来」，
 *    0 是「今天确实没写」。混成一个会让用户以为统计已接好而且真没写。
 * 2. **进工作区不受模型门禁。** 这与旧版相反，是有意的改动：规格 18.5 说的
 *    是「未绑定时 AI 功能置灰」，同时要求「编辑器本身可用，用户随时能手打
 *    正文」。旧版把「继续写」整个置灰，等于告诉用户整个软件都不能动。
 *    未就绪的表达改为：指标警示注 + 待你处理里一条「去配置」。
 *    谁要把门禁加回主按钮上，这一条会红——先读规格 18.5 再决定。
 * 3. **进度条在没填目标总字数时不出现。** 画一个 0% 会被读成「一点都没写」。
 * 4. **首次启动（0 项目）是两步引导**，槽位表按 readiness 真实数据渲染，
 *    影响文案要说人话（「正文生成不可用」而不只是英文槽位名）。
 * 5. **后端断连整页换成说明**，且要说清「数据没有丢」。
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { HomeDashboard } from '@/features/home/HomeDashboard';
import { fetchDashboard } from '@/services/dashboardClient';
import { dismissJob } from '@/services/inspectorClient';
import { getJob, type JobView } from '@/services/wizardClient';
import type { DashboardProjectCard, DashboardResponse, DashboardTask } from '@/types/dashboard';
import type { ReadinessReport } from '@/types/models';
import type { SidecarStatus } from '@/stores/sidecarStore';

vi.mock('@/services/chapterClient', () => ({ getChapter: vi.fn(async (id: string) => ({ chapter_id: id, project_id: 'p1', draft_content: '草稿文字', content: '', updated_at: '2026-10-07T00:00:00Z' })) }));

vi.mock('@/services/dashboardClient', () => ({ fetchDashboard: vi.fn() }));
vi.mock('@/services/inspectorClient', () => ({ dismissJob: vi.fn() }));
vi.mock('@/services/wizardClient', () => ({ getJob: vi.fn() }));

const mockedFetch = vi.mocked(fetchDashboard);
const mockedDismiss = vi.mocked(dismissJob);
const mockedGetJob = vi.mocked(getJob);

function cardStub(overrides: Partial<DashboardProjectCard> = {}): DashboardProjectCard {
  return {
    project_id: 'p1',
    title: '九天剑主',
    genre: '玄幻',
    committed_words: 532_284,
    target_total_words: null,
    progress_ratio: null,
    chapter_count: 35,
    committed_chapter_count: 34,
    volume_count: 2,
    today_words: 4_582,
    today_words_note: null,
    overdue_foreshadow_count: 0,
    pending_foreshadow_count: 0,
    pending_proposal_count: 0,
    unapplied_memory_patch_count: 0,
    unresolved_findings: { blocker: 0, major: 0, minor: 0 },
    last_activity_at: '2026-08-20T05:45:00+00:00',
    updated_at: '2026-08-20T05:45:00+00:00',
    ...overrides,
  };
}

function responseStub(overrides: Partial<DashboardResponse> = {}): DashboardResponse {
  return {
    projects: [cardStub()],
    suggested_project_id: 'p1',
    suggested_chapter_id: 'c35',
    suggested_chapter_label: '第 35 章 血月之夜 · 正在写',
    tasks: [],
    readiness: {
      ready: true,
      unbound_required_count: 0,
      unbound_optional_count: 0,
      message: '全部能力已配齐，可以开写。',
    },
    today_words_total: 4_582,
    today_run_count: 128,
    today_cost: 8.42,
    today_cost_is_partial: false,
    message: '没有待处理事项。',
    ...overrides,
  };
}

const READY_REPORT: ReadinessReport = {
  ready: true, unbound_required_slots: [], unbound_optional_slots: [],
  blocked_features: [], degraded_features: [], provider_issues: [],
};

function renderHome(
  response: DashboardResponse,
  options: {
    sidecarStatus?: SidecarStatus;
    sidecarError?: string | null;
    readiness?: ReadinessReport | null;
    currentProjectId?: string;
    currentChapter?: { chapterId: string; label: string } | null;
  } = {},
) {
  mockedFetch.mockResolvedValue(response);
  const onEnterWorkspace = vi.fn();
  const onOpenSettings = vi.fn();
  const onCreateProject = vi.fn();
  const onOpenInProject = vi.fn();
  const onOpenOverlay = vi.fn();
  const onRecheck = vi.fn();
  const rendered = render(<HomeDashboard
    onEnterWorkspace={onEnterWorkspace}
    currentProjectId={options.currentProjectId ?? ''}
    currentChapter={options.currentChapter ?? null}
    onOpenSettings={onOpenSettings}
    onCreateProject={onCreateProject}
    onOpenInProject={onOpenInProject}
    onOpenOverlay={onOpenOverlay}
    sidecarStatus={options.sidecarStatus ?? 'ready'}
    sidecarError={options.sidecarError ?? null}
    onRecheck={onRecheck}
    readiness={options.readiness === undefined ? READY_REPORT : options.readiness}
  />);
  return {
    ...rendered, onEnterWorkspace, onOpenSettings, onCreateProject,
    onOpenInProject, onOpenOverlay, onRecheck,
  };
}

function taskStub(overrides: Partial<DashboardTask> = {}): DashboardTask {
  return {
    kind: 'job',
    ref_id: 'job-1',
    project_id: 'p1',
    chapter_id: 'c35',
    label: '续写 · 已失败 · 工作流异常：测试用',
    status: 'failed',
    needs_user: true,
    updated_at: '2026-08-22T03:56:00+00:00',
    ...overrides,
  };
}

beforeEach(() => {
  // mockReset 而不是 restoreAllMocks：后者不清 mockResolvedValue，
  // 上一条用例设的返回值会漏到下一条，表现成「单跑通过、全跑失败」。
  mockedFetch.mockReset();
  mockedDismiss.mockReset();
  mockedDismiss.mockResolvedValue(undefined);
  mockedGetJob.mockReset().mockImplementation(async jobId => ({
    job_id: jobId, project_id: 'p1', chapter_id: 'c35', job_type: 'chapter_generate',
    status: 'failed', current_node: null, progress_note: null,
  }));
});

describe('驾驶舱（有项目）', () => {
  it('显示项目名、指标四格与最近活动', async () => {
    renderHome(responseStub());

    expect(await screen.findByText('《九天剑主》')).toBeTruthy();
    expect(screen.getByText('532,284')).toBeTruthy();
    expect(screen.getByText('34/35')).toBeTruthy();
    // 增量带符号，让「今天写了」这件事一眼能读出来。
    expect(screen.getByText('+4,582')).toBeTruthy();
    // 调用次数与花费在同一条注里。
    expect(screen.getByText(/128 次模型调用/)).toBeTruthy();
  });

  it('今日产出为 null 时显示暂不可用并说明原因，不显示 0', async () => {
    renderHome(responseStub({
      projects: [cardStub({ today_words: null })],
      today_words_total: null,
    }));

    await screen.findByText('《九天剑主》');
    expect(screen.queryByText('+0')).toBeNull();
    expect(screen.getByText('暂不可用')).toBeTruthy();
    expect(screen.getByText(/还没有正文版本记录/)).toBeTruthy();
  });

  it('今日产出为 0 时显示 +0，与暂不可用区分', async () => {
    renderHome(responseStub({
      projects: [cardStub({ today_words: 0 })],
      today_words_total: 0,
    }));

    await screen.findByText('《九天剑主》');
    expect(screen.getByText('+0')).toBeTruthy();
    expect(screen.queryByText('暂不可用')).toBeNull();
  });

  it('没填目标总字数时不画进度条，并说明原因', async () => {
    renderHome(responseStub());

    await screen.findByText('《九天剑主》');
    expect(document.querySelector('.home-progress')).toBeNull();
    expect(screen.getByText(/没设目标总字数/)).toBeTruthy();
  });

  it('填了目标总字数时画进度条并显示百分比', async () => {
    renderHome(responseStub({
      projects: [cardStub({ target_total_words: 2_000_000, progress_ratio: 0.266 })],
    }));

    await screen.findByText('《九天剑主》');
    expect(document.querySelector('.home-progress')).not.toBeNull();
    expect(screen.getByText(/27%/)).toBeTruthy();
  });

  it('未就绪时说明缺几个槽位并给出去配置入口，但进工作区不被拦', async () => {
    /*
     * 这条与旧版相反，是有意的：手打正文不依赖任何模型（规格 18.5 的
     * 「编辑器本身可用」）。AI 门禁在工作区内部的每个 AI 入口上，
     * 各自有测试钉着（AiToolbar、AiDock、ChapterWizard、aiGating）。
     */
    const { onOpenSettings, onEnterWorkspace } = renderHome(responseStub({
      readiness: {
        ready: false,
        unbound_required_count: 7,
        unbound_optional_count: 2,
        message: '还差 7 个必需能力没配模型。',
      },
    }));

    await screen.findByText('《九天剑主》');
    // 指标警示注 + 待你处理各说一次。
    expect(screen.getAllByText(/7 个必需槽位未绑定/).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole('button', { name: /去配置/ }));
    expect(onOpenSettings).toHaveBeenCalled();

    const enter = screen.getByRole('button', { name: '继续创作' }) as HTMLButtonElement;
    expect(enter.disabled).toBe(false);
    fireEvent.click(enter);
    expect(onEnterWorkspace).toHaveBeenCalledWith('p1', 'c35');
  });

  it('点继续创作带着项目与建议章节进工作区', async () => {
    const { onEnterWorkspace } = renderHome(responseStub());

    fireEvent.click(await screen.findByRole('button', { name: '继续创作' }));
    expect(onEnterWorkspace).toHaveBeenCalledWith('p1', 'c35');
  });

  it('空项目没有建议章节时主按钮是写第一章，进向导', async () => {
    const { onOpenInProject } = renderHome(responseStub({
      projects: [cardStub({ chapter_count: 0 })],
      suggested_chapter_id: null,
      suggested_chapter_label: null,
    }));

    fireEvent.click(await screen.findByRole('button', { name: '写第一章' }));
    expect(onOpenInProject).toHaveBeenCalledWith('p1', 'wizard');
  });

  it('继续创作与打开编辑器优先恢复当前有效章节，提示也对应该章', async () => {
    const { onEnterWorkspace } = renderHome(responseStub(), {
      currentProjectId: 'p1', currentChapter: { chapterId: 'c5', label: '第 5 章 刚编辑的章节' },
    });
    fireEvent.click(await screen.findByRole('button', { name: '继续创作' }));
    expect(screen.queryByRole('button', { name: '打开编辑器' })).toBeNull();
    expect(onEnterWorkspace.mock.calls).toEqual([['p1', 'c5']]);
    expect(screen.getByText(/继续编辑:.*第 5 章 刚编辑的章节/)).toBeTruthy();
    expect(screen.queryByText(/下一步:.*第 35 章/)).toBeNull();
  });

  it('当前作品与建议作品不同时，主卡与恢复章节保持同一作品', async () => {
    const { onEnterWorkspace } = renderHome(responseStub({
      projects: [cardStub(), cardStub({ project_id: 'p2', title: '魔女收容所' })],
    }), { currentProjectId: 'p2', currentChapter: { chapterId: 'c-p2', label: '第 2 章 入城' } });
    expect(await screen.findByText('《魔女收容所》')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '继续创作' }));
    expect(onEnterWorkspace).toHaveBeenCalledWith('p2', 'c-p2');
  });

  it('当前作品没有已选章节时，不借用另一作品的建议章节', async () => {
    const { onEnterWorkspace } = renderHome(responseStub({
      projects: [cardStub(), cardStub({ project_id: 'p2', title: '魔女收容所' })],
    }), { currentProjectId: 'p2' });
    fireEvent.click(await screen.findByRole('button', { name: '打开工作区' }));
    expect(onEnterWorkspace).toHaveBeenCalledWith('p2', '');
    expect(screen.queryByText(/第 35 章 血月之夜/)).toBeNull();
    expect(screen.queryByRole('button', { name: '写第一章' })).toBeNull();
  });

  it('当前作品失效时回到后端建议，也不会沿用失效作品的章节', async () => {
    const { onEnterWorkspace } = renderHome(responseStub(), {
      currentProjectId: 'deleted-project', currentChapter: { chapterId: 'deleted-chapter', label: '已删除章节' },
    });
    fireEvent.click(await screen.findByRole('button', { name: '继续创作' }));
    expect(onEnterWorkspace).toHaveBeenCalledWith('p1', 'c35');
  });

  it('当前章无效时采用同作品的后端建议章节', async () => {
    const { onEnterWorkspace } = renderHome(responseStub(), { currentProjectId: 'p1', currentChapter: null });
    fireEvent.click(await screen.findByRole('button', { name: '继续创作' }));
    expect(onEnterWorkspace).toHaveBeenCalledWith('p1', 'c35');
  });

  it('查看设定带着项目打开设定页', async () => {
    const { onOpenInProject } = renderHome(responseStub());

    fireEvent.click(await screen.findByRole('button', { name: '设定库' }));
    expect(onOpenInProject).toHaveBeenCalledWith('p1', 'bible');
  });

  it('金额不完整时常驻说明，不靠 hover', async () => {
    renderHome(responseStub({ today_cost_is_partial: true }));

    await screen.findByText('《九天剑主》');
    expect(screen.getByText(/低于实际花费/)).toBeTruthy();
  });

  it('过期伏笔、设定与历史阻断意见集中在待办中', async () => {
    renderHome(responseStub({
      projects: [cardStub({
        overdue_foreshadow_count: 3,
        pending_proposal_count: 5,
        unresolved_findings: { blocker: 1, major: 2, minor: 0 },
      })],
    }));

    await screen.findByText('《九天剑主》');
    expect(screen.getAllByText(/3 条伏笔已过期/).length).toBeGreaterThan(0);
    expect(screen.getByText(/5 条设定待确认/)).toBeTruthy();
    expect(screen.getByText(/1 条历史阻断意见待核对/)).toBeTruthy();
  });

  it('待你处理：等用户的任务带强调标记，点了跳到对应章节', async () => {
    const { onEnterWorkspace } = renderHome(responseStub({
      tasks: [
        {
          kind: 'chapter', ref_id: 'c35', project_id: 'p1', chapter_id: 'c35',
          label: '第 35 章 血月之夜 · 等你确认提交', status: 'awaiting_confirm',
          needs_user: true, updated_at: '2026-08-20T05:45:00+00:00',
        },
        {
          kind: 'job', ref_id: 'j1', project_id: 'p1', chapter_id: 'c36',
          label: '章节生成 · 正在运行', status: 'running',
          needs_user: false, updated_at: '2026-08-20T05:40:00+00:00',
        },
      ],
    }));

    await screen.findByText('《九天剑主》');
    const needsRows = document.querySelectorAll('.home-task-row.is-needs');
    expect(needsRows).toHaveLength(1);
    expect(needsRows[0]?.textContent).toContain('等你确认提交');

    fireEvent.click(needsRows[0] as HTMLButtonElement);
    expect(onEnterWorkspace).toHaveBeenCalledWith('p1', 'c35');
  });

  it('作品设定待确认直达完整候选列表，涵盖手工与导入来源', async () => {
    const { onOpenInProject } = renderHome(responseStub({
      projects: [cardStub({ pending_proposal_count: 2 })],
    }));

    await screen.findByText('《九天剑主》');
    fireEvent.click(screen.getByText(/2 条设定待确认/));
    expect(onOpenInProject).toHaveBeenCalledWith('p1', 'asset-proposals');
  });

  it('历史未应用的记忆更新出现在待你处理里', async () => {
    // 历史补丁仍由正文与设定确认页的作品积压列表处理。
    const { onOpenInProject } = renderHome(responseStub({
      projects: [cardStub({ unapplied_memory_patch_count: 7 })],
    }));

    await screen.findByText('《九天剑主》');
    fireEvent.click(screen.getByText(/7 份记忆更新一直没应用/));
    expect(onOpenInProject).toHaveBeenCalledWith('p1', 'canon');
  });

  it('没有任何待办时如实说没有，不留空白', async () => {
    renderHome(responseStub());

    await screen.findByText('《九天剑主》');
    expect(screen.getByText('没有待处理项')).toBeTruthy();
  });

  it('只有一个项目时不显示其它项目列表', async () => {
    renderHome(responseStub());

    await screen.findByText('《九天剑主》');
    expect(screen.queryByText('其它项目')).toBeNull();
  });

  it('多个项目时列出其它项目，点了进那个项目', async () => {
    const { onEnterWorkspace } = renderHome(responseStub({
      projects: [cardStub(), cardStub({ project_id: 'p2', title: '魔女收容所' })],
    }));

    await waitFor(() => expect(screen.getByText('作品切换与整理')).toBeTruthy());
    fireEvent.click(screen.getByText('魔女收容所'));
    expect(onEnterWorkspace).toHaveBeenCalledWith('p2', '');
  });

  it('同名项目要能分辨，不能是两行一模一样', async () => {
    /*
     * 真实库里出现过 4 个项目标题与统计全都相同，行与行像素级一致，点哪一行
     * 进哪个项目全凭猜。用户给两个项目起同名是正常的，所以要在界面上分开。
     */
    renderHome(responseStub({
      projects: [
        cardStub(),
        cardStub({
          project_id: 'dup-a1b2c3d4', title: '同一个名字',
          committed_words: 0, chapter_count: 1, committed_chapter_count: 0,
          last_activity_at: null, updated_at: '2026-08-20T05:45:00+00:00',
        }),
        cardStub({
          project_id: 'dup-e5f6a7b8', title: '同一个名字',
          committed_words: 0, chapter_count: 1, committed_chapter_count: 0,
          last_activity_at: null, updated_at: '2026-08-20T05:45:00+00:00',
        }),
      ],
    }));

    await waitFor(() => expect(screen.getByText('作品切换与整理')).toBeTruthy());
    const rows = document.querySelectorAll<HTMLElement>('.home-project-row');
    expect(rows).toHaveLength(2);
    const texts = [...rows].map(row => row.textContent);
    // 核心断言：两行文本必须不同。时间也撞（同一分钟）时靠 id 前 6 位兜住。
    expect(new Set(texts).size).toBe(2);
    expect(texts.some(text => text?.includes('dup-a1'))).toBe(true);
    expect(texts.some(text => text?.includes('dup-e5'))).toBe(true);
  });

  it('没有活动记录时，悬停提示不能一边显示时间一边说「未记录」', async () => {
    /*
     * 真机照出来的自相矛盾：标记按 `last_activity_at ?? updated_at` 兜底显示了
     * 时间，title 只读 last_activity_at 写着「最近活动 未记录」。用户悬停恰恰
     * 是为了核对那个时间，两处必须说得通。
     */
    renderHome(responseStub({
      projects: [
        cardStub(),
        cardStub({
          project_id: 'p2', title: '没有活动记录的项目',
          last_activity_at: null, updated_at: '2026-08-19T15:21:00+00:00',
        }),
      ],
    }));

    await waitFor(() => expect(screen.getByText('作品切换与整理')).toBeTruthy());
    const title = document.querySelector('.home-project-row')?.getAttribute('title') ?? '';
    expect(title).toContain('最近活动 未记录');
    // 兜底用的那个时间要标明来源，不能让它看起来像「最近活动」的值。
    expect(title).toContain('更新于');
    expect(/最近活动 \d/.test(title)).toBe(false);
  });

  it('标题不重复时不加任何区分标记，正常情况不许变吵', async () => {
    /*
     * 与上一条同等重要：区分标记只在真撞了的时候出现。少了这条，上面那条会
     * 诱导出「每行都挂时间戳」的实现——拿全局噪声换一个边缘场景。
     */
    renderHome(responseStub({
      projects: [
        cardStub(),
        cardStub({ project_id: 'p2', title: '魔女收容所' }),
        cardStub({ project_id: 'p3', title: '雪原孤旅' }),
      ],
    }));

    await waitFor(() => expect(screen.getByText('作品切换与整理')).toBeTruthy());
    expect(document.querySelectorAll('.home-project-mark')).toHaveLength(0);
  });

  it('同名但统计不同的两行本来就分得开，不加标记', async () => {
    /*
     * 判据是「整行可见文本」而不是「标题」。按标题判重会给这两行加上多余的
     * 标记，而它们靠字数已经能分辨了。
     */
    renderHome(responseStub({
      projects: [
        cardStub(),
        cardStub({ project_id: 'p2', title: '同一个名字', committed_words: 1_000 }),
        cardStub({ project_id: 'p3', title: '同一个名字', committed_words: 2_000 }),
      ],
    }));

    await waitFor(() => expect(screen.getByText('作品切换与整理')).toBeTruthy());
    expect(document.querySelectorAll('.home-project-mark')).toHaveLength(0);
  });

  it('两个项目时间都为空时，靠 id 兜住', async () => {
    /*
     * updated_at 类型上非空，但 DB 层没有 NOT NULL 约束。formatTime(null) 返回
     * 「未记录」，两个都是 null 时 text 都是「未记录」，必须走 id 区分那一级。
     */
    renderHome(responseStub({
      projects: [
        cardStub(),
        cardStub({
          project_id: 'a1b2c3d4e5f60718293a4b5c6d7e8f90', title: '都没时间',
          committed_words: 0, chapter_count: 0, committed_chapter_count: 0,
          last_activity_at: null, updated_at: null as unknown as string,
        }),
        cardStub({
          project_id: 'f0e1d2c3b4a5968778695a4b3c2d1e0f', title: '都没时间',
          committed_words: 0, chapter_count: 0, committed_chapter_count: 0,
          last_activity_at: null, updated_at: null as unknown as string,
        }),
      ],
    }));

    await waitFor(() => expect(screen.getByText('作品切换与整理')).toBeTruthy());
    const rows = document.querySelectorAll<HTMLElement>('.home-project-row');
    expect(rows).toHaveLength(2);
    const texts = [...rows].map(row => row.textContent);
    expect(new Set(texts).size).toBe(2);
    // 时间都是「未记录」，区分完全靠 id
    expect(texts.every(text => text?.includes('未记录'))).toBe(true);
  });

  it('id 前缀撞了要自动加长，不能退回两行一样', async () => {
    /*
     * 这一级的意义就是保证同屏可区分，写死 6 位等于取一个数然后祈祷不撞。
     * 两个 id 前 8 位相同、第 9 位才分岔，固定长度会让它们退回完全一致——
     * 恰好是整个函数要解决的那个问题。
     */
    renderHome(responseStub({
      projects: [
        cardStub(),
        cardStub({
          project_id: 'abcdef01' + '111111111111111111111111', title: '前缀撞车',
          committed_words: 0, chapter_count: 1, committed_chapter_count: 0,
          last_activity_at: null, updated_at: '2026-08-20T05:45:00+00:00',
        }),
        cardStub({
          project_id: 'abcdef01' + '222222222222222222222222', title: '前缀撞车',
          committed_words: 0, chapter_count: 1, committed_chapter_count: 0,
          last_activity_at: null, updated_at: '2026-08-20T05:45:00+00:00',
        }),
      ],
    }));

    await waitFor(() => expect(screen.getByText('作品切换与整理')).toBeTruthy());
    const rows = document.querySelectorAll<HTMLElement>('.home-project-row');
    expect(rows).toHaveLength(2);
    const texts = [...rows].map(row => row.textContent);
    expect(new Set(texts).size).toBe(2);
  });
});

describe('首次启动（0 项目）', () => {
  const FIRST_READINESS: ReadinessReport = {
    ready: false,
    unbound_required_slots: [
      'creative_longform', 'planning_reasoning', 'review_reasoning',
      'conversation_reasoning', 'setting_structuring',
      'extraction_structured', 'continuity_check',
    ],
    unbound_optional_slots: ['ai_style_detection', 'embedding'],
    blocked_features: [], degraded_features: [], provider_issues: [],
  };

  function firstResponse(): DashboardResponse {
    return responseStub({
      projects: [],
      suggested_project_id: null,
      suggested_chapter_id: null,
      suggested_chapter_label: null,
      today_words_total: null,
      readiness: {
        ready: false, unbound_required_count: 7, unbound_optional_count: 2,
        message: '九个能力槽位都还没绑定。',
      },
      message: '还没有项目。',
    });
  }

  it('两步引导：槽位表说人话，配置与建项目各有入口', async () => {
    const { onOpenSettings, onCreateProject } = renderHome(
      firstResponse(), { readiness: FIRST_READINESS },
    );

    expect(await screen.findByText('欢迎使用 AI 小说创作工作台')).toBeTruthy();
    expect(screen.getByText('第 1 步 · 配置模型')).toBeTruthy();
    expect(screen.getByText('第 2 步 · 新建项目')).toBeTruthy();

    // 槽位表按真实数据渲染：英文槽位名旁边必须有中文名与影响说明。
    expect(screen.getByText('creative_longform')).toBeTruthy();
    expect(screen.getByText('创作长文')).toBeTruthy();
    expect(screen.getByText('正文生成、续写、改写全部不可用')).toBeTruthy();
    // 可选槽位单独一行，说明是降级不是坏了。
    expect(screen.getByText('2 个可选槽位')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '前往模型中心配置' }));
    expect(onOpenSettings).toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '新建项目' }));
    expect(onCreateProject).toHaveBeenCalled();
  });

  it('从归档文件恢复走归档覆盖层', async () => {
    const { onOpenOverlay } = renderHome(firstResponse(), { readiness: FIRST_READINESS });

    fireEvent.click(await screen.findByRole('button', { name: '从归档文件恢复' }));
    expect(onOpenOverlay).toHaveBeenCalledWith('archive');
  });

  it('模型已配好时第 1 步显示已就绪，不再摆红色槽位表', async () => {
    renderHome(firstResponse(), { readiness: READY_REPORT });

    expect(await screen.findByText('欢迎使用 AI 小说创作工作台')).toBeTruthy();
    expect(screen.getByText('已就绪')).toBeTruthy();
    expect(screen.queryByText('creative_longform')).toBeNull();
  });

  it('readiness 还没读到时如实说读取中，不渲染一张空表', async () => {
    renderHome(firstResponse(), { readiness: null });

    expect(await screen.findByText('欢迎使用 AI 小说创作工作台')).toBeTruthy();
    expect(screen.getByText(/正在读取模型配置/)).toBeTruthy();
    expect(screen.queryByText('未绑定')).toBeNull();
  });
});

describe('异常路径', () => {
  it('后端断连整页换成说明：数据没丢、可重试、可看日志', async () => {
    const { onRecheck, onOpenOverlay } = renderHome(responseStub(), {
      sidecarStatus: 'error',
      sidecarError: 'GET /health → ECONNREFUSED',
    });

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('连不上后端服务');
    expect(alert.textContent).toContain('数据没有丢');
    // 技术详情原样可见，排障要用。
    expect(alert.textContent).toContain('ECONNREFUSED');

    fireEvent.click(screen.getByRole('button', { name: '重试连接' }));
    expect(onRecheck).toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '查看日志' }));
    expect(onOpenOverlay).toHaveBeenCalledWith('console');
  });

  it('读取失败时给出错误与重试，不显示空白页', async () => {
    mockedFetch.mockRejectedValue(new Error('调用后端接口 /api/dashboard 失败：后端未启动'));
    render(<HomeDashboard
      onEnterWorkspace={vi.fn()}
      onOpenSettings={vi.fn()}
      onCreateProject={vi.fn()}
      onOpenInProject={vi.fn()}
      onOpenOverlay={vi.fn()}
      sidecarStatus="ready"
      sidecarError={null}
      onRecheck={vi.fn()}
      readiness={READY_REPORT}
    />);

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('后端未启动');
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
  });
});

/*
  待办里的「不用管了」。

  failed 是终态，不会自己走掉，而待办只有 8 个格子——实机上出现过 7 条同一天
  调试留下的失败常驻首页，新来的待办被挤出上限。这组用例钉住那个出口存在、
  只给终态、并且成功后要重新拉数据（不能本地删行，否则第 9 条浮不上来）。
*/
describe('待办：把已结束的任务划掉', () => {
  it('失败任务给出「不用管了」，标签带上是哪一条', async () => {
    renderHome(responseStub({ tasks: [taskStub()] }));

    const button = await screen.findByRole('button', {
      name: '不用管了：续写 · 已失败 · 工作流异常：测试用',
    });
    expect(button).toBeTruthy();
  });

  it('点了之后调接口，并重新拉一次驾驶舱数据', async () => {
    renderHome(responseStub({ tasks: [taskStub()] }));
    const button = await screen.findByRole('button', { name: /^不用管了：/ });
    const fetchCallsBefore = mockedFetch.mock.calls.length;

    fireEvent.click(button);

    await waitFor(() => expect(mockedDismiss).toHaveBeenCalledWith('job-1'));
    // 待办是「取前 8 条」的结果，划掉一条会让第 9 条浮上来，所以必须重拉。
    await waitFor(
      () => expect(mockedFetch.mock.calls.length).toBeGreaterThan(fetchCallsBefore),
    );
  });

  it('还在跑的任务不给这个出口（那要的是暂停或取消）', async () => {
    renderHome(responseStub({
      tasks: [taskStub({ status: 'awaiting_user', label: '续写 · 等你确认' })],
    }));

    await screen.findByText(/续写 · 等你确认/);
    expect(screen.queryByRole('button', { name: /^不用管了/ })).toBeNull();
  });

  it('章节类待办不给这个出口：它没有 job 可划', async () => {
    renderHome(responseStub({
      tasks: [taskStub({ kind: 'chapter', status: 'failed', label: '第 3 章 · 待确认' })],
    }));

    await screen.findByText(/第 3 章 · 待确认/);
    expect(screen.queryByRole('button', { name: /^不用管了/ })).toBeNull();
  });

  it('划掉失败时把原因说出来，不静默', async () => {
    mockedDismiss.mockRejectedValue(new Error('任务还在「running」，不能从待办里划掉。'));
    renderHome(responseStub({ tasks: [taskStub()] }));
    const button = await screen.findByRole('button', { name: /^不用管了：/ });

    fireEvent.click(button);

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('不能从待办里划掉');
  });

  it('「处理」携带所点任务，没被划掉钮抢掉', async () => {
    const { onEnterWorkspace } = renderHome(responseStub({ tasks: [taskStub()] }));
    const row = await screen.findByText(/续写 · 已失败/);

    fireEvent.click(row);

    await waitFor(() => expect(onEnterWorkspace).toHaveBeenCalledWith('p1', 'c35', 'job-1'));
    expect(mockedDismiss).not.toHaveBeenCalled();
  });
});

describe('待办：定位具体任务并核对归属', () => {
  it.each(['awaiting_user', 'failed', 'paused', 'running', 'pending'])(
    '%s 的整章任务带精确 jobId 打开向导', async status => {
      const task = taskStub({ status, needs_user: !['running', 'pending'].includes(status) });
      const { onEnterWorkspace } = renderHome(responseStub({ tasks: [task] }));
      fireEvent.click(await screen.findByText(task.label));
      await waitFor(() => expect(onEnterWorkspace).toHaveBeenCalledWith('p1', 'c35', 'job-1'));
      expect(mockedGetJob).toHaveBeenCalledWith('job-1');
    },
  );

  it('同一章的两个任务分别打开自己的记录', async () => {
    const first = taskStub({ ref_id: 'job-older', label: '旧任务 · 等你确认', status: 'awaiting_user' });
    const second = taskStub({ ref_id: 'job-newer', label: '新任务 · 已失败' });
    const { onEnterWorkspace } = renderHome(responseStub({ tasks: [first, second] }));
    fireEvent.click(await screen.findByText(first.label));
    await waitFor(() => expect(onEnterWorkspace).toHaveBeenLastCalledWith('p1', 'c35', 'job-older'));
    fireEvent.click(screen.getByText(second.label));
    await waitFor(() => expect(onEnterWorkspace).toHaveBeenLastCalledWith('p1', 'c35', 'job-newer'));
  });

  it.each(['selection_rewrite', 'setting_import', 'chapter_summarize'])(
    '%s 进入所属作品的后台任务，不误进整章向导', async jobType => {
      mockedGetJob.mockResolvedValue({
        job_id: 'job-1', project_id: 'p1', chapter_id: null, job_type: jobType,
        status: 'running', current_node: null, progress_note: null,
      });
      const task = taskStub({ chapter_id: null });
      const { onEnterWorkspace, onOpenInProject } = renderHome(responseStub({ tasks: [task] }));
      fireEvent.click(await screen.findByText(task.label));
      await waitFor(() => expect(onOpenInProject).toHaveBeenCalledWith('p1', 'console'));
      expect(onEnterWorkspace).not.toHaveBeenCalled();
    },
  );

  it('待办缺少位置时按实际任务归属恢复，不借用当前作品与章节', async () => {
    const task = taskStub({ project_id: null, chapter_id: null });
    const { onEnterWorkspace } = renderHome(responseStub({ tasks: [task] }), {
      currentProjectId: 'p2', currentChapter: { chapterId: 'c-p2', label: '另一作品的章节' },
    });
    fireEvent.click(await screen.findByText(task.label));
    await waitFor(() => expect(onEnterWorkspace).toHaveBeenCalledWith('p1', 'c35', 'job-1'));
  });

  it('任务归属与待办不符时留在首页并显示错误', async () => {
    mockedGetJob.mockResolvedValue({
      job_id: 'job-1', project_id: 'other-project', chapter_id: 'c35', job_type: 'chapter_generate',
      status: 'failed', current_node: null, progress_note: null,
    });
    const task = taskStub();
    const { onEnterWorkspace, onOpenInProject } = renderHome(responseStub({ tasks: [task] }));
    fireEvent.click(await screen.findByText(task.label));
    expect((await screen.findByRole('alert')).textContent).toContain('任务位置已变化');
    expect(onEnterWorkspace).not.toHaveBeenCalled();
    expect(onOpenInProject).not.toHaveBeenCalled();
  });

  it('缺少位置的章节待办不打开当前章节', async () => {
    const task = taskStub({ kind: 'chapter', project_id: null, chapter_id: null });
    const { onEnterWorkspace } = renderHome(responseStub({ tasks: [task] }));
    fireEvent.click(await screen.findByText(task.label));
    expect((await screen.findByRole('alert')).textContent).toContain('缺少章节位置');
    expect(onEnterWorkspace).not.toHaveBeenCalled();
  });

  it('读取任务失败后可重试，不悄悄回到正文', async () => {
    mockedGetJob.mockRejectedValueOnce(new Error('任务读取失败，请重试。'));
    const task = taskStub();
    const { onEnterWorkspace } = renderHome(responseStub({ tasks: [task] }));
    fireEvent.click(await screen.findByText(task.label));
    expect((await screen.findByRole('alert')).textContent).toContain('任务读取失败');
    expect(onEnterWorkspace).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText(task.label));
    await waitFor(() => expect(onEnterWorkspace).toHaveBeenCalledWith('p1', 'c35', 'job-1'));
  });

  it('后点击的任务先返回时，旧查询不能覆盖新落点', async () => {
    let resolveFirst!: (job: JobView) => void;
    mockedGetJob.mockImplementation(jobId => jobId === 'job-first'
      ? new Promise(resolve => { resolveFirst = resolve; })
      : Promise.resolve({ job_id: jobId, project_id: 'p1', chapter_id: 'c35', job_type: 'chapter_generate',
        status: 'failed', current_node: null, progress_note: null }));
    const first = taskStub({ ref_id: 'job-first', label: '第一个任务' });
    const next = taskStub({ ref_id: 'job-next', label: '后点击的任务' });
    const { onEnterWorkspace } = renderHome(responseStub({ tasks: [first, next] }));
    fireEvent.click(await screen.findByText(first.label));
    expect(screen.getByRole('status').textContent).toContain('正在打开任务');
    fireEvent.click(screen.getByText(next.label));
    await waitFor(() => expect(onEnterWorkspace).toHaveBeenCalledWith('p1', 'c35', 'job-next'));
    await act(async () => resolveFirst({
      job_id: 'job-first', project_id: 'p1', chapter_id: 'c35', job_type: 'chapter_generate',
      status: 'failed', current_node: null, progress_note: null,
    }));
    expect(onEnterWorkspace).toHaveBeenCalledTimes(1);
  });

  it('离开首页后迟到的任务响应不再触发跳转', async () => {
    let resolveJob!: (job: JobView) => void;
    mockedGetJob.mockReturnValue(new Promise(resolve => { resolveJob = resolve; }));
    const task = taskStub();
    const { onEnterWorkspace, unmount } = renderHome(responseStub({ tasks: [task] }));
    fireEvent.click(await screen.findByText(task.label));
    unmount();
    await act(async () => resolveJob({
      job_id: task.ref_id, project_id: 'p1', chapter_id: 'c35', job_type: 'chapter_generate',
      status: 'failed', current_node: null, progress_note: null,
    }));
    expect(onEnterWorkspace).not.toHaveBeenCalled();
  });
});
