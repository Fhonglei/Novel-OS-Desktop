/**
 * 桌面外壳测试。
 *
 * ## 契约变了，意图没变
 *
 * `view` / `onViewChange` / `settingsOpen` / `onOpenSettings` / `onCloseSettings`
 * 已不存在——中栏不再是九个平级标签，手稿常驻，其余进覆盖层。
 * 取代它们的是 `overlay` / `onOverlayChange` / `activeModelName`。
 * `LayoutController` 的 `toggleConsole` 也已下线（控制台从常驻区变覆盖层），
 * 换成 `setDockMode` + `toggleFocusMode`。
 *
 * 三条要守住的意图逐条对应：三栏与状态线都在；左右折叠按钮键盘可达并真的
 * 调到布局控制器；折叠时各区仍固定在正确的 grid 列。
 *
 * A4 另守窄窗口：1280px 以下右坞离开栅格变成抽屉，不靠横向滚动、也不靠 clip。
 *
 * ## 为什么要 mock 两个 client
 *
 * ManuscriptPane 会真发 `getChapter`，ChapterContextProvider 会真发
 * `fetchChapterContext`。不 mock 的话每次 render 都打一次网络，
 * 测试会随环境飘。
 */

import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { CloudTransmissionConsentController } from '@/hooks/useCloudTransmissionConsent';
import { DEFAULT_LAYOUT, type LayoutController } from '@/hooks/usePersistentLayout';
import { NARROW_VIEWPORT_QUERY } from '@/hooks/useNarrowViewport';
import { DEFAULT_PROSE } from '@/hooks/useProsePreferences';
import type { ReadinessController } from '@/hooks/useReadiness';
import type { OperationController } from '@/hooks/useOperation';
import { DesktopShell } from '@/layouts/DesktopShell';
import type { ThemeController } from '@/hooks/useTheme';
import { chapterContextStub } from '@/test/chapterContextFixture';
import { chapterStub, novelTreeStub, volumeStub } from '@/test/novelTreeFixture';
import { proseReadOnly, setProse } from '@/test/proseSurface';
import { topBarStatsStub } from '@/test/topBarStatsFixture';
import type { OverlayView } from '@/types/ui';

vi.mock('@/features/phase8/Phase8Workspace', () => ({ Phase8Workspace: () => <div>Phase 8 验证面板</div> }));
vi.mock('@/features/phase9/CanonConfirmPanel', () => ({ CanonConfirmPanel: () => <div>Canon 验证面板</div> }));
vi.mock('@/features/archive/ArchivePanel', () => ({
  ArchivePanel: ({ onOpenProject, onRestored }: { onOpenProject?: (projectId: string) => void; onRestored?: () => Promise<void> }) => (
    <><button type="button" onClick={() => onOpenProject?.('project-imported')}>打开导入项目</button>
    <button type="button" onClick={() => void onRestored?.()}>模拟数据库还原完成</button></>
  ),
}));

/**
 * jsdom 没有 matchMedia。宽屏是历史布局，也是本文件原有用例的默认；
 * 窄屏那一组自己再 stub 成 true。
 *
 * ## 为什么要按查询串分发，不像 useTheme 那份一样只返一个对象
 *
 * 这棵树里 matchMedia 有**两个**使用者：本组件的窄屏判断，和 CodeMirror
 * 的 `print` 监听（DOMObserver.onPrint）。一个共享对象会让 `emit` 把
 * CodeMirror 的监听也叫起来，而它拿不到事件对象直接抛
 * 「Cannot read properties of undefined (reading 'type')」——报错位置在
 * @codemirror/view 里，看着完全像被测代码坏了。
 */
function stubMatchMedia(matches: boolean) {
  const state = { narrow: matches };
  const narrowListeners = new Set<() => void>();
  vi.stubGlobal('matchMedia', vi.fn((query: string) => {
    const isNarrow = query === NARROW_VIEWPORT_QUERY;
    return {
      media: query,
      get matches() { return isNarrow ? state.narrow : false; },
      addEventListener: (_: string, fn: () => void) => {
        if (isNarrow) narrowListeners.add(fn);
      },
      removeEventListener: (_: string, fn: () => void) => { narrowListeners.delete(fn); },
    };
  }));
  return {
    /** 模拟窗口拉宽 / 拉窄。只惊动窄屏那条查询的订阅者。 */
    emit(next: boolean) {
      state.narrow = next;
      narrowListeners.forEach(fn => fn());
    },
  };
}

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
vi.mock('@/services/chapterTaskClient', () => ({
  findLatestChapterTask: vi.fn(async () => null),
}));

beforeEach(() => {
  getChapter.mockReset();
  getChapter.mockResolvedValue({
    chapter_id: 'chapter-1',
    project_id: 'project-1',
    title: '起风了',
    content: '',
    draft_content: '',
    status: 'drafting',
    word_count: 0,
  });
  saveChapterDraft.mockReset();
  saveChapterDraft.mockResolvedValue({});
  saveChapterTitle.mockReset();
  saveChapterTitle.mockResolvedValue({});
  fetchChapterContext.mockReset();
  fetchChapterContext.mockResolvedValue(chapterContextStub());
  stubMatchMedia(false);
});

afterEach(() => { vi.unstubAllGlobals(); });

function createLayout(preferences = DEFAULT_LAYOUT): LayoutController {
  return {
    layout: preferences,
    setWidth: vi.fn(),
    nudgeWidth: vi.fn(),
    toggleCollapsed: vi.fn(),
    setDockMode: vi.fn(),
    toggleFocusMode: vi.fn(),
  };
}
function createOperation(): OperationController {
  return { operation: { status: 'idle', label: null, error: null, notice: null, cancellable: false }, entries: [], busy: false, run: vi.fn(), cancel: vi.fn(), beginBusy: vi.fn(), endBusy: vi.fn(), reportNotice: vi.fn(), reportError: vi.fn(), clearConsole: vi.fn() } as unknown as OperationController;
}
const theme: ThemeController = {
  mode: 'dark', theme: 'dark', setTheme: vi.fn(), toggleTheme: vi.fn(),
};
const readiness: ReadinessController = { readiness: null, loading: false, error: null, refresh: vi.fn(async () => {}) };
const cloudTransmission: CloudTransmissionConsentController = { consented: false, grant: vi.fn(), revoke: vi.fn() };

function renderShell(
  layout = createLayout(),
  overlay: OverlayView | null = null,
  handlers: {
    chapterId?: string;
    tree?: ReturnType<typeof novelTreeStub>;
    onProjectIdChange?: (value: string) => void;
    onChapterIdChange?: (value: string) => void;
  } = {},
) {
  const onOverlayChange = vi.fn();
  const onRefreshStudioProvider = vi.fn(async () => {});
  const tree = handlers.tree ?? novelTreeStub();
  const rendered = render(<DesktopShell
    projectId="project-1"
    chapterId={handlers.chapterId ?? 'chapter-1'}
    onProjectIdChange={handlers.onProjectIdChange ?? vi.fn()}
    onChapterIdChange={handlers.onChapterIdChange ?? vi.fn()}
    novelTree={tree}
    overlay={overlay}
    onOverlayChange={onOverlayChange}
    sidecarStatus="ready"
    sidecarVersion="1.0.0"
    sidecarError={null}
    onRecheck={vi.fn()}
    layout={layout}
    theme={theme}
    operation={createOperation()}
    readiness={readiness}
    cloudTransmission={cloudTransmission}
    studioProviderType={null}
    onRefreshStudioProvider={onRefreshStudioProvider}
    activeModelName={null}
    onGoHome={vi.fn()}
    createProjectRequested={false}
    onCreateProjectHandled={vi.fn()}
    onRequestCreateProject={vi.fn()}
    paletteRequested={false}
    onPaletteHandled={vi.fn()}
    topBarStats={topBarStatsStub()}
  />);
  return { layout, onOverlayChange, onRefreshStudioProvider, tree, ...rendered };
}

describe('DesktopShell', () => {
  it.each(['chapter-1', 'deleted-chapter'])('仅恢复当前作品目录里存在的章节：%s', async saved => {
    localStorage.setItem('novel-os:resume-chapter:project-1', saved);
    const onChapterIdChange = vi.fn();
    renderShell(createLayout(), null, { chapterId: '', onChapterIdChange,
      tree: novelTreeStub({ tree: [volumeStub({ project_id: 'project-1' }, [chapterStub({ chapter_id: 'chapter-1' })])] }),
    });
    if (saved === 'chapter-1') await waitFor(() => expect(onChapterIdChange).toHaveBeenCalledWith(saved));
    else expect(onChapterIdChange).not.toHaveBeenCalled();
    localStorage.removeItem('novel-os:resume-chapter:project-1');
  });
  it('渲染三栏与底部状态线', () => {
    // aria-label 跟着改版一起改了：「小说浏览器」→「卷章与设定」
    //（浏览器是文件管理器的词，这些是设定不是文件），
    //「工作区」→「手稿」（中栏不再是可替换的工作区，它就是手稿）。
    renderShell();
    expect(screen.getByRole('navigation', { name: '卷章与设定' })).toBeTruthy();
    expect(screen.getByRole('region', { name: '手稿' })).toBeTruthy();
    expect(screen.getByRole('complementary', { name: 'AI 编辑部面板' })).toBeTruthy();
    // 控制台从常驻区变覆盖层，状态线接管底部。入口仍在，一点可达。
    expect(screen.getByRole('contentinfo', { name: '状态' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '运行日志' })).toBeTruthy();
  });

  it('排版偏好真的生效：改字号后写到纸的 CSS 变量上', async () => {
    /*
     * 原断言（改版前）：
     *   expect(screen.getByLabelText('字体')).toBeTruthy();  ……四个控件
     *   const editor = container.querySelector('.prose-editor');
     *   expect(editor.style.getPropertyValue('--prose-font-size')).toBe('16px');
     *
     * 它守的是「排版偏好真的写到承载正文的容器上」。容器从 .prose-editor
     * 换成了 .sheet，四个控件从常驻工具条收进「排版设置」浮层，
     * 所以达成方式变成「先点开浮层，再改一个值，再看纸上的变量」。
     * 比原断言更强一点：原来只验初值，这里验用户改动真的传下去了。
     *
     * 四个初值改成对 DEFAULT_PROSE 取值而不是照抄字面量：这条用例的职责是
     * 「偏好真的到达纸面」，不是「默认值等于某个具体数字」。照抄字面量的
     * 后果本轮已经出现过——默认从 16px/1.8/760px 的黑体调成宋体 1.9/690px 之后，
     * 这条断言红了，而它红的原因跟它想守的东西毫无关系。
     */
    const user = userEvent.setup();
    const { container } = renderShell();

    await user.click(screen.getByLabelText('排版设置'));
    expect(screen.getByLabelText('字体')).toBeTruthy();
    expect(screen.getByLabelText('字号')).toBeTruthy();
    expect(screen.getByLabelText('行距')).toBeTruthy();
    expect(screen.getByLabelText('单页宽度')).toBeTruthy();

    const sheet = container.querySelector('.sheet') as HTMLElement;
    expect(sheet.style.getPropertyValue('--prose-font')).toBe(DEFAULT_PROSE.font);
    expect(sheet.style.getPropertyValue('--prose-font-size'))
      .toBe(`${DEFAULT_PROSE.fontSize}px`);
    expect(sheet.style.getPropertyValue('--prose-line-height'))
      .toBe(String(DEFAULT_PROSE.lineHeight));
    expect(sheet.style.getPropertyValue('--prose-page-width'))
      .toBe(`${DEFAULT_PROSE.pageWidth}px`);
    /*
     * 正文默认必须是衬线体，这是阶段 E 的一个产品决策而不是随手取的值：
     * 界面字体为小字号短标签优化，连续读几千字要靠衬线的笔画对比分辨字形。
     * 原先没有任何测试锁住它，所以顺手锁在这里——上面四条对 DEFAULT_PROSE
     * 取值，若不加这一条，把默认改回界面字体也不会有任何测试变红。
     */
    expect(DEFAULT_PROSE.font).toContain('serif');
    expect(DEFAULT_PROSE.font).not.toContain('YaHei');

    /*
     * 用 fireEvent.change 整体置值，而不是 user.type 逐字敲。
     *
     * 不是为了让测试好过：`TypePopover` 每次 onChange 都立刻 clamp 到
     * [12, 28]，逐字敲「20」会先得到 2 → 钳成 12，再接一个 0 → 120 → 钳成 28。
     * 也就是说这条路径测出来的是钳制策略，不是「改动有没有传到纸上」。
     * 逐字敲不出 20 这件事本身是产品侧的一个毛病，已在本轮报告中记录，
     * 但它不该由这条断言来承担。
     */
    fireEvent.change(screen.getByLabelText('字号'), { target: { value: '20' } });
    /*
     * 必须显式提交。数字框改成了「打字期间不钳制、失焦或回车才提交」
     * （原因见 TypePopover 里那段说明：原实现每次按键都钳制，导致键盘
     * 完全输不进任何值）。所以 change 之后要补一次 blur。
     * 这条用例验的仍然是「用户的改动真的传到纸上」，只是提交时机变了。
     */
    fireEvent.blur(screen.getByLabelText('字号'));
    await waitFor(() => {
      expect(
        (container.querySelector('.sheet') as HTMLElement).style.getPropertyValue('--prose-font-size'),
      ).toBe('20px');
    });
  });

  it('左右折叠按钮可键盘访问并调用布局控制器', async () => {
    const user = userEvent.setup();
    const { layout } = renderShell();
    await user.click(screen.getByRole('button', { name: '折叠左栏卷章与设定' }));
    await user.click(screen.getByRole('button', { name: '折叠右栏 AI 编辑部面板' }));
    expect(layout.toggleCollapsed).toHaveBeenNthCalledWith(1, 'left');
    expect(layout.toggleCollapsed).toHaveBeenNthCalledWith(2, 'right');
  });

  it('左栏折叠时仍将各区域固定在五列中的正确位置', () => {
    const { container } = renderShell(createLayout({ ...DEFAULT_LAYOUT, leftCollapsed: true }));
    const main = container.querySelector('.shell-main');
    expect(main?.children).toHaveLength(4);
    expect((main?.querySelector('.left-pane') as HTMLElement).style.gridColumn).toBe('1');
    expect((main?.querySelector('.center-pane') as HTMLElement).style.gridColumn).toBe('3');
    expect((main?.querySelector('.pane-divider') as HTMLElement).style.gridColumn).toBe('4');
    expect((main?.querySelector('.right-pane') as HTMLElement).style.gridColumn).toBe('5');
  });

  it('右栏折叠时仍将各区域固定在五列中的正确位置', () => {
    const { container } = renderShell(createLayout({ ...DEFAULT_LAYOUT, rightCollapsed: true }));
    const main = container.querySelector('.shell-main');
    expect(main?.children).toHaveLength(4);
    expect((main?.querySelector('.left-pane') as HTMLElement).style.gridColumn).toBe('1');
    expect((main?.querySelector('.pane-divider') as HTMLElement).style.gridColumn).toBe('2');
    expect((main?.querySelector('.center-pane') as HTMLElement).style.gridColumn).toBe('3');
    expect((main?.querySelector('.right-pane') as HTMLElement).style.gridColumn).toBe('5');
  });

  it('右坞审阅模式的正文与设定确认入口打开 Canon 覆盖层', async () => {
    /*
     * 原断言：点「打开 Canon 变更确认」→ onViewChange('canon')，
     * 即「右栏的事实冲突入口要能把用户送到 Canon 确认界面」。
     * Canon 从中栏视图变成覆盖层，所以现在断言 onOverlayChange('canon')。
     * 入口位于「审阅」坞，统一承接本章正文与设定的确认流程。
     */
    const user = userEvent.setup();
    const { onOverlayChange } = renderShell(
      createLayout({ ...DEFAULT_LAYOUT, dockMode: 'inspector' }),
    );
    await user.click(await screen.findByRole('button', { name: '确认本章正文与设定' }));
    await waitFor(() => expect(onOverlayChange).toHaveBeenCalledWith('canon'));
  });

  it('右坞审阅的同章入口先保存正文，保存失败时不打开覆盖层', async () => {
    const user = userEvent.setup();
    const { onOverlayChange } = renderShell(
      createLayout({ ...DEFAULT_LAYOUT, dockMode: 'inspector' }),
    );
    await waitFor(() => expect(proseReadOnly()).toBe(false));
    saveChapterDraft.mockRejectedValue(new Error('保存接口暂时不可用'));
    setProse('刚写完、还没自动保存的一句');

    await user.click(await screen.findByRole('button', { name: '确认本章正文与设定' }));

    await waitFor(() => expect(saveChapterDraft).toHaveBeenCalled());
    expect(onOverlayChange).not.toHaveBeenCalledWith('canon');
    expect(screen.getByText(/当前章节的草稿没保存成功/)).toBeTruthy();
  });

  it('归档导入后切换项目前先保存正文，保存失败时不切项目', async () => {
    const user = userEvent.setup();
    const onProjectIdChange = vi.fn();
    renderShell(createLayout(), 'archive', { onProjectIdChange });
    await waitFor(() => expect(proseReadOnly()).toBe(false));
    saveChapterDraft.mockRejectedValue(new Error('保存接口暂时不可用'));
    setProse('切项目之前必须保住的正文');

    await user.click(await screen.findByRole('button', { name: '打开导入项目' }));

    await waitFor(() => expect(saveChapterDraft).toHaveBeenCalled());
    expect(onProjectIdChange).not.toHaveBeenCalled();
  });

  it('坞模式按钮切到审阅并调用布局控制器', async () => {
    const user = userEvent.setup();
    const { layout } = renderShell();
    await user.click(screen.getByRole('button', { name: '审阅' }));
    expect(layout.setDockMode).toHaveBeenCalledWith('inspector');
  });

  it('坞里有创作日志这一档，点它切到 log', async () => {
    /*
     * 创作日志放在坞里而不是中栏：中栏是手稿，永不被替换
     * （shell.css 原则 1）。设计稿把它画在中栏下半，那个位置在本外壳里不存在。
     */
    const user = userEvent.setup();
    const { layout } = renderShell();
    await user.click(screen.getByRole('button', { name: '日志' }));
    expect(layout.setDockMode).toHaveBeenCalledWith('log');
  });

  it('log 模式下渲染创作日志面板', () => {
    /*
     * 只断言面板挂上了。本文件不 mock 各坞的取数接口（它们降级到错误态），
     * 所以断言具体文案会依赖那次失败的时机；面板自身的行为在
     * `features/dock/LogDock.test.tsx` 里有 20 条用例覆盖。
     */
    const { container } = renderShell(
      createLayout({ ...DEFAULT_LAYOUT, dockMode: 'log' }),
    );
    expect(container.querySelector('.log-dock')).toBeTruthy();
  });

  it('右坞折叠时也有创作日志的图标入口', async () => {
    const user = userEvent.setup();
    const { layout } = renderShell(
      createLayout({ ...DEFAULT_LAYOUT, rightCollapsed: true }),
    );
    await user.click(screen.getByRole('button', { name: '展开创作日志' }));
    expect(layout.setDockMode).toHaveBeenCalledWith('log');
  });

  it('快捷键调到对应的布局动作', async () => {
    const user = userEvent.setup();
    const { layout } = renderShell();

    await user.keyboard('{Control>}j{/Control}');
    expect(layout.toggleCollapsed).toHaveBeenCalledWith('right');

    await user.keyboard('{Control>}\\{/Control}');
    expect(layout.toggleCollapsed).toHaveBeenCalledWith('left');

    await user.keyboard('{Control>}{Shift>}f{/Shift}{/Control}');
    expect(layout.toggleFocusMode).toHaveBeenCalled();
  });

  it('Ctrl+K 打开命令面板', async () => {
    const user = userEvent.setup();
    renderShell();
    await user.keyboard('{Control>}k{/Control}');
    expect(screen.getByRole('dialog', { name: '命令面板' })).toBeTruthy();
  });

  it('有章节但没选中时，纸面给出最后一个有草稿的章', () => {
    /*
     * 这一档的文案在 ManuscriptPane.test.tsx 里已经锁过。这里锁的是
     * **选哪一章**：`ChapterSummary` 没有 updated_at，「最近编辑」算不出来，
     * 所以规则是「最后一个有草稿的章，没有就第 1 章」。按钮名必须写出
     * 实际会打开的那一章，否则又是一句假话。
     */
    const tree = [volumeStub({}, [
      chapterStub({ chapter_id: 'c1', chapter_number: 1, title: '起风了', has_draft: false }),
      chapterStub({ chapter_id: 'c2', chapter_number: 2, title: '入城', has_draft: true }),
      chapterStub({ chapter_id: 'c3', chapter_number: 3, title: '暗流', has_draft: true }),
    ])];
    render(<DesktopShell
      projectId="project-1"
      chapterId=""
      onProjectIdChange={vi.fn()}
      onChapterIdChange={vi.fn()}
      novelTree={novelTreeStub({ tree })}
      overlay={null}
      onOverlayChange={vi.fn()}
      sidecarStatus="ready"
      sidecarVersion="1.0.0"
      sidecarError={null}
      onRecheck={vi.fn()}
      layout={createLayout()}
      theme={theme}
      operation={createOperation()}
      readiness={readiness}
      cloudTransmission={cloudTransmission}
      studioProviderType={null}
      onRefreshStudioProvider={vi.fn(async () => {})}
      activeModelName={null}
      onGoHome={vi.fn()}
      createProjectRequested={false}
      onCreateProjectHandled={vi.fn()}
      onRequestCreateProject={vi.fn()}
      paletteRequested={false}
      onPaletteHandled={vi.fn()}
      topBarStats={topBarStatsStub()}
    />);

    expect(screen.queryByText('还没有章节')).toBeNull();
    expect(screen.getByText(/这个项目有 3 章/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '继续写 第 3 章 暗流' })).toBeTruthy();
  });
});

/**
 * A4：1280px 以下右坞离开栅格变成抽屉。
 *
 * 走查实测 1024px 时 body.scrollWidth=1273、overflow-x:clip，发送钮只露出 8px
 * 且滚不回来；Ctrl+J 把右坞收成 32px 图标带之后 scrollWidth 仍是 1273。
 * 所以「折叠成 rail-strip」救不了，必须把右列从栅格里拿出去。
 *
 * 本文件默认 stub 成宽屏，原有五列 / Ctrl+J 折叠断言不受影响。
 */
describe('窄窗口下右坞变成抽屉', () => {
  beforeEach(() => { stubMatchMedia(true); });

  it('右坞不占栅格列，--right-width 为 0', () => {
    const { container } = renderShell();
    const shell = container.querySelector('.shell') as HTMLElement;
    expect(shell.style.getPropertyValue('--right-width')).toBe('0px');
    expect(container.querySelector('.shell-main .right-pane')).toBeNull();
    expect(screen.queryByRole('complementary', { name: 'AI 编辑部面板' })).toBeNull();
    // 状态线给出打开入口——窄窗口没有 rail-strip，不靠这个钮就找不到坞。
    expect(screen.getByRole('button', { name: 'AI 坞' })).toBeTruthy();
  });

  it('Ctrl+J 打开抽屉，不改持久化的折叠偏好', async () => {
    const user = userEvent.setup();
    const { layout, container } = renderShell();

    await user.keyboard('{Control>}j{/Control}');

    expect(layout.toggleCollapsed).not.toHaveBeenCalled();
    const drawer = screen.getByRole('dialog', { name: 'AI 编辑部面板' });
    expect(drawer.className).toContain('dock-drawer');
    expect(container.querySelector('.dock-drawer-backdrop')).toBeTruthy();
    /*
     * 抽屉里五态都在，功能没有丢。查询限定在抽屉内：「上下文」在状态线上
     * 也有一个同名钮，全局查会撞上它。
     */
    const tabs = within(drawer);
    for (const label of ['助手', '审阅', '编辑部', '上下文', '日志']) {
      expect(tabs.getByRole('button', { name: label })).toBeTruthy();
    }
  });

  it('状态线「AI 坞」打开抽屉，再点一次关上', async () => {
    const user = userEvent.setup();
    renderShell();
    await user.click(screen.getByRole('button', { name: 'AI 坞' }));
    expect(screen.getByRole('dialog', { name: 'AI 编辑部面板' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'AI 坞' }).getAttribute('aria-pressed')).toBe('true');

    await user.click(screen.getByRole('button', { name: 'AI 坞' }));
    expect(screen.queryByRole('dialog', { name: 'AI 编辑部面板' })).toBeNull();
    expect(screen.getByRole('button', { name: 'AI 坞' }).getAttribute('aria-pressed')).toBe('false');
  });

  it('命令面板「开关 AI 坞」打开抽屉，不调 toggleCollapsed', async () => {
    const user = userEvent.setup();
    const { layout } = renderShell();
    await user.keyboard('{Control>}k{/Control}');
    await user.click(screen.getByRole('button', { name: /开关 AI 坞/ }));
    expect(layout.toggleCollapsed).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog', { name: 'AI 编辑部面板' })).toBeTruthy();
  });

  it('抽屉里切审阅仍然走 setDockMode，五态都还在', async () => {
    const user = userEvent.setup();
    const { layout } = renderShell();
    await user.click(screen.getByRole('button', { name: 'AI 坞' }));
    await user.click(screen.getByRole('button', { name: '审阅' }));
    expect(layout.setDockMode).toHaveBeenCalledWith('inspector');
  });

  it('点遮罩或 Escape 关上抽屉', async () => {
    const user = userEvent.setup();
    const { container } = renderShell();
    await user.click(screen.getByRole('button', { name: 'AI 坞' }));
    expect(screen.getByRole('dialog', { name: 'AI 编辑部面板' })).toBeTruthy();

    fireEvent.pointerDown(container.querySelector('.dock-drawer-backdrop') as HTMLElement);
    expect(screen.queryByRole('dialog', { name: 'AI 编辑部面板' })).toBeNull();

    await user.click(screen.getByRole('button', { name: 'AI 坞' }));
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog', { name: 'AI 编辑部面板' })).toBeNull();
  });

  it('拉回宽屏后抽屉卸掉，栅格右栏按持久化偏好回来', () => {
    /*
     * 走查当时 Ctrl+J 收坞救不了溢出。反过来也成立：窄窗口开过抽屉，
     * 拉宽之后不该把那次「打开」写进 rightCollapsed——宽屏该回到用户
     * 上次在宽屏留下的折叠偏好。
     */
    const media = stubMatchMedia(true);
    const { container } = renderShell(
      createLayout({ ...DEFAULT_LAYOUT, rightCollapsed: true }),
    );
    expect(container.querySelector('.shell-main .right-pane')).toBeNull();

    act(() => media.emit(false));

    expect(screen.queryByRole('dialog', { name: 'AI 编辑部面板' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'AI 坞' })).toBeNull();
    const right = container.querySelector('.shell-main .right-pane') as HTMLElement;
    expect(right).toBeTruthy();
    expect(right.className).toContain('is-collapsed');
    expect((container.querySelector('.shell') as HTMLElement)
      .style.getPropertyValue('--right-width')).toBe('32px');
  });

  it('窄窗口给外壳挂 is-narrow，宽屏不挂', () => {
    /*
     * 顶栏那半边的开关。阈值只能有一处（useNarrowViewport），所以顶栏的
     * 窄窗口规则由这个类名驱动，不在 CSS 里另写一份 @media。
     */
    const { container, unmount } = renderShell();
    expect((container.querySelector('.shell') as HTMLElement).className)
      .toContain('is-narrow');
    unmount();

    stubMatchMedia(false);
    const wide = renderShell();
    expect((wide.container.querySelector('.shell') as HTMLElement).className)
      .not.toContain('is-narrow');
  });

  it('顶栏也能在父级里收缩，窄窗口让出的是空气与两枚纯展示胶囊', () => {
    /*
     * 与 .shell-main 同一个成因的第二处：顶栏也是 .shell 的栅格项，
     * min-content 实测 1275，于是右坞换成抽屉之后剩下的 251px 溢出全是它——
     * ⚙、☀ 以及上面那枚窄窗口专用的「AI 坞」钮全被裁到屏外，点不到。
     *
     * 光加 min-width:0 不够：收缩会全压在 .nav-rail 上（这一行唯一可伸缩的
     * 孩子），1024px 下它只剩 345 而六项要 376，「模型配置」落进那个
     * scrollbar-width:none 的滚动区里——等于把裁切换了个地方。所以窄窗口
     * 还要让出品牌名、两枚非交互的 .is-usage 胶囊，以及三条 22px 间距。
     *
     * 反向那两条是这组规则的边界：可点的去处一个都不能藏。
     */
    const styles = join(dirname(dirname(fileURLToPath(import.meta.url))), 'styles');
    const css = readFileSync(join(styles, 'shell.css'), 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, ' ');

    const topBar = /\.top-bar\s*\{[^}]*\}/.exec(css)?.[0] ?? '';
    expect(topBar).toMatch(/min-width:\s*0/);

    const narrowRules = css.match(/\.shell\.is-narrow[^{]*\{[^}]*\}/g) ?? [];
    const narrow = narrowRules.join('\n');
    expect(narrow).toMatch(/\.brand-name/);
    expect(narrow).toMatch(/\.is-usage/);
    expect(narrow).toMatch(/gap:\s*\d+px/);
    // 品牌标记本身留着（它是回首页的去处），只藏名字。
    expect(narrow).not.toMatch(/\.brand-mark/);
    // 可点的胶囊与图标钮不许进这组隐藏规则。
    expect(narrow).not.toMatch(/is-alert|is-warn|btn-icon/);
  });

  it('.shell-main 自己能在父级里收缩，html/body 仍是 clip 不是 auto', () => {
    /*
     * 走查的根因有两层：栅格项默认 min-width:auto，五列按 min-content 把
     * .shell 撑到 1273；html/body overflow-x:clip 再把溢出裁掉。
     * 右坞离栅格之后，.shell-main 仍必须能收缩，否则左栏 200 + 中栏下限
     * 还会把窗口撑破。clip 不能改成 auto——那是走查建议的第 2 条，
     * 产品决策明确否决了「给一条横向滚动条」。
     */
    const styles = join(dirname(dirname(fileURLToPath(import.meta.url))), 'styles');
    const shell = readFileSync(join(styles, 'shell.css'), 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, ' ');
    const base = readFileSync(join(styles, 'base.css'), 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, ' ');
    const main = /\.shell-main\s*\{[^}]*\}/.exec(shell)?.[0] ?? '';
    expect(main).toMatch(/min-width:\s*0/);
    expect(base).toMatch(/overflow-x:\s*clip/);
    expect(base).not.toMatch(/overflow-x:\s*auto/);
  });
});


it('命令面板的确认入口也等待草稿保存，失败不进入确认清单', async () => {
  const user = userEvent.setup();
  const { onOverlayChange } = renderShell();
  await waitFor(() => expect(proseReadOnly()).toBe(false));
  saveChapterDraft.mockRejectedValue(new Error('保存接口暂时不可用'));
  setProse('命令入口前尚未保存的正文');
  await user.keyboard('{Control>}k{/Control}');
  await user.click(screen.getByText('正文与设定确认'));
  await waitFor(() => expect(saveChapterDraft).toHaveBeenCalled());
  expect(onOverlayChange).not.toHaveBeenCalledWith('canon');
  expect(screen.getByText(/当前章节的草稿没保存成功/)).toBeTruthy();
});

it('命令面板等待慢保存成功后才打开当前稿确认清单', async () => {
  const user = userEvent.setup();
  const { onOverlayChange } = renderShell();
  await waitFor(() => expect(proseReadOnly()).toBe(false));
  let finishSave!: (value: Record<string, unknown>) => void;
  saveChapterDraft.mockImplementation(() => new Promise(resolve => { finishSave = resolve; }));
  setProse('慢保存完成前不能读取旧稿确认清单。');
  await user.keyboard('{Control>}k{/Control}');
  await user.click(screen.getByText('正文与设定确认'));
  await waitFor(() => expect(saveChapterDraft).toHaveBeenCalled());
  expect(onOverlayChange).not.toHaveBeenCalledWith('canon');
  await act(async () => { finishSave({}); });
  await waitFor(() => expect(onOverlayChange).toHaveBeenCalledWith('canon'));
});


it('整库还原完成会清空选择、重挂手稿并刷新模型来源', async () => {
  const onProjectIdChange = vi.fn();
  const onChapterIdChange = vi.fn();
  const { onRefreshStudioProvider, tree } = renderShell(createLayout(), 'archive', { onProjectIdChange, onChapterIdChange });
  await waitFor(() => expect(proseReadOnly()).toBe(false));
  getChapter.mockClear();
  readiness.refresh = vi.fn(async () => {});
  fireEvent.click(await screen.findByRole('button', { name: '模拟数据库还原完成' }));
  await waitFor(() => expect(onRefreshStudioProvider).toHaveBeenCalledTimes(1));
  expect(onProjectIdChange).toHaveBeenCalledWith('');
  expect(onChapterIdChange).toHaveBeenCalledWith('');
  expect(tree.reloadProjects).toHaveBeenCalled();
  expect(readiness.refresh).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(getChapter).toHaveBeenCalled());
});
