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
 * ## 为什么要 mock 两个 client
 *
 * ManuscriptPane 会真发 `getChapter`，ChapterContextProvider 会真发
 * `fetchChapterContext`。不 mock 的话每次 render 都打一次网络，
 * 测试会随环境飘。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { CloudTransmissionConsentController } from '@/hooks/useCloudTransmissionConsent';
import { DEFAULT_LAYOUT, type LayoutController } from '@/hooks/usePersistentLayout';
import { DEFAULT_PROSE } from '@/hooks/useProsePreferences';
import type { ReadinessController } from '@/hooks/useReadiness';
import type { OperationController } from '@/hooks/useOperation';
import { DesktopShell } from '@/layouts/DesktopShell';
import type { ThemeController } from '@/hooks/useTheme';
import { chapterContextStub } from '@/test/chapterContextFixture';
import { chapterStub, novelTreeStub, volumeStub } from '@/test/novelTreeFixture';
import { topBarStatsStub } from '@/test/topBarStatsFixture';

vi.mock('@/features/phase8/Phase8Workspace', () => ({ Phase8Workspace: () => <div>Phase 8 验证面板</div> }));
vi.mock('@/features/phase9/CanonConfirmPanel', () => ({ CanonConfirmPanel: () => <div>Canon 验证面板</div> }));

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
});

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

function renderShell(layout = createLayout()) {
  const onOverlayChange = vi.fn();
  const rendered = render(<DesktopShell
    projectId="project-1"
    chapterId="chapter-1"
    onProjectIdChange={vi.fn()}
    onChapterIdChange={vi.fn()}
    novelTree={novelTreeStub()}
    overlay={null}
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
  return { layout, onOverlayChange, ...rendered };
}

describe('DesktopShell', () => {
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

  it('右坞审阅模式的事实冲突入口打开 Canon 覆盖层', async () => {
    /*
     * 原断言：点「打开 Canon 变更确认」→ onViewChange('canon')，
     * 即「右栏的事实冲突入口要能把用户送到 Canon 确认界面」。
     * Canon 从中栏视图变成覆盖层，所以现在断言 onOverlayChange('canon')。
     * 入口本身从常驻右栏移进「审阅」坞，先切模式再点。
     */
    const user = userEvent.setup();
    const { onOverlayChange } = renderShell(
      createLayout({ ...DEFAULT_LAYOUT, dockMode: 'inspector' }),
    );
    await user.click(await screen.findByRole('button', { name: '打开 Canon 变更确认' }));
    expect(onOverlayChange).toHaveBeenCalledWith('canon');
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
