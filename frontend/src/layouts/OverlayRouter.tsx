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
import type { ProsePreferences } from '@/hooks/useProsePreferences';
import type { ReadinessController } from '@/hooks/useReadiness';
import type { ThemeController } from '@/hooks/useTheme';
import type { OverlayView } from '@/types/ui';

const AgentCenterOverlay = lazy(() => import('@/features/agents/AgentCenterOverlay').then(m => ({ default: m.AgentCenterOverlay })));
const ArchivePanel = lazy(() => import('@/features/archive/ArchivePanel').then(m => ({ default: m.ArchivePanel })));
const BibleOverlay = lazy(() => import('@/features/browser/BibleOverlay').then(m => ({ default: m.BibleOverlay })));
const ChapterWizard = lazy(() => import('@/features/wizard/ChapterWizard').then(m => ({ default: m.ChapterWizard })));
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
  operation: OperationController;
  readiness: ReadinessController;
  cloudTransmission: CloudTransmissionConsentController;
  onRefreshStudioProvider: () => Promise<void>;
  onProjectsChanged: () => void;
  /**
   * 修订记录里确认 / 拒绝了补丁。
   *
   * 确认补丁会让服务端改写 draft_content，手稿区必须重载正文，
   * 否则下一次自动保存会把刚应用的补丁覆盖回去。
   */
  onPatchesChanged: () => void;
  /** 通用设置要的几样：主题档位、排版偏好、项目概况。 */
  theme: ThemeController;
  prose: ProsePreferences;
  onProseChange: (patch: Partial<ProsePreferences>) => void;
  onResetProse: () => void;
  project: { name: string; chapters: number; totalChapters: number; words: number } | null;
  /** 设置页里跳到别的覆盖层（例如归档）。 */
  onOpenView: (view: OverlayView) => void;
}

/** 哪些覆盖层要宽版。两栏内容需要，单栏表单不需要。 */
const WIDE_VIEWS: OverlayView[] = ['settings', 'bible', 'wizard', 'archive', 'prefs'];

export function OverlayRouter(props: Props) {
  const chapter = useChapterContext();
  const { view, onClose, projectId } = props;
  const chapterId = chapter.displayChapterId;

  if (view === null) return null;

  /*
    模型设置自带整套模态外壳（settings-backdrop / role="dialog"），
    套进 OverlayHost 会得到两层嵌套的 aria-modal，屏幕阅读器会读出
    两个对话框。所以它走自己的路径，由 open/onClose 控制。
  */
  if (view === 'settings') {
    /*
      它自带整套模态外壳，Suspense 只能包在外面；chunk 未到时 fallback
      渲染在页面流里而不是模态里，本地加载一帧内完成，可以接受。
    */
    return <Suspense fallback={OVERLAY_LOADING}>
      <ModelSettingsPanel
        open
        onClose={onClose}
        readiness={props.readiness.readiness}
        readinessLoading={props.readiness.loading}
        readinessError={props.readiness.error}
        onRefreshReadiness={props.readiness.refresh}
        onRefreshStudioProvider={props.onRefreshStudioProvider}
        consented={props.cloudTransmission.consented}
        onGrantConsent={props.cloudTransmission.grant}
        onRevokeConsent={props.cloudTransmission.revoke}
      />
    </Suspense>;
  }

  const width = WIDE_VIEWS.includes(view) ? 'wide' : 'default';

  return <OverlayHost view={view} onClose={onClose} width={width}>
    <Suspense fallback={OVERLAY_LOADING}>
    {view === 'bible' && <BibleOverlay
      projectId={projectId}
      initialSectionId={props.bibleSection}
      onOpenKnowledge={() => props.onOpenView('knowledge')}
      onOpenCanon={() => props.onOpenView('canon')}
    />}

    {view === 'wizard' && <ChapterWizard
      chapterId={chapterId}
      projectId={projectId}
      operation={props.operation}
      readiness={props.readiness.readiness}
      consented={props.cloudTransmission.consented}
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
      onOpenSettings={() => { /* 已经在覆盖层里，交给用户自己从命令面板去设置。 */ }}
      onPatchesChanged={props.onPatchesChanged}
      onOpenCanon={() => props.onOpenView('canon')}
      onOpenKnowledge={() => props.onOpenView('knowledge')}
    />}

    {view === 'canon' && <CanonConfirmPanel
      chapterId={chapterId}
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
      onOpenSettings={() => props.onOpenView('settings')}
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

    {view === 'prefs' && <GeneralSettingsPanel
      theme={props.theme}
      prose={props.prose}
      onProseChange={patch => props.onProseChange(patch)}
      onResetProse={props.onResetProse}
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
