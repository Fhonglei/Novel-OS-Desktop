/**
 * 「上次停在哪」在 App 这一层的接线测试。
 *
 * `useLastPlace` 自己的单元测试锁的是解析与校验逻辑。这里守的是另一件事：
 * 那个判断结果有没有真的落到用户看得见的位置上。判断对了但线断了，
 * 用户看到的仍然是每次都从首页开始。
 *
 * 单独一个文件而不是塞进 App.test.tsx：那个文件的每一处挂载都显式传
 * `initialPlace="workspace"`（它测的是发送门禁），而恢复功能正是被这个入参
 * 关掉的。混在一起会让两组用例互相干扰。
 */

import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { App } from '@/app/App';
import { LAST_PLACE_STORAGE_KEY } from '@/hooks/useLastPlace';
import { fetchDashboard } from '@/services/dashboardClient';

vi.mock('@/features/phase8/Phase8Workspace', () => ({ Phase8Workspace: () => null }));
vi.mock('@/features/phase9/CanonConfirmPanel', () => ({ CanonConfirmPanel: () => null }));
vi.mock('@/features/settings/ModelSettingsPanel', () => ({ ModelSettingsPanel: () => null }));
vi.mock('@/stores/sidecarStore', () => ({
  useSidecarStore: () => ({
    status: 'ready', health: { version: '1.0.0' }, errorMessage: null, checkHealth: vi.fn(),
  }),
}));
vi.mock('@/services/novelClient', () => ({
  listProjects: vi.fn(async () => [
    { project_id: 'p1', title: '项目一', volume_count: 0, chapter_count: 0 },
  ]),
  createProject: vi.fn(),
  listVolumes: vi.fn(async () => []),
  createVolume: vi.fn(),
  listChapters: vi.fn(async () => []),
  createChapter: vi.fn(),
  loadVolumeTree: vi.fn(async () => []),
}));
vi.mock('@/services/chatClient', () => ({
  confirmAction: vi.fn(), createSession: vi.fn(), deleteSession: vi.fn(),
  executeAction: vi.fn(), listMessages: vi.fn(async () => []),
  listSessions: vi.fn(async () => []), rejectAction: vi.fn(),
  sendMessage: vi.fn(), streamMessages: vi.fn(),
}));
vi.mock('@/services/modelsClient', () => ({ listAgents: vi.fn(async () => []) }));
/*
 * 首页要真的渲染出来（这一组用例的断言就落在它在不在），所以驾驶舱数据必须给。
 * 给空项目列表：这一组测的是「落在哪个位置」，项目卡片的内容与它无关。
 */
vi.mock('@/services/dashboardClient', () => ({
  fetchDashboard: vi.fn(async () => ({
    projects: [],
    suggested_project_id: null,
    suggested_chapter_id: null,
    suggested_chapter_label: null,
    tasks: [],
    readiness: {
      ready: true, unbound_required_count: 0, unbound_optional_count: 0, message: '已就绪',
    },
    today_words_total: 0,
    today_run_count: 0,
    today_cost: 0,
    today_cost_is_partial: false,
    message: '',
  })),
}));

/** 首页独有的标题。工作区里没有它，所以拿它区分两个位置。 */
const HOME_TITLE = '欢迎使用 AI 小说创作工作台';

function store(projectId: string, chapterId = ''): void {
  window.localStorage.setItem(
    LAST_PLACE_STORAGE_KEY,
    JSON.stringify({ place: 'workspace', projectId, chapterId }),
  );
}

describe('上次停在哪', () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.clearAllMocks();
  });

  it('存的项目还在，启动后直接落到工作区', async () => {
    store('p1', 'c1');
    render(<App />);
    await waitFor(() => {
      expect(screen.queryByText(HOME_TITLE)).toBeNull();
    });
  });

  it('存的项目已经不在了，留在首页', async () => {
    /*
      不是「恢复到一个空工作区」：空工作区在用户眼里等于书稿没了。
      首页只是多点两下，两种失败的代价差得很远。
    */
    store('p-已删除', 'c1');
    render(<App />);
    // 等项目列表落地，确保判断真的跑过了——否则这条断言只是「还没来得及跳」。
    await screen.findByText(HOME_TITLE);
    await waitFor(() => {
      expect(screen.queryByLabelText('切换项目与章节')).not.toBeNull();
    });
    expect(screen.queryByText(HOME_TITLE)).not.toBeNull();
  });

  it('没存过位置时留在首页', async () => {
    render(<App />);
    await screen.findByText(HOME_TITLE);
    expect(screen.queryByText(HOME_TITLE)).not.toBeNull();
  });

  it('显式给了落地位置就不看存值', async () => {
    /*
      注入优先于存值。不给这条出口，任何一个写过存储的用例都会污染后面所有
      用例的落地位置，而那种失败看起来像被测组件自己在乱跳。
    */
    store('p1', 'c1');
    render(<App initialPlace="home" />);
    await screen.findByText(HOME_TITLE);
    expect(screen.queryByText(HOME_TITLE)).not.toBeNull();
  });
});

/*
 * 借用本文件的 App 层 mock 台架：这一组守的是同一形状的缺陷——判断对了但
 * 线断了，用户看到的是控件说了一件没发生的事。
 */
describe('首页放大镜打开命令面板', () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.clearAllMocks();
  });

  /**
   * 原先这里只做了 `setPlace('workspace')`：点下去进了工作区，面板不开。
   * 而按钮的 aria-label 与 tooltip 都写着「命令面板 Ctrl+K」。
   *
   * 断言落在面板的内容上（命令项文字），不落在「离开了首页」——后者在只换页
   * 的旧实现下同样成立，那样这条测试就守不住任何东西。
   */
  it('点了之后进工作区并且面板真的开着', async () => {
    render(<App initialPlace="home" />);
    await screen.findByText(HOME_TITLE);

    const search = screen.getByLabelText('命令面板 Ctrl+K');
    search.click();

    // 面板里的命令项。选一个不依赖项目数据的界面类命令。
    await screen.findByText('专注模式');
  });
});

/*
 * 顶栏有两个渲染点：首页分支里的那个，与工作区分支里 DesktopShell 渲染的那个。
 * 树里位置不同，所以切 place 会让顶栏卸载重挂。统计 hook 原先在 TopBar 内部，
 * 于是每切一次就重拉一遍 dashboard 与 usage——而 dashboard 要扫全部项目。
 */
describe('切换首页与工作区不重拉顶栏统计', () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.clearAllMocks();
  });

  it('来回切一轮，跨项目的 dashboard 只拉一次', async () => {
    render(<App initialPlace="home" />);
    await screen.findByText(HOME_TITLE);

    /*
     * 首页自己也拉一次 dashboard（驾驶舱要项目卡片），与顶栏统计那次是两件事。
     * 所以基线取「进工作区之前的次数」，断言的是切换本身有没有新增，
     * 而不是一个写死的总数——写死总数会把首页那次也锁进断言里。
     */
    const baseline = vi.mocked(fetchDashboard).mock.calls.length;

    // 进工作区：首页的顶栏卸载，DesktopShell 里的顶栏挂上。
    screen.getByLabelText('命令面板 Ctrl+K').click();
    await screen.findByText('专注模式');

    // 回首页：反向再来一次。
    screen.getByLabelText('回首页').click();
    await screen.findByText(HOME_TITLE);

    /*
     * 首页重新挂载会让 HomeDashboard 再拉一次（那是它自己的数据，本条不管）。
     * 顶栏统计不该贡献任何新增，所以允许的新增上限就是 HomeDashboard 那一次。
     */
    await waitFor(() => expect(screen.queryByText(HOME_TITLE)).not.toBeNull());
    const added = vi.mocked(fetchDashboard).mock.calls.length - baseline;
    expect(added).toBeLessThanOrEqual(1);
  });
});
