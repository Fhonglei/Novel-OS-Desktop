/**
 * 桌面外壳。
 *
 * ## 布局
 *
 *   顶栏      项目 · 卷章 | 模型芯片 · 状态点一句话 · 设置
 *   左栏      卷章树常驻 + 本章相关 + 设定入口一排        200px
 *   中栏      手稿，永不被替换，最宽最亮                  1fr
 *   右坞      AI 助手 / 审阅，可折叠成图标带              356px
 *   状态线    本章字数 · 今日新增 · 已保存时间 · 入口       28px
 *
 * 三条不可动摇的原则见 shell.css 文件头。
 *
 * ## 窄窗口（1280px 以下）
 *
 * 右坞离开栅格，改成一层可开关的抽屉（`.dock-drawer`）。折叠成图标带救不了
 * 这件事：走查实测 1024px 时收掉坞之后 `scrollWidth` 仍是 1273，溢出被
 * `overflow-x: clip` 裁掉且没有滚动条，输入框够不着也拉不回来。
 *
 * 抽屉的开关是**本组件的局部状态**，不写进持久化的 `rightCollapsed`：
 * 那是用户在宽屏留下的偏好，窄窗口临时开一下坞不该改掉它。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { MkScope } from '@/components/MkScope';
import { PaneDivider } from '@/components/PaneDivider';
import { useEditorDisplay } from '@/hooks/useEditorDisplay';
import { useNarrowViewport } from '@/hooks/useNarrowViewport';
import { readResumeChapter, rememberResumeChapter } from '@/hooks/chapterResume';
import { DEFAULT_LAYOUT } from '@/hooks/usePersistentLayout';
import { DEFAULT_PROSE, useProsePreferences } from '@/hooks/useProsePreferences';
import { bibleSectionForAssetType } from '@/features/browser/bibleSections';
import { ChapterContextProvider, useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { AiDock } from '@/features/dock/AiDock';
import { ContextDock } from '@/features/dock/ContextDock';
import { EditorialDock } from '@/features/dock/EditorialDock';
import { LogDock } from '@/features/dock/LogDock';
import { ReviewDock } from '@/features/dock/ReviewDock';
import type { FindingLocationRequest, PassageLocationRequest } from '@/features/inspector/findingLocation';
import { ManuscriptPane, type ManuscriptSelection } from '@/features/manuscript/ManuscriptPane';
import { OverlayRouter } from '@/layouts/OverlayRouter';
import { CommandPalette, type Command } from '@/layouts/CommandPalette';
import { LeftRail } from '@/layouts/LeftRail';
import { navMetaOf, type NavDestination } from '@/layouts/navDestinations';
import { StatusLine } from '@/layouts/StatusLine';
import { TopBar } from '@/layouts/TopBar';
import type { CloudTransmissionConsentController } from '@/hooks/useCloudTransmissionConsent';
import type { LayoutController } from '@/hooks/usePersistentLayout';
import type { NovelTreeController } from '@/hooks/useNovelTree';
import type { OperationController } from '@/hooks/useOperation';
import type { ReadinessController } from '@/hooks/useReadiness';
import type { ThemeController } from '@/hooks/useTheme';
import type { TopBarStats } from '@/hooks/useTopBarStats';
import type { DockMode } from '@/types/layout';
import type { ProviderType } from '@/types/models';
import type { SidecarStatus } from '@/stores/sidecarStore';
import { OVERLAY_TITLES, type OverlayView, type SettingsFocus } from '@/types/ui';
import { callSidecar } from '@/services/sidecarClient';
import type { AssetView } from '@/types/inspector';

interface WorkflowTarget {
  projectId: string;
  chapterId: string;
  jobId: string;
}

interface DesktopShellProps {
  projectId: string;
  chapterId: string;
  onProjectIdChange: (value: string) => void;
  onChapterIdChange: (value: string) => void;
  novelTree: NovelTreeController;
  sidecarStatus: SidecarStatus;
  sidecarVersion: string | null;
  sidecarError: string | null;
  onRecheck: () => void;
  layout: LayoutController;
  theme: ThemeController;
  operation: OperationController;
  readiness: ReadinessController;
  overlay: OverlayView | null;
  onOverlayChange: (view: OverlayView | null) => void;
  cloudTransmission: CloudTransmissionConsentController;
  studioProviderType: ProviderType | null;
  onRefreshStudioProvider: () => Promise<void>;
  /** 当前生效的模型 wire ID。取不到时为 null。 */
  activeModelName: string | null;
  /**
   * 顶栏统计。只是转发给 TopBar，本组件不用它。
   *
   * 由 App 持有的理由见 `TopBarProps.stats`：顶栏在首页与工作区各有一个渲染点，
   * 切换 place 会重挂，hook 放在组件里就会跟着重拉。
   */
  topBarStats: TopBarStats;
  /** 回驾驶舱。 */
  onGoHome: () => void;
  /**
   * 外部请求弹出「新建项目」浮层。
   *
   * 驾驶舱的「新建项目」要先进工作区再弹浮层，跨了组件边界，
   * 所以这个请求由 App 持有。壳内自己的入口（纸面空态）也走同一条通路，
   * 不再各持一份 state——两份会出现「点了没反应」的分叉。
   */
  createProjectRequested: boolean;
  onCreateProjectHandled: () => void;
  /** 壳内入口（纸面空态）请求新建项目。 */
  onRequestCreateProject: () => void;
  /**
   * 外部请求打开命令面板。
   *
   * 与 `createProjectRequested` 同形状、同理由：面板的 state 与快捷键都在壳内，
   * 而首页顶栏的放大镜在壳外。首页点它要先进工作区再开面板，跨了组件边界。
   *
   * 原先首页那处只做了 `setPlace('workspace')`，面板从没打开——按钮的
   * tooltip 却写着「命令面板 Ctrl+K」。控件陈述了一件没发生的事。
   */
  paletteRequested: boolean;
  onPaletteHandled: () => void;
  initialSettingsFocus?: SettingsFocus | null;
  /** 从首页进入时精确恢复所点任务，之后由壳内导航管理并清理。 */
  initialWorkflowTarget?: WorkflowTarget | null;
}

/**
 * 哪些覆盖层算「在某个导航项里」。
 *
 * 只列导航直接去得到的三处 + 模型配置。其余覆盖层（向导、Canon、设定、
 * 上下文明细…）不在导航里——它们是「在当前这一章上做一件事」，起点是手稿。
 * 开着它们时导航仍然高亮「创作」，因为用户确实还在工作台上。
 */
const NAV_BY_OVERLAY: Partial<Record<OverlayView, NavDestination>> = {
  settings: 'models',
  knowledge: 'knowledge',
  agents: 'agents',
  stats: 'stats',
};

/**
 * 工作区的章节上下文边界。
 *
 * 外壳本身也要参与「离开前先保存」这条通路（例如归档还原后切到新项目），
 * 所以不能只把 Provider 放在返回 JSX 的最底层：那样本组件执行 hooks 时还在
 * Provider 外面。把边界提到一层包装组件，外壳内部就能和 OverlayRouter、右坞
 * 使用同一个 `prepareToLeave()`。
 */
export function DesktopShell(props: DesktopShellProps) {
  const [workspaceVersion, setWorkspaceVersion] = useState(0);
  return <ChapterContextProvider key={workspaceVersion}
    chapterId={props.chapterId}
    projectId={props.projectId}
    onChapterIdChange={props.onChapterIdChange}
  >
    <DesktopShellContent {...props} onWorkspaceReset={() => setWorkspaceVersion(value => value + 1)} />
  </ChapterContextProvider>;
}

function DesktopShellContent(props: DesktopShellProps & { onWorkspaceReset: () => void }) {
  const chapter = useChapterContext();
  const { layout, theme, operation, novelTree } = props;
  const {
    leftCollapsed, rightCollapsed, leftWidth, rightWidth, dockMode, focusMode,
  } = layout.layout;

  /*
   * 排版偏好放在这一层：手稿的字号浮层与设置页的「编辑器」页改的是同一份。
   * 各自 useProsePreferences() 会各持一份 state，于是在设置里改完手稿不动。
   */
  const prose = useProsePreferences();
  /*
   * 显示开关同理，而且它多一条：手稿工具条上那个「行号」钮与设置页「编辑器 ·
   * 显示」里的复选框是同一个值的两个入口。原先行号是 ManuscriptPane 自己的
   * useState，于是关掉行号切一次章节又回来了，设置页也改不到它。
   */
  const editorDisplay = useEditorDisplay();
  /*
   * 窄窗口（1280px 以下）。它决定右坞是栅格里的一列还是一层抽屉——
   * 是结构差异，所以必须在 JS 里知道，纯 CSS 藏起来的输入框仍然可聚焦。
   */
  const narrow = useNarrowViewport();
  /**
   * 窄窗口下抽屉开着没有。
   *
   * **刻意是局部 state，不进 `layout.rightCollapsed`。** 那个字段是用户在
   * 宽屏拖出来的偏好，会被持久化；窄窗口临时开一下坞把它改掉的话，
   * 用户回到大屏会发现坞的折叠状态莫名其妙变了。
   */
  const [dockDrawerOpen, setDockDrawerOpen] = useState(false);
  const currentProject = novelTree.projects.find(item => item.project_id === props.projectId);
  const resumedProjectRef = useRef('');
  useEffect(() => {
    const chapters = novelTree.tree.flatMap(entry => entry.chapters);
    if (novelTree.treeLoading || novelTree.treeError || chapters.length === 0) return;
    if (chapters.some(item => item.chapter_id === props.chapterId)) {
      rememberResumeChapter(props.projectId, props.chapterId);
    }
    if (resumedProjectRef.current === props.projectId) return;
    resumedProjectRef.current = props.projectId;
    if (props.chapterId) return;
    const saved = readResumeChapter(props.projectId);
    if (chapters.some(item => item.chapter_id === saved)) props.onChapterIdChange(saved);
  }, [props.projectId, props.chapterId, props.onChapterIdChange, novelTree.tree, novelTree.treeLoading, novelTree.treeError]);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [restoreInProgress, setRestoreInProgress] = useState(false);
  const [bibleSection, setBibleSection] = useState('characters');
  /** 打开设定库时要定位到哪一条（`view_character` 卡的 target_id）。 */
  const [bibleAssetId, setBibleAssetId] = useState<string | null>(null);
  const [bibleAssetType, setBibleAssetType] = useState<string | null>(null);
  const [knowledgeDocumentId, setKnowledgeDocumentId] = useState<string | null>(null);
  /**
   * 打开设置时要落在哪个控件上。跟 `bibleSection` 同一形状：覆盖层身份
   * 在 App（`overlay`），落点在外壳。关覆盖层时清掉，避免下次从齿轮进来
   * 还带着上一次拦截的落点。
   */
  const [settingsFocus, setSettingsFocus] = useState<SettingsFocus | null>(props.initialSettingsFocus ?? null);
  const [selection, setSelection] = useState<ManuscriptSelection | null>(null);
  const [findingLocation, setFindingLocation] = useState<FindingLocationRequest | null>(null);
  const [passageLocation, setPassageLocation] = useState<PassageLocationRequest | null>(null);
  const [initialFindingId, setInitialFindingId] = useState<string | null>(null);
  const [workflowTarget, setWorkflowTarget] = useState<WorkflowTarget | null>(props.initialWorkflowTarget ?? null);
  const [dockSeed, setDockSeed] = useState<{ content: string; tags: string[] } | null>(null);
  const [pendingCount, setPendingCount] = useState(0);
  const [createVolumeRequested, setCreateVolumeRequested] = useState(false);
  const [createChapterRequested, setCreateChapterRequested] = useState<string | null>(null);
  const [draftWords, setDraftWords] = useState(0);
  /**
   * 修订记录里确认 / 拒绝补丁的次数。
   *
   * 修订记录在覆盖层里，手稿在中栏，两者不是父子关系，所以这个信号由外壳持有。
   * 用计数器而不是布尔量：连续确认两条补丁要能各触发一次重载。
   */
  const [patchesChangedAt, setPatchesChangedAt] = useState(0);
  const [reviewChangedAt, setReviewChangedAt] = useState(0);
  const [saveInfo, setSaveInfo] = useState<{
    state: Parameters<typeof StatusLine>[0]['saveState'];
    savedAt: string | null;
    error: string | null;
  }>({ state: 'clean', savedAt: null, error: null });
  const previousSave = useRef({ state: saveInfo.state, savedAt: saveInfo.savedAt });
  useEffect(() => {
    const previous = previousSave.current;
    previousSave.current = { state: saveInfo.state, savedAt: saveInfo.savedAt };
    if (saveInfo.state === 'saved' && (previous.state !== 'saved' || previous.savedAt !== saveInfo.savedAt)) {
      // 保存成功才失效审阅快照；按键和保存失败不会产生轮询，也不会反向重载正文。
      setReviewChangedAt(value => value + 1);
    }
  }, [saveInfo.state, saveInfo.savedAt]);

  /**
   * 打开 / 关闭覆盖层。第二参只在打开设置时有意义：拦截提示带进来的落点。
   *
   * 默认 `null`，于是现有所有 `openOverlay('settings')`（顶栏齿轮、命令面板、
   * 导航）都不带落点——用户自己进来浏览，不该被抢走焦点。拦截条那几处
   * 显式传 `'consent'` / `'assignment'`。
   *
   * 每次调用都重置落点（包括打开别的覆盖层、关掉覆盖层）：否则「去设置
   * 同意」关掉之后再从齿轮进来，同意钮还会被自动聚焦。
   */
  function openOverlay(view: OverlayView | null, focus: SettingsFocus | null = null) {
    if (restoreInProgress) return;
    if (view === 'canon') {
      void chapter.prepareToLeave().then(saved => {
        if (!saved) return;
        chapter.cancelPreview();
        setInitialFindingId(null);
        setSettingsFocus(null);
        props.onOverlayChange(view);
      });
      return;
    }
    if (view === null) setWorkflowTarget(null);
    if (view !== 'knowledge') setKnowledgeDocumentId(null);
    if (view !== 'patches') setInitialFindingId(null);
    setSettingsFocus(view === 'settings' ? focus : null);
    props.onOverlayChange(view);
  }

  function openWizard(jobId?: string, targetChapterId = props.chapterId) {
    // 普通入口重新选择本章任务；从向导去配置再返回时仍保留原任务。
    // 跨章节导航的异步回调可能仍持有旧 props，任务目标必须使用调用方已打开的章节。
    setWorkflowTarget(jobId ? { projectId: props.projectId, chapterId: targetChapterId, jobId } : null);
    openOverlay('wizard');
  }

  /**
   * 主导航当前落在哪一项。
   *
   * 由覆盖层状态推出来，而不是另存一份 state：多存一份就会出现「顶栏高亮
   * 知识库、屏幕上开着的是设定」这类分叉。没开覆盖层时落在「创作」——
   * 手稿常驻中栏，那就是工作台本身。
   */
  const navCurrent: NavDestination = props.overlay === null
    ? 'write'
    : NAV_BY_OVERLAY[props.overlay] ?? 'write';

  /**
   * 点导航。
   *
   * 三种去处：回驾驶舱、打开某个覆盖层、以及「创作」——后者是关掉覆盖层
   * 回到手稿，不是跳到另一个页面（shell.css 原则 1：中栏永不被替换）。
   */
  function navigate(id: NavDestination) {
    if (restoreInProgress) return;
    const meta = navMetaOf(id);
    if (id === 'home') { props.onGoHome(); return; }
    if (id === 'write') { openOverlay(null); return; }
    if (meta.overlay !== undefined) { openOverlay(meta.overlay); return; }
    // 未实现的三项：它们自己就是 OverlayView，点开显示说明。
    openOverlay(id as OverlayView);
  }

  /*
   * 拉回宽屏就把抽屉收掉：宽屏的坞是栅格里的一列，抽屉留着会变成
   * 一层压在三栏之上的重影。只动局部 state，持久化的折叠偏好不碰。
   */
  useEffect(() => {
    if (!narrow) setDockDrawerOpen(false);
  }, [narrow]);

  /**
   * 开关 AI 坞。窄窗口开抽屉，宽屏走原来的折叠。
   *
   * Ctrl+J 与命令面板「开关 AI 坞」共用这一份，不各写一遍——两份一定会分叉，
   * 而分叉的表现是「快捷键有用、命令面板点了没反应」这类极难归因的毛病。
   */
  const toggleDock = useCallback(() => {
    if (narrow) { setDockDrawerOpen(current => !current); return; }
    layout.toggleCollapsed('right');
  }, [layout, narrow]);

  /**
   * 「把坞露出来，并落在某一态」——选区提问、AI 检查、待确认跳转都要它。
   *
   * 这三处原先各写一遍 `if (rightCollapsed) toggleCollapsed('right')`，
   * 窄窗口下那句话没有意义（右列根本不在栅格里），必须改成开抽屉。
   */
  const revealDock = useCallback((mode: DockMode) => {
    if (narrow) setDockDrawerOpen(true);
    else if (rightCollapsed) layout.toggleCollapsed('right');
    // setDockMode 自己会顺带展开（见 usePersistentLayout），所以宽屏那条
    // 分支其实是冗余的保险；留着是因为「已经是目标态」时不会再调它。
    if (dockMode !== mode) layout.setDockMode(mode);
  }, [dockMode, layout, narrow, rightCollapsed]);

  /**
   * 快捷键。
   *
   * Ctrl+K 命令面板 · Ctrl+J 开关 AI 坞 · Ctrl+\ 开关侧栏 ·
   * Ctrl+Shift+F 专注模式。
   *
   * 只在没有覆盖层时响应布局类快捷键：覆盖层开着时按 Ctrl+\ 去收侧栏，
   * 用户看不到效果，只会以为快捷键坏了。
   */
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      const meta = event.ctrlKey || event.metaKey;
      if (!meta) return;
      const key = event.key.toLowerCase();
      if (key === 'k') { event.preventDefault(); setPaletteOpen(current => !current); return; }
      if (props.overlay !== null) return;
      if (key === 'j') { event.preventDefault(); toggleDock(); return; }
      if (key === '\\') { event.preventDefault(); layout.toggleCollapsed('left'); return; }
      if (event.shiftKey && key === 'f') { event.preventDefault(); layout.toggleFocusMode(); }
    }
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [layout, props.overlay, toggleDock]);

  /*
   * Escape 关抽屉。
   *
   * 覆盖层开着或命令面板开着时不接：那两层在抽屉之上（`--z-overlay` /
   * `--z-palette`），Escape 该先关最上面那层。它们各自也监听 Escape，
   * 这里不退让就会一次按键关掉两层。
   */
  useEffect(() => {
    if (!narrow || !dockDrawerOpen) return undefined;
    if (props.overlay !== null || paletteOpen) return undefined;
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      setDockDrawerOpen(false);
    }
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [dockDrawerOpen, narrow, paletteOpen, props.overlay]);

  /*
   * 首页的放大镜请求开面板。挂载后立刻消费掉请求标记，
   * 否则关掉面板它会再次弹出（标记还是 true）。
   */
  useEffect(() => {
    if (!props.paletteRequested) return;
    setPaletteOpen(true);
    props.onPaletteHandled();
  }, [props.paletteRequested, props.onPaletteHandled]);

  const handleSelectionChange = useCallback((next: ManuscriptSelection | null) => {
    setSelection(next);
  }, []);

  /**
   * 纸面「新建章节」建到哪一卷下。
   *
   * 三条规则，按优先级：
   *   1. 当前章节所属的卷——用户正在那一卷里写，下一章大概率也在那儿；
   *   2. 没有当前章节但只有一卷，就是那一卷（也就是最后一卷），无歧义；
   *   3. 没有当前章节且有多卷，返回 `''`——**不猜**。VolumeTree 收到空串只展开树，
   *      让用户点自己想要的那一卷的 `+`。替他挑一卷，挑错了他得先发现章建错了
   *      地方，再去挪，比多点一下贵得多。
   *
   * 零卷不在考虑范围：纸内空态那两个分支互斥，没有卷时给的是「新建第一卷」。
   */
  function resolveChapterTargetVolume(): string {
    const tree = novelTree.tree;
    const owning = tree.find(
      entry => entry.chapters.some(item => item.chapter_id === props.chapterId),
    );
    if (owning !== undefined) return owning.volume.volume_id;
    if (tree.length === 1) return tree[0]?.volume.volume_id ?? '';
    return '';
  }

  /** 优先恢复本作品最近打开的章节；首次使用时以最后一个草稿章作为继续入口。 */
  const chapterSummary = useMemo(() => {
    const all = novelTree.tree.flatMap(entry => entry.chapters);
    if (all.length === 0) return { count: 0, resume: null };
    const drafted = all.filter(item => item.has_draft);
    const target = all.find(item => item.chapter_id === readResumeChapter(props.projectId))
      ?? (drafted.length > 0 ? drafted[drafted.length - 1] : all[0]);
    if (target === undefined) return { count: all.length, resume: null };
    return {
      count: all.length,
      resume: {
        chapterId: target.chapter_id,
        label: `第 ${target.chapter_number} 章 ${target.title || '未命名'}`,
      },
    };
  }, [novelTree.tree, props.projectId, props.chapterId]);


  /** 选中即问：把选区连同意图送进 AI 坞的输入框。 */
  const askAboutSelection = useCallback((intent: string, target: ManuscriptSelection) => {
    const prompts: Record<string, string> = {
      rewrite: '改写这一段：',
      continue: '照这个往下写：',
      review: '评审这一段：',
      ask: '关于这一段我想问：',
    };
    setDockSeed({
      content: `${prompts[intent] ?? ''}@选区`,
      tags: ['selection'],
    });
    // 坞折叠着（或窄窗口下抽屉关着）都要露出来，否则用户点了「改写」
    // 什么也没发生。
    revealDock('assistant');
    void target;
  }, [revealDock]);

  const commands = buildCommands({
    openOverlay: view => { if (view === 'wizard') openWizard(); else openOverlay(view); },
    toggleFocus: layout.toggleFocusMode,
    toggleDock,
    toggleSidebar: () => layout.toggleCollapsed('left'),
    hasProject: props.projectId !== '',
  });

  /**
   * 坞的内容：五态标签 + 当前那一态的面板。
   *
   * 抽成一处是因为它有**两个**承载面——宽屏是栅格第 5 列，窄窗口是抽屉。
   * 各写一份的话，往坞里加第六态、改一个 props 都得记住改两处，而漏掉的
   * 那一处只在某个窗口宽度下才看得出来。
   *
   * `close` 由调用方给：栅格里那份是「折叠成图标带」，抽屉那份是「关掉抽屉」，
   * 两者动的不是同一个状态（前者持久化，后者不）。
   */
  function dockBody(close: { label: string; onClose: () => void }) {
    return <div className="side-pane-body">
      <div className="dock-head">
        {/*
          坞标签用设计稿的 `.dock-tabs`：激活态是顶部圆角的紫底
          加一条下边线（类名 `on`），不是本项目原来的 `is-active`。
          `mk` 是设计稿样式的作用域标记，见 styles/mockup.css。

          默认落点必须是「助手」。另外四态（审阅 / 编辑部 / 上下文 /
          日志）是切过去才看的工具，不能把助手换成 Agent 网格。
        */}
        <MkScope><div className="dock-tabs" role="group" aria-label="坞模式">
          <button
            type="button"
            className={dockMode === 'assistant' ? 'on' : ''}
            aria-pressed={dockMode === 'assistant'}
            onClick={() => layout.setDockMode('assistant')}
          >助手</button>
          <button
            type="button"
            className={dockMode === 'inspector' ? 'on' : ''}
            aria-pressed={dockMode === 'inspector'}
            onClick={() => layout.setDockMode('inspector')}
          >审阅</button>
          <button
            type="button"
            className={dockMode === 'editorial' ? 'on' : ''}
            aria-pressed={dockMode === 'editorial'}
            onClick={() => layout.setDockMode('editorial')}
          >编辑部</button>
          {/*
            上下文态（设计稿第四个标签）。它回答写作时最常问的一句
            「这次生成 AI 到底读到了什么」——放在坞里是因为那是
            写作时唯一常驻可见的地方，而裁剪必须可见（规格 11.4）。
          */}
          <button
            type="button"
            className={dockMode === 'context' ? 'on' : ''}
            aria-pressed={dockMode === 'context'}
            onClick={() => layout.setDockMode('context')}
          >上下文</button>
          <button
            type="button"
            className={dockMode === 'log' ? 'on' : ''}
            aria-pressed={dockMode === 'log'}
            onClick={() => layout.setDockMode('log')}
          >日志</button>
        </div></MkScope>
        <button
          type="button"
          className="btn-icon"
          aria-expanded
          aria-label={close.label}
          onClick={close.onClose}
        >›</button>
      </div>
      {dockPanel()}
    </div>;
  }

  /** 当前那一态的面板。跟标签行分开只是为了让上面那个函数读得完。 */
  function dockPanel() {
    if (dockMode === 'assistant') return <AiDock key={props.projectId}
      projectId={props.projectId}
      readiness={props.readiness.readiness}
      consented={props.cloudTransmission.consented}
      providerType={props.studioProviderType}
      activeModelName={props.activeModelName}
      hasSelection={selection !== null}
      selection={selection}
      seed={dockSeed}
      onSeedConsumed={() => setDockSeed(null)}
      onPendingCountChange={setPendingCount}
      onOpenSettings={focus => openOverlay('settings', focus)}
      onOpenContext={() => openOverlay('context')}
      onOpenWizard={() => openWizard()}
      onOpenCharacters={assetId => {
        setBibleSection('characters');
        setBibleAssetId(assetId);
        openOverlay('bible');
      }}
      onNavigate={async (target, active) => {
        if (!active() || restoreInProgress) return false;
        if (target.view === 'chapter' && target.chapter_id) return chapter.open(target.chapter_id, active);
        if (target.view === 'wizard' && target.job_id) {
          const job = await callSidecar<{ project_id: string; chapter_id: string | null }>(`/api/jobs/${encodeURIComponent(target.job_id)}`);
          if (job.project_id !== props.projectId || !job.chapter_id || (target.chapter_id && target.chapter_id !== job.chapter_id)) throw new Error('任务与当前作品或章节不匹配，请重新读取执行结果。');
          if (!active() || !await chapter.open(job.chapter_id, active) || !active()) return false;
          openWizard(target.job_id, job.chapter_id);
          return true;
        }
        let asset: AssetView | null = null;
        if (target.asset_id) {
          if (!target.asset_type) throw new Error('成果缺少设定类别，请重新读取执行结果。');
          asset = await callSidecar<AssetView>(`/api/bible/${encodeURIComponent(target.asset_type)}/${encodeURIComponent(target.asset_id)}`);
          if (target.view !== 'bible' || asset.project_id !== props.projectId) throw new Error('设定与目标页面不匹配，请重新读取成果。');
        }
        if (target.document_id) {
          const doc = await callSidecar<{ project_id: string }>(`/api/knowledge/${encodeURIComponent(props.projectId)}/documents/${encodeURIComponent(target.document_id)}/content`);
          if (target.view !== 'knowledge' || doc.project_id !== props.projectId) throw new Error('资料不属于当前作品，请重新读取成果。');
        }
        if (!active() || !(target.view in OVERLAY_TITLES) || !await chapter.prepareToLeave() || !active()) return false;
        if (asset) {
          setBibleSection(asset.asset_type === 'outline' && asset.status !== 'candidate' ? 'outline'
            : bibleSectionForAssetType(asset.asset_type)?.id ?? 'all');
          setBibleAssetId(asset.asset_id); setBibleAssetType(asset.asset_type);
        }
        if (target.document_id) setKnowledgeDocumentId(target.document_id);
        openOverlay(target.view as OverlayView);
        await new Promise<void>(resolve => requestAnimationFrame(() => resolve()));
        return active();
      }}
      onActionResult={result => {
        if (result.workspace_changed === true) {
          void novelTree.reloadTree();
          void novelTree.reloadProjects();
          void props.readiness.refresh();
          setPatchesChangedAt(count => count + 1);
          const navigation = result.navigation as { view?: string; chapter_id?: string } | undefined;
          if (navigation?.view === 'chapter' && navigation.chapter_id) void chapter.open(navigation.chapter_id);
          else if (navigation?.view && navigation.view in OVERLAY_TITLES) openOverlay(navigation.view as OverlayView);
          else void chapter.prepareToLeave().then(saved => { if (saved) return chapter.refresh(); });
        }
        if (result.card_type === 'open_canon_confirm_ui') openOverlay('canon');
        else if (result.card_type === 'polish_selection' || result.card_type === 'rewrite_selection') openOverlay('patches');
        else if (result.card_type === 'review_chapter') revealDock('inspector');
      }}
    />;
    if (dockMode === 'inspector') return <ReviewDock
      projectId={props.projectId}
      onOpenCanon={() => openOverlay('canon')}
      onOpenPatches={finding => { setInitialFindingId(finding?.finding_id ?? null); openOverlay('patches'); }}
      onOpenAsset={asset => {
        // 面板只对有分类页的类型给出按钮，这里找不到分类就什么都不做，
        // 而不是跳到一个显示不出这条设定的分类。
        const section = bibleSectionForAssetType(asset.asset_type);
        if (!section) return;
        setBibleSection(section.id);
        setBibleAssetId(asset.asset_id);
        openOverlay('bible');
        if (narrow) setDockDrawerOpen(false);
      }}
      refreshKey={patchesChangedAt + reviewChangedAt}
      onLocateFinding={finding => {
        setFindingLocation(previous => ({ finding, sequence: (previous?.sequence ?? 0) + 1 }));
        if (narrow) setDockDrawerOpen(false);
      }}
    />;
    if (dockMode === 'editorial') return <EditorialDock
      projectId={props.projectId}
      onOpenSettings={() => openOverlay('settings')}
    />;
    if (dockMode === 'context') return <ContextDock
      chapterId={props.chapterId}
      onOpenReport={() => openOverlay('context')}
      onOpenModels={() => openOverlay('settings')}
    />;
    /*
      创作日志读的是「当前显示的那一章」，所以用 chapterId 而不是
      projectId。补丁确认会产生新的 run 记录，复用同一个信号重取。
    */
    return <LogDock chapterId={props.chapterId} refreshKey={patchesChangedAt} />;
  }

  return <div
      /*
       * `is-narrow` 与右坞抽屉同一个 `narrow`，因此阈值只有 useNarrowViewport
       * 那一处。顶栏在窄窗口要让出品牌名与两枚纯展示胶囊，理由见 shell.css
       * 里 `.shell.is-narrow` 那段——不让的话收缩会全压在导航栏上。
       */
      className={`shell ${focusMode ? 'is-focus' : ''} ${narrow ? 'is-narrow' : ''}`}
      style={{
        ['--left-width' as string]: leftCollapsed ? '32px' : `${leftWidth}px`,
        /*
         * 窄窗口把右列彻底从栅格里拿出去。折叠成 32px 图标带救不了溢出
         * （走查实测 Ctrl+J 之后 scrollWidth 仍是 1273），所以这里是 0 不是 32。
         */
        ['--right-width' as string]: narrow ? '0px' : (rightCollapsed ? '32px' : `${rightWidth}px`),
      }}
    >
      <TopBar
        projectId={props.projectId}
        chapterId={props.chapterId}
        onProjectIdChange={props.onProjectIdChange}
        onChapterIdChange={props.onChapterIdChange}
        novelTree={novelTree}
        sidecarStatus={props.sidecarStatus}
        sidecarVersion={props.sidecarVersion}
        sidecarError={props.sidecarError}
        onRecheck={props.onRecheck}
        readiness={props.readiness.readiness}
        readinessLoading={props.readiness.loading}
        readinessError={props.readiness.error}
        onOpenSettings={() => openOverlay('settings')}
        onOpenUsage={() => openOverlay('settings', 'usage')}
        onOpenPrefs={() => openOverlay('prefs')}
        onOpenProjectSettings={() => openOverlay('project-settings')}
        operation={operation.operation}
        theme={theme.theme}
        onToggleTheme={theme.toggleTheme}
        activeModelName={props.activeModelName}
        stats={props.topBarStats}
        createProjectRequested={props.createProjectRequested}
        onCreateProjectHandled={props.onCreateProjectHandled}
        onGoHome={props.onGoHome}
        navCurrent={navCurrent}
        onNavigate={navigate}
        onOpenPalette={() => setPaletteOpen(true)}
        onOpenCanon={() => openOverlay('canon')}
      />

      <div className="shell-main" inert={restoreInProgress}>
        <aside
          className={`side-pane left-pane ${leftCollapsed ? 'is-collapsed' : ''}`}
          style={{ gridColumn: 1 }}
        >
          {leftCollapsed
            ? <div className="rail-strip">
                <button
                  type="button"
                  className="btn-icon"
                  aria-expanded={false}
                  aria-label="展开左栏卷章与设定"
                  onClick={() => layout.toggleCollapsed('left')}
                >›</button>
              </div>
            : <>
                {/*
                  栏头做成项目摘要，而不是一行空的折叠钮。

                  原先折叠钮独占一整行 `tree-head`，下面 LeftRail 再写一次
                  「项目管理」——两行栏头、零项目信息。参考工作台左栏是
                  「项目名 + 体量」，坐标一眼能看见；项目名已经在顶栏选择器里，
                  这里再写一遍是给「这棵树属于谁」当锚，不是再做一个选择器。
                */}
                <div className="pane-chrome">
                  <div className="pane-chrome-copy">
                    <span className="pane-kicker">项目</span>
                    <span className="pane-title">
                      {currentProject?.title
                        ?? (props.projectId ? '当前项目' : '未选择项目')}
                    </span>
                    {currentProject !== undefined && <span className="pane-meta">
                      {currentProject.volume_count} 卷 · {currentProject.chapter_count} 章
                    </span>}
                  </div>
                  <button type="button" className="btn-icon" aria-label="恢复推荐栏宽" title="恢复推荐栏宽"
                    onClick={() => { layout.setWidth('left', DEFAULT_LAYOUT.leftWidth); layout.setWidth('right', DEFAULT_LAYOUT.rightWidth); }}>↔</button>
                  <button
                    type="button"
                    className="btn-icon"
                    aria-expanded
                    aria-label="折叠左栏卷章与设定"
                    onClick={() => layout.toggleCollapsed('left')}
                  >‹</button>
                </div>
                <LeftRail
                  projectId={props.projectId}
                  novelTree={novelTree}
                  onOpenBible={id => { setBibleSection(id); openOverlay('bible'); }}
                  onOpenRedlines={() => { setBibleSection('redlines'); openOverlay('bible'); }}
                  createVolumeRequested={createVolumeRequested}
                  onCreateVolumeHandled={() => setCreateVolumeRequested(false)}
                  createChapterRequested={createChapterRequested}
                  onCreateChapterHandled={() => setCreateChapterRequested(null)}
                  onImportManuscript={() => openOverlay('manuscript-import')}
                />
              </>}
        </aside>

        {!leftCollapsed && <PaneDivider
          pane="left" width={leftWidth} label="调整左栏宽度" gridColumn={2}
          onResize={width => layout.setWidth('left', width)}
          onNudge={direction => layout.nudgeWidth('left', direction)}
        />}

        <section className="center-pane" aria-label="手稿" style={{ gridColumn: 3 }}>
          <ManuscriptPane workspaceLocked={restoreInProgress} consented={props.cloudTransmission.consented}
            onOpenPatches={() => openOverlay('patches')}
            operationReadiness={props.readiness.readiness?.operations ?? null}
            findingLocation={findingLocation}
            passageLocation={passageLocation}
            projectId={props.projectId}
            prose={prose.preferences}
            onProseChange={prose.setPreferences}
            display={editorDisplay.display}
            onDisplayChange={editorDisplay.toggle}
            hasVolumes={novelTree.tree.length > 0}
            chapterSummary={chapterSummary}
            /*
              新建项目走顶栏浮层，不走左栏卷章树：项目还不存在时，
              卷章树自己是空的（它在 !projectId 时只显示「先在顶栏选一个项目」），
              把请求发给它等于发给一个不会渲染输入行的组件。
            */
            onCreateProject={props.onRequestCreateProject}
            onCreateVolume={() => {
              if (leftCollapsed) layout.toggleCollapsed('left');
              setCreateVolumeRequested(true);
            }}
            /*
              新建章节走章节通路，不再复用新建卷那条。原先两者接到同一个
              setCreateVolumeRequested，于是点「新建章节」弹出的是「新卷标题」
              输入框——干的是另一件事，比没反应更容易误导。
            */
            onCreateChapter={() => {
              if (leftCollapsed) layout.toggleCollapsed('left');
              setCreateChapterRequested(resolveChapterTargetVolume());
            }}
            onSelectionChange={handleSelectionChange}
            onAskAboutSelection={askAboutSelection}
            onWordsChange={setDraftWords}
            onSaveStateChange={setSaveInfo}
            patchesChangedAt={patchesChangedAt}
            /*
              必需槽位未绑定时，AI 工具栏的按钮要禁用并说明需要先配置
              （规格 18.5、3.2：不静默失败，也不回退到任何内置模型）。
              就绪状态由外壳持有，传下去而不是让手稿再读一份——读第二份会在
              刷新时刻不同时显示两种就绪状态。
            */
            notReady={null}
            /* 「AI 检查」打开右坞审阅，那是已有的审校通路，不是新东西。 */
            onOpenReview={() => revealDock('inspector')}
            onOpenWizard={() => openWizard()}
            onOpenWorkflow={openWizard}
          />
        </section>

        {!rightCollapsed && <PaneDivider
          pane="right" width={rightWidth} label="调整右栏宽度" gridColumn={4}
          onResize={width => layout.setWidth('right', width)}
          onNudge={direction => layout.nudgeWidth('right', direction)}
        />}

        {/*
          窄窗口下右坞整块不在栅格里——不是宽度为 0 的一列，是根本不渲染。
          留在树里的话输入框仍可聚焦、发送钮仍在 tab 序列上，正是走查
          「看得见左边缘、打不出字」那个形状。内容由下面的抽屉承载。
        */}
        {!narrow && <aside
          className={`side-pane right-pane ${rightCollapsed ? 'is-collapsed' : ''}`}
          aria-label="AI 编辑部面板"
          style={{ gridColumn: 5 }}
        >
          {rightCollapsed
            ? <div className="rail-strip">
                <button
                  type="button"
                  className="btn-icon"
                  aria-expanded={false}
                  aria-label="展开右栏 AI 编辑部面板"
                  onClick={() => layout.toggleCollapsed('right')}
                >‹</button>
                <button
                  type="button"
                  className="btn-icon"
                  aria-label="展开 AI 助手"
                  onClick={() => layout.setDockMode('assistant')}
                >◇</button>
                <button
                  type="button"
                  className={`btn-icon ${pendingCount > 0 ? 'is-active' : ''}`}
                  aria-label={`展开审阅${pendingCount > 0 ? `，${pendingCount} 项等你确认` : ''}`}
                  onClick={() => layout.setDockMode('inspector')}
                >✓</button>
                <button
                  type="button"
                  className="btn-icon"
                  aria-label="展开 AI 编辑部"
                  onClick={() => layout.setDockMode('editorial')}
                >⣿</button>
                <button
                  type="button"
                  className="btn-icon"
                  aria-label="展开创作日志"
                  onClick={() => layout.setDockMode('log')}
                >⋮</button>
              </div>
            : dockBody({
                label: '折叠右栏 AI 编辑部面板',
                onClose: () => layout.toggleCollapsed('right'),
              })}
        </aside>}
      </div>

      {/*
        窄窗口的坞：一层从右边滑出的抽屉，压在纸上面但不盖顶栏与状态线。
        专注模式下不渲染——那个模式的定义就是「只留纸」。

        role="dialog" 而不是 complementary：它是临时浮层，遮罩点掉、Escape
        关掉，与栅格里那块常驻补充内容不是一回事。但不加 aria-modal——
        底下的手稿仍然可读可选，声明成模态会对读屏用户说假话。
      */}
      {narrow && dockDrawerOpen && !focusMode && <div
        className="dock-drawer-backdrop"
        role="presentation"
        onPointerDown={event => {
          if (event.target === event.currentTarget) setDockDrawerOpen(false);
        }}
      >
        <div
          className="side-pane right-pane dock-drawer"
          role="dialog"
          aria-label="AI 编辑部面板"
          /* 宽度沿用用户拖过的坞宽，窄窗口不顺手改掉他的偏好。 */
          style={{ ['--drawer-width' as string]: `${rightWidth}px` }}
        >
          {dockBody({ label: '关闭 AI 编辑部面板', onClose: () => setDockDrawerOpen(false) })}
        </div>
      </div>}

      <StatusLine
        draftWords={draftWords}
        todayDelta={null}
        showWordCount={editorDisplay.display.wordCount}
        saveState={saveInfo.state}
        savedAt={saveInfo.savedAt}
        saveError={saveInfo.error}
        operation={operation.operation}
        pendingCount={pendingCount}
        onOpenConsole={() => openOverlay('console')}
        onOpenContext={() => openOverlay('context')}
        onJumpToPending={() => revealDock('assistant')}
        /*
          窄窗口下右坞不在栅格里，也没有折叠图标带，所以状态线要给一个
          常驻入口——不然「坞在哪」只剩 Ctrl+J 与命令面板两条不可见的路。
          宽屏不给这个钮：那里图标带就在屏幕上，再加一个是重复入口。
        */
        {...(narrow && !focusMode
          ? { dockToggle: { open: dockDrawerOpen, onToggle: toggleDock } }
          : {})}
        onToggleFocus={layout.toggleFocusMode}
      />

      <OverlayRouter
        initialKnowledgeDocumentId={knowledgeDocumentId}
        initialFindingId={initialFindingId}
        onLocatePassage={(chapterId, excerpt) => setPassageLocation(previous => ({ chapterId, excerpt, sequence: (previous?.sequence ?? 0) + 1 }))}
        initialWizardJobId={workflowTarget?.projectId === props.projectId
          && workflowTarget.chapterId === props.chapterId ? workflowTarget.jobId : null}
          onOpenWizardJob={openWizard}
          onAskAboutAsset={asset => {
            setDockSeed({ content: `请检查设定「${asset.name}」与当前作品是否一致，先读取它的来源和相关设定，给出依据与修改建议。\n设定 ID：${asset.asset_id}\n作品 ID：${asset.project_id}`, tags: [] });
            revealDock('assistant');
          }}
        onKnowledgeReference={(reference, target, chapterId) => {
          const citation = [
            `参考资料：${reference.title}`,
            `资料引用：${reference.source_type}:${reference.source_id}${reference.document_id ? `（文档 ${reference.document_id}）` : ''}`,
            reference.source_url ? `出处：${reference.source_url}` : '',
            target === 'chapter' ? '用于当前章的讨论参考。' : '作为这次讨论的参考。',
            reference.text,
          ].filter(Boolean).join('\n\n');
          setDockSeed({ content: citation, tags: target === 'chapter' && chapterId ? [`chapter_id:${chapterId}`] : [] });
          revealDock('assistant');
        }}
        display={editorDisplay.display}
        onDisplayChange={editorDisplay.toggle}
        view={props.overlay}
        onClose={() => openOverlay(null)}
        projectId={props.projectId}
        bibleSection={bibleSection}
        bibleAssetId={bibleAssetId}
        bibleAssetType={bibleSection === 'all' ? bibleAssetType : null}
        operation={operation}
        readiness={props.readiness}
        cloudTransmission={props.cloudTransmission}
        onRefreshStudioProvider={props.onRefreshStudioProvider}
        onProjectsChanged={() => void novelTree.reloadProjects()}
        onRestoringChange={setRestoreInProgress}
        onWorkspaceRestored={async () => {
          // 还原改变了整个数据库身份空间，清空选择并重挂编辑器，防止旧缓冲再次写回。
          props.onChapterIdChange('');
          props.onProjectIdChange('');
          props.onOverlayChange(null);
          props.onWorkspaceReset();
          await Promise.all([novelTree.reloadProjects(), props.readiness.refresh(), props.onRefreshStudioProvider()]);
          operation.reportNotice('工作台已还原，正文、目录、上下文与模型缓存已重新加载。请重新选择作品。');
        }}
        onProjectCreated={async projectId => {
          // 归档导入或冷启动建好项目后会切换当前项目；先把纸上的草稿落盘，
          // 保存失败就停在原项目，不能让切项目动作把正在写的字带走。
          if (!await chapter.prepareToLeave()) return;
          props.onProjectIdChange(projectId);
          /*
            切项目要清空章节，与顶栏那个选择器同一个理由：
            上个项目的章节留着，手稿会继续显示别的项目的正文。
          */
          props.onChapterIdChange('');
        }}
        onPatchesChanged={() => { setPatchesChangedAt(count => count + 1); void novelTree.reloadTree(); }}
        onReviewChanged={() => setReviewChangedAt(count => count + 1)}
        onChaptersImported={() => void novelTree.reloadTree()}
        theme={theme}
        prose={prose.preferences}
        onProseChange={patch => prose.setPreferences({ ...prose.preferences, ...patch })}
        onResetProse={() => prose.setPreferences(DEFAULT_PROSE)}
        /*
          项目概况给设置的「数据」页。没选项目时传 null——
          那时不该给出导出与删除入口，它们没有对象。
        */
        project={props.projectId === ''
          ? null
          : {
            name: novelTree.projects.find(item => item.project_id === props.projectId)?.title
              ?? props.projectId,
            chapters: novelTree.tree.reduce((sum, vol) => sum + vol.chapters.length, 0),
            totalChapters: 500,
            words: draftWords,
          }}
        onOpenView={openOverlay}
        onOpenWizard={() => openWizard()}
        onOpenSettings={focus => openOverlay('settings', focus)}
        settingsFocus={settingsFocus}
        /*
          跳到设定页的某个分类。模型中心的红线管理页用它把「添加/编辑」
          导到设定页的红线分类——红线是 Canon 资产，改动必须走那条带
          变更原因的通路（最高原则 11、12）。
          与上面 LeftRail 的 onOpenRedlines 是同一套做法，不另起一份。
        */
        onOpenBibleSection={id => { setBibleSection(id); openOverlay('bible'); }}
      />

      <CommandPalette
        open={paletteOpen}
        commands={commands}
        onClose={() => setPaletteOpen(false)}
      />
    </div>;
}

/**
 * 命令面板的命令表。
 *
 * 改版前中栏那 6 个非工作区标签全在这里。它们是「偶尔要去一次的地方」。
 */
function buildCommands(options: {
  openOverlay: (view: OverlayView) => void;
  toggleFocus: () => void;
  toggleDock: () => void;
  toggleSidebar: () => void;
  hasProject: boolean;
}): Command[] {
  const { openOverlay, toggleFocus, toggleDock, toggleSidebar, hasProject } = options;

  /**
   * 需要项目的命令。
   *
   * `disabledReason` 在 tsconfig 的 `exactOptionalPropertyTypes` 下不能收
   * `undefined`——「这个键不存在」与「这个键的值是 undefined」是两件事。
   * 所以用条件展开而不是赋 undefined：可用时这个键根本不出现。
   */
  function needsProject(
    id: string, group: string, view: OverlayView,
  ): Command {
    return {
      id, group, label: OVERLAY_TITLES[view],
      run: () => openOverlay(view),
      ...(hasProject ? {} : { disabledReason: '先选一个项目' }),
    };
  }

  return [
    /*
      新建项目不走 needsProject——它就是用来「还没有项目」时用的那一条。
      排在最前：命令面板刚打开时第一条最容易被找到，而这是新用户的第一步。
    */
    {
      id: 'coldstart', group: '写作', label: OVERLAY_TITLES.coldstart,
      run: () => openOverlay('coldstart'),
    },
    needsProject('wizard', '写作', 'wizard'),
    needsProject('canon', '写作', 'canon'),
    needsProject('bible', '写作', 'bible'),
    needsProject('manuscript-import', '写作', 'manuscript-import'),
    needsProject('project-settings', '作品', 'project-settings'),
    needsProject('craft', '参考', 'craft'),
    needsProject('style', '参考', 'style'),
    needsProject('patches', '参考', 'patches'),
    {
      id: 'context', group: '参考', label: OVERLAY_TITLES.context,
      run: () => openOverlay('context'),
    },
    {
      id: 'prompts', group: '配置', label: OVERLAY_TITLES.prompts,
      run: () => openOverlay('prompts'),
    },
    {
      id: 'prefs', group: '配置', label: OVERLAY_TITLES.prefs,
      run: () => openOverlay('prefs'),
    },
    {
      id: 'settings', group: '配置', label: OVERLAY_TITLES.settings,
      run: () => openOverlay('settings'),
    },
    {
      id: 'archive', group: '配置', label: OVERLAY_TITLES.archive,
      run: () => openOverlay('archive'),
    },
    {
      id: 'console', group: '配置', label: OVERLAY_TITLES.console,
      run: () => openOverlay('console'),
    },
    { id: 'focus', group: '界面', label: '专注模式', hint: 'Ctrl+Shift+F', run: toggleFocus },
    { id: 'dock', group: '界面', label: '开关 AI 坞', hint: 'Ctrl+J', run: toggleDock },
    { id: 'sidebar', group: '界面', label: '开关左栏', hint: 'Ctrl+\\', run: toggleSidebar },
  ];
}
