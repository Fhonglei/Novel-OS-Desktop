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

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { HomeDashboard } from '@/features/home/HomeDashboard';
import { fetchDashboard } from '@/services/dashboardClient';
import type { DashboardProjectCard, DashboardResponse } from '@/types/dashboard';
import type { ReadinessReport } from '@/types/models';
import type { SidecarStatus } from '@/stores/sidecarStore';

vi.mock('@/services/dashboardClient', () => ({ fetchDashboard: vi.fn() }));

const mockedFetch = vi.mocked(fetchDashboard);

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

beforeEach(() => {
  mockedFetch.mockReset();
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

  it('没有建议章节时主按钮是写第一章，进向导', async () => {
    const { onOpenInProject } = renderHome(responseStub({
      suggested_chapter_id: null,
      suggested_chapter_label: null,
    }));

    fireEvent.click(await screen.findByRole('button', { name: '写第一章' }));
    expect(onOpenInProject).toHaveBeenCalledWith('p1', 'wizard');
  });

  it('查看设定带着项目打开设定页', async () => {
    const { onOpenInProject } = renderHome(responseStub());

    fireEvent.click(await screen.findByRole('button', { name: '查看设定' }));
    expect(onOpenInProject).toHaveBeenCalledWith('p1', 'bible');
  });

  it('金额不完整时常驻说明，不靠 hover', async () => {
    renderHome(responseStub({ today_cost_is_partial: true }));

    await screen.findByText('《九天剑主》');
    expect(screen.getByText(/低于实际花费/)).toBeTruthy();
  });

  it('过期伏笔与待确认设定出现在项目卡上', async () => {
    renderHome(responseStub({
      projects: [cardStub({
        overdue_foreshadow_count: 3,
        pending_proposal_count: 5,
        unresolved_findings: { blocker: 1, major: 2, minor: 0 },
      })],
    }));

    await screen.findByText('《九天剑主》');
    expect(screen.getAllByText(/3 条伏笔已过期/).length).toBeGreaterThan(0);
    expect(screen.getByText(/5 条设定等你确认/)).toBeTruthy();
    expect(screen.getByText(/1 条必须解决的审校意见/)).toBeTruthy();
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

  it('Canon 待确认从待你处理直达确认页', async () => {
    const { onOpenInProject } = renderHome(responseStub({
      projects: [cardStub({ pending_proposal_count: 2 })],
    }));

    await screen.findByText('《九天剑主》');
    fireEvent.click(screen.getByText(/2 条 Canon 变更待确认/));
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

    await waitFor(() => expect(screen.getByText('其它项目')).toBeTruthy());
    fireEvent.click(screen.getByText('魔女收容所'));
    expect(onEnterWorkspace).toHaveBeenCalledWith('p2', '');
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
