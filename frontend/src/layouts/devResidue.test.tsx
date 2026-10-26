/**
 * 交付级守卫：生产 UI 不得出现开发轮次标签与将来时占位文案。
 *
 * 用户在安装态界面上直接看到「W33 实现」「将读取 /api/bible ...」这类文字，
 * 属交付缺陷而非文案瑕疵：它把未实现功能描述成即将到来的承诺，
 * 并把内部迭代编号暴露给最终用户。
 *
 * 这个守卫按渲染结果断言，不按源码字符串断言——只有真正渲染到
 * 用户可见节点上的文字才算残留。
 *
 * ## 为什么整个文件重写了扫描目标
 *
 * 它原先扫的是 `LeftSidebar` / `RightInspector` / `BottomConsole` 三个组件。
 * 这三个已经不在生产 UI 里：没有任何地方渲染它们。于是这个守卫一直是绿的，
 * 而它守的界面用户看不到，用户看到的界面它没在守——一个指错目标的守卫
 * 等于没有守卫，而且比没有更糟，因为那片绿色会让人以为查过了。
 * （那三个组件此后已删除，连同同批的 `StudioWorkspace`。）
 *
 * 现在从 `DesktopShell` 进：那是安装态真正渲染的那棵树。覆盖面按用户能
 * 走到的位置铺开——常驻三栏与状态线、顶栏两个浮层、右坞两种模式（审阅模式
 * 里八块面板逐个展开）、命令面板，以及 `OverlayView` 十一个覆盖层各一次。
 */

import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { CloudTransmissionConsentController } from '@/hooks/useCloudTransmissionConsent';
import { DEFAULT_LAYOUT, type LayoutController } from '@/hooks/usePersistentLayout';
import type { OperationController } from '@/hooks/useOperation';
import type { ReadinessController } from '@/hooks/useReadiness';
import type { ThemeController } from '@/hooks/useTheme';
import { DesktopShell } from '@/layouts/DesktopShell';
import { chapterContextStub } from '@/test/chapterContextFixture';
import { chapterStub, novelTreeStub, projectStub, volumeStub } from '@/test/novelTreeFixture';
import { topBarStatsStub } from '@/test/topBarStatsFixture';
import { OVERLAY_TITLES, type OverlayView } from '@/types/ui';
vi.mock('@/services/chapterTaskClient', () => ({ findLatestChapterTask: vi.fn(async () => null) }));

/**
 * 面板都会真发请求，测试环境里没有 sidecar。
 *
 * 全部 mock 成「取到了，但是空的」而不是让它们 reject：残留文案的守卫
 * 要检查的是**正常渲染路径**上的文字。如果所有面板都停在错误态，
 * 这个守卫就只验证了错误提示里没有轮次编号——而残留最可能出现在
 * 空态与正常态的文案里。
 */
vi.mock('@/services/inspectorClient', () => ({
  fetchAssets: vi.fn(async () => []),
  // 设定页左栏的分类计数（阶段 2）。空数组＝八类都是 0 条。
  fetchBibleSummary: vi.fn(async () => []),
  // 设定详情的「出处」按需拉取，默认收起时不会被调用。
  fetchAssetHistory: vi.fn(async () => []),
  fetchOutline: vi.fn(async () => ({
    project_id: 'p1', outlines: [], by_level: {},
    message: '没有符合当前筛选条件的已确认大纲。',
  })),
  fetchChapterFindings: vi.fn(async () => ({
    chapter_id: 'c1', items: [], by_severity: {}, by_category: {},
    has_any_run: false, message: '这一章还没有跑过审校，因此没有意见可显示。',
  })),
  fetchChapterFindingMatrix: vi.fn(async (chapterId: string) => ({
    chapter_id: chapterId, cells: [], severities: ['blocker', 'major', 'minor'],
    categories: ['naming', 'ai_style'],
    category_status: ['naming', 'ai_style'].map(category => ({
      category, checked: false, reason: '负责这一类的审校这一章还没跑过。',
    })),
    has_any_run: false, message: '这一章还没跑过任何审校，所以每一格都是「没查过」。',
  })),
  fetchThreePerspectiveReview: vi.fn(async () => ({
    chapter_id: 'c1', perspectives: [], message: '三个审校视角都还没跑过。',
  })),
  fetchAiStyleFindings: vi.fn(async () => ({
    chapter_id: 'c1', items: [], auto_fixable_count: 0, slot_bound: false,
    message: 'AI 味检测槽位还没有绑定模型，当前按降级运行，不产出整改项。',
  })),
  fetchForeshadowReminders: vi.fn(async () => ({
    project_id: 'p1', current_chapter: 1, lookahead: 10, items: [],
    overdue_count: 0, message: '以第 1 章为基准，未来 10 章内没有需要回收的伏笔。',
  })),
  fetchNarrativeLineStatus: vi.fn(async () => ({
    lines: [],
    health: {
      project_id: 'p1', current_chapter: 1, alerts: [],
      message: '当前没有停滞的进行中叙事线。',
    },
  })),
  fetchLatestContextSources: vi.fn(async () => null),
  fetchStoryHealth: vi.fn(async () => ({
    project_id: 'p1', is_model_generated: false, open_conflicts: 0,
    open_blocker_conflicts: 0, committed_chapters: 0, total_chapters: 0,
    committed_words: 0, active_assertions: 0, pending_proposals: 0,
    unresolved_findings: {}, stalled_line_count: 0, overdue_foreshadow_count: 0,
    recent_metrics: [], attention_items: [],
    message: '还没有已提交的章节，健康统计暂时只能反映设定与提案。',
  })),
  fetchUsageSummary: vi.fn(async () => ({
    project_id: null, run_count: 0, input_tokens: 0, output_tokens: 0,
    cached_tokens: 0, total_tokens: 0, cost: 0, retry_count: 0, failed_runs: 0,
    runs_without_cost: 0, cost_is_partial: false, first_run_at: null,
    last_run_at: null, by_agent: [], by_day: [], recent_runs: [],
    message: '还没有模型调用记录。',
  })),
  fetchJobs: vi.fn(async () => ({ items: [], total: 0, limit: 50, offset: 0 })),
  pauseJob: vi.fn(), resumeJob: vi.fn(), cancelJob: vi.fn(),
  // 导出与还原点覆盖层要用。
  exportProject: vi.fn(), inspectArchive: vi.fn(), importArchive: vi.fn(),
  createRestorePoint: vi.fn(), listRestorePoints: vi.fn(async () => []),
  verifyRestorePoint: vi.fn(), restoreBackup: vi.fn(),
}));

vi.mock('@/services/chapterClient', () => ({
  getChapter: vi.fn(async (id: string) => ({
    chapter_id: id, project_id: 'p1', title: '起风了',
    content: '', draft_content: '', status: 'drafting', word_count: 0,
  })),
  saveChapterDraft: vi.fn(async () => ({})),
  saveChapterTitle: vi.fn(async () => ({})),
}));
vi.mock('@/services/chapterContextClient', () => ({
  fetchChapterContext: vi.fn(async () => chapterContextStub()),
}));
vi.mock('@/services/chatClient', () => ({
  listSessions: vi.fn(async () => []), createSession: vi.fn(), deleteSession: vi.fn(),
  listMessages: vi.fn(async () => []), sendMessage: vi.fn(), streamMessages: vi.fn(),
  confirmAction: vi.fn(), rejectAction: vi.fn(), executeAction: vi.fn(),
}));
vi.mock('@/services/contextClient', () => ({
  fetchLatestContextPacket: vi.fn(async () => null),
}));
vi.mock('@/services/promptsClient', () => ({
  listPrompts: vi.fn(async () => []), getPrompt: vi.fn(), getVersion: vi.fn(),
  createVersion: vi.fn(), setCurrentVersion: vi.fn(),
}));
vi.mock('@/services/wizardClient', () => ({
  getJob: vi.fn(), listUnfinishedJobs: vi.fn(async () => []), streamJob: vi.fn(),
  pauseJob: vi.fn(), resumeJob: vi.fn(), cancelJob: vi.fn(), rerunNode: vi.fn(),
  generateBlueprint: vi.fn(), saveBlueprint: vi.fn(), generateChapter: vi.fn(),
  getFindings: vi.fn(), getCandidates: vi.fn(), selectCandidate: vi.fn(),
}));
vi.mock('@/services/phase8Client', () => ({
  fetchCraftReference: vi.fn(async () => null), saveCraftReference: vi.fn(),
  fetchStyleProfile: vi.fn(async () => null), distillStyleProfile: vi.fn(),
  fetchRevisionPatches: vi.fn(async () => ({ items: [], message: null })),
  confirmRevisionPatch: vi.fn(), rejectRevisionPatch: vi.fn(),
}));
vi.mock('@/services/chapterVersionClient', async () => {
  // 手稿区的版本下拉要取版本列表。VERSION_SOURCE_LABELS 是纯常量表，
  // 保留真实实现，否则本文件要复制一份文案，而它正是在查文案残留。
  const real = await import('@/services/chapterVersionClient');
  return {
    ...real,
    fetchChapterVersions: vi.fn(async () => []),
    fetchChapterVersion: vi.fn(),
    fetchChapterDiff: vi.fn(),
  };
});
vi.mock('@/services/phase9Client', () => ({
  prepareCommit: vi.fn(async () => null), commitChapter: vi.fn(),
  markConflictIntentional: vi.fn(), fetchPostcommitTasks: vi.fn(async () => []),
  runPostcommitTasks: vi.fn(), retryPostcommitTask: vi.fn(),
}));
vi.mock('@/services/modelsClient', () => ({
  listProviders: vi.fn(async () => []), createProvider: vi.fn(), updateProvider: vi.fn(),
  deleteProvider: vi.fn(), testProvider: vi.fn(), discoverModels: vi.fn(),
  listDiscoveredModels: vi.fn(async () => []), listModels: vi.fn(async () => []),
  createModel: vi.fn(), updateModel: vi.fn(), deleteModel: vi.fn(),
  listCapabilityBindings: vi.fn(async () => []), bindCapabilitySlot: vi.fn(),
  listAgents: vi.fn(async () => []), bindAgent: vi.fn(),
  getReadiness: vi.fn(async () => null),
}));

/** 禁止出现在生产 UI 的模式。轮次编号与将来时承诺各占一类。 */
const FORBIDDEN = [
  /W3[0-9]\s*实现/,
  /将读取/,
  /将展示/,
  /将在/,
  /本轮已在/,
  /本轮临时/,
];

const layout: LayoutController = {
  layout: DEFAULT_LAYOUT,
  setWidth: vi.fn(), nudgeWidth: vi.fn(), toggleCollapsed: vi.fn(),
  setDockMode: vi.fn(), toggleFocusMode: vi.fn(),
};
const theme: ThemeController = {
  mode: 'dark', theme: 'dark', setTheme: vi.fn(), toggleTheme: vi.fn(),
};
const readiness: ReadinessController = {
  readiness: {
    ready: false,
    unbound_required_slots: ['creative_longform'],
    unbound_optional_slots: ['ai_style_detection'],
    blocked_features: ['章节正文生成'],
    degraded_features: ['AI 味检测'],
    provider_issues: [],
  },
  loading: false, error: null, refresh: vi.fn(async () => {}),
};
const cloudTransmission: CloudTransmissionConsentController = {
  consented: false, grant: vi.fn(), revoke: vi.fn(),
};

function createOperation(): OperationController {
  return {
    operation: { status: 'idle', label: null, error: null, notice: null, cancellable: false },
    entries: [], busy: false, run: vi.fn(), cancel: vi.fn(),
    beginBusy: vi.fn(), endBusy: vi.fn(), reportNotice: vi.fn(),
    reportError: vi.fn(), clearConsole: vi.fn(),
  } as unknown as OperationController;
}

/** 树里有一卷一章，让卷章树、纸面、坞都渲染出真实内容而不是空态。 */
const TREE = [volumeStub({ volume_id: 'v1', volume_number: 1, title: '开篇' }, [
  chapterStub({ chapter_id: 'chapter-1', chapter_number: 1, title: '起风了' }),
])];

function renderShell(options: {
  overlay?: OverlayView | null;
  dockMode?: 'assistant' | 'inspector';
} = {}) {
  const { overlay = null, dockMode = 'assistant' } = options;
  return render(<DesktopShell
    projectId="project-1"
    chapterId="chapter-1"
    onProjectIdChange={vi.fn()}
    onChapterIdChange={vi.fn()}
    novelTree={novelTreeStub({
      projects: [projectStub({ project_id: 'project-1', title: '长夜将至' })],
      tree: TREE,
    })}
    overlay={overlay}
    onOverlayChange={vi.fn()}
    sidecarStatus="ready"
    sidecarVersion="1.0.0"
    sidecarError={null}
    onRecheck={vi.fn()}
    layout={{ ...layout, layout: { ...DEFAULT_LAYOUT, dockMode } }}
    theme={theme}
    operation={createOperation()}
    readiness={readiness}
    cloudTransmission={cloudTransmission}
    studioProviderType="anthropic"
    onRefreshStudioProvider={vi.fn(async () => {})}
    activeModelName="some-wire-model-id"
    onGoHome={vi.fn()}
    createProjectRequested={false}
    onCreateProjectHandled={vi.fn()}
    onRequestCreateProject={vi.fn()}
    paletteRequested={false}
    onPaletteHandled={vi.fn()}
    topBarStats={topBarStatsStub()}
  />);
}

function assertClean(container: HTMLElement, label: string) {
  const text = container.textContent ?? '';
  for (const pattern of FORBIDDEN) {
    expect(text, `${label} 仍含开发残留 ${pattern}`).not.toMatch(pattern);
  }
}

/**
 * 断言之前先确认这一屏真的渲染出了内容。
 *
 * 「没有残留文案」在整个组件渲染失败、什么都没画出来时同样成立。
 * 所以每条用例都要先有一个正面锚点，否则守卫会在最需要它的时候静默通过。
 */
function assertRendered(container: HTMLElement, label: string) {
  const text = (container.textContent ?? '').trim();
  expect(text.length, `${label} 什么都没渲染出来，这条断言等于空转`).toBeGreaterThan(20);
}

beforeEach(() => {
  window.localStorage.clear();
});

describe('生产 UI 无开发残留文案', () => {
  it('常驻三栏与状态线', async () => {
    const { container } = renderShell();
    // 等章节聚合数据落地，否则断言的是骨架屏而不是最终文案。
    await waitFor(() => expect(screen.getByText('本章出场')).toBeTruthy());
    assertRendered(container, '常驻三栏');
    assertClean(container, '常驻三栏');
  });

  it('顶栏两个浮层展开后', async () => {
    const user = userEvent.setup();
    const { container } = renderShell();
    await waitFor(() => expect(screen.getByText('本章出场')).toBeTruthy());

    await user.click(screen.getByLabelText('切换项目与章节'));
    assertRendered(container, '顶栏项目浮层');
    assertClean(container, '顶栏项目浮层');

    // 后端状态是顶栏胶囊组里的第一枚，点它展开详情浮层。
    const summary = container.querySelector('.status-pill');
    if (summary === null) throw new Error('未找到后端状态胶囊。');
    await user.click(summary);
    // 状态详情浮层里那三个状态灯必须真的在，否则这一屏没被覆盖到。
    expect(container.querySelectorAll('.status-chip').length).toBeGreaterThan(0);
    assertClean(container, '顶栏状态详情浮层');
  });

  it('AI 坞的更多操作菜单展开后', async () => {
    const user = userEvent.setup();
    const { container } = renderShell();
    await waitFor(() => expect(screen.getByRole('button', { name: '历史会话' })).toBeTruthy());

    await user.click(screen.getByLabelText('更多操作'));
    expect(screen.getByRole('button', { name: '导出这个会话' })).toBeTruthy();
    assertClean(container, 'AI 坞菜单');
  });

  it('右坞审阅模式八块面板全部展开后', async () => {
    const user = userEvent.setup();
    const { container } = renderShell({ dockMode: 'inspector' });
    await screen.findByRole('button', { name: '确认本章正文与设定' });

    // 默认仅展开本章审校意见，其余七块必须真实点开，才能扫描到正常内容。
    const dock = container.querySelector('.right-pane') as HTMLElement;
    expect(within(dock).getByRole('button', { name: /本章审校意见/ })
      .getAttribute('aria-expanded')).toBe('true');
    for (const label of [
      '审稿来源与历史视角', '文风规则与统计', '伏笔提醒', '叙事线状态', '上下文来源', '故事健康', '状态矩阵',
    ]) {
      const toggle = within(dock).getByRole('button', { name: new RegExp(label) });
      expect(toggle.getAttribute('aria-expanded')).toBe('false');
      await user.click(toggle);
      expect(toggle.getAttribute('aria-expanded')).toBe('true');
    }
    // 等异步取数落地，否则断言的是加载态而不是最终文案。
    await waitFor(() => expect(
      screen.getByText('还没有已提交的章节，健康统计暂时只能反映设定与提案。'),
    ).toBeTruthy());
    await within(dock).findByRole('table', { name: /按严重度与类别统计的审校意见/ });
    assertClean(container, '右坞审阅模式');
  });

  it('手稿区排版浮层展开后', async () => {
    const user = userEvent.setup();
    const { container } = renderShell();
    await waitFor(() => expect(screen.getByLabelText('章节草稿')).toBeTruthy());

    await user.click(screen.getByLabelText('排版设置'));
    expect(screen.getByLabelText('字号')).toBeTruthy();
    assertClean(container, '排版浮层');
  });

  it('命令面板打开后', async () => {
    const user = userEvent.setup();
    const { container } = renderShell();
    await user.keyboard('{Control>}k{/Control}');
    const dialog = await screen.findByRole('dialog', { name: '命令面板' });
    assertRendered(dialog, '命令面板');
    assertClean(container, '命令面板');
  });

  // 十一个覆盖层逐个过一遍。用 OVERLAY_TITLES 的键而不是手写清单：
  // 新增覆盖层时这条用例自动跟着覆盖，不会漏。
  it.each(Object.keys(OVERLAY_TITLES) as OverlayView[])(
    '覆盖层「%s」不显示轮次标签或将来时占位',
    async view => {
      const { container } = renderShell({ overlay: view });
      // 覆盖层内容异步取数，等它落地；取不到内容的覆盖层至少要有标题。
      await waitFor(() => {
        assertRendered(container, `覆盖层 ${view}`);
      });
      assertClean(container, `覆盖层 ${OVERLAY_TITLES[view]}`);
    },
  );
});
