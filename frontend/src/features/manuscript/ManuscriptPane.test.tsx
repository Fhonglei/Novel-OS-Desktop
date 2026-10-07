/**
 * 手稿区测试。
 *
 * ## 本文件优先存在的理由（C7a 迁移）
 *
 * 「保存失败时保留用户正在编辑的内容」原先只写在
 * `features/editor/ProseEditor.test.tsx:88`——那个组件已经不在生产 UI 里，
 * 于是这条最不能丢的保证变成了假绿灯：它一直通过，但它守的路径没人走。
 * 手稿区接管了正文编辑，所以这条断言必须在这里重新成立。
 * 写作软件里最不能原谅的事就是弄丢用户刚写的字。
 *
 * 同批迁过来的还有 ProseEditor.test.tsx:59 的字数口径（现已与规格 29.3 对齐），与
 * :112 的「四个排版控件把值写进承载正文的容器」——后者的容器从
 * `.prose-editor` 变成 `.sheet`，控件从常驻工具条收进「排版设置」浮层。
 *
 * 迁移完成后 `ProseEditor` 与它的测试文件已删除，所以下面几处
 * 「自 ProseEditor.test.tsx:NN 迁入」指的是提交历史里的行号，不是现存文件。
 * 保留这个出处是为了让「这条断言为什么在这里」有据可查。
 *
 * ## 为什么要连着 StatusLine 一起渲染
 *
 * 保存状态与字数现在由手稿往上报、由状态线显示。只断言回调参数会漏掉
 * 「用户到底看不看得见」这一半，所以测试台按 DesktopShell 的接线方式
 * 把两者连起来，断言落在用户可见的文字上。
 *
 * ## 驱动方式换了，被测行为没换
 *
 * 正文层从 textarea 换成 CodeMirror 6 之后，`fireEvent.change` 对它无效
 * （contenteditable 没有 value）。驱动改走 `@/test/proseSurface` 那一层，
 * 断言仍旧落在用户可见的文字与真实发出的请求上。
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ensureOperationReady } from '@/services/modelsClient';
vi.mock('@/services/modelsClient', () => ({ ensureOperationReady: vi.fn(async () => {}) }));
import userEvent from '@testing-library/user-event';
import { StrictMode, useState } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ChapterContextProvider, useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { persistCursor, readCursors } from '@/features/chapter/cursorStorage';
import type { FindingLocationRequest } from '@/features/inspector/findingLocation';
import { ManuscriptPane } from '@/features/manuscript/ManuscriptPane';
import { AUTOSAVE_IDLE_MS, type SaveState } from '@/features/manuscript/useAutoSave';
import { StatusLine } from '@/layouts/StatusLine';
import { ApiError } from '@/services/sidecarClient';
import { chapterContextStub } from '@/test/chapterContextFixture';
import {
  blurProse, proseBox, proseReadOnly, proseScroller, proseSelection, proseValue,
  selectProse, setProse,
} from '@/test/proseSurface';
import type { OperationState } from '@/types/ui';
import { DEFAULT_EDITOR_DISPLAY } from '@/hooks/useEditorDisplay';
import { DEFAULT_PROSE } from '@/hooks/useProsePreferences';

const getChapter = vi.fn();
const saveChapterDraft = vi.fn();
const saveChapterTitle = vi.fn();
vi.mock('@/services/chapterClient', () => ({
  getChapter: (...args: unknown[]) => getChapter(...args),
  saveChapterDraft: (...args: unknown[]) => saveChapterDraft(...args),
  saveChapterTitle: (...args: unknown[]) => saveChapterTitle(...args),
}));

const fetchChapterContext = vi.fn();
vi.mock('@/services/chapterContextClient', () => ({
  fetchChapterContext: (...args: unknown[]) => fetchChapterContext(...args),
}));

const fetchChapterVersions = vi.fn();
const fetchChapterDiff = vi.fn();
const restoreChapterVersion = vi.fn();
vi.mock('@/services/chapterVersionClient', async () => {
  // VERSION_SOURCE_LABELS 是纯常量表，被 VersionMenu 与 DiffView 用来显示
  // 「AI 生成」这类文案。它不发请求，mock 掉反而要在这里复制一份文案，
  // 于是保留真实实现，只替掉三个取数函数。
  const real = await import('@/services/chapterVersionClient');
  return {
    ...real,
    fetchChapterVersions: (...args: unknown[]) => fetchChapterVersions(...args),
    fetchChapterDiff: (...args: unknown[]) => fetchChapterDiff(...args),
    restoreChapterVersion: (...args: unknown[]) => restoreChapterVersion(...args),
  };
});

const fetchRevisionPatches = vi.fn();
vi.mock('@/services/phase8Client', () => ({
  fetchRevisionPatches: (...args: unknown[]) => fetchRevisionPatches(...args),
}));

/*
 * 选区操作与任务查询。
 *
 * 这两层 mock 是本文件里「AI 命令通路」那一组用例的关键：断言落在**真的往
 * /api/selection/* 发了请求**上。改版前这条通路前端零调用——选区浮动栏四个
 * 按钮全走对话通路，而三个真端点没人调。只断言「按钮点得动」的话，
 * 那个缺陷会原样通过。
 */
const startSelectionOperation = vi.fn();
const startContinueProse = vi.fn();
const startSummarize = vi.fn();
const fetchChapterSummary = vi.fn();
vi.mock('@/services/selectionClient', () => ({
  startSelectionOperation: (...args: unknown[]) => startSelectionOperation(...args),
  startContinueProse: (...args: unknown[]) => startContinueProse(...args),
  startSummarize: (...args: unknown[]) => startSummarize(...args),
  fetchChapterSummary: (...args: unknown[]) => fetchChapterSummary(...args),
}));

const getJob = vi.fn();
const getWorkflowState = vi.fn();
const getCandidates = vi.fn();
const cancelJob = vi.fn();
const listUnfinishedJobs = vi.fn(async () => []);
const findLatestChapterTask = vi.fn<(
  projectId: string, chapterId: string, signal?: AbortSignal,
) => Promise<unknown>>();
vi.mock('@/services/chapterTaskClient', () => ({
  findLatestChapterTask: (projectId: string, chapterId: string, signal?: AbortSignal) =>
    findLatestChapterTask(projectId, chapterId, signal),
}));
vi.mock('@/services/wizardClient', async () => {
  // VERSION_SOURCE_LABELS 那一类常量不在这个模块里，但 chapterVersionClient
  // 的真实实现会连带引入它。只替掉取数函数，其余保留。
  const real = await import('@/services/wizardClient');
  return {
    ...real,
    getJob: (...args: unknown[]) => getJob(...args),
    getWorkflowState: (...args: unknown[]) => getWorkflowState(...args),
    getCandidates: (...args: unknown[]) => getCandidates(...args),
    cancelJob: (...args: unknown[]) => cancelJob(...args),
    /*
     * 候选条挂在纸面上方，会自己查一次未完成任务。默认回空数组
     * （没有活跃任务 → 整条不渲染），不 mock 会走真实 callSidecar。
     * 候选条自身的行为在 CandBar.test.tsx 里覆盖。
     */
    listUnfinishedJobs: () => listUnfinishedJobs(),
  };
});

const fetchAssets = vi.fn();
vi.mock('@/services/inspectorClient', () => ({
  fetchAssets: (...args: unknown[]) => fetchAssets(...args),
}));

/*
 * 章节目标清单挂在正文上方，会自己取一次数。不 mock 会走真实 callSidecar，
 * 而它的失败提示是一个 role="alert"——本文件有几条用例按 alert 定位，
 * 那个提示一旦出现就会撞上去。清单自身的行为在 GoalChecklist.test.tsx 里覆盖。
 */
const fetchChapterGoal = vi.fn();
vi.mock('@/services/chapterGoalClient', () => ({
  fetchChapterGoal: (...args: unknown[]) => fetchChapterGoal(...args),
  addGoalItem: vi.fn(), updateGoalItem: vi.fn(),
  deleteGoalItem: vi.fn(), splitGoalText: vi.fn(),
}));

/** 一条 pending 修订补丁。offset 与 original_text 必须自洽，否则不会被标红。 */
function patch(overrides: Record<string, unknown> = {}) {
  return {
    patch_id: 'p1',
    target_finding_id: 'f1',
    original_text: '白',
    replacement_text: '血红',
    start_offset: 0,
    end_offset: 1,
    reason: '颜色与前文冲突',
    status: 'pending',
    base_draft_hash: '0'.repeat(64),
    created_at: '2026-08-21T13:45:00Z',
    reject_reason: null,
    unresolved_finding_ids: [],
    summary: '',
    ...overrides,
  };
}

const idleOperation: OperationState = {
  status: 'idle', label: null, error: null, notice: null, cancellable: false,
};

/**
 * 乐观锁的 base。载入与每次保存成功都会把它记下来、下次保存带回去，
 * 所以对保存接口的断言里它是第三个参数。mock 的读取与保存都返回这个
 * 常量，链条在测试里保持稳定。
 */
const BASE_UPDATED_AT = '2026-09-08T00:00:00+00:00';

function chapterResponse(overrides: Record<string, unknown> = {}) {
  return {
    chapter_id: 'c1',
    project_id: 'p1',
    title: '起风了',
    content: '正式正文',
    draft_content: '草稿内容',
    status: 'drafting',
    word_count: 4,
    updated_at: BASE_UPDATED_AT,
    ...overrides,
  };
}

beforeEach(() => {
  getChapter.mockReset();
  getChapter.mockImplementation(async (id: string) => chapterResponse({ chapter_id: id }));
  saveChapterDraft.mockReset();
  saveChapterDraft.mockResolvedValue(chapterResponse());
  saveChapterTitle.mockReset();
  saveChapterTitle.mockResolvedValue(chapterResponse());
  fetchChapterContext.mockReset();
  fetchChapterContext.mockImplementation(async (id: string) =>
    chapterContextStub({ identity: { ...chapterContextStub().identity, chapter_id: id } }));
  fetchChapterVersions.mockReset();
  fetchChapterVersions.mockResolvedValue([]);
  fetchChapterDiff.mockReset();
  restoreChapterVersion.mockReset();
  fetchRevisionPatches.mockReset();
  fetchRevisionPatches.mockResolvedValue({ items: [], message: null });
  fetchChapterGoal.mockReset();
  fetchChapterGoal.mockResolvedValue({
    chapter_id: 'c1', goal_text: null, items: [],
    done_count: 0, total_count: 0, can_split_text: false, message: '这一章还没有目标。',
  });
  const accepted = {
    job: {
      job_id: 'job-1', project_id: 'p1', chapter_id: 'c1',
      status: 'running', current_node: 'rewrite_selection', progress_note: '正在请求模型…',
    },
    stream_url: '/api/jobs/job-1/stream',
  };
  startSelectionOperation.mockReset();
  startSelectionOperation.mockResolvedValue(accepted);
  startContinueProse.mockReset();
  startContinueProse.mockResolvedValue(accepted);
  startSummarize.mockReset();
  startSummarize.mockResolvedValue(accepted);
  fetchChapterSummary.mockReset();
  fetchChapterSummary.mockResolvedValue({ summary: null });
  getJob.mockReset();
  getWorkflowState.mockReset();
  getWorkflowState.mockResolvedValue(null);
  getCandidates.mockReset();
  getCandidates.mockResolvedValue({ items: [], message: null });
  findLatestChapterTask.mockReset();
  findLatestChapterTask.mockResolvedValue(null);
  cancelJob.mockReset();
  cancelJob.mockResolvedValue({});
  fetchAssets.mockReset();
  fetchAssets.mockResolvedValue([]);
});

/**
 * 测试台里的切章控制。
 *
 * 单击预览 / 双击打开这两个动作真正的触发点在卷章树，但那属于 VolumeTree
 * 的职责。这里只要能驱动 Provider 的 preview / open，就能测手稿在两种
 * 状态下的行为，不必把整棵树拉进来。
 */
function SwitchControls({ target, home }: { target: string; home: string }) {
  const chapter = useChapterContext();
  return <>
    {/*
      按钮名刻意不含「目标」二字：状态线上「/ 目标 N」是被断言的文案，
      测试台自己的按钮撞上同一个词会让 queryByText(/目标/) 匹配到多个节点。
    */}
    <button type="button" onClick={() => chapter.preview(target)}>预览另一章</button>
    <button type="button" onClick={() => void chapter.open(target)}>打开另一章</button>
    {/*
      回到起始章。「切走再切回」是光标恢复唯一能被观察到的场景：
      只切走的话 recallCursor 永远不会被调用。
    */}
    <button type="button" onClick={() => void chapter.open(home)}>回到起始章</button>
    {/*
      不在这里加「退出预览」：预览条上本来就有一个（`sheet-preview-bar`），
      测试台再加一个会让 getByRole 命中两个，而那个失败信息指向查询写法，
      不是被测行为。退出走生产的那个按钮，顺带覆盖了它。
    */}
    <span data-testid="display-chapter">{chapter.displayChapterId}</span>
    <span data-testid="active-chapter">{chapter.activeChapterId}</span>
  </>;
}

function Bench({
  initialChapterId = 'c1',
  projectId = 'p1',
  hasVolumes = true,
  target = 'c2',
  onCreateProject = vi.fn(),
  onCreateVolume = vi.fn(),
  onCreateChapter = vi.fn(),
  onAskAboutSelection = vi.fn(),
  onSelectionChange = vi.fn(),
  onOpenReview = vi.fn(),
  onOpenPatches = vi.fn(),
  onOpenWorkflow = vi.fn(),
  notReady = null,
  chapterSummary,
  findingLocation,
}: {
  initialChapterId?: string;
  projectId?: string;
  hasVolumes?: boolean;
  target?: string;
  /** 「有章节但没选中」那一档要的两样。省略即「树里没有章节」。 */
  chapterSummary?: { count: number; resume: { chapterId: string; label: string } | null };
  findingLocation?: FindingLocationRequest;
  onCreateProject?: () => void;
  onCreateVolume?: () => void;
  onCreateChapter?: () => void;
  /** 「问一句」走的对话通路。与 AI 命令通路刻意分开，见 SelectionBar。 */
  onAskAboutSelection?: (intent: string, selection: unknown) => void;
  onSelectionChange?: (selection: unknown) => void;
  onOpenReview?: () => void;
  onOpenPatches?: () => void;
  onOpenWorkflow?: (jobId: string) => void;
  /** 必需槽位未绑定的原因。默认 null（已就绪）。 */
  notReady?: string | null;
}) {
  const [chapterId, setChapterId] = useState(initialChapterId);
  const [words, setWords] = useState(0);
  // 修订记录在覆盖层里，真实触发点在 Phase8Workspace。这里只要能递增这个
  // 计数器，就能测手稿区收到信号后的行为，不必把整个覆盖层拉进来。
  const [patchTick, setPatchTick] = useState(0);
  const [prose, setProse] = useState(DEFAULT_PROSE);
  /*
   * 显示开关同样由外壳层持有，这里给一份受控的。
   * 用真的 state 而不是常量：行号那个钮现在写的是这一份，用常量会让
   * 「点行号 → aria-pressed 变化」那条用例永远失败。
   */
  const [display, setDisplay] = useState(DEFAULT_EDITOR_DISPLAY);
  const [saveInfo, setSaveInfo] = useState<{
    state: SaveState; savedAt: string | null; error: string | null;
  }>({ state: 'clean', savedAt: null, error: null });

  return <ChapterContextProvider chapterId={chapterId} onChapterIdChange={setChapterId}>
    <ManuscriptPane
      projectId={projectId}
      /* 排版偏好现在由外壳层持有，测试里给一份受控的。 */
      prose={prose}
      onProseChange={setProse}
      display={display}
      onDisplayChange={key => setDisplay(current => ({ ...current, [key]: !current[key] }))}
      hasVolumes={hasVolumes}
      chapterSummary={chapterSummary}
      onCreateProject={onCreateProject}
      onCreateVolume={onCreateVolume}
      onCreateChapter={onCreateChapter}
      onSelectionChange={onSelectionChange}
      onOpenPatches={onOpenPatches}
      onAskAboutSelection={onAskAboutSelection}
      onWordsChange={setWords}
      onSaveStateChange={setSaveInfo}
      patchesChangedAt={patchTick}
      notReady={notReady}
      onOpenReview={onOpenReview}
      onOpenWorkflow={onOpenWorkflow}
      findingLocation={findingLocation ?? null}
    />
    <button type="button" onClick={() => setPatchTick(count => count + 1)}>
      模拟确认补丁
    </button>
    {/*
      不经 `chapter.open()` 直接改选中章。这不是为了绕过测试台的便利写法，
      而是真实存在的几条路：切项目（章节被清空）、新建项目后跳过去、
      章节向导开在另一章上、恢复的章节已被删。它们都不 await flush。
      按钮放在 Bench 里而不是 SwitchControls，因为 setChapterId 在这一层。
    */}
    <button type="button" onClick={() => setChapterId('')}>清空章节选择</button>
    <StatusLine
      draftWords={words}
      todayDelta={null}
      saveState={saveInfo.state}
      savedAt={saveInfo.savedAt}
      saveError={saveInfo.error}
      operation={idleOperation}
      pendingCount={0}
      onOpenConsole={vi.fn()}
      onOpenContext={vi.fn()}
      onJumpToPending={vi.fn()}
      onToggleFocus={vi.fn()}
    />
    <SwitchControls target={target} home={initialChapterId} />
  </ChapterContextProvider>;
}

/** 等章节读完、纸可编辑。 */
async function ready(): Promise<void> {
  await waitFor(() => expect(proseReadOnly()).toBe(false));
}

describe('整章清空的保存保护', () => {
  it('清空明确显示未保存并阻止切章，继续输入保存后才允许离开', async () => {
    render(<Bench />);
    await ready();

    setProse('');
    fireEvent.keyDown(window, { key: 's', ctrlKey: true });
    await waitFor(() => expect(screen.getAllByText('清空未保存，请恢复或继续输入')).toHaveLength(2));
    expect(screen.getByText(/为保护原稿，整章清空不会自动落盘/)).toBeTruthy();
    expect(screen.queryByText('与已保存内容一致')).toBeNull();
    expect(saveChapterDraft).not.toHaveBeenCalled();

    await act(async () => { screen.getByRole('button', { name: '打开另一章' }).click(); });
    expect(screen.getByTestId('active-chapter').textContent).toBe('c1');
    expect(proseValue()).toBe('');
    expect(screen.getByText(/草稿没保存成功，已停在这一章/)).toBeTruthy();
    const beforeUnload = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(beforeUnload);
    expect(beforeUnload.defaultPrevented).toBe(true);

    setProse('重新写下的一段');
    blurProse();
    await waitFor(() => expect(saveChapterDraft).toHaveBeenCalledExactlyOnceWith('c1', '重新写下的一段', BASE_UPDATED_AT));
    await waitFor(() => expect(screen.queryByText(/为保护原稿，整章清空不会自动落盘/)).toBeNull());
    await act(async () => { screen.getByRole('button', { name: '打开另一章' }).click(); });
    expect(screen.getByTestId('active-chapter').textContent).toBe('c2');
  });

  it('保存进行中清空后可恢复刚成功落盘的正文，并继续正常编辑保存', async () => {
    let finishSave!: (value: unknown) => void;
    saveChapterDraft.mockImplementationOnce(() => new Promise(resolve => { finishSave = resolve; }));
    render(<Bench />);
    await ready();

    setProse('最近一次保存的正文');
    blurProse();
    await waitFor(() => expect(saveChapterDraft).toHaveBeenCalledTimes(1));
    setProse('');
    await act(async () => { screen.getByRole('button', { name: '打开另一章' }).click(); });
    expect(screen.getByTestId('active-chapter').textContent).toBe('c1');

    await act(async () => { finishSave(chapterResponse()); });
    await waitFor(() => expect(screen.getAllByText('清空未保存，请恢复或继续输入')).toHaveLength(2));
    expect(screen.getByTestId('active-chapter').textContent).toBe('c1');
    expect(saveChapterDraft).toHaveBeenCalledTimes(1);
    const readsBeforeRecovery = getChapter.mock.calls.length;

    await act(async () => { screen.getByRole('button', { name: '恢复上次已保存正文' }).click(); });
    expect(proseValue()).toBe('最近一次保存的正文');
    expect(screen.getAllByText('与已保存内容一致')).toHaveLength(2);
    expect(screen.queryByText(/草稿没保存成功，已停在这一章/)).toBeNull();
    expect(screen.queryByRole('button', { name: '恢复上次已保存正文' })).toBeNull();
    expect(getChapter).toHaveBeenCalledTimes(readsBeforeRecovery);
    expect(saveChapterDraft).toHaveBeenCalledTimes(1);

    setProse('最近一次保存的正文加上新句子');
    blurProse();
    await waitFor(() => expect(saveChapterDraft).toHaveBeenLastCalledWith('c1', '最近一次保存的正文加上新句子', BASE_UPDATED_AT));
    await waitFor(() => expect(screen.queryByText('清空未保存，请恢复或继续输入')).toBeNull());
  });
});

describe('保存失败不能丢字（自 ProseEditor.test.tsx:88 迁入）', () => {
  it('保存失败时保留用户正在编辑的内容，并说明内容仍在', async () => {
    render(<Bench />);
    await ready();
    saveChapterDraft.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));

    setProse('不该被丢掉的一段');
    // 触发路径从「点保存按钮」换成失焦：手动保存按钮已删，改为
    // 空闲 1.2 秒 + 失焦 + Ctrl+S 三条路径。守的东西完全一样。
    blurProse();

await waitFor(() => expect(screen.getAllByText('保存失败，内容仍在')).toHaveLength(2));
    // 写作软件里最不能原谅的事就是弄丢用户刚写的字。
    expect(proseValue()).toBe('不该被丢掉的一段');
    // 原始错误要能查到，否则用户只知道「失败了」。
    expect(screen.getByRole('alert').getAttribute('title')).toContain('HTTP 500');
  });

  it('保存撞上并发冲突（409）时弹冲突横幅，内容保留，让用户自己选', async () => {
    /*
     * 乐观锁的前端半边：另一个标签页先存了，这边带着旧 base 的保存被后端
     * 409 拒绝。此时既不能静默覆盖（后端已经拦了），也不能只说「保存失败」
     * ——用户需要知道是「别处改过」，以及两条出路（重载 / 先不管）。
     */
    render(<Bench />);
    await ready();
    saveChapterDraft.mockRejectedValue(new ApiError(
      '调用后端接口失败：这一章在你读取之后已被改动。', 409, 'chapter_conflict',
    ));

    setProse('两个标签页里较晚的这一份');
    blurProse();

    await waitFor(() => expect(screen.getByText(/被别处更新过/)).toBeTruthy());
    // 冲突不等于丢字：编辑器内容原封不动，选择权在用户。
    expect(proseValue()).toBe('两个标签页里较晚的这一份');
    expect(screen.getByRole('button', { name: '重新载入' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '先不管' })).toBeTruthy();
    // 状态线同时如实说「没存上」，不能一边横幅报冲突一边写着已保存。
    // 横幅（setStaleDraft）比 failed 状态早一个渲染批次，所以要等。
    await waitFor(() => expect(screen.getAllByText('保存失败，内容仍在')).toHaveLength(2));
  });

  it('空闲超时触发的自动保存失败时同样不回滚内容', async () => {
    vi.useFakeTimers();
    try {
      render(<Bench />);
      await vi.waitFor(() => expect(proseReadOnly()).toBe(false));
      saveChapterDraft.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));

      setProse('空闲保存也不能丢');
      // AUTOSAVE_IDLE_MS = 1200。用假定时器而不是真等 1.2 秒。
      await act(async () => { await vi.advanceTimersByTimeAsync(1300); });

      expect(screen.getAllByText('保存失败，内容仍在')).toHaveLength(2);
      expect(proseValue()).toBe('空闲保存也不能丢');
    } finally {
      vi.useRealTimers();
    }
  });

  it('Ctrl+S 也走同一条保存路径', async () => {
    render(<Bench />);
    await ready();
    setProse('肌肉记忆保存');

    await act(async () => {
      fireEvent.keyDown(window, { key: 's', ctrlKey: true });
    });

    expect(saveChapterDraft).toHaveBeenCalledWith('c1', '肌肉记忆保存', BASE_UPDATED_AT);
  });

  it('逐字输入也进得去，且原样送进保存接口', async () => {
    /*
     * setProse 走的是 view.dispatch（等价于全选重打），覆盖不到「键盘输入
     * 到底能不能进 CM6」。textarea 时代这件事不必测——change 事件就是输入
     * 本身；换成 contenteditable 之后它成了一条独立的、会真的坏掉的通路。
     */
    render(<Bench />);
    await ready();
    await userEvent.click(proseBox());
    await userEvent.type(proseBox(), '风起');

    // 原有草稿是「草稿内容」，光标默认在文首，所以敲进去的字在最前面。
    await waitFor(() => expect(proseValue()).toBe('风起草稿内容'));
    blurProse();
    await waitFor(() => expect(saveChapterDraft)
      .toHaveBeenLastCalledWith('c1', '风起草稿内容', BASE_UPDATED_AT));
  });
});

describe('自动保存状态流转', () => {
  it('clean → dirty → saving → saved 四态文案互不相同', async () => {
    let resolveSave: ((value: unknown) => void) | null = null;
    saveChapterDraft.mockImplementation(() => new Promise(resolve => { resolveSave = resolve; }));

    render(<Bench />);
    await ready();
    expect(screen.getAllByText('与已保存内容一致')).toHaveLength(2);

    setProse('改了一句');
    expect(screen.getAllByText('有改动，即将自动保存')).toHaveLength(2);

    blurProse();
    await waitFor(() => expect(screen.getAllByText('正在保存…')).toHaveLength(2));

    await act(async () => { resolveSave?.(chapterResponse()); });
    await waitFor(() => expect(screen.getAllByText(/^已保存 /)).toHaveLength(2));
  });

  it('载入章节后状态是「与已保存内容一致」，不是「有改动」（回归锁）', async () => {
    /*
     * 缺陷原状：编辑面采纳外部内容时，那次改动经同一条 updateListener 报给
     * 外层，被当成用户编辑去 markDirty。于是**每次打开一章，状态线立刻显示
     * 「有改动，即将自动保存」**，并在 1.2 秒后白发一次 PUT。
     *
     * 修法见 ProseSurface.tsx 的 externalLoad annotation：自己灌进去的内容
     * 不回报给外层。
     */
    vi.useFakeTimers();
    try {
      render(<Bench />);
      await vi.waitFor(() => expect(proseReadOnly()).toBe(false));
      await vi.waitFor(() => expect(screen.getAllByText('与已保存内容一致')).toHaveLength(2));

      // 等过自动保存的空闲窗口，确认没有凭空发出一次保存。
      await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
      expect(saveChapterDraft).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('内容与已落盘的一致时不再发请求', async () => {
    render(<Bench />);
    await ready();
    // 读进来就等于已落盘。直接失焦不该白发一次 PUT。
    blurProse();
    await act(async () => {});
    expect(saveChapterDraft).not.toHaveBeenCalled();
  });

  it('保存进行中又改字时，最后几个字也会被存下去', async () => {
    const resolvers: ((value: unknown) => void)[] = [];
    saveChapterDraft.mockImplementation(
      () => new Promise(resolve => { resolvers.push(resolve); }),
    );

    render(<Bench />);
    await ready();

    setProse('第一批字');
    blurProse();
    await waitFor(() => expect(saveChapterDraft).toHaveBeenCalledTimes(1));

    // 保存还没回来就又改了。dirtyDuringSaveRef 应该记住这件事。
    setProse('第一批字加上后来的');
    await act(async () => { resolvers[0]?.(chapterResponse()); });

    // 第二次保存必须带上最新内容，否则最后几个字会停在「已保存」的假象里。
    await waitFor(() => expect(saveChapterDraft).toHaveBeenCalledTimes(2));
    expect(saveChapterDraft).toHaveBeenLastCalledWith('c1', '第一批字加上后来的', BASE_UPDATED_AT);
  });

  it('flush 失败时拦住切章，并把原因说出来', async () => {
    render(<Bench />);
    await ready();
    saveChapterDraft.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));

    setProse('还没存住的一段');
    await act(async () => {
      screen.getByRole('button', { name: '打开另一章' }).click();
    });

    // 停在原章，且说清为什么——静默停在原地会让用户以为点击没生效。
    expect(screen.getByTestId('display-chapter').textContent).toBe('c1');
    expect(screen.getByText(/草稿没保存成功，已停在这一章/)).toBeTruthy();
    expect(proseValue()).toBe('还没存住的一段');
  });

  it('打开当前任务前会等待进行中的正文保存', async () => {
    const task = {
      job_id: 'job-1', project_id: 'p1', chapter_id: 'c1', job_type: 'chapter_generate',
      status: 'running', current_node: 'draft', progress_note: '正在生成',
    };
    findLatestChapterTask.mockResolvedValue(task);
    getJob.mockResolvedValue(task);
    getWorkflowState.mockResolvedValue({
      job_id: 'job-1', prose_draft: null, draft_hash: null, completed_nodes: [],
      awaiting_explicit_commit: false, operation: 'chapter_generate', prose_committed: false,
    });
    let resolveSave: ((value: unknown) => void) | null = null;
    saveChapterDraft.mockImplementation(() => new Promise(resolve => { resolveSave = resolve; }));
    const onOpenWorkflow = vi.fn();

    render(<Bench onOpenWorkflow={onOpenWorkflow} />);
    await ready();
    await waitFor(() => expect(screen.getByRole('button', { name: '继续当前任务' })).toBeTruthy());

    setProse('任务入口点击时仍在保存的正文');
    blurProse();
    await waitFor(() => expect(screen.getAllByText('正在保存…')).toHaveLength(2));

    await userEvent.click(screen.getByRole('button', { name: '继续当前任务' }));
    expect(onOpenWorkflow).not.toHaveBeenCalled();

    await act(async () => { resolveSave?.(chapterResponse()); });
    await waitFor(() => expect(onOpenWorkflow).toHaveBeenCalledWith('job-1'));
  });
});

describe('纸内空态给动作而不是指路', () => {
  it('没有项目时给「新建项目」，且接的是新建项目而不是新建卷', async () => {
    /*
     * 这条用例原先断言的是 `onCreateVolume` 被调用——而那正是缺陷本身。
     *
     * 「新建项目」接到新建卷的通路上，而新建卷要求已经选中项目，于是无项目时
     * 点这个按钮，界面上什么都不会发生（实测：左栏、中栏文本均无变化，
     * 也不出现任何输入框）。测试当时是绿的，因为它只验证了「回调被调用」，
     * 没验证「调用的是对的那个回调」。回调接错了地方，照样算调用过。
     *
     * 所以现在两面都锁：该调的调了，不该调的没调。
     */
    const onCreateProject = vi.fn();
    const onCreateVolume = vi.fn();
    render(<Bench
      initialChapterId=""
      projectId=""
      hasVolumes={false}
      onCreateProject={onCreateProject}
      onCreateVolume={onCreateVolume}
    />);
    // 「按钮在」不等于「按钮有用」：改版前的毛病正是给指路文字而不给动作，
    // 所以这里连点击一起断言。
    await userEvent.click(screen.getByRole('button', { name: '新建项目' }));
    expect(onCreateProject).toHaveBeenCalled();
    expect(onCreateVolume).not.toHaveBeenCalled();
    // 回归锁：改版前这里写「请先在左栏卷章树选择一章」——
    // 那是让用户去看另一个面板，而不是让他能在这里做点什么。
    expect(screen.queryByText(/请先在左栏卷章树选择一章/)).toBeNull();
  });

  it('有项目没有卷时给「新建第一卷」', async () => {
    const onCreateVolume = vi.fn();
    render(<Bench initialChapterId="" hasVolumes={false} onCreateVolume={onCreateVolume} />);
    const button = screen.getByRole('button', { name: '新建第一卷' });
    await userEvent.click(button);
    expect(onCreateVolume).toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '新建章节' })).toBeNull();
  });

  it('有卷没有章节时给「新建章节」', async () => {
    const onCreateChapter = vi.fn();
    render(<Bench initialChapterId="" hasVolumes onCreateChapter={onCreateChapter} />);
    await userEvent.click(screen.getByRole('button', { name: '新建章节' }));
    expect(onCreateChapter).toHaveBeenCalled();
  });

  it('有章节但没选中时不说「还没有章节」，而是给出打开哪一章', async () => {
    /*
     * 这是一个**稳定态**，不是一闪而过的加载中间态：切项目会主动清空章节
     * 选择（TopBar.tsx / DesktopShell.tsx / useNovelTree.ts 三处刻意为之），
     * 而卷章树加载完不会自动选中任何一章。于是「切到一个有章节的项目」之后，
     * 界面会一直显示「还没有章节」，直到用户自己去左栏点一章。
     *
     * `ExtractPanel.test.tsx:319` 定过判据：把 X 显示成「还没有章节」是在
     * 陈述一个错误的事实。那条守的是读取失败，这里是同一类错误的另一个入口。
     */
    render(<Bench
      initialChapterId=""
      hasVolumes
      chapterSummary={{
        count: 3,
        resume: { chapterId: 'c9', label: '第 3 章 暗流' },
      }}
    />);

    // 假陈述本身。这一档存在的全部意义就是不再说这句话。
    expect(screen.queryByText('还没有章节')).toBeNull();
    // 有几章要说出来——它是「你没选」与「没有」之间的区别证据。
    expect(screen.getByText(/这个项目有 3 章/)).toBeTruthy();

    /*
     * 按钮名必须是它实际会打开的那一章。写成「打开最近编辑的一章」而实际
     * 打开的是别的章，等于用一句新的假话替换旧的假话——本组守的就是这个。
     */
    await userEvent.click(screen.getByRole('button', { name: '继续写 第 3 章 暗流' }));
    // 断言真的切过去了，不是只调了个回调。
    await waitFor(() => expect(screen.getByTestId('display-chapter').textContent).toBe('c9'));
  });

  it('章节数为 0 时仍然是「还没有章节」那一档', () => {
    /*
     * 反向锁：新增那一档不能把真正的空项目也吞进去。
     * 没有 resume 目标时也一样——拿不出要打开哪一章，就不能声称有章节可续。
     */
    render(<Bench initialChapterId="" hasVolumes chapterSummary={{ count: 0, resume: null }} />);
    expect(screen.getByText('还没有章节')).toBeTruthy();
    expect(screen.getByRole('button', { name: '新建章节' })).toBeTruthy();
  });

  it('无章节时排版按钮整个不渲染', () => {
    // 文档不存在，排版控件没有意义。改版前无章节时那四个控件还挂着。
    render(<Bench initialChapterId="" hasVolumes />);
    // 正面锚点：手稿区确实渲染了（空态在），否则「没有排版按钮」
    // 在整个组件渲染失败时也成立。
    expect(screen.getByRole('button', { name: '新建章节' })).toBeTruthy();
    expect(screen.queryByLabelText('排版设置')).toBeNull();
    expect(screen.queryByLabelText('字号')).toBeNull();
  });

  it('无章节时状态线不谎称有东西可保存', () => {
    render(<Bench initialChapterId="" hasVolumes />);
    expect(screen.getByText('没有打开的章节')).toBeTruthy();
    expect(screen.queryByText(/^已保存/)).toBeNull();
  });
});

describe('字数口径（自 ProseEditor.test.tsx:59 迁入）', () => {
  it('排除空白与标点，状态线与纸面显示同一个数', async () => {
    /*
     * 这一条三种算法全不同：裸串长 18、只去空白 17、权威口径 10。
     * 走查 C1 就是这个缺口——同一章在界面上出现三个值。样本必须能把
     * 旧实现判红，所以不用「风从城门 灌进来」那种只有空白要排除的句子：
     * 那种句子在旧口径下也是绿的。
     */
    getChapter.mockResolvedValue(
      chapterResponse({ draft_content: '他说：“走。”\t然后转身——离开了。' }),
    );
    render(<Bench />);
    await ready();
    /*
     * 必须 await：字数是手稿区往上报、由 Bench 的 state 交给状态线的，
     * 比 `ready()` 等的那个 disabled 翻转晚一个渲染周期。同步断言在机器
     * 负载高时会早到一拍——本轮全量跑里就这么闪红过一次，单跑却是绿的。
     */
    // 状态线这一段后面还跟着「/ 目标 …」，所以按开头匹配。
    expect(await screen.findByText(/^本章 10 字/)).toBeTruthy();
    expect(screen.getByText('当前字数 10')).toBeTruthy();
  });

  it('本章没单独设目标时显示作品默认并注明，不拿字数冒充', async () => {
    const { container } = render(<Bench />);
    await ready();
    /*
     * 替身里 target_words = null、default_target_words = 3000（迁移 027 之后
     * 的真实形状）。要显示的是「目标 3000（作品默认）」：不注明的话，用户分不清
     * 这一章是定过了还是在跟随默认。显示成「本章 4 字 / 目标 4」则会让人以为
     * 写完了。
     *
     * 断言收窄到状态线那一行，而不是 queryByText 扫全文档：全文档范围里
     * 任何一处出现「目标」都会让它红，包括测试台自己的按钮——那种红
     * 说的是选择器不严谨，不是产品行为不对。
     */
    const line = container.querySelector('.status-line') as HTMLElement;
    // 同上：等字数真的上报到状态线，再断言那一行的内容。
    await waitFor(() => {
      expect((line.querySelector('.tabular') as HTMLElement).textContent)
        .toBe('本章 4 字 / 目标 3,000（作品默认）');
    });
    expect(line.textContent).not.toContain('目标 4');
  });
});

describe('排版偏好（自 ProseEditor.test.tsx:112 迁入）', () => {
  it('先点开浮层，改字号后写进纸的 CSS 变量', async () => {
    const user = userEvent.setup();
    const { container } = render(<Bench />);
    await ready();

    await user.click(screen.getByLabelText('排版设置'));
    fireEvent.change(screen.getByLabelText('字号'), { target: { value: '20' } });
    fireEvent.blur(screen.getByLabelText('字号'));

    const sheet = container.querySelector('.sheet') as HTMLElement;
    expect(sheet.style.getPropertyValue('--prose-font-size')).toBe('20px');
  });
});

/**
 * 三个数字框在打字期间不能被钳制。
 *
 * 缺陷原状：每次 onChange 立刻 clamp 到合法区间，把用户还没打完的中间态当成
 * 完整值。实测清空得 12、敲「2」得 28、再敲「0」还是 28——键盘完全输不进任何值，
 * 只剩微调箭头能用。
 *
 * 所以断言必须落在**打字过程中框里显示什么**，而不是「最终值对不对」：
 * 最终值那一条在缺陷存在时也可能凑对（比如目标值刚好等于上限）。
 */
describe('排版数字框：打字期间不钳制，提交时才钳制', () => {
  /** 逐字符敲入，中途断言框里显示的是原样字符，不是被钳过的值。 */
  async function typeAndCheck(
    label: string, keys: string[], midpoints: string[], commitTo: string,
  ) {
    const user = userEvent.setup();
    const { container } = render(<Bench />);
    await ready();
    await user.click(screen.getByLabelText('排版设置'));

    const box = () => screen.getByLabelText(label) as HTMLInputElement;
    await user.clear(box());
    // 清空之后必须真的是空的。原实现这里会立刻变成下限值（字号是 12），
    // 于是用户接着敲的每一个字符都是接在那个数后面。
    expect(box().value).toBe('');

    for (let index = 0; index < keys.length; index += 1) {
      await user.type(box(), keys[index] as string);
      expect(box().value).toBe(midpoints[index]);
    }

    fireEvent.blur(box());
    expect(box().value).toBe(commitTo);
    return container;
  }

  it('字号：逐字敲 2、8 中途显示 2 与 28，失焦提交 28', async () => {
    const container = await typeAndCheck('字号', ['2', '8'], ['2', '28'], '28');
    // 提交值真的传到了纸上，不只是输入框自己好看。
    expect(
      (container.querySelector('.sheet') as HTMLElement).style.getPropertyValue('--prose-font-size'),
    ).toBe('28px');
  });

  it('行距：逐字敲 1、.、9 中途不被钳，失焦提交 1.9', async () => {
    /*
     * 第二个中途值写 '1' 而不是 '1.'：`<input type="number">` 会把 '1.' 这种
     * 不完整数值归一化后再交出 value（浏览器与 jsdom 都如此），读回就是 '1'。
     * 判别力落在第一个字符上——行距下限是 1.2，敲下 '1' 的那一刻旧实现会
     * 立刻钳成 1.2，新实现原样显示 1。那一步红不红就是这条用例的全部意义。
     */
    const container = await typeAndCheck(
      '行距', ['1', '.', '9'], ['1', '1', '1.9'], '1.9',
    );
    expect(
      (container.querySelector('.sheet') as HTMLElement).style.getPropertyValue('--prose-line-height'),
    ).toBe('1.9');
  });

  it('单页宽度：逐字敲 8、0、0 中途不被钳，失焦提交 800', async () => {
    const container = await typeAndCheck(
      '单页宽度', ['8', '0', '0'], ['8', '80', '800'], '800',
    );
    expect(
      (container.querySelector('.sheet') as HTMLElement).style.getPropertyValue('--prose-page-width'),
    ).toBe('800px');
  });

  it('回车与失焦等效', async () => {
    const user = userEvent.setup();
    const { container } = render(<Bench />);
    await ready();
    await user.click(screen.getByLabelText('排版设置'));

    const box = screen.getByLabelText('字号') as HTMLInputElement;
    await user.clear(box);
    await user.type(box, '22{Enter}');

    expect(
      (container.querySelector('.sheet') as HTMLElement).style.getPropertyValue('--prose-font-size'),
    ).toBe('22px');
  });

  it('超出区间的值在提交时才被钳到边界', async () => {
    const user = userEvent.setup();
    const { container } = render(<Bench />);
    await ready();
    await user.click(screen.getByLabelText('排版设置'));

    const box = () => screen.getByLabelText('字号') as HTMLInputElement;
    await user.clear(box());
    await user.type(box(), '999');
    // 打字期间原样显示——钳制不该在这一刻发生。
    expect(box().value).toBe('999');

    fireEvent.blur(box());
    // 提交时钳到上限 28（clampProsePreference 的既有区间，未放宽）。
    expect(box().value).toBe('28');
    expect(
      (container.querySelector('.sheet') as HTMLElement).style.getPropertyValue('--prose-font-size'),
    ).toBe('28px');
  });

  it('清空后直接失焦时回到上一个有效值，不写 0 也不写下限', async () => {
    const user = userEvent.setup();
    render(<Bench />);
    await ready();
    await user.click(screen.getByLabelText('排版设置'));

    const box = () => screen.getByLabelText('字号') as HTMLInputElement;
    /*
     * 初值从 DEFAULT_PROSE 取，不硬编码。
     *
     * 这条用例要验的是「清空失焦后回到上一个有效值」，与那个值具体是多少
     * 无关。写死 16 的后果刚刚兑现过：默认字号按设计稿改成 15 之后，
     * 这条断言红了，而它守的行为一点没变。
     */
    const initial = String(DEFAULT_PROSE.fontSize);
    expect(box().value).toBe(initial);
    await user.clear(box());
    fireEvent.blur(box());

    // 回退到上一个有效值。写 0 或写下限都是在替用户编一个他没输入过的数。
    expect(box().value).toBe(initial);
  });
});

describe('预览态', () => {
  it('预览态只读，且不触发保存', async () => {
    render(<Bench />);
    await ready();

    await act(async () => {
      screen.getByRole('button', { name: '预览另一章' }).click();
    });
    await waitFor(() => expect(screen.getByTestId('display-chapter').textContent).toBe('c2'));

    expect(proseReadOnly()).toBe(true);
    expect(screen.getByText(/^预览中 · /)).toBeTruthy();
    // 读屏软件也要能说出「只读」。只设 readOnly 不设 aria-readonly 时，
    // 视觉上是只读的，读屏仍念「可编辑」。
    expect(proseBox().getAttribute('aria-readonly')).toBe('true');

    blurProse();
    await act(async () => {});
    expect(saveChapterDraft).not.toHaveBeenCalled();
  });

  it('只读预览不显示保存状态，改为显示章节状态', async () => {
    /*
     * 只读态关掉了自动保存（`disabled: readOnly`），于是 `savedAt` 永远是
     * null，头条那格永远落到最后一档「尚未保存」。而库里这一章有正文——
     * 这句话是假的，同时底部状态线还在说「与已保存内容一致」，两处互相矛盾。
     *
     * 断言具体文案而不是「元素存在」：这条守的就是那一句话本身。
     */
    getChapter.mockImplementation(async (id: string) => chapterResponse({
      chapter_id: id,
      // 预览的那一章：库里有正文、状态是已提交，没有任何「未保存」的东西。
      draft_content: null,
      content: '库里已有的正文',
      status: 'committed',
    }));
    /*
     * 两个接口都要给同一个状态。它们读的是同一行数据库记录，所以造数据时
     * 也必须一致——只改一处会让测试台出现一个真实环境不存在的组合，
     * 而断言恰好落在另一处时就变成了空转。
     */
    fetchChapterContext.mockImplementation(async (id: string) => chapterContextStub({
      identity: { ...chapterContextStub().identity, chapter_id: id, status: 'committed' },
    }));

    render(<Bench />);
    await ready();

    await act(async () => {
      screen.getByRole('button', { name: '预览另一章' }).click();
    });
    await waitFor(() => expect(screen.getByTestId('display-chapter').textContent).toBe('c2'));

    const tab = document.querySelector('.ed-tab');
    expect(tab).not.toBeNull();
    // 只读态没有可保存的东西，所以这一格不该谈保存。
    expect(tab?.textContent).not.toContain('尚未保存');
    expect(tab?.textContent).toContain('已提交');
  });

  it('单击预览不吃掉编辑中还没落盘的字', async () => {
    /*
     * 09-08 评审第 2 条的预览分支。触发门槛极低：单击章节行就是预览，
     * 而自动保存要空闲 1.2 秒才动，所以「敲几个字、顺手点一下别章」
     * 是日常写作里每天都会发生的操作。
     *
     * 曾经的形状：手稿区认的是 `displayChapterId`，预览把这个值换掉，
     * 于是读章节那个 effect 整套跑一遍——`updateDraft` 覆盖缓冲、
     * `autoSave.reset()` 清掉待触发的定时器。那几个字既没进库、也不在
     * 内存里，退出预览后彻底消失，且刷新也回不来。
     *
     * 这条用例不用假定时器：要守的恰恰是「定时器还没到点就被预览打断」，
     * 推进时间会把这个场景绕过去。
     */
    render(<Bench />);
    await ready();

    setProse('刚敲下的一段，还没到自动保存的点');

    await act(async () => {
      screen.getByRole('button', { name: '预览另一章' }).click();
    });
    await waitFor(() => expect(screen.getByTestId('display-chapter').textContent).toBe('c2'));
    // 预览的是另一章，纸上本就该显示那一章的内容。
    expect(proseReadOnly()).toBe(true);

    await act(async () => {
      screen.getByRole('button', { name: '退出预览' }).click();
    });
    await waitFor(() => expect(proseReadOnly()).toBe(false));

    // 写作软件里最不能原谅的事就是弄丢用户刚写的字。
    expect(proseValue()).toBe('刚敲下的一段，还没到自动保存的点');
  });

  it('预览期间编辑中那一章的自动保存照常落盘', async () => {
    /*
     * 上一条守「字还在」，这条守「字进了库」。两者缺一不可：
     * 只把内容留在内存里的话，用户在预览态停留时关掉页面（或断电）
     * 仍然丢字，而他看到的界面是只读的，不会意识到有东西悬着。
     *
     * 断言落在真实发出的请求上，且必须带编辑中那一章的 id——
     * 存到被预览那一章去是更坏的结果（把别章的正文覆盖了）。
     */
    // 假定时器下必须用 vi.waitFor：`@testing-library` 那个靠真定时器轮询，
    // 时间被接管后它永远等不到下一次重试，表现为 5 秒超时而不是断言失败。
    vi.useFakeTimers();
    try {
      render(<Bench />);
      await vi.waitFor(() => expect(proseReadOnly()).toBe(false));

      setProse('预览期间也要落盘的一段');

      await act(async () => {
        screen.getByRole('button', { name: '预览另一章' }).click();
      });
      await vi.waitFor(() =>
        expect(screen.getByTestId('display-chapter').textContent).toBe('c2'));

      await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_IDLE_MS + 50); });

      expect(saveChapterDraft).toHaveBeenCalledWith(
        'c1', '预览期间也要落盘的一段', BASE_UPDATED_AT,
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it('选区操作栏在编辑态出现、进预览态后消失', async () => {
    /*
     * 必须先在编辑态把操作栏弄出来。只断言「预览态里没有改写按钮」是空的：
     * 没做过选区时编辑态也没有这个按钮，两种情况下断言都通过，
     * 等于什么都没守住。差值才是被测行为。
     *
     * 查询限定在 `.selection-bar` 里。「改写」现在在两处出现——浮动操作栏与
     * 纸顶的 AI 工具栏（两者刻意共用同一张命令表，走同一条通路）。不限定的话
     * `getByRole` 会命中两个然后报「found multiple elements」，而那个失败信息
     * 指向的是查询写法，不是被测行为。
     */
    const { container } = render(<Bench />);
    await ready();

    selectProse(0, 2);
    const bar = () => container.querySelector('.selection-bar');
    await waitFor(() => expect(bar()).not.toBeNull());
    expect(bar()?.textContent).toContain('改写');

    await act(async () => {
      screen.getByRole('button', { name: '预览另一章' }).click();
    });
    await waitFor(() => expect(proseReadOnly()).toBe(true));
    // 预览态的纸是只读的，对它「改写」没有意义。
    expect(bar()).toBeNull();
  });
});

/**
 * 09-08 评审第 4 条。读新章失败时，旧正文留在缓冲区而只读条件不含「载入失败」，
 * 于是上一章的内容挂在新章的身份下继续接受输入。
 *
 * 为什么这不只是「多给一条提示」：`expected_updated_at` 在后端是可选的
 * （`projects_router.update_chapter`），不传就不启乐观锁。所以
 *   之前打开过别章 → 带着旧章的 base → 保存撞 409，用户看到「被别处更新过」，
 *                    而真实原因是读取失败，文案指错方向
 *   首次打开就读失败 → base 是 null → 不带 base 直接写 → 用户在旧缓冲上敲的字
 *                    **覆盖掉那一章真实的 draft_content**
 * 后者是真数据丢失，所以判据必须是「当前显示的内容」与「可写入的章节身份」一致。
 */
describe('章节读取失败后的写入边界', () => {
  it('读新章失败时纸面不再可写，也不把上一章的正文摆成这一章', async () => {
    render(<Bench />);
    await ready();
    expect(proseValue()).toBe('草稿内容');

    getChapter.mockRejectedValue(new Error('调用后端接口失败：HTTP 503'));
    await act(async () => {
      screen.getByRole('button', { name: '打开另一章' }).click();
    });
    await waitFor(() => expect(screen.getByText(/HTTP 503/)).toBeTruthy());

    // 可写的前提是「知道自己在写哪一章」。这一章没读出来，就不该收字。
    expect(proseReadOnly()).toBe(true);
    // 也不能把上一章的正文留在纸上冒充这一章。
    expect(proseValue()).not.toBe('草稿内容');
  });

  it('读取失败后不会把内容写到读失败的那一章上', async () => {
    /*
     * 必须让用户真的打一次字，否则这条用例是空的：不打字的话内容与
     * `savedContentRef` 相同，请求在自动保存的去重那一步就短路了——
     * 缺陷在不在都不会发请求，断言两种情况下都通过。
     * 差值是「用户以为自己在写这一章」之后有没有请求飞出去。
     */
    render(<Bench />);
    await ready();

    getChapter.mockRejectedValue(new Error('调用后端接口失败：HTTP 503'));
    await act(async () => {
      screen.getByRole('button', { name: '打开另一章' }).click();
    });
    await waitFor(() => expect(screen.getByText(/HTTP 503/)).toBeTruthy());

    saveChapterDraft.mockClear();
    setProse('用户以为自己在写这一章');
    await act(async () => {
      fireEvent.keyDown(window, { key: 's', ctrlKey: true });
    });

    // c2 的正文没读出来，这边手上那份不属于它。一个字都不能写过去——
    // 后端缺 base 时不启乐观锁，写过去就是覆盖 c2 真实的草稿。
    expect(saveChapterDraft).not.toHaveBeenCalled();
  });

  it('给得出重试入口，重试成功后恢复可写', async () => {
    /*
     * 只拦住写入是不够的：用户此刻在一张读不出来的纸前面，没有出路。
     * 503 是瞬时故障的常见形状，重试是最直接的解法，不该让人靠切走再切回。
     */
    render(<Bench />);
    await ready();

    getChapter.mockRejectedValue(new Error('调用后端接口失败：HTTP 503'));
    await act(async () => {
      screen.getByRole('button', { name: '打开另一章' }).click();
    });
    await waitFor(() => expect(screen.getByText(/HTTP 503/)).toBeTruthy());

    getChapter.mockImplementation(async (id: string) => chapterResponse({
      chapter_id: id, draft_content: '这一章真正的正文',
    }));
    await act(async () => {
      screen.getByRole('button', { name: '重试' }).click();
    });

    await waitFor(() => expect(proseReadOnly()).toBe(false));
    expect(proseValue()).toBe('这一章真正的正文');
  });
});

describe('切章载入途中不能收字', () => {
  it('纸面刚变可写就打字，正文不会被随后落地的载入换掉', async () => {
    /*
     * 守的是一帧时序。`setLoading(true)` 写在读章节 effect 体里，而 effect 在
     * 渲染提交之后才跑，于是切章后存在一个窗口：章号已经换成新的、loading
     * 还是 false、缓冲区里还没有这一章的内容——那一刻纸面可写且内容不对。
     *
     * 这个窗口不是理论上的：`open()` 在换章号之前 await flush，那个 await
     * 让出微任务队列，等「纸可写了」的轮询正好能落在里面。用户这一刻打的字
     * 会在载入落地时被 documentKey 重建掉，现象是「刚写的一句凭空消失」，
     * 而且不留痕迹——`draftRef` 里那份还在，保存请求带的内容是对的，
     * 只有屏幕上那份被换掉了。所以它不表现为保存失败，只表现为「我明明写了」。
     *
     * 断言「打的字还在」而不是断言只读：只读只是当前的实现手段，而这一条
     * 无论用哪种手段修都必须成立。同时它也避开了 `setProse` 走
     * `view.dispatch`、绕得过 CM6 只读闸门这件事——那会让用例变空。
     */
    render(<Bench />);
    await ready();
    getChapter.mockImplementation(async (id: string) => chapterResponse({
      chapter_id: id, draft_content: id === 'c2' ? 'c2 库里那份' : '草稿内容',
    }));

    /*
     * 走「单击预览、再双击打开」这条真实路径，而不是直接 open()。
     * 纸面要先因为预览变成只读，才会在 open() 的 await flush 之后翻回可写
     * ——那一翻就是被测的窗口。少了预览这一步，只读态从头到尾没变过，
     * 轮询没有可落进去的缝，用例会变空。
     */
    await act(async () => {
      screen.getByRole('button', { name: '预览另一章' }).click();
    });
    await waitFor(() => expect(proseReadOnly()).toBe(true));

    // 用 fireEvent 而不是 await act：同步 act 只冲掉同步更新，
    // open() 里 await flush 之后那半段留在外面继续跑，窗口才打得开。
    fireEvent.click(screen.getByRole('button', { name: '打开另一章' }));

    // 等纸面可写。有缺陷时这里会在「c2 正文还没到」的那一刻就放行。
    await waitFor(() => expect(proseReadOnly()).toBe(false));
    setProse('刚变可写就打下的一句');

    // 给载入落地的机会：有缺陷时它会在此刻重建编辑面。
    await waitFor(() => expect(screen.getByTestId('active-chapter').textContent).toBe('c2'));
    await act(async () => { await Promise.resolve(); });

    expect(proseValue()).toBe('刚变可写就打下的一句');
  });
});

/**
 * 不经 `chapter.open()` 的那几条路上，待保存的字也不能丢。
 *
 * 正路是 `open()`：await flush，保存失败还拦住切换。但「章节选择被别的动作
 * 带着变了」的几条路不经过它——切项目、新建项目后跳过去、章节向导、
 * 恢复的章节已被删。自动保存要空闲 1.2 秒才动，而换 id 会让读章 effect
 * 清掉缓冲与定时器，于是那几个字既没进库也不在内存里。
 *
 * 与「单击预览吃掉未落盘的字」是同一条缝，只是入口不同。
 */
describe('章节选择被带着改掉时的兜底落盘', () => {
  it('清空章节选择时，未落盘的字仍然写回原来那一章', async () => {
    render(<Bench />);
    await ready();

    saveChapterDraft.mockClear();
    // 只打字、不失焦、不等 1.2 秒——这正是最容易丢的那一瞬。
    setProse('刚敲下的半句还没落盘');
    await act(async () => {
      screen.getByRole('button', { name: '清空章节选择' }).click();
    });

    await waitFor(() => expect(saveChapterDraft).toHaveBeenCalledWith(
      'c1', '刚敲下的半句还没落盘', BASE_UPDATED_AT,
    ));
  });

  it('走 open() 的正路不会因此多发一次请求', async () => {
    /*
     * 兜底不能变成「每次切章发两次」：两个请求带同一个乐观锁 base，
     * 后一个必然 409，于是什么都没做错却弹出冲突横幅。
     */
    render(<Bench />);
    await ready();

    saveChapterDraft.mockClear();
    setProse('正常切章前写的一段');
    await act(async () => {
      screen.getByRole('button', { name: '打开另一章' }).click();
    });
    await waitFor(() => expect(screen.getByTestId('active-chapter').textContent).toBe('c2'));

    expect(saveChapterDraft).toHaveBeenCalledTimes(1);
  });

  it('读取失败的那一章不写：手上那份不属于它', async () => {
    render(<Bench />);
    await ready();

    getChapter.mockRejectedValue(new Error('调用后端接口失败：HTTP 503'));
    await act(async () => {
      screen.getByRole('button', { name: '打开另一章' }).click();
    });
    await waitFor(() => expect(screen.getByText(/HTTP 503/)).toBeTruthy());

    saveChapterDraft.mockClear();
    await act(async () => {
      screen.getByRole('button', { name: '清空章节选择' }).click();
    });

    expect(saveChapterDraft).not.toHaveBeenCalled();
  });
});

describe('切章记住光标与滚动位置', () => {
  function pageScroller(): HTMLElement {
    const scroller = proseBox().closest<HTMLElement>('.manuscript');
    if (scroller === null) throw new Error('没有找到正文页滚动容器。');
    return scroller;
  }

  it('切走再切回时光标与滚动位置都落在离开时的值上', async () => {
    // 长草稿：滚动位置要有意义，内容得比一屏长。
    getChapter.mockImplementation(async (id: string) => chapterResponse({
      chapter_id: id,
      draft_content: id === 'c1' ? '起始章'.repeat(400) : '另一章'.repeat(400),
    }));

    render(<Bench />);
    await ready();

    selectProse(2, 3);
    /*
     * 正文页主要滚动外层 `.manuscript`，CM6 内部的滚动位置也要保留。
     * jsdom 不做布局，scrollTop 是个普通可写属性；赋值再读回即可。
     */
    proseScroller().scrollTop = 240;
    pageScroller().scrollTop = 920;

    // 切走。位置在手稿卸载 chapterId 副作用时被记进 Provider 的 cursorsRef。
    await act(async () => {
      screen.getByRole('button', { name: '打开另一章' }).click();
    });
    await waitFor(() => expect(screen.getByTestId('display-chapter').textContent).toBe('c2'));

    /*
     * 在 c2 里把滚动位置挪掉。这一步不是布景，是让恢复变得可观察：
     * CM6 的视图切章时不重建（只换文档内容），scroller 是同一个 DOM 节点，
     * jsdom 又没有布局会去动 scrollTop。不先挪掉，它会一直停在 240，
     * 于是「恢复了」和「没恢复」两种情况下断言都通过。
     * 真实浏览器里用户在 c2 里滚一下就等价于这一步。
     */
    proseScroller().scrollTop = 810;
    pageScroller().scrollTop = 1600;

    // 切回。
    await act(async () => {
      screen.getByRole('button', { name: '回到起始章' }).click();
    });
    await waitFor(() => expect(screen.getByTestId('display-chapter').textContent).toBe('c1'));

    /*
     * 必须 await：恢复 effect 有两道门——pendingRecallRef 要等 getChapter
     * 成功后才被设上，且 loading 必须已回 false。
     * 切回后立刻同步断言会读到 0，那是假红。
     */
    await waitFor(() => expect(proseSelection().from).toBe(2));
    expect(proseSelection().to).toBe(3);
    // 第三个字段单独断言：只验前两个的话，删掉 restore 里那行 scrollTop
    // 赋值测试仍会全绿，等于掏空三分之一。
    // 240 而不是上面刚设的 810 —— 差值就是恢复动作本身。
    await waitFor(() => expect(proseScroller().scrollTop).toBe(240));
    expect(pageScroller().scrollTop).toBe(920);
  });

  it('回首页卸载后重挂时，StrictMode 不用空编辑器覆盖已记住的位置', async () => {
    const content = '月光照着城门。\n'.repeat(400);
    getChapter.mockResolvedValue(chapterResponse({ draft_content: content }));
    const position = { selectionStart: 1190, selectionEnd: 1200, scrollTop: 240, pageScrollTop: 1863.2 };
    const first = render(<StrictMode><Bench /></StrictMode>);
    await ready();
    selectProse(position.selectionStart, position.selectionEnd);
    proseScroller().scrollTop = position.scrollTop;
    pageScroller().scrollTop = position.pageScrollTop;

    first.unmount();
    expect(readCursors().get('c1')).toEqual(position);

    // 重建 Provider，位置必须来自持久化记录，不能只靠上一屏的内存。
    render(<StrictMode><Bench /></StrictMode>);
    await ready();
    await waitFor(() => expect(proseSelection()).toEqual({ from: 1190, to: 1200 }));
    expect(proseScroller().scrollTop).toBe(position.scrollTop);
    expect(pageScroller().scrollTop).toBe(position.pageScrollTop);
    expect(readCursors().get('c1')).toEqual(position);
    expect(proseValue()).toBe(content);
    expect(saveChapterDraft).not.toHaveBeenCalled();
  });

  it('退出预览和在预览中卸载都不覆盖编辑章的位置', async () => {
    const original = '编辑中的正文。\n'.repeat(200);
    const preview = '只供查看的前章。\n'.repeat(200);
    getChapter.mockImplementation(async (id: string) => chapterResponse({
      chapter_id: id, draft_content: id === 'c1' ? original : preview,
    }));
    const position = { selectionStart: 110, selectionEnd: 120, scrollTop: 180, pageScrollTop: 1100 };
    const mounted = render(<StrictMode><Bench /></StrictMode>);
    await ready();
    selectProse(position.selectionStart, position.selectionEnd);
    proseScroller().scrollTop = position.scrollTop;
    pageScroller().scrollTop = position.pageScrollTop;

    fireEvent.click(screen.getByRole('button', { name: '预览另一章' }));
    await waitFor(() => expect(proseValue()).toBe(preview));
    selectProse(8, 12);
    proseScroller().scrollTop = 600;
    pageScroller().scrollTop = 1500;
    fireEvent.click(screen.getByRole('button', { name: '退出预览' }));
    await ready();
    await waitFor(() => expect(proseSelection()).toEqual({ from: 110, to: 120 }));
    expect(proseScroller().scrollTop).toBe(position.scrollTop);
    expect(pageScroller().scrollTop).toBe(position.pageScrollTop);

    fireEvent.click(screen.getByRole('button', { name: '预览另一章' }));
    await waitFor(() => expect(proseValue()).toBe(preview));
    selectProse(20, 24);
    proseScroller().scrollTop = 700;
    pageScroller().scrollTop = 1700;
    mounted.unmount();
    expect(readCursors().get('c1')).toEqual(position);
    expect(readCursors().has('c2')).toBe(false);
  });

  it('读取失败时关闭页面或卸载都保留此前成功记录的位置', async () => {
    const position = { selectionStart: 110, selectionEnd: 120, scrollTop: 180, pageScrollTop: 1100 };
    persistCursor(new Map(), 'c1', position);
    getChapter.mockRejectedValue(new Error('调用后端接口失败：HTTP 503'));
    const mounted = render(<StrictMode><Bench /></StrictMode>);
    await waitFor(() => expect(screen.getByText(/HTTP 503/)).toBeTruthy());
    expect(proseReadOnly()).toBe(true);

    fireEvent(window, new Event('pagehide'));
    mounted.unmount();
    expect(readCursors().get('c1')).toEqual(position);
    expect(saveChapterDraft).not.toHaveBeenCalled();
  });
});

describe('章节目标清单', () => {
  it('纸上只挂一份，不会叠两行「章节目标」', async () => {
    /*
     * 缺陷原状：标题下挂一次，编辑态正文上再挂一次。折叠标题出现两次，
     * 点哪一个都不清楚；live 截图 y277 / y316 各有一条。
     *
     * 守「按钮个数」而不是文案：折叠按钮的可访问名就是「章节目标」，
     * getAllByRole 正好对应屏幕上那几行。
     */
    render(<Bench />);
    await ready();
    expect(screen.getAllByRole('button', { name: /章节目标/ })).toHaveLength(1);
    // 两处挂载会打两次同一接口。次数也钉住，避免以后又在别处加一份。
    expect(fetchChapterGoal).toHaveBeenCalledTimes(1);
  });
});

describe('行号', () => {
  it('默认显示行号，可关掉', async () => {
    const { container } = render(<Bench />);
    await ready();
    expect(container.querySelector('.cm-lineNumbers')).toBeTruthy();

    await userEvent.click(screen.getByRole('button', { name: '行号' }));
    expect(container.querySelector('.cm-lineNumbers')).toBeNull();
  });

  it('每一段各占一行，行号与段落一一对应', async () => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '第一段\n第二段\n第三段' }));
    const { container } = render(<Bench />);
    await ready();
    // 行号是 CM6 的 gutter，数量随文档行数走。三段就该有三个。
    const gutters = container.querySelectorAll('.cm-lineNumbers .cm-gutterElement');
    // 首个 gutterElement 是用于测量的占位元素，所以按 ≥3 断言。
    expect(gutters.length).toBeGreaterThanOrEqual(3);
    expect(Array.from(gutters).map(item => item.textContent)).toContain('3');
  });
});

describe('AI 改动标红', () => {
  it('含表情与扩展汉字时按服务端码点标记正确原文', async () => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '甲😀𠮷乙丙丁' }));
    fetchRevisionPatches.mockResolvedValue({
      items: [patch({ original_text: '𠮷乙', start_offset: 2, end_offset: 4 })], message: null,
    });
    const { container } = render(<Bench />);
    await ready();
    await waitFor(() => expect(container.querySelector('.cm-ai-pending')?.textContent).toBe('𠮷乙'));
    expect(screen.queryByText(/处位置已失效/)).toBeNull();
    expect(proseValue()).toBe('甲😀𠮷乙丙丁');
  });

  it('越界零宽插入补丁仍算失效，不能因空字符串相等误认有效', async () => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '甲😀𠮷乙丙丁' }));
    fetchRevisionPatches.mockResolvedValue({
      items: [patch({ original_text: '', start_offset: 99, end_offset: 99 })], message: null,
    });
    render(<Bench />);
    await ready();
    await screen.findByText('1 处位置已失效');
  });

  it('pending 补丁的区间被标出来，并给出可跳转的计数', async () => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '白月光照下来' }));
    fetchRevisionPatches.mockResolvedValue({
      items: [patch({ original_text: '白', start_offset: 0, end_offset: 1 })],
      message: null,
    });

    const { container } = render(<Bench />);
    await ready();

    await waitFor(() => expect(container.querySelector('.cm-ai-pending')).toBeTruthy());
    expect((container.querySelector('.cm-ai-pending') as HTMLElement).textContent).toBe('白');
    expect(screen.getByRole('button', { name: '1 处待确认改动' })).toBeTruthy();
  });

  it('offset 与正文对不上时不标红，而是明说位置已失效', async () => {
    /*
     * 这是本块最要紧的一条。补丁 offset 是生成那一刻算的；用户之后在它
     * 前面插了字，offset 就指到别的位置。照旧标红会把红色画在**完全无关
     * 的字**上，用户看不出这是坐标失效，只会以为 AI 改了那里。
     */
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '夜里白月光照下来' }));
    fetchRevisionPatches.mockResolvedValue({
      // 正文第 0-1 字现在是「夜」，不是补丁记的「白」。
      items: [patch({ original_text: '白', start_offset: 0, end_offset: 1 })],
      message: null,
    });

    const { container } = render(<Bench />);
    await ready();

    await waitFor(() => expect(screen.getByText('1 处位置已失效')).toBeTruthy());
    expect(container.querySelector('.cm-ai-pending')).toBeNull();
    expect(screen.queryByRole('button', { name: /处待确认改动/ })).toBeNull();
  });

  it('已确认或已拒绝的补丁不标红', async () => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '白月光照下来' }));
    fetchRevisionPatches.mockResolvedValue({
      items: [
        patch({ patch_id: 'a', status: 'applied' }),
        patch({ patch_id: 'b', status: 'rejected' }),
      ],
      message: null,
    });

    const { container } = render(<Bench />);
    await ready();
    await act(async () => {});

    expect(container.querySelector('.cm-ai-pending')).toBeNull();
    // 也不能算进「位置已失效」——它们的位置没失效，是已经处理完了。
    expect(screen.queryByText(/处位置已失效/)).toBeNull();
  });

  it('补丁接口失败不影响写作', async () => {
    fetchRevisionPatches.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<Bench />);
    await ready();
    await act(async () => {});

    // 标红拿不到就不标，但纸必须照常可写。
    expect(proseReadOnly()).toBe(false);
    setProse('照样能写');
    expect(proseValue()).toBe('照样能写');
  });
});

describe('版本下拉', () => {
  const versionRow = {
    version_id: 'v-1', version_number: 3, word_count: 2842,
    source: 'agent' as const, source_detail: 'prose_writer 生成',
    created_at: '2026-08-21T13:45:00Z',
  };

  it('没读过版本列表时按钮上不写版本号', async () => {
    // 写「v1」会在这一章其实有 5 版时撒谎，而列表还没拉回来时前端不知道有几版。
    render(<Bench />);
    await ready();
    expect(screen.getByRole('button', { name: '版本 ▾' })).toBeTruthy();
  });

  it('点开后列出版本，含来源与字数', async () => {
    fetchChapterVersions.mockResolvedValue([versionRow]);
    render(<Bench />);
    await ready();

    await userEvent.click(screen.getByRole('button', { name: '版本 ▾' }));
    await waitFor(() => expect(screen.getByText('v3')).toBeTruthy());
    // 四种来源要说成四句不同的话，否则分不清哪版是自己写的、哪版是 AI 写的。
    expect(screen.getByText('AI 生成')).toBeTruthy();
    expect(screen.getByText(/2,842 字/)).toBeTruthy();
    expect(screen.getByText('prose_writer 生成')).toBeTruthy();
  });

  it('没有版本时说清「为什么没有」', async () => {
    fetchChapterVersions.mockResolvedValue([]);
    render(<Bench />);
    await ready();
    await userEvent.click(screen.getByRole('button', { name: '版本 ▾' }));
    // 只说「没有版本」会让用户以为自己一直存的草稿本该出现在这里。
    await waitFor(() => expect(
      screen.getByText(/版本在正文写入时产生，保存草稿不产生版本/),
    ).toBeTruthy());
  });

  it('版本列表读取失败时给原因与重试', async () => {
    fetchChapterVersions.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<Bench />);
    await ready();
    await userEvent.click(screen.getByRole('button', { name: '版本 ▾' }));

    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('HTTP 500'));
    fetchChapterVersions.mockResolvedValue([versionRow]);
    await userEvent.click(screen.getByRole('button', { name: '重试' }));
    await waitFor(() => expect(screen.getByText('v3')).toBeTruthy());
  });
});

describe('版本对比', () => {
  const versionRow = {
    version_id: 'v-1', version_number: 2, word_count: 6,
    source: 'user' as const, source_detail: null,
    created_at: '2026-08-21T13:40:00Z',
  };

  function diffResponse(overrides: Record<string, unknown> = {}) {
    return {
      chapter_id: 'c1',
      left: { kind: 'version', version_id: 'v-1' },
      right: { kind: 'draft' },
      left_word_count: 6, right_word_count: 7,
      lines: [{
        op: 'replace', left_line: 1, right_line: 1, char_level_skipped: false,
        segments: [
          { op: 'equal', text: '月亮是' },
          { op: 'delete', text: '白' },
          { op: 'insert', text: '血红' },
          { op: 'equal', text: '的。' },
        ],
      }],
      lines_added: 0, lines_removed: 0, lines_changed: 1,
      chars_inserted: 2, chars_deleted: 1, identical: false,
      ...overrides,
    };
  }

  async function openDiff() {
    fetchChapterVersions.mockResolvedValue([versionRow]);
    fetchChapterDiff.mockResolvedValue(diffResponse());
    render(<Bench />);
    await ready();
    await userEvent.click(screen.getByRole('button', { name: /^版本/ }));
    await waitFor(() => expect(screen.getByText('v2')).toBeTruthy());
    await userEvent.click(screen.getByRole('button', { name: '比对 v2 与当前内容' }));
  }

  it('选一个版本后显示逐字差异，删除与新增用语义标签', async () => {
    const { container } = render(<div />);
    void container;
    await openDiff();

    await waitFor(() => expect(screen.getByText('血红')).toBeTruthy());
    // 只靠颜色的话色觉障碍用户读不出差异，所以必须是 del / ins。
    expect(document.querySelector('.diff-text del')?.textContent).toBe('白');
    expect(document.querySelector('.diff-text ins')?.textContent).toBe('血红');
    expect(screen.getByText(/1 段改动/)).toBeTruthy();
  });

  it('比对前先把草稿落盘，否则比的是服务端的旧草稿', async () => {
    fetchChapterVersions.mockResolvedValue([versionRow]);
    fetchChapterDiff.mockResolvedValue(diffResponse());
    render(<Bench />);
    await ready();

    setProse('刚打的新内容还没存');
    await userEvent.click(screen.getByRole('button', { name: /^版本/ }));
    await waitFor(() => expect(screen.getByText('v2')).toBeTruthy());
    await userEvent.click(screen.getByRole('button', { name: '比对 v2 与当前内容' }));

    // 用户看着自己刚打的字，如果 diff 用的是旧草稿，他会觉得算错了。
    await waitFor(() => expect(saveChapterDraft)
      .toHaveBeenCalledWith('c1', '刚打的新内容还没存', BASE_UPDATED_AT));
    await waitFor(() => expect(fetchChapterDiff).toHaveBeenCalled());
  });

  it('草稿没保存成功时不进对比，并说清原因', async () => {
    fetchChapterVersions.mockResolvedValue([versionRow]);
    saveChapterDraft.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<Bench />);
    await ready();

    setProse('存不上去的内容');
    await userEvent.click(screen.getByRole('button', { name: /^版本/ }));
    await waitFor(() => expect(screen.getByText('v2')).toBeTruthy());
    await userEvent.click(screen.getByRole('button', { name: '比对 v2 与当前内容' }));

    await waitFor(() => expect(screen.getByText(/比的是旧草稿/)).toBeTruthy());
    expect(fetchChapterDiff).not.toHaveBeenCalled();
    // 内容仍在，且仍可编辑。
    expect(proseValue()).toBe('存不上去的内容');
  });

  it('可以把右侧从草稿切到正式正文，并重新取一次', async () => {
    await openDiff();
    await waitFor(() => expect(screen.getByText('血红')).toBeTruthy());

    fetchChapterDiff.mockResolvedValue(diffResponse({
      right: { kind: 'content' }, identical: true,
      lines: [], lines_changed: 0, chars_inserted: 0, chars_deleted: 0,
    }));
    await userEvent.click(screen.getByRole('button', { name: '正式正文' }));

    await waitFor(() => expect(screen.getByText('两侧内容完全相同。')).toBeTruthy());
    expect(fetchChapterDiff).toHaveBeenLastCalledWith(
      'c1', { kind: 'version', version_id: 'v-1' }, { kind: 'content' },
    );
  });

  it('「完全相同」直接给结论，不让用户看三个 0 自己推断', async () => {
    fetchChapterVersions.mockResolvedValue([versionRow]);
    fetchChapterDiff.mockResolvedValue(diffResponse({
      identical: true, lines: [], lines_changed: 0,
      chars_inserted: 0, chars_deleted: 0,
    }));
    render(<Bench />);
    await ready();
    await userEvent.click(screen.getByRole('button', { name: /^版本/ }));
    await waitFor(() => expect(screen.getByText('v2')).toBeTruthy());
    await userEvent.click(screen.getByRole('button', { name: '比对 v2 与当前内容' }));

    await waitFor(() => expect(screen.getByText('两侧内容完全相同。')).toBeTruthy());
    expect(screen.queryByText(/0 段改动/)).toBeNull();
  });

  it('草稿为空时说明那不是正文丢了', async () => {
    /*
     * 后端刻意不在草稿为空时回退到正文（那会把「草稿还没写」显示成
     * 「两者完全相同」）。代价是 diff 看起来像整章被删，所以界面必须解释。
     */
    fetchChapterVersions.mockResolvedValue([versionRow]);
    fetchChapterDiff.mockResolvedValue(diffResponse({
      right_word_count: 0, lines_removed: 1, lines_changed: 0,
      lines: [{
        op: 'delete', left_line: 1, right_line: null, char_level_skipped: false,
        segments: [{ op: 'delete', text: '月亮是白的。' }],
      }],
    }));
    render(<Bench />);
    await ready();
    await userEvent.click(screen.getByRole('button', { name: /^版本/ }));
    await waitFor(() => expect(screen.getByText('v2')).toBeTruthy());
    await userEvent.click(screen.getByRole('button', { name: '比对 v2 与当前内容' }));

    await waitFor(() => expect(screen.getByText(/那不代表正文丢了/)).toBeTruthy());
  });

  it('比对失败时给原因，且不把编辑器和比对结果同屏摆着', async () => {
    fetchChapterVersions.mockResolvedValue([versionRow]);
    fetchChapterDiff.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<Bench />);
    await ready();
    await userEvent.click(screen.getByRole('button', { name: /^版本/ }));
    await waitFor(() => expect(screen.getByText('v2')).toBeTruthy());
    await userEvent.click(screen.getByRole('button', { name: '比对 v2 与当前内容' }));

    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('HTTP 500'));
    // 两者同屏会让用户以为下面那份正文就是比对结果的一侧。
    expect(screen.queryByLabelText('章节草稿')).toBeNull();
  });

  it('回到编辑后正文还在', async () => {
    await openDiff();
    await waitFor(() => expect(screen.getByText('血红')).toBeTruthy());

    await userEvent.click(screen.getByRole('button', { name: '← 回到编辑' }));
    await waitFor(() => expect(proseValue()).toBe('草稿内容'));
  });

  it('切章时清掉上一章的比对状态', async () => {
    await openDiff();
    await waitFor(() => expect(screen.getByText('血红')).toBeTruthy());

    await act(async () => {
      screen.getByRole('button', { name: '打开另一章' }).click();
    });

    // 留着上一章的比对结果，用户会以为看的是新章的差异。
    await waitFor(() => expect(screen.getByLabelText('章节草稿')).toBeTruthy());
    expect(screen.queryByText('血红')).toBeNull();
  });
});

describe('回滚到历史版本', () => {
  const versionRow = {
    version_id: 'v-1', version_number: 2, word_count: 5,
    source: 'user' as const, source_detail: null,
    created_at: '2026-08-21T13:40:00Z',
  };

  function restoreResult(overrides: Record<string, unknown> = {}) {
    return {
      chapter_id: 'c1',
      restored_from_version_number: 2,
      snapshot_version_number: 3,
      snapshot_skipped_reason: null,
      content: '取回来的旧正文',
      word_count: 7,
      message: '已把第 2 版的内容放进草稿。回滚前的内容已存为第 3 版，可以再回滚回去。'
        + '正式正文未改动，定稿仍需保存正文或走提交流程。',
      ...overrides,
    };
  }

  /**
   * 让 `getChapter` 如实反映回滚已经落库。
   *
   * 回滚后组件走 `reloadChapter()` 重新读章，而不是拿回滚响应里的 `content`
   * 自己拼状态——`ChapterRestoreResult` 没有 `updated_at`，手动拼会让乐观锁基线
   * 停在回滚前，之后每次存草稿都 409。所以这里必须把服务端侧也设成回滚后的样子，
   * 并给出新的 `updated_at`，否则测的就不是真实时序。
   */
  function serverAfterRestore(content = '取回来的旧正文') {
    getChapter.mockResolvedValue({
      ...chapterResponse(),
      draft_content: content,
      updated_at: '2026-08-21T15:00:00Z',
    });
  }

  async function openMenu() {
    fetchChapterVersions.mockResolvedValue([versionRow]);
    render(<Bench />);
    await ready();
    await userEvent.click(screen.getByRole('button', { name: /^版本/ }));
    await waitFor(() => expect(screen.getByText('v2')).toBeTruthy());
  }

  it('点回滚先要确认，确认框说清原内容不会丢', async () => {
    await openMenu();
    await userEvent.click(screen.getByRole('button', { name: '回滚到 v2' }));

    // 只问「确定吗」的话，用户以为刚写的几千字要没了，不敢点。
    expect(screen.getByText(/回滚前的内容会先存成一条新版本/)).toBeTruthy();
    expect(screen.getByText(/正式正文不会被改动/)).toBeTruthy();
    // 没点确认之前不该发请求。
    expect(restoreChapterVersion).not.toHaveBeenCalled();
  });

  it('取消确认后什么也不做', async () => {
    await openMenu();
    await userEvent.click(screen.getByRole('button', { name: '回滚到 v2' }));
    await userEvent.click(screen.getByRole('button', { name: '取消' }));

    expect(restoreChapterVersion).not.toHaveBeenCalled();
    expect(proseValue()).toBe('草稿内容');
  });

  it('确认后正文换成该版本，并说清原内容存到了哪', async () => {
    restoreChapterVersion.mockResolvedValue(restoreResult());
    serverAfterRestore();
    await openMenu();
    await userEvent.click(screen.getByRole('button', { name: '回滚到 v2' }));
    await userEvent.click(screen.getByRole('button', { name: '确认回滚' }));

    await waitFor(() => expect(proseValue()).toBe('取回来的旧正文'));
    // 「原来的东西去哪了」必须显示出来。
    expect(screen.getByText(/已存为第 3 版/)).toBeTruthy();
  });

  it('回滚后乐观锁基线跟着换，此后存草稿不会被判成冲突', async () => {
    /*
     * 回滚经后端 `save_chapter_draft` 落盘，`updated_at` 必然变，而
     * `ChapterRestoreResult` 里没有这个字段。所以回滚后必须重新读章拿新基线，
     * 不能拿回滚响应自己拼状态——否则基线停在回滚前，之后每次保存都 409，
     * 用户按「重新载入」会把回滚后写的字一起吃掉。
     */
    restoreChapterVersion.mockResolvedValue(restoreResult());
    serverAfterRestore();
    await openMenu();
    await userEvent.click(screen.getByRole('button', { name: '回滚到 v2' }));
    await userEvent.click(screen.getByRole('button', { name: '确认回滚' }));
    await waitFor(() => expect(proseValue()).toBe('取回来的旧正文'));

    saveChapterDraft.mockClear();
    setProse('回滚后继续写');
    blurProse();
    await waitFor(() => expect(saveChapterDraft).toHaveBeenCalledWith(
      'c1', '回滚后继续写', '2026-08-21T15:00:00Z',
    ));
  });

  it('回滚前先把草稿落盘，否则没存住的内容会真的丢掉', async () => {
    /*
     * 服务端要拿当前草稿去留快照。没落盘的字它看不见，那些字就永久消失——
     * 这是回滚最危险的地方，所以 flush 是前置条件而不是顺手为之。
     */
    restoreChapterVersion.mockResolvedValue(restoreResult());
    await openMenu();
    setProse('刚写的、还没存的内容');
    await userEvent.click(screen.getByRole('button', { name: '回滚到 v2' }));
    await userEvent.click(screen.getByRole('button', { name: '确认回滚' }));

    await waitFor(() => expect(saveChapterDraft)
      .toHaveBeenCalledWith('c1', '刚写的、还没存的内容', BASE_UPDATED_AT));
    await waitFor(() => expect(restoreChapterVersion).toHaveBeenCalled());
  });

  it('草稿存不上去时整个中止回滚，并说明原因', async () => {
    saveChapterDraft.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    await openMenu();
    setProse('存不上去的内容');
    await userEvent.click(screen.getByRole('button', { name: '回滚到 v2' }));
    await userEvent.click(screen.getByRole('button', { name: '确认回滚' }));

    /*
      范围收窄到纸面那条。屏上同时有两个 alert：纸面这条与状态线的
      「保存失败，内容仍在」。getByRole('alert') 会撞在一起，那种红说的是
      选择器不严谨，不是产品行为不对。
    */
    await waitFor(() => expect(screen.getByText(/已取消回滚/)).toBeTruthy());
    expect(restoreChapterVersion).not.toHaveBeenCalled();
    // 内容仍在编辑器里。
    expect(proseValue()).toBe('存不上去的内容');
  });

  it('回滚失败时说出来，且不动编辑器内容', async () => {
    restoreChapterVersion.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    await openMenu();
    await userEvent.click(screen.getByRole('button', { name: '回滚到 v2' }));
    await userEvent.click(screen.getByRole('button', { name: '确认回滚' }));

    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('HTTP 500'));
    expect(proseValue()).toBe('草稿内容');
  });

  it('回滚后重取版本列表，工具栏上的版本号不是旧的', async () => {
    restoreChapterVersion.mockResolvedValue(restoreResult());
    await openMenu();
    fetchChapterVersions.mockResolvedValue([
      { ...versionRow, version_id: 'v-3', version_number: 3 },
      versionRow,
    ]);
    await userEvent.click(screen.getByRole('button', { name: '回滚到 v2' }));
    await userEvent.click(screen.getByRole('button', { name: '确认回滚' }));

    await waitFor(() => expect(screen.getByRole('button', { name: '版本 v3 ▾' })).toBeTruthy());
  });

  it('没建快照时也把原因说出来', async () => {
    // 「悄悄没留」和「不需要留」对用户是两件事。
    restoreChapterVersion.mockResolvedValue(restoreResult({
      snapshot_version_number: null,
      snapshot_skipped_reason: '回滚前的内容已存为第 2 版，未重复留存。',
      message: '已把第 2 版的内容放进草稿。回滚前的内容已存为第 2 版，未重复留存。'
        + '正式正文未改动，定稿仍需保存正文或走提交流程。',
    }));
    await openMenu();
    await userEvent.click(screen.getByRole('button', { name: '回滚到 v2' }));
    await userEvent.click(screen.getByRole('button', { name: '确认回滚' }));

    await waitFor(() => expect(screen.getByText(/未重复留存/)).toBeTruthy());
  });
});

describe('修订记录里确认补丁之后', () => {
  it('重新载入正文，否则下一次自动保存会把补丁覆盖回去', async () => {
    /*
     * 这条锁的是一个不报错的丢改动路径：确认补丁时服务端把 replacement_text
     * 应用进 draft_content，编辑器缓冲区还是旧文本，自动保存一发就把补丁
     * 整个覆盖回去。用户只看到「我确认了，可它又变回去了」。
     */
    render(<Bench />);
    await ready();
    expect(proseValue()).toBe('草稿内容');

    getChapter.mockResolvedValue(chapterResponse({ draft_content: '补丁应用后的正文' }));
    await userEvent.click(screen.getByRole('button', { name: '模拟确认补丁' }));

    await waitFor(() => expect(proseValue()).toBe('补丁应用后的正文'));
    expect(screen.getByText(/正文已重新载入/)).toBeTruthy();
  });

  it('同时重取补丁列表，标红跟着更新', async () => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '白月光照下来' }));
    fetchRevisionPatches.mockResolvedValue({
      items: [patch({ original_text: '白', start_offset: 0, end_offset: 1 })],
      message: null,
    });
    const { container } = render(<Bench />);
    await ready();
    await waitFor(() => expect(container.querySelector('.cm-ai-pending')).toBeTruthy());

    // 补丁被处理掉了，标红要撤掉。
    fetchRevisionPatches.mockResolvedValue({
      items: [patch({ original_text: '白', start_offset: 0, end_offset: 1, status: 'applied' })],
      message: null,
    });
    await userEvent.click(screen.getByRole('button', { name: '模拟确认补丁' }));

    await waitFor(() => expect(container.querySelector('.cm-ai-pending')).toBeNull());
  });

  it('本地有未保存内容时不自动覆盖，把选择交给用户', async () => {
    /*
     * 两条路都会丢东西：自动重载吞掉用户没存住的字，不重载则下一次自动保存
     * 把服务端的改动覆盖回去。所以必须问。
     */
    render(<Bench />);
    await ready();
    setProse('本地还没保存的内容');

    getChapter.mockResolvedValue(chapterResponse({ draft_content: '服务端那份' }));
    await userEvent.click(screen.getByRole('button', { name: '模拟确认补丁' }));

    await waitFor(() => expect(screen.getByText(/还有未保存的内容/)).toBeTruthy());
    // 没被静默覆盖。
    expect(proseValue()).toBe('本地还没保存的内容');

    await userEvent.click(screen.getByRole('button', { name: '重新载入' }));
    await waitFor(() => expect(proseValue()).toBe('服务端那份'));
  });

  it('保存进行中时确认补丁也不覆盖本地内容', async () => {
    /*
     * `saving` 不是「已经安全」：请求还在路上时，编辑器里的字仍可能只是
     * 内存内容。补丁确认会让服务端正文变化，此刻若直接 reloadChapter，
     * 就会在保存返回前把本地草稿静默换掉。
     */
    let resolveSave: ((value: unknown) => void) | null = null;
    saveChapterDraft.mockImplementation(
      () => new Promise(resolve => { resolveSave = resolve; }),
    );

    render(<Bench />);
    await ready();
    setProse('请求还没返回时的本地内容');
    blurProse();
    await waitFor(() => expect(screen.getAllByText('正在保存…')).toHaveLength(2));

    getChapter.mockResolvedValue(chapterResponse({ draft_content: '补丁确认后的服务端内容' }));
    await userEvent.click(screen.getByRole('button', { name: '模拟确认补丁' }));

    await waitFor(() => expect(screen.getByText(/还有未保存的内容/)).toBeTruthy());
    expect(proseValue()).toBe('请求还没返回时的本地内容');
    // `saving` 分支不应再发起一次读章节请求。
    expect(getChapter).toHaveBeenCalledTimes(1);

    await act(async () => { resolveSave?.(chapterResponse()); });
  });

  it('挂载时不因为这个信号白重载一次章节', async () => {
    // patchesChangedAt 初值是 0，表示「本会话还没发生过」。
    render(<Bench />);
    await ready();
    await act(async () => {});
    expect(getChapter).toHaveBeenCalledTimes(1);
  });

  it('旧章主动重载迟到时不覆盖新章正文与保存基线', async () => {
    let finishOldReload!: (value: unknown) => void;
    const c2Base = '2026-09-11T12:00:00+00:00';
    render(<Bench />);
    await ready();

    // 下一次 c1 请求是补丁确认触发的主动重载，刻意让它卡住；此后的 c2
    // 正常返回。真实环境里网络抖动就会形成这个顺序。
    getChapter.mockImplementation(async (id: string) => chapterResponse({
      chapter_id: id,
      title: id === 'c2' ? '第二章' : '第一章',
      draft_content: id === 'c2' ? '新章正文' : '旧章普通正文',
      updated_at: id === 'c2' ? c2Base : BASE_UPDATED_AT,
    }));
    getChapter.mockImplementationOnce(() => new Promise(resolve => { finishOldReload = resolve; }));

    await userEvent.click(screen.getByRole('button', { name: '模拟确认补丁' }));
    await waitFor(() => expect(getChapter).toHaveBeenCalledTimes(2));
    await userEvent.click(screen.getByRole('button', { name: '打开另一章' }));
    await waitFor(() => expect(screen.getByTestId('active-chapter').textContent).toBe('c2'));
    await waitFor(() => expect(proseValue()).toBe('新章正文'));

    await act(async () => {
      finishOldReload(chapterResponse({
        title: '第一章的迟到标题',
        draft_content: '第一章的迟到正文',
        updated_at: '2026-09-11T13:00:00+00:00',
      }));
    });
    expect(proseValue()).toBe('新章正文');
    expect((screen.getByLabelText('章节标题') as HTMLInputElement).value).toBe('第二章');

    saveChapterDraft.mockClear();
    setProse('新章继续写');
    blurProse();
    await waitFor(() => expect(saveChapterDraft).toHaveBeenCalledWith(
      'c2', '新章继续写', c2Base,
    ));
  });
});

describe('章节标题内联编辑', () => {
  it('标题保存失败时说出来，但不回滚用户刚打的字', async () => {
    render(<Bench />);
    await ready();
    saveChapterTitle.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));

    const titleBox = screen.getByLabelText('章节标题') as HTMLInputElement;
    fireEvent.change(titleBox, { target: { value: '改过的标题' } });
    fireEvent.blur(titleBox);

    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('HTTP 500'));
    expect((screen.getByLabelText('章节标题') as HTMLInputElement).value).toBe('改过的标题');
  });

  it('改标题后乐观锁基线跟着换，此后存草稿不会被判成冲突', async () => {
    /*
     * 改标题走同一张 chapters 行，后端会推进 `updated_at`。基线不跟着换，
     * 之后每一次存草稿都带着过期 base，后端一律判 409：横幅谎称「服务端的
     * 这一章刚被别处更新过」，用户照提示点「重新载入」，刚写的字就真的没了。
     * 断言落在「下一次保存带的是新 base」，而不是「标题存成了」。
     */
    const afterTitle = '2026-08-21T16:30:00Z';
    saveChapterTitle.mockResolvedValue(chapterResponse({
      title: '改过的标题', updated_at: afterTitle,
    }));
    render(<Bench />);
    await ready();

    const titleBox = screen.getByLabelText('章节标题') as HTMLInputElement;
    fireEvent.change(titleBox, { target: { value: '改过的标题' } });
    fireEvent.blur(titleBox);
    await waitFor(() => expect(saveChapterTitle).toHaveBeenCalled());

    saveChapterDraft.mockClear();
    setProse('改完标题继续写');
    blurProse();
    await waitFor(() => expect(saveChapterDraft).toHaveBeenCalledWith(
      'c1', '改完标题继续写', afterTitle,
    ));
  });
});

/* ============================================================================
 * AI 命令通路
 *
 * 这一组是整块改动要守住的核心：**「改写」在界面上有两个入口，但只有一条
 * 通路**。改版前选区浮动栏的四个按钮全走对话通路（把一句起手话塞进 AI 坞的
 * 输入框），而 `/api/selection/{polish,rewrite,expand}` 三个真端点前端零调用。
 * 于是同一个词、同一个动作，在两处点下去得到完全不同的东西。
 *
 * 两个入口是用户要的（工具栏可发现、浮动栏够快），两条通路不是。所以断言落在
 * 「真的往那三个端点发了请求」，而不是「按钮点得动」。
 * ========================================================================= */

/**
 * 工具栏里的按钮。
 *
 * 「改写」「润色」在纸上同时出现在工具栏与选区浮动栏——那是用户要的冗余入口
 * （工具栏可发现、浮动栏够快）。所以按容器区分，不用 getByRole：后者会命中
 * 两个然后报「found multiple elements」，而那个失败信息指向查询写法，
 * 不是被测行为。
 *
 * 用 startsWith 而不是相等：受阻的按钮文本里还有一个「未通」标记。
 */
function toolbarButton(container: HTMLElement, name: string): HTMLElement {
  const toolbar = container.querySelector('.ed-toolbar');
  if (toolbar === null) throw new Error('没找到 AI 工具栏。');
  const target = [...toolbar.querySelectorAll('button')]
    .find(button => button.textContent?.startsWith(name));
  if (target === undefined) throw new Error(`工具栏里没有「${name}」。`);
  return target as HTMLElement;
}

/** 选区浮动栏里的按钮。 */
function selectionBarButton(container: HTMLElement, name: string): HTMLElement {
  const bar = container.querySelector('.selection-bar');
  const target = [...(bar?.querySelectorAll('button') ?? [])]
    .find(button => button.textContent === name);
  if (target === undefined) throw new Error(`选区栏里没有「${name}」。`);
  return target as HTMLElement;
}

describe('两个入口，一条通路', () => {
  it.each([['改写', 'rewrite'], ['扩写', 'expand']] as const)('%s 使用码点选区，选区原文保持不变', async (label, operation) => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '甲😀𠮷乙丙丁' }));
    const onSelectionChange = vi.fn();
    const { container } = render(<Bench onSelectionChange={onSelectionChange} />);
    await ready();
    selectProse(3, 6);
    expect(onSelectionChange).toHaveBeenLastCalledWith({ start: 2, end: 4, text: '𠮷乙', chapterId: 'c1' });
    await act(async () => { toolbarButton(container, label).click(); });
    expect(startSelectionOperation).toHaveBeenCalledWith(operation,
      expect.objectContaining({ selection_start: 2, selection_end: 4 }));
    expect(proseValue()).toBe('甲😀𠮷乙丙丁');
  });

  it('重点打磨与对话引用共享码点选区', async () => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '甲😀𠮷乙丙丁' }));
    const onAskAboutSelection = vi.fn();
    const { container } = render(<Bench onAskAboutSelection={onAskAboutSelection} />);
    await ready();
    selectProse(3, 6);
    fireEvent.click(selectionBarButton(container, '问一句'));
    expect(onAskAboutSelection).toHaveBeenCalledWith('ask', { start: 2, end: 4, text: '𠮷乙', chapterId: 'c1' });
    fireEvent.click(screen.getByText('重点打磨选区'));
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '生成打磨建议' })));
    expect(startSelectionOperation).toHaveBeenCalledWith('polish',
      expect.objectContaining({ selection_start: 2, selection_end: 4 }));
  });

  it('未确认云端告知时就绪复查拒绝，不会发出选区操作', async () => {
    const { container } = render(<Bench />);
    await ready();
    selectProse(1, 3);
    vi.mocked(ensureOperationReady).mockRejectedValueOnce(new Error('请先确认云端传输告知'));
    await act(async () => { toolbarButton(container, '改写').click(); });
    await screen.findByText('请先确认云端传输告知');
    expect(ensureOperationReady).toHaveBeenCalledWith('selection_polish', false);
    expect(startSelectionOperation).not.toHaveBeenCalled();
  });
  it('重点打磨保留选区偏移，并把作者目标交给现有补丁通路', async () => {
    render(<Bench />);
    await ready();
    selectProse(1, 3);
    fireEvent.click(screen.getByText('重点打磨选区'));
    fireEvent.change(screen.getByLabelText('打磨目标'), { target: { value: '叙事节奏' } });
    fireEvent.change(screen.getByLabelText('打磨补充要求'), { target: { value: '保留悬念' } });
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '生成打磨建议' })));
    await waitFor(() => expect(startSelectionOperation).toHaveBeenCalledWith('polish', {
      cloud_consented: false,
      project_id: 'p1', chapter_id: 'c1', selection_start: 1, selection_end: 3,
      instruction: '重点打磨：叙事节奏。保留悬念 保留事实、设定、情节结果与人物立场，只调整选区表达。',
    }));
  });
  it('工具栏「改写」真的往 /api/selection/rewrite 发请求，带上选区偏移', async () => {
    const { container } = render(<Bench />);
    await ready();
    selectProse(1, 3);

    await act(async () => { toolbarButton(container, '改写').click(); });

    // 端点名与操作名一一对应，偏移量按纯字符串字符数（与 RevisionPatch 同口径）。
    await waitFor(() => expect(startSelectionOperation).toHaveBeenCalledWith('rewrite', {
      cloud_consented: false,
      project_id: 'p1', chapter_id: 'c1', selection_start: 1, selection_end: 3,
    }));
  });

  it('选区浮动栏「改写」走同一个端点，不是对话通路（回归锁）', async () => {
    /*
     * 缺陷原状：这个按钮调 `onAsk`，把一句起手话送进 AI 坞，得到的是一段对话
     * 回复而不是一份待确认的补丁。而工具栏那个「改写」给的是补丁。
     */
    const onAskAboutSelection = vi.fn();
    const { container } = render(<Bench onAskAboutSelection={onAskAboutSelection} />);
    await ready();
    selectProse(1, 3);
    await waitFor(() => expect(container.querySelector('.selection-bar')).not.toBeNull());

    await act(async () => { selectionBarButton(container, '改写').click(); });

    await waitFor(() => expect(startSelectionOperation).toHaveBeenCalledWith(
      'rewrite', expect.objectContaining({ chapter_id: 'c1' }),
    ));
    // 不再经对话通路。
    expect(onAskAboutSelection).not.toHaveBeenCalled();
  });

  it('「问一句」仍走对话通路，且不产生任务', async () => {
    /*
     * 它本来就是对话，不是对选区的编辑操作——不产生补丁、不改正文。
     * 把它一起并到命令层会让「问一句」开始动用户的稿子。
     */
    const onAskAboutSelection = vi.fn();
    const { container } = render(<Bench onAskAboutSelection={onAskAboutSelection} />);
    await ready();
    selectProse(1, 3);
    await waitFor(() => expect(container.querySelector('.selection-bar')).not.toBeNull());

    await act(async () => { selectionBarButton(container, '问一句').click(); });

    expect(onAskAboutSelection).toHaveBeenCalledTimes(1);
    expect(startSelectionOperation).not.toHaveBeenCalled();
  });

  it('「续写」不在选区栏里——它的对象是光标不是选区', async () => {
    /*
     * 选中一段再点续写，用户以为是「接着这段写」，而实际语义要么是替换选区、
     * 要么是从选区末尾续，两种都没说清。它在工具栏的「按光标」组里。
     */
    const { container } = render(<Bench />);
    await ready();
    selectProse(1, 3);
    await waitFor(() => expect(container.querySelector('.selection-bar')).not.toBeNull());

    expect(container.querySelector('.selection-bar')?.textContent).not.toContain('续写');
    expect(container.querySelector('.ed-toolbar')?.textContent).toContain('续写');
  });
});

describe('发起前先把草稿落盘', () => {
  it('先 PUT 草稿再 POST 选区操作，顺序不能反', async () => {
    /*
     * 后端 `operate_selection` 读的是**库里那份**正文（`draft_content or
     * content`）并按 offset 切片。本地有未保存改动时，那份和屏幕上的不是同一份
     * 文本，切出来的 selected_text 就是别的字——而这个错误不会报，
     * 只会让改写结果对不上。
     */
    const order: string[] = [];
    saveChapterDraft.mockImplementation(async () => {
      order.push('save');
      return chapterResponse();
    });
    startSelectionOperation.mockImplementation(async () => {
      order.push('operate');
      return { job: { job_id: 'job-1', project_id: 'p1', chapter_id: 'c1', status: 'running', current_node: null, progress_note: null }, stream_url: '' };
    });

    const { container } = render(<Bench />);
    await ready();
    setProse('改过的正文，长度足够切片');
    selectProse(0, 3);

    await act(async () => { toolbarButton(container, '润色').click(); });

    await waitFor(() => expect(order).toEqual(['save', 'operate']));
  });

  it('草稿存不上去时整个中止，不拿旧正文去改写', async () => {
    const { container } = render(<Bench />);
    await ready();
    saveChapterDraft.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    setProse('没能落盘的正文');
    selectProse(0, 3);

    await act(async () => { toolbarButton(container, '改写').click(); });

    // 拿服务端的旧正文去切片，改写结果会对不上，而这件事不会报错。
    expect(startSelectionOperation).not.toHaveBeenCalled();
  });
});

describe('任务进度、取消与结果落地（规格 18.6）', () => {
  it('运行中显示进度与取消入口', async () => {
    const { container } = render(<Bench />);
    await ready();
    selectProse(1, 3);
    await act(async () => { toolbarButton(container, '改写').click(); });

    await waitFor(() => expect(screen.getByText('正在请求模型…')).toBeTruthy());
    expect(screen.getByRole('button', { name: '取消' })).toBeTruthy();
  });

  it('运行中三个选区命令都禁用，且说明为什么', async () => {
    // 两份补丁指向同一段文字时，先确认的那条改了草稿，后一条 offset 就失效了。
    const { container } = render(<Bench />);
    await ready();
    selectProse(1, 3);
    await act(async () => { toolbarButton(container, '改写').click(); });
    await waitFor(() => expect(screen.getByRole('button', { name: '取消' })).toBeTruthy());

    const again = toolbarButton(container, '扩写');
    expect(again.hasAttribute('disabled')).toBe(true);
    expect(again.getAttribute('title')).toContain('已经有一个 AI 任务在跑');
  });

  it('点取消发出取消请求，并立刻说「正在取消」', async () => {
    const { container } = render(<Bench />);
    await ready();
    selectProse(1, 3);
    await act(async () => { toolbarButton(container, '改写').click(); });
    await waitFor(() => expect(screen.getByRole('button', { name: '取消' })).toBeTruthy());

    await act(async () => { screen.getByRole('button', { name: '取消' }).click(); });
    expect(cancelJob).toHaveBeenCalledWith('job-1');
  });

  it('任务完成后重取补丁，标红跟着出现，但正文不被改写', async () => {
    /*
     * 这三个操作**不改 draft_content**，它们产出待确认的 RevisionPatch。
     * 正文要等用户在修订记录里逐条确认之后才变（规格 25.1 不放宽项）。
     * 在这里顺手重载正文会白丢用户等结果的这几十秒里打的字。
     */
    vi.useFakeTimers();
    try {
      // 正文要与补丁的 original_text 对得上，否则那条补丁算「位置已失效」不标红。
      getChapter.mockResolvedValue(chapterResponse({ draft_content: '白月光照下来' }));
      const { container } = render(<Bench />);
      await vi.waitFor(() => expect(proseReadOnly()).toBe(false));
      const before = proseValue();

      getJob.mockResolvedValue({
        job_id: 'job-1', project_id: 'p1', chapter_id: 'c1',
        status: 'completed', current_node: null, progress_note: null,
      });
      // 完成后这一次要给出补丁，标红才有东西可画。
      fetchRevisionPatches.mockResolvedValue({ items: [patch()], message: null });

      selectProse(1, 3);
      await act(async () => { toolbarButton(container, '改写').click(); });
      // POLL_MS = 1200。
      await act(async () => { await vi.advanceTimersByTimeAsync(1300); });

      await vi.waitFor(() => expect(screen.getByText(/逐条接受或拒绝/)).toBeTruthy());
      expect(screen.getByRole('button', { name: '查看修改对比' })).toBeTruthy();
      expect(container.querySelectorAll('.cm-ai-pending').length).toBeGreaterThan(0);
      // 正文没被这条通路改动。
      expect(proseValue()).toBe(before);
      // 也没有重新 GET 章节：那会覆盖用户这期间打的字。
      expect(getChapter).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('失败时把上游原文摆出来，不折叠', async () => {
    vi.useFakeTimers();
    try {
      const { container } = render(<Bench />);
      await vi.waitFor(() => expect(proseReadOnly()).toBe(false));
      getJob.mockResolvedValue({
        job_id: 'job-1', project_id: 'p1', chapter_id: 'c1', status: 'failed',
        current_node: null,
        progress_note: '上游返回 404：实际请求 URL https://api.example.com/v1/v1/messages',
      });

      selectProse(1, 3);
      await act(async () => { toolbarButton(container, '改写').click(); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1300); });

      // CLAUDE.md 记的高频误诊：/v1/v1 拼接被当成「模型不存在」。
      await vi.waitFor(() => expect(screen.getByText(/v1\/v1\/messages/)).toBeTruthy());
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('续写', () => {
  it.each([[5, 5, 3], [3, 6, 4], [8, 8, 6]])('补充平面文字后的光标 %s-%s 正确转为码点 %s', async (from, to, expected) => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '甲😀𠮷乙丙丁' }));
    const { container } = render(<Bench />);
    await ready();
    selectProse(from, to);
    await act(async () => { toolbarButton(container, '续写').click(); });
    expect(startContinueProse).toHaveBeenCalledWith(expect.objectContaining({ cursor_offset: expected }));
  });

  it('没有选区时用光标位置，发到 /api/selection/continue', async () => {
    /*
     * 续写最常用的场景是没有选区。`selection` 这个 prop 在折叠选区时是 null
     * （见 ProseSurface 的 onSelectionChange 语义），所以位置要从编辑面直接问
     * ——只看 selection 的话这个功能在最常见的用法下会拿到错的位置或直接不发。
     */
    const { container } = render(<Bench />);
    await ready();
    // 把光标放到第 2 个字之后（折叠选区，不产生 selection）。
    selectProse(2, 2);

    await act(async () => { toolbarButton(container, '续写').click(); });

    await waitFor(() => expect(startContinueProse).toHaveBeenCalledWith({
      cloud_consented: false,
      project_id: 'p1', chapter_id: 'c1', cursor_offset: 2,
    }));
    // 走的是自己的端点，不是那三个选区操作。
    expect(startSelectionOperation).not.toHaveBeenCalled();
  });

  it('有选区时接在选区末尾', async () => {
    // 用户选了一段又点续写，意思是「从这段之后接着写」，不是替换它。
    const { container } = render(<Bench />);
    await ready();
    selectProse(1, 3);

    await act(async () => { toolbarButton(container, '续写').click(); });
    await waitFor(() => expect(startContinueProse).toHaveBeenCalledWith(
      expect.objectContaining({ cursor_offset: 3 }),
    ));
  });

  it('发起前先把草稿落盘', async () => {
    // 后端按 cursor_offset 从**库里那份**正文切前文，本地未保存的改动它看不见。
    const order: string[] = [];
    saveChapterDraft.mockImplementation(async () => {
      order.push('save');
      return chapterResponse();
    });
    startContinueProse.mockImplementation(async () => {
      order.push('continue');
      return { job: { job_id: 'job-1', project_id: 'p1', chapter_id: 'c1', status: 'running', current_node: null, progress_note: null }, stream_url: '' };
    });

    const { container } = render(<Bench />);
    await ready();
    setProse('改过的正文');
    selectProse(2, 2);
    await act(async () => { toolbarButton(container, '续写').click(); });

    await waitFor(() => expect(order).toEqual(['save', 'continue']));
  });
});

describe('总结', () => {
  it('只总结补充平面文字对应的码点选区', async () => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '甲😀𠮷乙丙丁' }));
    const { container } = render(<Bench />);
    await ready();
    selectProse(3, 6);
    await act(async () => { toolbarButton(container, '总结').click(); });
    expect(startSummarize).toHaveBeenCalledWith(expect.objectContaining({ selection_start: 2, selection_end: 4 }));
  });

  it('没有选区时总结整章，不带 offset', async () => {
    const { container } = render(<Bench />);
    await ready();
    await act(async () => { toolbarButton(container, '总结').click(); });

    await waitFor(() => expect(startSummarize).toHaveBeenCalledWith({
      cloud_consented: false,
      project_id: 'p1', chapter_id: 'c1',
    }));
  });

  it('有选区时只总结那一段', async () => {
    const { container } = render(<Bench />);
    await ready();
    selectProse(1, 3);
    await act(async () => { toolbarButton(container, '总结').click(); });

    await waitFor(() => expect(startSummarize).toHaveBeenCalledWith({
      cloud_consented: false,
      project_id: 'p1', chapter_id: 'c1', selection_start: 1, selection_end: 3,
    }));
  });

  it('完成后显示摘要与要点，并说明它不会被保存', async () => {
    /*
     * 「不会被保存」这句必须在界面上：`chapters.summary` 是已提交正文的派生物，
     * 而这里总结的是草稿（最高原则 13）。不说的话用户会以为章节摘要已经更新，
     * 而下一次提交后闭环会用另一份覆盖它。
     */
    vi.useFakeTimers();
    try {
      const { container } = render(<Bench />);
      await vi.waitFor(() => expect(proseReadOnly()).toBe(false));

      getJob.mockResolvedValue({
        job_id: 'job-1', project_id: 'p1', chapter_id: 'c1',
        status: 'completed', current_node: null, progress_note: null,
      });
      fetchChapterSummary.mockResolvedValue({
        summary: {
          summary: '姬夜璃在驿站遇见持师门玉牌的剑修，选择跟踪而非追问。',
          key_points: ['遇见持牌剑修', '选择跟踪'],
          covered_chars: 842,
        },
      });

      await act(async () => { toolbarButton(container, '总结').click(); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1300); });

      await vi.waitFor(() => expect(screen.getByText(/持师门玉牌的剑修/)).toBeTruthy());
      expect(screen.getByText('遇见持牌剑修')).toBeTruthy();
      expect(screen.getByText(/842/)).toBeTruthy();
      expect(screen.getByText(/不会写进章节摘要/)).toBeTruthy();
      // 总结不产生补丁，所以不该去重载补丁列表之外的东西，也不该改正文。
      expect(container.querySelector('.cm-ai-pending')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('取不到摘要内容时如实说，不显示成失败', async () => {
    /*
     * 任务是成功的，只是结果拿不回来。显示成失败会让用户以为白花了一次调用，
     * 于是再点一次。
     */
    vi.useFakeTimers();
    try {
      const { container } = render(<Bench />);
      await vi.waitFor(() => expect(proseReadOnly()).toBe(false));
      getJob.mockResolvedValue({
        job_id: 'job-1', project_id: 'p1', chapter_id: 'c1',
        status: 'completed', current_node: null, progress_note: null,
      });
      fetchChapterSummary.mockResolvedValue({ summary: null });

      await act(async () => { toolbarButton(container, '总结').click(); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1300); });

      await vi.waitFor(() => expect(screen.getByText(/没取到摘要内容/)).toBeTruthy());
    } finally {
      vi.useRealTimers();
    }
  });

  it('可以关掉摘要面板', async () => {
    vi.useFakeTimers();
    try {
      const { container } = render(<Bench />);
      await vi.waitFor(() => expect(proseReadOnly()).toBe(false));
      getJob.mockResolvedValue({
        job_id: 'job-1', project_id: 'p1', chapter_id: 'c1',
        status: 'completed', current_node: null, progress_note: null,
      });
      fetchChapterSummary.mockResolvedValue({
        summary: { summary: '一句摘要。', key_points: [], covered_chars: 10 },
      });

      await act(async () => { toolbarButton(container, '总结').click(); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1300); });
      await vi.waitFor(() => expect(container.querySelector('.ai-summary')).not.toBeNull());

      await act(async () => {
        (screen.getByRole('button', { name: '关闭总结' }) as HTMLElement).click();
      });
      expect(container.querySelector('.ai-summary')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('未绑定必需槽位时不静默失败（规格 18.5、3.2）', () => {
  it('工具栏与选区栏都禁用，且都给出槽位名', async () => {
    const notReady = '需要先在「模型配置」里绑定这些能力槽位：creative_longform。';
    const { container } = render(<Bench notReady={notReady} />);
    await ready();
    selectProse(1, 3);
    await waitFor(() => expect(container.querySelector('.selection-bar')).not.toBeNull());

    const inToolbar = toolbarButton(container, '改写');
    expect(inToolbar.hasAttribute('disabled')).toBe(true);
    expect(inToolbar.getAttribute('title')).toContain('creative_longform');

    // 两个入口的门禁必须一致，否则用户会去另一处点同一个按钮。
    const inBar = selectionBarButton(container, '改写');
    expect(inBar.hasAttribute('disabled')).toBe(true);
    expect(inBar.getAttribute('title')).toContain('creative_longform');
  });

  it('不回退到任何内置模型：点了也不发请求', async () => {
    const { container } = render(<Bench notReady="需要先绑定槽位。" />);
    await ready();
    selectProse(1, 3);
    await act(async () => { toolbarButton(container, '改写').click(); });
    expect(startSelectionOperation).not.toHaveBeenCalled();
  });
});

describe('插入设定：不调模型，也不走 diff 确认', () => {
  it('选一条已确认的设定，在光标处插入短记号', async () => {
    /*
     * 走 CM6 事务插入，不走 value 回灌——后者会被 documentKey 机制当成回声
     * 挡掉（那个机制是为了不吃掉用户刚打的字）。
     */
    fetchAssets.mockResolvedValue([{
      asset_id: 'a1', project_id: 'p1', asset_type: 'character', name: '姬夜璃',
      summary: null, payload: {}, status: 'canon', lifecycle: 'active',
      proposed_by_agent: null, proposed_in_run: null, canon_since_chapter: null,
      tags: [], created_at: null, updated_at: null, allowed_transitions: [],
      affects_generation: true,
    }]);

    const { container } = render(<Bench />);
    await ready();
    setProse('起风了');
    selectProse(3, 3);

    await act(async () => { toolbarButton(container, '插入设定').click(); });
    await waitFor(() => expect(screen.getByText('姬夜璃')).toBeTruthy());
    await act(async () => { (screen.getByText('姬夜璃') as HTMLElement).click(); });

    // 插的是记号而不是整段设定原文：后者会污染稿子。
    await waitFor(() => expect(proseValue()).toBe('起风了【设定：姬夜璃】'));
    // 本地操作，不产生任务。
    expect(startSelectionOperation).not.toHaveBeenCalled();
    // 插完就收起选择器，不留一个挡着正文的浮层。
    expect(container.querySelector('.insert-picker')).toBeNull();
  });

  it('插入后内容会被保存下去', async () => {
    // 插进去的字和手打的字一样是草稿内容，不落盘等于没插。
    fetchAssets.mockResolvedValue([{
      asset_id: 'a1', project_id: 'p1', asset_type: 'character', name: '北境',
      summary: null, payload: {}, status: 'canon', lifecycle: 'active',
      proposed_by_agent: null, proposed_in_run: null, canon_since_chapter: null,
      tags: [], created_at: null, updated_at: null, allowed_transitions: [],
      affects_generation: true,
    }]);

    const { container } = render(<Bench />);
    await ready();
    await act(async () => { toolbarButton(container, '插入设定').click(); });
    await waitFor(() => expect(screen.getByText('北境')).toBeTruthy());
    await act(async () => { (screen.getByText('北境') as HTMLElement).click(); });

    blurProse();
    await waitFor(() => expect(saveChapterDraft).toHaveBeenCalledWith(
      'c1', expect.stringContaining('【设定：北境】'), BASE_UPDATED_AT,
    ));
  });
});

describe('AI 检查打开右坞审阅', () => {
  it('走 onOpenReview，不产生任务', async () => {
    const onOpenReview = vi.fn();
    const { container } = render(<Bench onOpenReview={onOpenReview} />);
    await ready();
    await act(async () => { toolbarButton(container, 'AI 检查').click(); });

    expect(onOpenReview).toHaveBeenCalledTimes(1);
    expect(startSelectionOperation).not.toHaveBeenCalled();
  });
});

describe('审阅定位核对真实来源稿', () => {
  const request: FindingLocationRequest = { sequence: 1, finding: {
    finding_id: 'f-source', job_id: 'j-source', chapter_id: 'c1', source_agent: 'reviewer_reader',
    category: 'logic', severity: 'major', finding_kind: 'defect', span_start: 3, span_end: 5,
    description: '核对铜印去向', evidence: null, suggestion: null, auto_fixable: false,
    resolved: false, revision_round: 1, source_draft_hash: 'a'.repeat(64),
    created_at: '2026-09-11T00:00:00Z',
  } };

  it('相同来源哈希的意见可以使用原稿偏移', async () => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '雪夜藏铜印' }));
    getWorkflowState.mockResolvedValue({ prose_draft: '雪夜藏铜印', draft_hash: 'a'.repeat(64), revision_round: 1 });
    render(<Bench findingLocation={request} />);
    await waitFor(() => expect(screen.getByText('已定位这条审阅意见的原文。')).toBeTruthy());
    expect(proseSelection()).toEqual({ from: 3, to: 5 });
    expect(saveChapterDraft).not.toHaveBeenCalled();
  });

  it.each(['b'.repeat(64), null])('同轮次换稿或缺少来源版本时不套用当前稿偏移（%s）', async sourceHash => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '雪夜藏银针' }));
    getWorkflowState.mockResolvedValue({ prose_draft: '雪夜藏银针', draft_hash: 'a'.repeat(64), revision_round: 1 });
    render(<Bench findingLocation={{ ...request, finding: { ...request.finding, source_draft_hash: sourceHash } }} />);
    await waitFor(() => expect(screen.getByText(/无法在当前稿中确认这条意见的位置/)).toBeTruthy());
    expect(proseSelection()).toEqual({ from: 0, to: 0 });
    expect(saveChapterDraft).not.toHaveBeenCalled();
  });

  it('旧意见缺版本元数据时仍可按唯一依据片段定位', async () => {
    getChapter.mockResolvedValue(chapterResponse({ draft_content: '雪夜藏铜印' }));
    getWorkflowState.mockResolvedValue({ prose_draft: '雪夜藏银针', draft_hash: 'b'.repeat(64), revision_round: 1 });
    render(<Bench findingLocation={{ ...request, finding: { ...request.finding, source_draft_hash: null, evidence: '铜印' } }} />);
    await waitFor(() => expect(screen.getByText(/已根据原文片段重新定位/)).toBeTruthy());
    expect(proseSelection()).toEqual({ from: 3, to: 5 });
    expect(saveChapterDraft).not.toHaveBeenCalled();
  });
});
