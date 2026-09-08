/**
 * 覆盖层路由。
 *
 * 把改版前中栏那 6 个非工作区标签、加上设定与上下文明细与运行日志，
 * 全部挂到覆盖层里。手稿在底下继续存在，关掉覆盖层就回到原来那一段。
 *
 * ## 覆盖层全部按需加载（React.lazy）
 *
 * 十几个覆盖层用户不会同时打开，却曾全部打进主包——主包 875 KB，
 * vite 每次构建都在警告。这里是天然的分割点：工作区（手稿、左栏、坞）
 * 保持静态导入常驻主包，覆盖层各自成 chunk，第一次打开时才加载。
 *
 * 两个前提都验证过才这么做的：
 * - 13 个覆盖层组件除 CanonConfirmPanel（被 ChapterWizard 静态引用，
 *   会随 wizard chunk 一起走）外，只有这一个文件引用它们；
 * - Tauri 生产态（tauri.localhost）下动态 import 可用（安装态 CDP 实测，
 *   见 docs/mockup-migration.md 的验证记录）。
 *
 * lazy 的 `.then(m => ({ default: m.X }))` 是因为这些组件全是命名导出；
 * 不为 lazy 改成默认导出——默认导出会让 IDE 重命名与 re-export 都变脆。
 */

import { lazy, Suspense } from 'react';

import { StateBlock } from '@/components/StateBlock';
import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { NAV_DESTINATIONS } from '@/layouts/navDestinations';
import { OverlayHost } from '@/layouts/OverlayHost';
import type { CloudTransmissionConsentController } from '@/hooks/useCloudTransmissionConsent';
import type { OperationController } from '@/hooks/useOperation';
import type { EditorDisplay } from '@/hooks/useEditorDisplay';
import type { ProsePreferences } from '@/hooks/useProsePreferences';
import type { ReadinessController } from '@/hooks/useReadiness';
import type { ThemeController } from '@/hooks/useTheme';
import type { OverlayView, SettingsFocus } from '@/types/ui';

const AgentCenterOverlay = lazy(() => import('@/features/agents/AgentCenterOverlay').then(m => ({ default: m.AgentCenterOverlay })));
const ArchivePanel = lazy(() => import('@/features/archive/ArchivePanel').then(m => ({ default: m.ArchivePanel })));
const BibleOverlay = lazy(() => import('@/features/browser/BibleOverlay').then(m => ({ default: m.BibleOverlay })));
const ChapterWizard = lazy(() => import('@/features/wizard/ChapterWizard').then(m => ({ default: m.ChapterWizard })));
const ColdstartWizard = lazy(() => import('@/features/coldstart/ColdstartWizard').then(m => ({ default: m.ColdstartWizard })));
const ConsoleOverlay = lazy(() => import('@/features/console/ConsoleOverlay').then(m => ({ default: m.ConsoleOverlay })));
const ContextReport = lazy(() => import('@/features/context/ContextReport').then(m => ({ default: m.ContextReport })));
const GeneralSettingsPanel = lazy(() => import('@/features/settings/GeneralSettingsPanel').then(m => ({ default: m.GeneralSettingsPanel })));
const ModelSettingsPanel = lazy(() => import('@/features/settings/ModelSettingsPanel').then(m => ({ default: m.ModelSettingsPanel })));
const Phase8Workspace = lazy(() => import('@/features/phase8/Phase8Workspace').then(m => ({ default: m.Phase8Workspace })));
const PromptsWorkspace = lazy(() => import('@/features/prompts/PromptsWorkspace').then(m => ({ default: m.PromptsWorkspace })));
const CanonConfirmPanel = lazy(() => import('@/features/phase9/CanonConfirmPanel').then(m => ({ default: m.CanonConfirmPanel })));
const KnowledgePanel = lazy(() => import('@/features/knowledge/KnowledgePanel').then(m => ({ default: m.KnowledgePanel })));
const StatsPanel = lazy(() => import('@/features/stats/StatsPanel').then(m => ({ default: m.StatsPanel })));

/**
 * chunk 还在路上时的占位。本地文件加载通常一帧内完成，但仍要有它：
 * Suspense 没有 fallback 时挂起会把整棵树换成空白，看起来像点了没反应。
 */
const OVERLAY_LOADING = <StateBlock size="mini" type="loading" title="正在打开……" />;

interface Props {
  view: OverlayView | null;
  onClose: () => void;
  projectId: string;
  bibleSection: string;
  /** 打开设定库时定位到哪一条设定。null 表示只定位到分类。 */
  bibleAssetId: string | null;
  operation: OperationController;
  readiness: ReadinessController;
  cloudTransmission: CloudTransmissionConsentController;
  onRefreshStudioProvider: () => Promise<void>;
  onProjectsChanged: () => void;
  /**
   * 冷启动向导建好了项目：刷新列表**并选中它**。
   *
   * 与 `onProjectsChanged` 分开，是因为「列表里多了一项」和「现在在这个项目里」
   * 是两件事。建完不选中的话，向导后两步（卷纲、设定）操作的是刚建的项目，
   * 而顶栏显示的还是上一个——两边不是同一个项目，用户会以为卷纲生成到了别处。
   */
  onProjectCreated: (projectId: string) => void;
  /**
   * 修订记录里确认 / 拒绝了补丁。
   *
   * 确认补丁会让服务端改写 draft_content，手稿区必须重载正文，
   * 否则下一次自动保存会把刚应用的补丁覆盖回去。
   */
  onPatchesChanged: () => void;
  /** 通用设置要的几样：主题档位、排版偏好、显示开关、项目概况。 */
  theme: ThemeController;
  prose: ProsePreferences;
  onProseChange: (patch: Partial<ProsePreferences>) => void;
  onResetProse: () => void;
  /**
   * 编辑器显示元素的开关。
   *
   * 与 `prose` 同一个理由要从上面传下来而不是这里自己 `useEditorDisplay()`：
   * 手稿区也读同一份，各持一份 state 会导致在设置里勾掉行号、手稿不动。
   */
  display: EditorDisplay;
  onDisplayChange: (key: keyof EditorDisplay) => void;
  project: { name: string; chapters: number; totalChapters: number; words: number } | null;
  /** 设置页里跳到别的覆盖层（例如归档）。 */
  onOpenView: (view: OverlayView) => void;
  /**
   * 打开设置并落在指定控件上。
   *
   * 与 `onOpenView('settings')` 的差别是它同时定位控件：拦截提示要的
   * 不是「设置开了」，是「同意钮 / 模型路由页出现在眼前」。没有特定
   * 目标时传 `null`（顶栏那枚齿轮、命令面板进来的就是这一档）。
   */
  onOpenSettings: (focus: SettingsFocus | null) => void;
  /**
   * 设置面板当前该落在哪。`null` 表示用户自己进来浏览。
   *
   * 由 DesktopShell 持有（跟 `bibleSection` 同一形状），关覆盖层时清掉，
   * 避免下次从齿轮进来还带着上一次拦截的落点。
   */
  settingsFocus: SettingsFocus | null;
  /**
   * 跳到设定页的某个分类。
   *
   * 与 onOpenView('bible') 的差别是它同时定位分类——模型中心的红线管理页
   * 要把「添加红线」导到设定页的**红线**分类，落在默认的「角色」上等于
   * 把用户丢在一个和他刚点的按钮无关的页面。
   */
  onOpenBibleSection: (sectionId: string) => void;
}

/** 哪些覆盖层要宽版。两栏内容需要，单栏表单不需要。 */
/* coldstart 也是两栏（左步骤、右表单），窄版会把 216px 的步骤栏挤没。 */
const WIDE_VIEWS: OverlayView[] = [
  'settings', 'bible', 'wizard', 'archive', 'prefs', 'coldstart',
];

/**
 * 标题行里「当前在处理什么」（设计稿 `.ov-h .work`）。
 *
 * 只写路由这一层确实知道、且**不用再发一次请求**的事实。屏自己知道的细节
 * （多少个 Agent、多少条补丁）不在这里编——写不出来就返回 null，那一格
 * 连竖分隔线一起不渲染。宁可空着，也不要在标题上放一个可能过期的数。
 */
function headerWork(
  view: OverlayView,
  context: { chapterLabel: string | null; projectName: string | null },
): string | null {
  switch (view) {
    /* 这几屏都是围着当前章节转的，标题上写清是哪一章。 */
    case 'wizard':
    case 'patches':
    case 'canon':
    case 'context':
      return context.chapterLabel;
    /* 项目级的屏写项目名：设定与知识库都是整本共用的。 */
    case 'bible':
    case 'knowledge':
    case 'stats':
    case 'archive':
    case 'style':
      return context.projectName;
    default:
      return null;
  }
}

/**
 * 标题行右端的状态（设计稿 `.ov-h .r.sp`）。
 *
 * 与 `headerWork` 同一条规矩：只写这一层已经拿在手上的事实，写不出来就
 * 返回 undefined，那一格不渲染。
 *
 * 目前只有模型配置屏有：readiness 是全局的，但「就绪」这个词只在那一屏
 * 有明确含义——别的屏的「状态」各不相同（章节的保存状态、任务的运行状态），
 * 各自的内容各自加，不在这里塞一个所有屏共用的通用状态。
 *
 * 圆点用设计稿的 `.dot.err` 而不是项目自己的 `.dot-error`：这一格渲染在
 * `.ov-h` 里，而那一行已经在 MkScope 内，两套类名混用会让同一个圆点在
 * 不同覆盖层里是两种颜色。
 */
function headerStatus(view: OverlayView, readiness: ReadinessController): React.ReactNode {
  /*
    偏好设置屏（设计稿 `#scrSet` 的 `.set-save`）：一句「已自动保存」。
    它是真话——主题走 useTheme、布局与排版走 usePersistentLayout，两者都在每次
    改动时写 localStorage，没有「保存」按钮可按。没有这句话时，一屏全是开关却
    找不到保存按钮，用户会怀疑改动没生效。

    设计稿在这里还放了个「恢复默认」，这边不搬：本项目那个按钮只重置排版
    （`onResetProse`），摆在标题行会读成「把所有偏好恢复默认」，范围说大了。
    它留在面板里「恢复默认排版」那一行，名字自带范围。
  */
  if (view === 'prefs') {
    return <span><i className="dot" aria-hidden="true" /> 已自动保存</span>;
  }
  if (view !== 'settings') return undefined;
  if (readiness.error !== null) {
    return <span><i className="dot wait" aria-hidden="true" /> 就绪状态未知</span>;
  }
  const report = readiness.readiness;
  if (report === null) return undefined;
  /*
    `ready` 的含义是「必需槽位都绑好了」，可选槽位可能仍是空的。
    所以这里写「必需槽位已全部绑定」而不是「九个槽位已就绪」——
    后者会让用户以为向量检索与 AI 味检测也配好了。
  */
  if (report.ready) return <span><i className="dot" aria-hidden="true" /> 必需槽位已全部绑定</span>;
  return <span>
    <i className="dot err" aria-hidden="true" />
    {' '}{report.unbound_required_slots.length} 个必需槽位未绑定
  </span>;
}

export function OverlayRouter(props: Props) {
  const chapter = useChapterContext();
  const { view, onClose, projectId } = props;
  const chapterId = chapter.displayChapterId;

  if (view === null) return null;

  const width = WIDE_VIEWS.includes(view) ? 'wide' : 'default';

  /*
    标题行的「当前对象」。章节名取自已经在手上的聚合上下文，项目名取自
    已经传进来的概况——两者都不额外发请求，所以标题行不会比内容先亮后跳。
  */
  const identity = chapter.context?.identity ?? null;
  const work = headerWork(view, {
    chapterLabel: identity === null
      ? null
      : `第 ${identity.volume_number} 卷 · 第 ${identity.chapter_number} 章 ${identity.title}`,
    projectName: props.project?.name ?? null,
  });

  return <OverlayHost
    view={view}
    onClose={onClose}
    width={width}
    work={work}
    status={headerStatus(view, props.readiness)}
  >
    <Suspense fallback={OVERLAY_LOADING}>
    {view === 'bible' && <BibleOverlay
      projectId={projectId}
      initialSectionId={props.bibleSection}
      initialAssetId={props.bibleAssetId ?? undefined}
      onOpenKnowledge={() => props.onOpenView('knowledge')}
      onOpenCanon={() => props.onOpenView('canon')}
    />}

    {view === 'wizard' && <ChapterWizard
      chapterId={chapterId}
      projectId={projectId}
      operation={props.operation}
      readiness={props.readiness.readiness}
      consented={props.cloudTransmission.consented}
      onOpenSettings={props.onOpenSettings}
    />}

    {view === 'prompts' && <PromptsWorkspace />}

    {/* Phase8Workspace 自己按 view 分派 craft / style / patches 三块。 */}
    {(view === 'craft' || view === 'style' || view === 'patches') && <Phase8Workspace
      view={view}
      projectId={projectId}
      chapterId={chapterId}
      operation={props.operation}
      readiness={props.readiness.readiness}
      consentedToCloudTransmission={props.cloudTransmission.consented}
      /*
        覆盖层之间能直接互相切换，不需要绕命令面板。

        这里原先是个空函数，注释设想的是「不提供入口」——但下游已经把
        这个 prop 当成「一定能用的入口」在渲染一个可点、不禁用的
        「打开模型设置」。于是点它什么都不发生。

        现在走 `onOpenSettings` 而不是 `onOpenView('settings')`：拦截成因
        决定落点（缺授权去同意区段、缺绑定去模型路由页）。只打开设置
        会把用户丢在模型管理页，同意钮在整屏最底部（缺陷 B2）。
      */
      onOpenSettings={props.onOpenSettings}
      onPatchesChanged={props.onPatchesChanged}
      onOpenCanon={() => props.onOpenView('canon')}
      onOpenKnowledge={() => props.onOpenView('knowledge')}
      /* 与 Canon 那边的 onEditDraft 同一个约定：关掉覆盖层就是回手稿，
         手稿一直在底下没被卸载。版本对比与回退在那里。 */
      onOpenManuscript={onClose}
    />}

    {view === 'canon' && <CanonConfirmPanel
      chapterId={chapterId}
      /* 项目 id 让这一屏能多列一节「历史遗留的记忆更新」——那些补丁
         不属于任何一个当前章，只有项目这一层看得全。 */
      projectId={projectId}
      /* 跳过去处理别的章的补丁：切章后关掉覆盖层，用户落在那一章的手稿上，
         再打开 Canon 屏就是那一章的清单。不自动重开，避免连跳两层。 */
      onOpenChapter={id => { void chapter.open(id).then(onClose); }}
      /* 「修改本章正文」= 关掉覆盖层回手稿。手稿一直在底下，没被卸载。 */
      onEditDraft={onClose}
      disabled={props.operation.busy}
      onBusyChange={busy => (busy
        ? props.operation.beginBusy('Canon 变更确认')
        : props.operation.endBusy())}
      onNotice={props.operation.reportNotice}
      onError={props.operation.reportError}
    />}

    {view === 'archive' && <ArchivePanel
      projectId={projectId}
      onProjectsChanged={props.onProjectsChanged}
    />}

    {view === 'coldstart' && <ColdstartWizard
      onClose={onClose}
      onCreated={project => {
        props.onProjectsChanged();
        props.onProjectCreated(project.project_id);
      }}
      onOpenModels={() => props.onOpenView('settings')}
    />}

    {view === 'context' && <ContextReport
      chapterId={chapterId}
      onOpenModels={() => props.onOpenView('settings')}
      /* 「看构建事件」去控制台的任务页——节点事件在那里，不在这一屏。 */
      onOpenConsole={() => props.onOpenView('console')}
    />}

    {view === 'console' && <ConsoleOverlay
      entries={props.operation.entries}
      operation={props.operation.operation}
      onCancel={props.operation.cancel}
      onClear={props.operation.clearConsole}
      projectId={projectId}
    />}

    {view === 'agents' && <AgentCenterOverlay
      projectId={projectId}
      readiness={props.readiness.readiness}
      onOpenPrompts={() => props.onOpenView('prompts')}
      onOpenSettings={() => props.onOpenSettings(null)}
    />}

    {view === 'stats' && <StatsPanel
      projectId={projectId}
      onOpenWizard={() => props.onOpenView('wizard')}
      /* token 与费用在模型中心的调用统计页，不在这一屏（边界见 navDestinations 3）。 */
      onOpenUsage={() => props.onOpenView('settings')}
    />}

    {view === 'knowledge' && <KnowledgePanel
      projectId={projectId}
      /* embedding 槽位绑在模型设置的记忆系统页。 */
      onOpenModelSettings={() => props.onOpenView('settings')}
    />}

    {/*
      模型配置。它曾经走一条自己的路径，因为自带整套模态外壳
      （settings-backdrop + role="dialog" aria-modal），套进 OverlayHost
      会得到两层嵌套的对话框。那套外壳已经删了——现在它和别的屏一样只渲染
      内容，外壳统一由 OverlayHost 出，标题行的图标、竖线、工作对象、
      右端状态与关闭键因此才和其余覆盖层完全一致。
    */}
    {view === 'settings' && <ModelSettingsPanel
      readiness={props.readiness.readiness}
      readinessLoading={props.readiness.loading}
      readinessError={props.readiness.error}
      onRefreshReadiness={props.readiness.refresh}
      onRefreshStudioProvider={props.onRefreshStudioProvider}
      consented={props.cloudTransmission.consented}
      onGrantConsent={props.cloudTransmission.grant}
      onRevokeConsent={props.cloudTransmission.revoke}
      /*
        红线管理页要用：红线是项目级的 bible 资产，不是全局配置。
        没选项目时那一页显示「先选一个项目」，不是空表格。
      */
      projectId={projectId}
      /*
        红线的增删改都回设定页做（理由见 RedlinePage.tsx 文件头）。
        'redlines' 是 bibleSections.ts 里红线分类的 id，不是 asset_type。
      */
      onOpenBibleRedlines={() => props.onOpenBibleSection('redlines')}
      focus={props.settingsFocus}
    />}

    {view === 'prefs' && <GeneralSettingsPanel
      theme={props.theme}
      prose={props.prose}
      onProseChange={patch => props.onProseChange(patch)}
      onResetProse={props.onResetProse}
      display={props.display}
      onDisplayChange={props.onDisplayChange}
      project={props.project}
      onOpenArchive={() => props.onOpenView('archive')}
    />}

    {/*
      顶栏导航里还没做的去处。只说明为什么还没有，不给任何控件——
      画一个点了没反应的界面比一句解释更糟。理由逐条写在 navDestinations.ts。
    */}
    {PENDING_VIEWS.includes(view) && <PendingDestination view={view} />}
    </Suspense>
  </OverlayHost>;
}

/**
 * 与 navDestinations 里 pending 的项一一对应。
 *
 * **现在是空的**：`knowledge` 与 `stats` 都有真实现了（KnowledgePanel 与
 * StatsPanel）。这份清单与 `NAV_DESTINATIONS` 的 pending 字段必须同步，
 * 漏改的话一个已经做好的页面会被占位说明盖住，或者一个没做的页面点开是
 * 一片空白。
 *
 * 空数组不代表这套机制可以删：下一个还没做的去处仍然该走
 * 「可点、点开说明为什么还没有」这条惯例，而不是留一个死按钮。
 *
 * 导出是为了让 `navDestinations.test.ts` 能直接比对两处，而不是从源码里
 * 抠字符串——抠字符串的提取器自己会有 bug（归档那条守卫就踩过：
 * 它把「注释行 + 紧跟的表名」整块丢掉，然后指错一侧）。
 */
export const PENDING_VIEWS: OverlayView[] = [];

/**
 * 未实现去处的说明页。
 *
 * 文案取自 `NAV_DESTINATIONS`，不在这里再抄一份：抄一份的话导航项的说明与
 * 点开后的说明会各自演化，而它们讲的是同一件事。
 */
function PendingDestination({ view }: { view: OverlayView }) {
  const meta = NAV_DESTINATIONS.find(item => item.id === view);
  if (meta?.pending === undefined) {
    // 走到这里说明 PENDING_VIEWS 与 NAV_DESTINATIONS 脱节了，不静默留白。
    return <p className="error-note" role="alert">
      导航项 {view} 被标成未实现，但清单里没有对应的说明。这是配置不一致，不是功能缺失。
    </p>;
  }
  return <section className="section-card">
    <div className="section-head">
      <h3>{meta.label}</h3>
      <p className="section-desc">{meta.hint}</p>
    </div>
    <div className="section-body">
      <p className="warning">{meta.pending}</p>
    </div>
  </section>;
}
