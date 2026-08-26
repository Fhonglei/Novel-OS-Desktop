import { useCallback, useEffect, useState } from 'react';

import { IconSprite } from '@/components/IconSprite';
import { HomeDashboard } from '@/features/home/HomeDashboard';
import { useActiveModel } from '@/hooks/useActiveModel';
import { useCloudTransmissionConsent } from '@/hooks/useCloudTransmissionConsent';
import { useNovelTree } from '@/hooks/useNovelTree';
import { useOperation } from '@/hooks/useOperation';
import { usePersistentLayout } from '@/hooks/usePersistentLayout';
import { useReadiness } from '@/hooks/useReadiness';
import { useStudioProviderType } from '@/hooks/useStudioProviderType';
import { useTheme } from '@/hooks/useTheme';
import { DesktopShell } from '@/layouts/DesktopShell';
import { navMetaOf, type NavDestination } from '@/layouts/navDestinations';
import { TopBar } from '@/layouts/TopBar';
import { useSidecarStore } from '@/stores/sidecarStore';
import type { OverlayView } from '@/types/ui';

/**
 * 顶层两个位置：驾驶舱与工作区。
 *
 * 不引路由库：只有两个位置，且都不需要 URL 可分享（桌面应用没有地址栏）。
 * 加一个 react-router 会为两个分支引入一整套依赖与 history 抽象。
 */
export type Place = 'home' | 'workspace';

interface AppProps {
  /**
   * 落地位置。默认驾驶舱。
   *
   * 存在这个入参不是为了测试方便，是因为「上次停在哪」是真实需求：
   * 写到一半关掉软件，下次打开应该回到那一章，而不是每次都从首页
   * 重新点两下。持久化留待后续接上（与 usePersistentLayout 同一套 localStorage
   * 口径），这里先把位置做成可注入的，避免落地位置被写死在组件内部。
   */
  initialPlace?: Place;
}

export function App({ initialPlace = 'home' }: AppProps = {}) {
  const { status, health, errorMessage, checkHealth } = useSidecarStore();
  const [place, setPlace] = useState<Place>(initialPlace);
  const [projectId, setProjectId] = useState('');
  const [chapterId, setChapterId] = useState('');
  const [overlay, setOverlay] = useState<OverlayView | null>(null);
  const [createProjectRequested, setCreateProjectRequested] = useState(false);
  const layout = usePersistentLayout();
  const theme = useTheme();
  const operation = useOperation();
  const readiness = useReadiness();
  const cloudTransmission = useCloudTransmissionConsent();
  const studioProvider = useStudioProviderType();
  const activeModel = useActiveModel();

  // 选中值仍由本组件的 useState 持有；useNovelTree 只管数据，不存第二份选中态。
  // 否则会出现顶栏显示 A 项目、手稿读 B 项目章节这类不一致。
  const selectProject = useCallback((value: string) => setProjectId(value), []);
  const selectChapter = useCallback((value: string) => setChapterId(value), []);
  const novelTree = useNovelTree({
    projectId,
    onSelectProject: selectProject,
    onSelectChapter: selectChapter,
  });

  useEffect(() => { void checkHealth(); }, [checkHealth]);

  const enterWorkspace = useCallback((nextProject: string, nextChapter: string) => {
    // 项目为空串时不清掉已有选择：驾驶舱的任务行可能没带 project_id，
    // 清空会让用户落到一个空工作区，比保留上次的位置更差。
    if (nextProject) setProjectId(nextProject);
    if (nextChapter) setChapterId(nextChapter);
    setPlace('workspace');
  }, []);

  const openOverlayInWorkspace = useCallback((view: OverlayView) => {
    setPlace('workspace');
    setOverlay(view);
  }, []);

  /**
   * 采纳驾驶舱回传的主项目——只在还没选项目时。用户已经选了别的项目再回
   * 首页时，驾驶舱不该悄悄把选择改掉。
   */
  const adoptSuggestedProject = useCallback((pid: string) => {
    setProjectId(prev => (prev === '' ? pid : prev));
  }, []);

  /**
   * 首页顶栏的导航。与 DesktopShell.navigate 同一张 NAV_DESTINATIONS 表：
   * 「创作」回工作区（覆盖层收掉），其余带覆盖层的项进工作区并打开它。
   */
  const navigateFromHome = useCallback((id: NavDestination) => {
    if (id === 'home') return;
    const meta = navMetaOf(id);
    setPlace('workspace');
    setOverlay(meta.overlay ?? null);
  }, []);

  if (place === 'home') {
    /*
     * 顶栏在首页同样渲染（设计稿的顶栏是全局的，不是工作区的部件）。
     * 没有它，首页是一个既回不去工作区、也够不到导航与状态的孤岛。
     */
    return <div className="home-shell">
      {/*
        图标 sprite 两条 place 各挂一次。`<use>` 是同文档引用，sprite 不在
        DOM 里时浏览器静默画不出图标——不报错、不占位，所以必须两边都有。
        两条路径互斥（同一时刻只渲染一个 place），不会产生重复 id。
      */}
      <IconSprite />
      <TopBar
        projectId={projectId}
        chapterId={chapterId}
        onProjectIdChange={setProjectId}
        onChapterIdChange={setChapterId}
        novelTree={novelTree}
        sidecarStatus={status}
        sidecarVersion={health?.version ?? null}
        sidecarError={errorMessage}
        onRecheck={() => void checkHealth()}
        readiness={readiness.readiness}
        readinessLoading={readiness.loading}
        readinessError={readiness.error}
        onOpenSettings={() => openOverlayInWorkspace('settings')}
        operation={operation.operation}
        theme={theme.theme}
        onToggleTheme={theme.toggleTheme}
        activeModelName={activeModel.wireModelId}
        createProjectRequested={createProjectRequested}
        onCreateProjectHandled={() => setCreateProjectRequested(false)}
        onGoHome={() => setPlace('home')}
        navCurrent="home"
        onNavigate={navigateFromHome}
        /*
         * 首页没有命令面板（它挂在 DesktopShell 的快捷键上），所以这里
         * 点放大镜直接进工作区再开——比在首页复制一份面板实现简单，
         * 也符合「命令面板操作的是工作区里的东西」。
         */
        onOpenPalette={() => setPlace('workspace')}
        onOpenCanon={() => openOverlayInWorkspace('canon')}
      />
      <HomeDashboard
        onEnterWorkspace={enterWorkspace}
        onOpenSettings={() => openOverlayInWorkspace('settings')}
        onCreateProject={() => setCreateProjectRequested(true)}
        onOpenInProject={(nextProject, view) => {
          setProjectId(nextProject);
          setPlace('workspace');
          setOverlay(view);
        }}
        onOpenOverlay={openOverlayInWorkspace}
        sidecarStatus={status}
        sidecarError={errorMessage}
        onRecheck={() => void checkHealth()}
        readiness={readiness.readiness}
        onSuggestedProject={adoptSuggestedProject}
      />
    </div>;
  }

  return <>
    <IconSprite />
    <DesktopShell
      projectId={projectId}
      chapterId={chapterId}
      onProjectIdChange={setProjectId}
      onChapterIdChange={setChapterId}
      novelTree={novelTree}
      sidecarStatus={status}
      sidecarVersion={health?.version ?? null}
      sidecarError={errorMessage}
      onRecheck={() => void checkHealth()}
      layout={layout}
      theme={theme}
      operation={operation}
      readiness={readiness}
      overlay={overlay}
      onOverlayChange={setOverlay}
      cloudTransmission={cloudTransmission}
      studioProviderType={studioProvider.providerType}
      onRefreshStudioProvider={studioProvider.refresh}
      activeModelName={activeModel.wireModelId}
      onGoHome={() => setPlace('home')}
      createProjectRequested={createProjectRequested}
      onCreateProjectHandled={() => setCreateProjectRequested(false)}
      onRequestCreateProject={() => setCreateProjectRequested(true)}
    />
  </>;
}
