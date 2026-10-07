import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { AuthLostBanner } from '@/components/AuthLostBanner';
import { IconSprite } from '@/components/IconSprite';
import { HomeDashboard } from '@/features/home/HomeDashboard';
import { useActiveModel } from '@/hooks/useActiveModel';
import { useCloudTransmissionConsent } from '@/hooks/useCloudTransmissionConsent';
import { chapterStillThere, useLastPlace } from '@/hooks/useLastPlace';
import { useNovelTree } from '@/hooks/useNovelTree';
import { useOperation } from '@/hooks/useOperation';
import { usePersistentLayout } from '@/hooks/usePersistentLayout';
import { useReadiness } from '@/hooks/useReadiness';
import { useTheme } from '@/hooks/useTheme';
import { useTopBarStats } from '@/hooks/useTopBarStats';
import { DesktopShell } from '@/layouts/DesktopShell';
import { navMetaOf, type NavDestination } from '@/layouts/navDestinations';
import { TopBar } from '@/layouts/TopBar';
import { useSidecarStore } from '@/stores/sidecarStore';
import type { OverlayView, Place, SettingsFocus } from '@/types/ui';

/*
 * `Place` 搬到了 types/ui.ts：`useLastPlace` 要用它，而本文件又要用那个 hook，
 * 声明留在这里就成了循环引用。这里重新导出，因为已有几处从 `@/app/App`
 * 引它，而 `Place` 在概念上确实属于这一层。
 */
export type { Place };

interface AppProps {
  /**
   * 落地位置。给定时**覆盖**存储值。
   *
   * 「上次停在哪」已经由 `useLastPlace` 接上（见下面的 `restoredPlace`）。
   * 这个入参保留下来的作用变了：它现在是注入口，用于让测试拿到确定的落地
   * 位置。给了它就关掉恢复——否则任何一个写过存储的用例都会污染后面所有
   * 用例的落地位置，而那种失败看起来像是被测组件自己在乱跳。
   */
  initialPlace?: Place;
}

export function App(props: AppProps = {}) {
  /*
   * 不在形参上写默认值：默认值会把 `undefined` 变成 `'home'`，于是
   * 「调用方给没给这个入参」就分辨不出来了，而恢复开关正是靠这个分辨的。
   */
  const injectedPlace = props.initialPlace;
  const { status, health, errorMessage, checkHealth } = useSidecarStore();
  const [place, setPlace] = useState<Place>(injectedPlace ?? 'home');
  const [projectId, setProjectId] = useState('');
  const [chapterId, setChapterId] = useState('');
  const [overlay, setOverlay] = useState<OverlayView | null>(null);
  const [initialWorkflowTarget, setInitialWorkflowTarget] = useState<{
    projectId: string; chapterId: string; jobId: string;
  } | null>(null);
  const [initialSettingsFocus, setInitialSettingsFocus] = useState<SettingsFocus | null>(null);
  const [createProjectRequested, setCreateProjectRequested] = useState(false);
  // 首页点放大镜要「进工作区并开面板」，面板 state 在壳内，所以请求由这里持有。
  const [paletteRequested, setPaletteRequested] = useState(false);
  const layout = usePersistentLayout();
  const theme = useTheme();
  const operation = useOperation();
  const readiness = useReadiness();
  const cloudTransmission = useCloudTransmissionConsent();
  /*
   * 顶栏要 wire ID 显示，AI 坞要 provider 类型判断云端告知——同一个
   * `intent_dispatcher` 的两个字段，所以只读一次。原先是两个 hook 各读一次。
   */
  const activeModel = useActiveModel();
  /*
   * 顶栏统计由这里持有而不是 TopBar 自己调 hook：顶栏有两个渲染点（下面的首页
   * 分支、以及工作区分支里 DesktopShell 渲染的那个），树里位置不同，切换 place
   * 会让它卸载重挂。放在组件里的话每切一次就重拉一遍 dashboard 与 usage。
   */
  const topBarStats = useTopBarStats(projectId);

  // 选中值仍由本组件的 useState 持有；useNovelTree 只管数据，不存第二份选中态。
  // 否则会出现顶栏显示 A 项目、手稿读 B 项目章节这类不一致。
  const selectProject = useCallback((value: string) => setProjectId(value), []);
  const selectChapter = useCallback((value: string) => setChapterId(value), []);
  const novelTree = useNovelTree({
    projectId,
    onSelectProject: selectProject,
    onSelectChapter: selectChapter,
  });
  const currentHomeProjectId = novelTree.projects.some(item => item.project_id === projectId) ? projectId : '';
  const currentHomeChapter = currentHomeProjectId ? novelTree.tree
    .filter(group => group.volume.project_id === currentHomeProjectId)
    .flatMap(group => group.chapters)
    .find(item => item.chapter_id === chapterId) : undefined;

  /*
   * 「上次停在哪」。
   *
   * 恢复的前提是那个项目还在——项目被删过、归档还原过、或者换了数据目录，
   * 存下来的 id 就是悬空的。所以要等项目列表回来才判断，判断依据是列表本身
   * 而不是「存了就信」。校验不过就留在首页：用户看到首页会自己点进项目，
   * 看到空工作区会以为书稿没了。
   *
   * 章节 id 不在这里校验。它要等卷章树加载完，而树是选中项目之后才拉的——
   * 那一步在下面单独一个 effect 里做。
   */
  const projectIds = useMemo(
    () => novelTree.projects.map(item => item.project_id),
    [novelTree.projects],
  );
  const restoreLastPlace = useCallback((
    nextProject: string, nextChapter: string,
  ) => {
    setProjectId(nextProject);
    setChapterId(nextChapter);
    setPlace('workspace');
  }, []);
  useLastPlace({
    place,
    projectId,
    chapterId,
    knownProjectIds: projectIds,
    projectsLoading: novelTree.projectsLoading,
    projectsError: novelTree.projectsError,
    onRestore: restoreLastPlace,
    disabled: injectedPlace !== undefined,
  });

  /*
   * 恢复来的章节还在不在。
   *
   * 项目在但那一章被删了：清掉章节选择，留在这个项目里，不要整个回首页——
   * 项目还在的时候把人踢回首页，用户会以为项目也一起没了。
   *
   * 只做一次（`chapterCheckedRef`）：之后用户自己选章节时不该再被校验插手，
   * 而且切项目的瞬间树还是旧的，那一帧任何章节都会被判成「不存在」。
   */
  const chapterCheckedRef = useRef(false);
  useEffect(() => {
    if (chapterCheckedRef.current) return;
    if (chapterId === '' || novelTree.treeLoading) return;
    if (novelTree.tree.length === 0) return;
    chapterCheckedRef.current = true;
    const chapterIds = novelTree.tree.flatMap(
      group => group.chapters.map(chapter => chapter.chapter_id),
    );
    if (!chapterStillThere(chapterId, chapterIds)) setChapterId('');
  }, [chapterId, novelTree.tree, novelTree.treeLoading]);

  useEffect(() => { void checkHealth(); }, [checkHealth]);

  /**
   * 项目与章节当一件事切。
   *
   * 换项目时章节必须跟着换或清掉。留着上个项目的章节，手稿会读那一章的正文
   * 摆在新项目下——顶栏、卷章树、字数、AI 上下文全指着新项目，纸上是旧项目的
   * 字，而写入通路（保存、AI 命令）落回旧项目那一章。没有任何一处会报错。
   *
   * 项目为空串时不动已有选择：驾驶舱的任务行可能没带 project_id，
   * 清空会让用户落到一个空工作区，比保留上次的位置更差。
   */
  const selectPlace = useCallback((nextProject: string, nextChapter: string) => {
    if (nextProject && nextProject !== projectId) {
      setProjectId(nextProject);
      // 可能是空串：那正是「进这个项目但不指定章节」，此时旧章节必须走。
      setChapterId(nextChapter);
      return;
    }
    if (nextProject) setProjectId(nextProject);
    if (nextChapter) setChapterId(nextChapter);
  }, [projectId]);

  const enterWorkspace = useCallback((nextProject: string, nextChapter: string, jobId?: string) => {
    selectPlace(nextProject, nextChapter);
    const target = jobId && nextProject && nextChapter
      ? { projectId: nextProject, chapterId: nextChapter, jobId } : null;
    setInitialWorkflowTarget(target);
    setOverlay(target ? 'wizard' : null);
    setPlace('workspace');
  }, [selectPlace]);

  const goHome = useCallback(() => {
    setInitialWorkflowTarget(null);
    setPlace('home');
  }, []);

  const openOverlayInWorkspace = useCallback((view: OverlayView, focus: SettingsFocus | null = null) => {
    setInitialSettingsFocus(focus);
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
      {/* 令牌失效横幅两条 place 各挂一次，与 IconSprite 同理：树里位置互斥。 */}
      <AuthLostBanner />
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
        onOpenUsage={() => openOverlayInWorkspace('settings', 'usage')}
        onOpenPrefs={() => openOverlayInWorkspace('prefs')}
        onOpenProjectSettings={() => openOverlayInWorkspace('project-settings')}
        operation={operation.operation}
        theme={theme.theme}
        onToggleTheme={theme.toggleTheme}
        activeModelName={activeModel.wireModelId}
        stats={topBarStats}
        createProjectRequested={createProjectRequested}
        onCreateProjectHandled={() => setCreateProjectRequested(false)}
        onGoHome={() => setPlace('home')}
        navCurrent="home"
        onNavigate={navigateFromHome}
        /*
         * 首页没有命令面板（它挂在 DesktopShell 的快捷键上），所以这里
         * 点放大镜直接进工作区再开——比在首页复制一份面板实现简单，
         * 也符合「命令面板操作的是工作区里的东西」。
         *
         * 两件事都要做。只 setPlace 的话进了工作区而面板不开，而按钮的
         * tooltip 写着「命令面板 Ctrl+K」——用户按它是为了开面板，不是换页。
         */
        onOpenPalette={() => { setPlace('workspace'); setPaletteRequested(true); }}
        onOpenCanon={() => openOverlayInWorkspace('canon')}
      />
      <HomeDashboard
        onOrganizationChanged={hiddenProjectId => {
          if (hiddenProjectId && hiddenProjectId === projectId) {
            setProjectId('');
            setChapterId('');
          }
          void novelTree.reloadProjects();
          void novelTree.reloadTree();
        }}
        onEnterWorkspace={enterWorkspace}
        currentProjectId={currentHomeProjectId}
        currentChapter={currentHomeChapter ? {
          chapterId: currentHomeChapter.chapter_id,
          label: `第 ${currentHomeChapter.chapter_number} 章 ${currentHomeChapter.title}`,
        } : null}
        onOpenSettings={() => openOverlayInWorkspace('settings')}
        onCreateProject={() => setCreateProjectRequested(true)}
        onOpenInProject={(nextProject, view) => {
          // 同样经 selectPlace：这条路也会换项目，章节不能留在旧项目里。
          selectPlace(nextProject, '');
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
    <AuthLostBanner />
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
      initialSettingsFocus={initialSettingsFocus}
      initialWorkflowTarget={initialWorkflowTarget}
      onOverlayChange={setOverlay}
      cloudTransmission={cloudTransmission}
      studioProviderType={activeModel.providerType}
      onRefreshStudioProvider={activeModel.refresh}
      activeModelName={activeModel.wireModelId}
      topBarStats={topBarStats}
      onGoHome={goHome}
      createProjectRequested={createProjectRequested}
      onCreateProjectHandled={() => setCreateProjectRequested(false)}
      onRequestCreateProject={() => setCreateProjectRequested(true)}
      paletteRequested={paletteRequested}
      onPaletteHandled={() => setPaletteRequested(false)}
    />
  </>;
}
