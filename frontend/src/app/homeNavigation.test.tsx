import { useEffect, useState } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { App } from '@/app/App';
import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { LAST_PLACE_STORAGE_KEY } from '@/hooks/useLastPlace';
import { fetchDashboard } from '@/services/dashboardClient';
import { getJob } from '@/services/wizardClient';
import { chapterContextStub } from '@/test/chapterContextFixture';
import { topBarStatsStub } from '@/test/topBarStatsFixture';
import type { AssetProposalTarget } from '@/types/assetProposal';
import type { DashboardProjectCard, DashboardResponse, DashboardTask } from '@/types/dashboard';
import type { SettingsFocus } from '@/types/ui';

const { saveBeforeLeave } = vi.hoisted(() => ({ saveBeforeLeave: vi.fn(async () => true) }));

vi.mock('@/stores/sidecarStore', () => ({
  useSidecarStore: () => ({ status: 'ready', health: { version: 'test' }, errorMessage: null, checkHealth: vi.fn() }),
}));
vi.mock('@/hooks/useActiveModel', () => ({
  useActiveModel: () => ({ wireModelId: '本地模型', providerType: 'local', loading: false, error: null, refresh: vi.fn() }),
}));
vi.mock('@/hooks/useReadiness', () => ({
  useReadiness: () => ({
    readiness: { ready: true, unbound_required_slots: [], unbound_optional_slots: [], blocked_features: [], degraded_features: [], provider_issues: [] },
    loading: false, error: null, refresh: vi.fn(),
  }),
}));
vi.mock('@/hooks/useCloudTransmissionConsent', () => ({
  useCloudTransmissionConsent: () => ({ consented: true, grant: vi.fn(), revoke: vi.fn() }),
}));
vi.mock('@/hooks/useTopBarStats', () => ({ useTopBarStats: () => topBarStatsStub() }));
vi.mock('@/services/dashboardClient', () => ({ fetchDashboard: vi.fn() }));
vi.mock('@/services/wizardClient', () => ({ getJob: vi.fn() }));
vi.mock('@/services/novelClient', () => ({
  listProjects: vi.fn(async () => [
    { project_id: 'p1', title: '项目一', volume_count: 1, chapter_count: 2 },
    { project_id: 'p2', title: '项目二', volume_count: 1, chapter_count: 1 },
  ]),
  loadVolumeTree: vi.fn(async (projectId: string) => [{
    volume: { volume_id: `v-${projectId}`, project_id: projectId, volume_number: 1, title: '第一卷', chapter_count: 2 },
    chapters: (projectId === 'p1' ? [1, 5] : [2]).map(number => ({
      chapter_id: projectId === 'p1' ? `c${number}` : 'c-p2', volume_id: `v-${projectId}`,
      chapter_number: number, title: `章节${number}`, status: 'drafting', word_count: 100, has_draft: true,
    })),
  }]),
  createProject: vi.fn(), createVolume: vi.fn(), createChapter: vi.fn(), listVolumes: vi.fn(), listChapters: vi.fn(),
}));
vi.mock('@/services/chapterContextClient', () => ({
  fetchChapterContext: vi.fn(async () => chapterContextStub()),
}));

// 保留 App、外壳、覆盖层路由与章节上下文，末端面板只展示它实际收到的对象。
vi.mock('@/features/manuscript/ManuscriptPane', () => ({
  ManuscriptPane: ({ onOpenWizard }: { onOpenWizard: () => void }) => {
    const chapter = useChapterContext();
    const [saveGateReady, setSaveGateReady] = useState(false);
    useEffect(() => {
      const unregister = chapter.registerFlush(saveBeforeLeave);
      setSaveGateReady(true);
      return unregister;
    }, [chapter.registerFlush]);
    return <div data-testid="manuscript-save-gate" data-ready={saveGateReady}><p>编辑中的章节：{chapter.activeChapterId || '未选择'}</p>
      <button onClick={onOpenWizard}>普通打开向导</button></div>;
  },
}));
vi.mock('@/features/dock/AiDock', () => ({ AiDock: () => null }));
vi.mock('@/features/dock/ContextDock', () => ({ ContextDock: () => null }));
vi.mock('@/features/dock/EditorialDock', () => ({ EditorialDock: () => null }));
vi.mock('@/features/dock/ReviewDock', () => ({ ReviewDock: () => null }));
vi.mock('@/features/dock/LogDock', () => ({ LogDock: () => null }));
vi.mock('@/layouts/LeftRail', () => ({ LeftRail: () => null }));
vi.mock('@/features/wizard/ChapterWizard', () => ({
  ChapterWizard: ({ projectId, chapterId, initialJobId, onOpenSettings, onEditDraft }: {
    projectId: string; chapterId: string; initialJobId?: string;
    onOpenSettings: (focus: SettingsFocus) => void; onEditDraft: () => void;
  }) => <div>
    <p>向导对象：{projectId}/{chapterId}/{initialJobId ?? '自动恢复'}</p>
    <button onClick={() => onOpenSettings('assignment')}>配置当前任务模型</button>
    <button onClick={onEditDraft}>返回正文</button>
  </div>,
}));
vi.mock('@/features/settings/ModelSettingsPanel', () => ({ ModelSettingsPanel: () => <p>模型配置内容</p> }));
vi.mock('@/features/browser/AssetProposalsPanel', () => ({
  AssetProposalsPanel: ({ projectId, target }: { projectId: string; target: AssetProposalTarget | null }) =>
    <p>设定候选范围：{projectId}/{target?.assetId ?? target?.importSessionId ?? '全部候选'}</p>,
}));
vi.mock('@/features/phase9/CanonConfirmPanel', () => ({
  CanonConfirmPanel: ({ projectId }: { projectId: string }) => <p>正文与记忆确认作品：{projectId}</p>,
}));
vi.mock('@/features/console/ConsoleOverlay', () => ({
  ConsoleOverlay: ({ projectId }: { projectId: string }) => <p>后台任务作品：{projectId}</p>,
}));
vi.mock('@/features/stats/StatsPanel', () => ({
  StatsPanel: ({ onOpenWizard }: { onOpenWizard?: () => void }) =>
    <button onClick={onOpenWizard}>统计页写第一章</button>,
}));

function card(projectId: string, title: string): DashboardProjectCard {
  return {
    project_id: projectId, title, genre: '玄幻', committed_words: 100, target_total_words: null,
    progress_ratio: null, chapter_count: 2, committed_chapter_count: 0, volume_count: 1,
    today_words: 0, today_words_note: null, overdue_foreshadow_count: 0, pending_foreshadow_count: 0,
    pending_proposal_count: 0, unapplied_memory_patch_count: 0, unresolved_findings: {},
    last_activity_at: null, updated_at: '2026-09-11T00:00:00Z',
  };
}

function dashboard(overrides: Partial<DashboardResponse> = {}): DashboardResponse {
  return {
    projects: [card('p1', '项目一'), card('p2', '项目二')],
    suggested_project_id: 'p1', suggested_chapter_id: 'c1', suggested_chapter_label: '第 1 章 章节1',
    tasks: [], readiness: { ready: true, unbound_required_count: 0, unbound_optional_count: 0, message: '已就绪' },
    today_words_total: 0, today_run_count: 0, today_cost: 0, today_cost_is_partial: false, message: '',
    ...overrides,
  };
}

function task(jobId: string, overrides: Partial<DashboardTask> = {}): DashboardTask {
  return {
    kind: 'job', ref_id: jobId, project_id: 'p1', chapter_id: 'c1', label: `处理任务 ${jobId}`,
    status: 'awaiting_user', needs_user: true, updated_at: '2026-09-11T00:00:00Z', ...overrides,
  };
}

function rememberPlace(projectId: string, chapterId: string) {
  window.localStorage.setItem(LAST_PLACE_STORAGE_KEY, JSON.stringify({ place: 'workspace', projectId, chapterId }));
}

async function backHome() {
  fireEvent.click(screen.getByRole('button', { name: '回首页' }));
  await screen.findByText(/项目驾驶舱/);
}

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  saveBeforeLeave.mockReset().mockResolvedValue(true);
  vi.mocked(fetchDashboard).mockReset().mockResolvedValue(dashboard());
  vi.mocked(getJob).mockReset().mockImplementation(async jobId => ({
    job_id: jobId, project_id: 'p1', chapter_id: 'c1', job_type: 'chapter_generate',
    status: 'awaiting_user', current_node: 'human_review', progress_note: null,
  }));
});

describe('首页到工作区的真实导航接线', () => {
  it('同一章的两个待办分别将具体任务传到向导，不按最新任务替换', async () => {
    vi.mocked(fetchDashboard).mockResolvedValue(dashboard({ tasks: [task('old-job'), task('new-job', { status: 'failed' })] }));
    render(<App initialPlace="home" />);
    fireEvent.click(await screen.findByText('处理任务 old-job'));
    await screen.findByText('向导对象：p1/c1/old-job');
    await backHome();
    fireEvent.click(screen.getByText('处理任务 new-job'));
    await screen.findByText('向导对象：p1/c1/new-job');
  });

  it('跨作品任务一起切换作品、章节和任务身份', async () => {
    vi.mocked(fetchDashboard).mockResolvedValue(dashboard({ tasks: [task('p2-job', { project_id: 'p2', chapter_id: 'c-p2' })] }));
    vi.mocked(getJob).mockResolvedValue({
      job_id: 'p2-job', project_id: 'p2', chapter_id: 'c-p2', job_type: 'chapter_review',
      status: 'paused', current_node: 'review', progress_note: null,
    });
    render(<App initialPlace="home" />);
    fireEvent.click(await screen.findByText('处理任务 p2-job'));
    await screen.findByText('向导对象：p2/c-p2/p2-job');
    expect(screen.getByText('编辑中的章节：c-p2')).toBeTruthy();
  });

  it('从指定任务去配置再返回，保留任务；关闭后普通打开不携带旧目标', async () => {
    vi.mocked(fetchDashboard).mockResolvedValue(dashboard({ tasks: [task('old-job')] }));
    render(<App initialPlace="home" />);
    fireEvent.click(await screen.findByText('处理任务 old-job'));
    await screen.findByText('向导对象：p1/c1/old-job');
    fireEvent.click(screen.getByRole('button', { name: '配置当前任务模型' }));
    await screen.findByText('模型配置内容');
    fireEvent.click(screen.getByRole('button', { name: /返回.*向导/ }));
    await screen.findByText('向导对象：p1/c1/old-job');
    fireEvent.click(screen.getByRole('button', { name: '返回正文' }));
    fireEvent.click(screen.getByRole('button', { name: '普通打开向导' }));
    await screen.findByText('向导对象：p1/c1/自动恢复');
  });

  it('带任务回首页后继续创作，旧任务不会跟随普通向导入口', async () => {
    vi.mocked(fetchDashboard).mockResolvedValue(dashboard({ tasks: [task('old-job')] }));
    render(<App initialPlace="home" />);
    fireEvent.click(await screen.findByText('处理任务 old-job'));
    await screen.findByText('向导对象：p1/c1/old-job');
    await backHome();
    fireEvent.click(screen.getByRole('button', { name: '继续创作' }));
    await screen.findByRole('button', { name: '普通打开向导' });
    expect(screen.queryByText(/向导对象/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '普通打开向导' }));
    await screen.findByText('向导对象：p1/c1/自动恢复');
  });

  it('从旧任务进入数据统计后，写第一章不会携带旧任务', async () => {
    vi.mocked(fetchDashboard).mockResolvedValue(dashboard({ tasks: [task('old-job')] }));
    render(<App initialPlace="home" />);
    fireEvent.click(await screen.findByText('处理任务 old-job'));
    await screen.findByText('向导对象：p1/c1/old-job');

    fireEvent.click(screen.getByRole('button', { name: '数据统计' }));
    await screen.findByRole('button', { name: '统计页写第一章' });
    fireEvent.click(screen.getByRole('button', { name: '统计页写第一章' }));

    await screen.findByText('向导对象：p1/c1/自动恢复');
  });

  it.each([['p1', 'c5', '项目一'], ['p2', 'c-p2', '项目二']])(
    '返回首页后继续 %s 的上次有效章节 %s', async (projectId, chapterId, title) => {
      rememberPlace(projectId, chapterId);
      render(<App />);
      await screen.findByText(`编辑中的章节：${chapterId}`);
      await backHome();
      await screen.findByRole('heading', { name: `《${title}》`, level: 1 });
      fireEvent.click(screen.getByRole('button', { name: '继续创作' }));
      await screen.findByText(`编辑中的章节：${chapterId}`);
    },
  );

  it('已失效的章节不会再次作为继续创作目标，改用后端建议', async () => {
    rememberPlace('p1', 'deleted-chapter');
    render(<App />);
    await screen.findByText('编辑中的章节：未选择');
    await backHome();
    fireEvent.click(screen.getByRole('button', { name: '继续创作' }));
    await screen.findByText('编辑中的章节：c1');
  });

  it('回首页继续创作仍经过正文保存门禁', async () => {
    rememberPlace('p1', 'c5');
    saveBeforeLeave.mockResolvedValue(false);
    render(<App />);
    await screen.findByText('编辑中的章节：c5');
    // 章节文字先渲染，保存回调随后才由 effect 注册；先等门禁就绪再验证导航。
    await waitFor(() => expect(screen.getByTestId('manuscript-save-gate').getAttribute('data-ready')).toBe('true'));
    fireEvent.click(screen.getByRole('button', { name: '回首页' }));
    await waitFor(() => expect(saveBeforeLeave).toHaveBeenCalled());
    expect(screen.queryByText(/项目驾驶舱/)).toBeNull();
    expect(screen.getByText('编辑中的章节：c5')).toBeTruthy();
  });

  it('作品候选打开完整设定待确认范围，历史记忆仍进入正文确认页', async () => {
    vi.mocked(fetchDashboard).mockResolvedValue(dashboard({ projects: [{
      ...card('p1', '项目一'), pending_proposal_count: 4, unapplied_memory_patch_count: 2,
    }] }));
    render(<App initialPlace="home" />);
    fireEvent.click(await screen.findByText('4 条设定待确认'));
    await screen.findByText('设定候选范围：p1/全部候选');
    expect(screen.queryByText(/正文与记忆确认作品/)).toBeNull();
    await backHome();
    fireEvent.click(screen.getByText('2 份记忆更新一直没应用'));
    await screen.findByText('正文与记忆确认作品：p1');
  });
});
