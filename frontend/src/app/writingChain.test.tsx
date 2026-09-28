/**
 * 写作链路贯通测试（App 级，真实 state 流转）。
 *
 * ## 为什么必须有这个文件
 *
 * 单看组件层，每个组件各自都「通过」了。但用户实际卡住的地方在**连接处**：
 * 改版前没有任何组件能把 chapter_id 写进状态，所以中栏编辑器永远置灰。
 * 这类缺陷只有在 App 级用真实 state 与真实 hook 串起来才能暴露。
 *
 * ## 这条链在新架构里的路径
 *
 *   VolumeTree 点击章节
 *     → ChapterContextProvider.preview / open(chapterId)
 *     → displayChapterId
 *     → ManuscriptPane 可编辑
 *
 * 与改版前的两处实质差别，本文件逐条锁住：
 *
 * 1. **单击是预览，双击 / 回车才打开编辑**（学 VS Code）。预览态的纸只读。
 *    所以「点一下就能写」不再成立，「点一下能看，双击能写」才是被测行为。
 * 2. **没有「保存草稿」按钮**。改为空闲 1.2 秒自动存 + 失焦立即存 + Ctrl+S，
 *    保存状态显示在底部状态线。所以原先「点保存 → 看提示」换成
 *    「失焦 → 看状态线」，守的东西（内容真的被送进保存接口、失败时不丢字）
 *    一个没少。
 *
 * 仍需注意：本文件里的服务层是被 mock 掉的，**不产生 CORS 预检**。
 * 端到端连通性由 `backend/tests/test_cors_preflight.py` 与安装态实测负责，
 * 这两层不能互相替代（这正是第 11 节记录的、让缺陷长期漏过的机制）。
 */

import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { App } from '@/app/App';
import { getChapter, saveChapterDraft } from '@/services/chapterClient';
import { fetchChapterContext } from '@/services/chapterContextClient';
import {
  createChapter,
  createProject,
  createVolume,
  listProjects,
  loadVolumeTree,
} from '@/services/novelClient';
import { chapterContextStub } from '@/test/chapterContextFixture';
import {
  proseBox, proseReadOnly, proseValue, queryProseBox, setProse,
} from '@/test/proseSurface';

vi.mock('@/features/phase8/Phase8Workspace', () => ({ Phase8Workspace: () => null }));
vi.mock('@/features/phase9/CanonConfirmPanel', () => ({ CanonConfirmPanel: () => null }));
vi.mock('@/features/settings/ModelSettingsPanel', () => ({ ModelSettingsPanel: () => null }));

vi.mock('@/services/novelClient', () => ({
  listProjects: vi.fn(),
  createProject: vi.fn(),
  listVolumes: vi.fn(),
  createVolume: vi.fn(),
  listChapters: vi.fn(),
  createChapter: vi.fn(),
  loadVolumeTree: vi.fn(),
}));
vi.mock('@/services/chapterClient', () => ({
  getChapter: vi.fn(),
  saveChapterDraft: vi.fn(),
  saveChapterTitle: vi.fn(),
}));
vi.mock('@/services/chapterContextClient', () => ({
  fetchChapterContext: vi.fn(),
}));
vi.mock('@/services/chapterTaskClient', () => ({
  findLatestChapterTask: vi.fn(async () => null),
}));
/*
 * 手稿区现在还会取版本列表与修订补丁（版本下拉 + 正文标红）。
 * 不 mock 会走到真实 callSidecar，本文件的前提是服务层全部被替掉。
 * VERSION_SOURCE_LABELS 是纯常量表，保留真实实现，否则要在这里复制文案。
 */
vi.mock('@/services/chapterVersionClient', async () => {
  const real = await import('@/services/chapterVersionClient');
  return {
    ...real,
    fetchChapterVersions: vi.fn(async () => []),
    fetchChapterVersion: vi.fn(),
    fetchChapterDiff: vi.fn(),
  };
});
vi.mock('@/services/phase8Client', () => ({
  fetchRevisionPatches: vi.fn(async () => ({ items: [], message: null })),
  confirmRevisionPatch: vi.fn(),
  rejectRevisionPatch: vi.fn(),
  fetchCraftReference: vi.fn(),
  saveCraftReference: vi.fn(),
  fetchStyleProfile: vi.fn(),
  distillStyleProfile: vi.fn(),
}));
vi.mock('@/services/chatClient', () => ({
  confirmAction: vi.fn(), createSession: vi.fn(), deleteSession: vi.fn(),
  executeAction: vi.fn(), listMessages: vi.fn(async () => []),
  listSessions: vi.fn(async () => []), rejectAction: vi.fn(),
  sendMessage: vi.fn(), streamMessages: vi.fn(),
}));
vi.mock('@/services/modelsClient', () => ({
  getReadiness: vi.fn(async () => ({
    ready: true,
    unbound_required_slots: [],
    unbound_optional_slots: [],
    blocked_features: [],
    degraded_features: [],
    provider_issues: [],
  })),
  listAgents: vi.fn(async () => []),
}));
vi.mock('@/stores/sidecarStore', () => ({
  useSidecarStore: () => ({
    status: 'ready',
    health: { version: '0.1.0-phase0' },
    errorMessage: null,
    checkHealth: vi.fn(),
  }),
}));

const mockedListProjects = vi.mocked(listProjects);
const mockedLoadTree = vi.mocked(loadVolumeTree);
const mockedCreateProject = vi.mocked(createProject);
const mockedCreateVolume = vi.mocked(createVolume);
const mockedCreateChapter = vi.mocked(createChapter);
const mockedGetChapter = vi.mocked(getChapter);
const mockedSaveDraft = vi.mocked(saveChapterDraft);
const mockedFetchContext = vi.mocked(fetchChapterContext);

const PROJECT = { project_id: 'p1', title: '长夜将至', volume_count: 1, chapter_count: 2 };
const VOLUME = {
  volume_id: 'v1', project_id: 'p1', volume_number: 1, title: '开篇', chapter_count: 2,
};
const CHAPTER_ONE = {
  chapter_id: 'c1', volume_id: 'v1', chapter_number: 1, title: '起风了',
  status: 'drafting', word_count: 1200, has_draft: true,
};
const CHAPTER_TWO = {
  chapter_id: 'c2', volume_id: 'v1', chapter_number: 2, title: '入城',
  status: 'planned', word_count: 0, has_draft: false,
};

function chapterDetail(overrides: Record<string, unknown> = {}) {
  return {
    chapter_id: 'c1', project_id: 'p1', title: '起风了',
    content: '正式正文内容', draft_content: '草稿内容',
    status: 'drafting', word_count: 1200,
    // 乐观锁的 base。真实后端每次保存都会前进，测试给个常量就够——
    // 这里的 mock 保存从不真正比对它。
    updated_at: '2026-09-08T00:00:00+00:00',
    ...overrides,
  };
}

/*
 * 章节草稿编辑区。
 *
 * 正文层是 CodeMirror 6，不是 textarea，所以「中栏是否可用」看的是
 * `proseReadOnly()` 而不是 `.disabled`，取内容走 `proseValue()` 而不是
 * `.value`。这两件事收在 `@/test/proseSurface`。
 */

beforeEach(() => {
  vi.clearAllMocks();
  mockedListProjects.mockResolvedValue([PROJECT]);
  mockedLoadTree.mockResolvedValue([{ volume: VOLUME, chapters: [CHAPTER_ONE, CHAPTER_TWO] }]);
  mockedGetChapter.mockResolvedValue(chapterDetail());
  mockedSaveDraft.mockResolvedValue(chapterDetail());
  mockedFetchContext.mockImplementation(async (id: string) => chapterContextStub({
    identity: { ...chapterContextStub().identity, chapter_id: id },
  }));
});

/**
 * 打开顶栏的「切换项目与章节」浮层。
 *
 * 项目与章节选择器从常驻顶栏收进这个浮层。控件仍然存在、仍然可达、
 * 文案仍然逐字锁住，只是从常驻改成一次点击可达。
 */
async function openPicker(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  await user.click(screen.getByLabelText('切换项目与章节'));
}

/**
 * 把查询限定在项目浮层内。
 *
 * 「新建项目」这个名字在界面上有两处：顶栏浮层里一个，纸内空态里一个。
 * 不限定范围会撞在一起。限定的是**查询范围**，不是断言强度——
 * 浮层里取不到这个按钮照样会红。
 */
function pickerScope() {
  const select = screen.getByLabelText('选择项目');
  const popover = select.closest('.status-popover');
  if (popover === null) throw new Error('未找到项目与章节浮层。');
  return within(popover as HTMLElement);
}

/** 选中 p1 并等卷章树落地。 */
async function selectProject(
  user: ReturnType<typeof userEvent.setup>,
  projectId = 'p1',
): Promise<void> {
  await openPicker(user);
  await screen.findByRole('option', { name: '长夜将至' });
  await user.selectOptions(screen.getByLabelText('选择项目'), projectId);
  // 浮层收起，否则它盖在左栏卷章树上，后续点击会打到浮层。
  await user.keyboard('{Escape}');
}

/**
 * 左栏卷章树里的某一章。
 *
 * 必须限定在 `.tree-pane` 内。纸面空态「有章节但没选中」那一档也会渲染一枚
 * 「继续写 第 N 章 标题」（`ManuscriptPane` 的 `EmptySheet`），而本文件所有
 * 用例都从「选了项目、还没选章」出发——正是那一档。于是 `/第 1 章 起风了/`
 * 同时命中左栏那一行和纸面那枚续写钮，`getByRole` 直接报
 * Found multiple elements。
 *
 * 两枚钮确实是两个不同的控件（一个选章、一个续写），所以这里说清要哪一枚，
 * 而不是把断言放宽成 `getAllByRole()[0]`——那样左栏那一行整个消失时测试还会绿。
 * 同 `treeHeadScope` 的理由。
 */
function treePaneScope() {
  const pane = document.querySelector('.tree-pane');
  if (pane === null) throw new Error('未找到左栏卷章树。');
  return within(pane as HTMLElement);
}

function chapterRow(pattern: RegExp): HTMLElement {
  return treePaneScope().getByRole('button', { name: pattern });
}

/** 等卷章树把某一章渲染出来。选完项目后树是异步加载的。 */
function findChapterRow(pattern: RegExp): Promise<HTMLElement> {
  return waitFor(() => chapterRow(pattern));
}

/**
 * 卷章树标题栏里的 +。
 *
 * 「新建卷」这个可访问名同样有两处：标题栏的 + 与空态里的按钮。
 * K3 第 5 项验的是标题栏那个 +，所以限定在 `.tree-head` 内取。
 */
function treeHeadScope() {
  const head = document.querySelector('.tree-pane .tree-head');
  if (head === null) throw new Error('未找到卷章树标题栏。');
  return within(head as HTMLElement);
}

describe('写作链路：选项目 → 看卷章树 → 点开一章 → 编辑器可用', () => {
  it('初始未选项目时纸上没有可编辑正文，给的是动作而不是要求手输 UUID', async () => {
    const user = userEvent.setup();
    render(<App initialPlace="workspace" />);

    // 没有章节，正文编辑区整个不渲染——纸上是空态，不是一个置灰的输入框。
    await waitFor(() => expect(screen.getByText('还没有项目')).toBeTruthy());
    expect(queryProseBox()).toBeNull();
    // 空态给动作。改版前这里写「请先在左栏卷章树选择一章」，
    // 那是让用户去看另一个面板，而不是让他能在这里做点什么。
    expect(screen.getByRole('button', { name: '新建项目' })).toBeTruthy();
    expect(screen.queryByText(/请先在左栏卷章树选择一章/)).toBeNull();

    // 回归锁：要求用户手输内部 UUID 的裸输入框必须不存在。收起时与展开时都不能有。
    expect(screen.queryByPlaceholderText('project_id')).toBeNull();
    expect(screen.queryByPlaceholderText('chapter_id')).toBeNull();
    await openPicker(user);
    expect(screen.queryByPlaceholderText('project_id')).toBeNull();
    expect(screen.queryByPlaceholderText('chapter_id')).toBeNull();
    // 回归锁：这句话曾经是「请先填写 chapter_id。」
    expect(screen.queryByText('请先填写 chapter_id。')).toBeNull();

    // 未选章节时不该去请求章节内容。
    expect(mockedGetChapter).not.toHaveBeenCalled();
    expect(mockedFetchContext).not.toHaveBeenCalled();
  });

  it('选中项目后左栏卷章树出现真实卷与章', async () => {
    const user = userEvent.setup();
    render(<App initialPlace="workspace" />);
    await selectProject(user);

    await waitFor(() => expect(mockedLoadTree).toHaveBeenCalledWith('p1'));
    expect(await screen.findByText('第 1 卷 开篇')).toBeTruthy();
    expect(chapterRow(/第 1 章 起风了/)).toBeTruthy();
    expect(chapterRow(/第 2 章 入城/)).toBeTruthy();
  });

  it('单击左栏某章是预览：纸上出现该章内容，但只读', async () => {
    /*
     * 这一条是改版新增的行为，不是放宽。单击预览、双击编辑是刻意的
     * （学 VS Code），所以「单击之后纸仍只读」必须被锁住——否则
     * 下面那条「双击才可编辑」在单击也能编辑的实现下同样会通过。
     */
    const user = userEvent.setup();
    render(<App initialPlace="workspace" />);
    await selectProject(user);

    await user.click(await findChapterRow(/第 1 章 起风了/));

    await waitFor(() => expect(mockedGetChapter).toHaveBeenCalledWith('c1'));
    await waitFor(() => expect(proseValue()).toBe('草稿内容'));
    expect(proseReadOnly()).toBe(true);
    expect(screen.getByText(/^预览中 · /)).toBeTruthy();
    // 预览态给一条明确的出路，不是让用户猜怎么开始写。
    expect(screen.getByRole('button', { name: '开始编辑' })).toBeTruthy();
  });

  it('双击左栏某章后中栏由只读转为可编辑，并读到该章内容', async () => {
    const user = userEvent.setup();
    render(<App initialPlace="workspace" />);
    await selectProject(user);

    const row = await findChapterRow(/第 1 章 起风了/);
    // 双击前：纸上还没有正文编辑区。
    expect(queryProseBox()).toBeNull();

    await user.dblClick(row);

    // 双击后：真的按这一章的 id 去读，且编辑器可用。
    await waitFor(() => expect(mockedGetChapter).toHaveBeenCalledWith('c1'));
    await waitFor(() => expect(proseReadOnly()).toBe(false));
    expect(proseValue()).toBe('草稿内容');
    // 编辑态没有预览条。
    expect(screen.queryByText(/^预览中 · /)).toBeNull();
  });

  it('回车与双击等效，都能把一章打开成可编辑', async () => {
    const user = userEvent.setup();
    render(<App initialPlace="workspace" />);
    await selectProject(user);

    const row = await findChapterRow(/第 1 章 起风了/);
    row.focus();
    await user.keyboard('{Enter}');

    await waitFor(() => expect(mockedGetChapter).toHaveBeenCalledWith('c1'));
    await waitFor(() => expect(proseReadOnly()).toBe(false));
  });

  it('打开一章后能改字并把内容真的送进保存接口', async () => {
    const user = userEvent.setup();
    render(<App initialPlace="workspace" />);
    await selectProject(user);
    await user.dblClick(await findChapterRow(/第 1 章 起风了/));
    await waitFor(() => expect(proseReadOnly()).toBe(false));

    // 先聚焦再改内容：下面靠 tab 把焦点切走来触发失焦保存，
    // 而 setProse 走的是 view.dispatch，本身不带焦点。
    await user.click(proseBox());
    setProse('风从城门灌进来。');
    // 保存按钮已删。失焦是三条自动保存路径之一（另两条是空闲 1.2 秒与 Ctrl+S）。
    await user.tab();

    await waitFor(() => expect(mockedSaveDraft)
      .toHaveBeenCalledWith('c1', '风从城门灌进来。', '2026-09-08T00:00:00+00:00'));
    /*
     * 原断言是「草稿已保存；未写入正式正文。」这句提示随手动保存按钮一起下线，
     * 保存状态由纸顶与底部状态线同步承载。「草稿不是事实」这条原则没有变，
     * 这里同时锁住两处的已保存态和保存时间，不能让其中一处显示过期状态。
     */
    await waitFor(() => {
      const statuses = screen.getAllByText(/^已保存 \d{2}:\d{2}$/);
      expect(statuses).toHaveLength(2);
      expect(new Set(statuses.map(status => status.textContent)).size).toBe(1);
    });
  });

  it('换章时按新章的 id 重新读取', async () => {
    const user = userEvent.setup();
    render(<App initialPlace="workspace" />);
    await selectProject(user);
    await user.dblClick(await findChapterRow(/第 1 章 起风了/));
    await waitFor(() => expect(mockedGetChapter).toHaveBeenCalledWith('c1'));
    await waitFor(() => expect(proseReadOnly()).toBe(false));

    mockedGetChapter.mockResolvedValue(chapterDetail({
      chapter_id: 'c2', title: '入城', content: '', draft_content: null, word_count: 0,
    }));
    await user.dblClick(chapterRow(/第 2 章 入城/));

    await waitFor(() => expect(mockedGetChapter).toHaveBeenCalledWith('c2'));
    await waitFor(() => expect(proseValue()).toBe(''));
    expect(proseReadOnly()).toBe(false);
  });

  it('顶栏切换章节与左栏双击等效，都能让编辑器可用', async () => {
    const user = userEvent.setup();
    render(<App initialPlace="workspace" />);
    await selectProject(user);
    await screen.findByText('第 1 卷 开篇');

    mockedGetChapter.mockResolvedValue(chapterDetail({
      chapter_id: 'c2', title: '入城', content: '', draft_content: '第二章草稿', word_count: 0,
    }));
    await openPicker(user);
    await user.selectOptions(screen.getByLabelText('选择章节'), 'c2');

    await waitFor(() => expect(mockedGetChapter).toHaveBeenCalledWith('c2'));
    await waitFor(() => expect(proseReadOnly()).toBe(false));
    // 身份区常驻，用户随时看得到自己在哪一章。
    expect(screen.getByText('第 1 卷 · 第 2 章 入城')).toBeTruthy();
  });

  it('切换项目时清空章节选择，纸回到空态而不是继续显示上个项目的正文', async () => {
    const user = userEvent.setup();
    mockedListProjects.mockResolvedValue([
      PROJECT,
      { project_id: 'p2', title: '第二部', volume_count: 0, chapter_count: 0 },
    ]);
    render(<App initialPlace="workspace" />);
    await selectProject(user);
    await user.dblClick(await findChapterRow(/第 1 章 起风了/));
    await waitFor(() => expect(proseReadOnly()).toBe(false));

    mockedLoadTree.mockResolvedValue([]);
    await openPicker(user);
    await user.selectOptions(screen.getByLabelText('选择项目'), 'p2');

    // 上个项目的正文必须整块消失，不是留在那里置灰——留着比置灰更糟。
    await waitFor(() => expect(queryProseBox()).toBeNull());
    expect(screen.getByText('还没有章节')).toBeTruthy();
  });
});

describe('写作链路：空库冷启动也能走通', () => {
  it('纸内空态的「新建项目」真的能开出输入框，不是一个点了没反应的按钮', async () => {
    /*
     * 这条是修完缺陷之后补的锁。
     *
     * 缺陷原状：纸面那个「新建项目」接到 `onCreateVolume`，而新建卷的通路要求
     * 已选中项目，`VolumeTree` 在 `!projectId` 时提前返回，内联输入行永远不渲染。
     * 结果是：按钮可点、内部状态也变了、界面上什么都不会发生。
     *
     * 为什么组件级测试没拦住：`ManuscriptPane.test.tsx` 当时断言的是
     * 「回调被调用了」——回调接错地方照样算调用过。要拦住这类缺陷，
     * 断言必须落在「用户接下来能不能做下一步」上，也就是输入框有没有出现。
     * 所以这条锁放在 App 级，跨 ManuscriptPane → DesktopShell → TopBar 三层。
     */
    const user = userEvent.setup();
    mockedListProjects.mockResolvedValue([]);
    mockedLoadTree.mockResolvedValue([]);
    render(<App initialPlace="workspace" />);

    await waitFor(() => expect(screen.getByText('还没有项目')).toBeTruthy());
    // 此刻输入框还不存在，点击前后的差值才是被测行为。
    expect(screen.queryByLabelText('新项目标题')).toBeNull();

    const sheet = document.querySelector('.center-pane') as HTMLElement;
    await user.click(within(sheet).getByRole('button', { name: '新建项目' }));

    // 点一次就能开始打标题，不必再自己去顶栏找那个浮层。
    const input = await screen.findByLabelText('新项目标题');
    expect(input).toBeTruthy();
    expect(screen.getByRole('button', { name: '创建' })).toBeTruthy();

    // 而且真的能一路建成。
    mockedCreateProject.mockResolvedValue(PROJECT);
    mockedListProjects.mockResolvedValue([PROJECT]);
    await user.type(input, '长夜将至');
    await user.click(screen.getByRole('button', { name: '创建' }));
    await waitFor(() => expect(mockedCreateProject).toHaveBeenCalledWith('长夜将至'));
  });

  it('纸内空态的「新建章节」开出的是章节输入框，不是新卷输入框', async () => {
    /*
     * 缺陷原状：`onCreateChapter` 与 `onCreateVolume` 接到同一个
     * `setCreateVolumeRequested(true)`，于是点「新建章节」弹出「新卷标题」。
     * 与 12.1 同族，但症状不同——不是死按钮，是干了另一件事，
     * 比没反应更容易误导：用户以为自己点错了。
     *
     * 断言两面都要：该出现的出现，不该出现的不出现。只断言前者的话，
     * 一个同时弹两个输入框的实现也能过。
     */
    const user = userEvent.setup();
    // 有一卷、零章节——这正是纸内空态给「新建章节」的条件。
    mockedLoadTree.mockResolvedValue([{ volume: VOLUME, chapters: [] }]);
    render(<App initialPlace="workspace" />);
    await selectProject(user);
    await waitFor(() => expect(screen.getByText('第 1 卷 开篇')).toBeTruthy());

    const sheet = document.querySelector('.center-pane') as HTMLElement;
    await user.click(within(sheet).getByRole('button', { name: '新建章节' }));

    expect(await screen.findByLabelText('新章节标题')).toBeTruthy();
    expect(screen.queryByLabelText('新卷标题')).toBeNull();

    // 而且真的建到那一卷下面去。
    mockedCreateChapter.mockResolvedValue(CHAPTER_ONE);
    await user.type(screen.getByLabelText('新章节标题'), '起风了{Enter}');
    await waitFor(() => expect(mockedCreateChapter).toHaveBeenCalledWith('v1', '起风了'));
  });

  it('多卷且没有当前章节时不猜哪一卷，只展开树让用户自己点', async () => {
    /*
     * 产品决策：替用户挑一卷，挑错了他得先发现章建错了地方再去挪，
     * 比让他多点一下贵得多。所以这种情形只展开树，不弹输入框。
     *
     * 这条同时是 12.1 修法的反面锁：不能为了「按钮必须有反应」
     * 就退回去随便弹一个输入框。
     */
    const user = userEvent.setup();
    mockedLoadTree.mockResolvedValue([
      { volume: VOLUME, chapters: [] },
      {
        volume: {
          volume_id: 'v2', project_id: 'p1', volume_number: 2,
          title: '风暴', chapter_count: 0,
        },
        chapters: [],
      },
    ]);
    render(<App initialPlace="workspace" />);
    await selectProject(user);
    await waitFor(() => expect(screen.getByText('第 2 卷 风暴')).toBeTruthy());

    const sheet = document.querySelector('.center-pane') as HTMLElement;
    await user.click(within(sheet).getByRole('button', { name: '新建章节' }));

    // 两种输入框都不该出现——不猜，也不退回去弹一个卷输入框。
    expect(screen.queryByLabelText('新章节标题')).toBeNull();
    expect(screen.queryByLabelText('新卷标题')).toBeNull();
    // 树是展开的，两卷的 + 都在，用户点哪个由他定。
    expect(screen.getByRole('button', { name: '在第 1 卷新建章节' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '在第 2 卷新建章节' })).toBeTruthy();
  });

  /*
   * 关于「当前章节所属卷」那条规则为什么没有对应用例：
   *
   * 纸内空态只在 `chapterId === ''` 时渲染（有当前章节时纸上是编辑器），
   * 所以从「新建章节」这个入口出发，永远不存在「有当前章节」的情形——
   * 那条规则从当前唯一的调用点不可达。规则保留在
   * `DesktopShell.resolveChapterTargetVolume` 里作为优先级的第一条，
   * 是为了将来多一个调用点时顺序是对的，但本轮不为它写用例：
   * 从一个到不了那条分支的入口去点，测出来的是别的东西。
   */

  it('从零个项目开始，建项目 → 建卷 → 建章后编辑器可用', async () => {
    const user = userEvent.setup();
    // 全新安装：库里什么都没有。
    mockedListProjects.mockResolvedValue([]);
    mockedLoadTree.mockResolvedValue([]);
    render(<App initialPlace="workspace" />);

    await openPicker(user);
    await screen.findByRole('option', { name: '还没有项目，请新建' });
    expect(queryProseBox()).toBeNull();

    // 1. 建项目。建完后列表里有它，并自动选中。
    mockedCreateProject.mockResolvedValue(PROJECT);
    mockedListProjects.mockResolvedValue([PROJECT]);
    await user.click(pickerScope().getByRole('button', { name: '新建项目' }));
    await user.type(screen.getByLabelText('新项目标题'), '长夜将至');
    await user.click(screen.getByRole('button', { name: '创建' }));
    await waitFor(() => expect(mockedLoadTree).toHaveBeenCalledWith('p1'));
    // 建完项目浮层自动收起，所以这里直接断言左栏的空态。
    expect(await screen.findByText('还没有卷')).toBeTruthy();

    // 2. 建卷。树标题栏的 + 开一行内联输入，回车确认。
    mockedCreateVolume.mockResolvedValue(VOLUME);
    mockedLoadTree.mockResolvedValue([{ volume: VOLUME, chapters: [] }]);
    await user.click(treeHeadScope().getByRole('button', { name: '新建卷' }));
    await user.type(screen.getByLabelText('新卷标题'), '开篇{Enter}');
    await waitFor(() => expect(mockedCreateVolume).toHaveBeenCalledWith('p1', '开篇'));
    expect(await screen.findByText('第 1 卷 开篇')).toBeTruthy();
    expect(screen.getByText('本卷还没有章节。')).toBeTruthy();

    // 3. 建章。建完自动选中，中栏应立即可编辑。
    mockedCreateChapter.mockResolvedValue(CHAPTER_ONE);
    mockedLoadTree.mockResolvedValue([{ volume: VOLUME, chapters: [CHAPTER_ONE] }]);
    mockedGetChapter.mockResolvedValue(
      chapterDetail({ content: '', draft_content: null, word_count: 0 }),
    );
    await user.click(screen.getByRole('button', { name: '在第 1 卷新建章节' }));
    await user.type(screen.getByLabelText('新章节标题'), '起风了{Enter}');

    await waitFor(() => expect(mockedCreateChapter).toHaveBeenCalledWith('v1', '起风了'));
    await waitFor(() => expect(mockedGetChapter).toHaveBeenCalledWith('c1'));
    // 建完就能直接开始写，不必再回树里点一次。
    await waitFor(() => expect(proseReadOnly()).toBe(false));
  });
});

describe('写作链路的失败路径', () => {
  it('项目列表读取失败时显示中文错误，不谎称没有项目', async () => {
    const user = userEvent.setup();
    mockedListProjects.mockRejectedValue(
      new Error('调用后端接口 /api/projects 失败：请求缺少启动令牌请求头 X-Novel-OS-Token。'),
    );
    render(<App initialPlace="workspace" />);

    await openPicker(user);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('X-Novel-OS-Token');
    // 取不到列表与「确实没有项目」是两件事，不能混成一句。
    expect(screen.queryByRole('option', { name: '还没有项目，请新建' })).toBeNull();
    expect(screen.getByRole('option', { name: '项目列表读取失败' })).toBeTruthy();
  });

  it('卷章读取失败时保留用户已选的项目，并给出重试', async () => {
    const user = userEvent.setup();
    mockedLoadTree.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<App initialPlace="workspace" />);
    await selectProject(user);

    // 失败提示落在左栏卷章树里，用户不必展开任何浮层就能看到。
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('HTTP 500');
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
    // 关键：不因为一次失败就把用户的选择清掉。
    await openPicker(user);
    expect((screen.getByLabelText('选择项目') as HTMLSelectElement).value).toBe('p1');
  });

  it('保存草稿失败时保留用户正在编辑的内容', async () => {
    const user = userEvent.setup();
    render(<App initialPlace="workspace" />);
    await selectProject(user);
    await user.dblClick(await findChapterRow(/第 1 章 起风了/));
    await waitFor(() => expect(proseReadOnly()).toBe(false));

    mockedSaveDraft.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    await user.click(proseBox());
    setProse('不该被丢掉的一段');
    await user.tab();

    await waitFor(() => {
      const statuses = screen.getAllByText('保存失败，内容仍在');
      expect(statuses).toHaveLength(2);
      expect(new Set(statuses.map(status => status.textContent)).size).toBe(1);
    });
    // 写作软件里最不能原谅的事就是弄丢用户刚写的字。
    expect(proseValue()).toBe('不该被丢掉的一段');
    // 原始错误要能查到，否则用户只知道「失败了」。
    expect(screen.getByRole('alert').getAttribute('title')).toContain('HTTP 500');
  });

  it('保存失败时切另一章会被拦下，仍停在当前章并说清原因', async () => {
    /*
     * 这条路径是改版新增的（ChapterContextProvider.open 先 await flush）。
     * 它守的是「切章不能吞掉没存住的字」：静默停在原地会让用户以为点击没生效，
     * 直接切走则会丢字，两者都不行。
     */
    const user = userEvent.setup();
    render(<App initialPlace="workspace" />);
    await selectProject(user);
    await user.dblClick(await findChapterRow(/第 1 章 起风了/));
    await waitFor(() => expect(proseReadOnly()).toBe(false));

    mockedSaveDraft.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
        setProse('还没存住的一段');

    await act(async () => {
      chapterRow(/第 2 章 入城/).dispatchEvent(
        new MouseEvent('dblclick', { bubbles: true }),
      );
    });

    expect(screen.getByText(
      '当前章节的草稿没保存成功，已停在这一章。请先处理保存失败再切换。',
    )).toBeTruthy();
    // 停在原章：c2 的内容一次都没被请求。
    expect(mockedGetChapter).not.toHaveBeenCalledWith('c2');
    expect(proseValue()).toBe('还没存住的一段');
  });
});

describe('mk 专属类名不能落在作用域外', () => {
  it('工作区整棵树里，mk 专属类名的祖先都有 .mk', async () => {
    /*
     * `mkClassScope.test.ts` 只在合成的小树上测守卫本身。真实组件树才是
     * 事故发生的地方：Composer 的 `.btn primary`、首页的「继续创作」都曾
     * 写了稿的类名却不在 MkScope 里，主按钮与次按钮同色同高。
     *
     * 服务层是 mock 的，所以这条**不替代**真浏览器量颜色。它守的是结构：
     * 只要有一个元素带了只在 mockup.css 的 `.mk {}` 内定义的类名、祖先却
     * 没有 `.mk`，那条规则就匹配不上。
     */
    const { computeMkOnlyClasses, findMkScopeViolations } = await import('@/test/mkClassScope');
    const user = userEvent.setup();
    const { container } = render(<App initialPlace="workspace" />);
    await selectProject(user);
    await user.dblClick(await findChapterRow(/第 1 章 起风了/));
    await waitFor(() => expect(proseReadOnly()).toBe(false));

    const found = findMkScopeViolations(container, computeMkOnlyClasses());
    expect(found).toEqual([]);
  });
});
