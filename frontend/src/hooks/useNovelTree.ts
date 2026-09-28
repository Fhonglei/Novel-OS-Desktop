/**
 * 项目列表与卷章树的数据加载（规格 18.1 左栏小说浏览器、顶栏项目与卷/章切换）。
 *
 * ## 为什么选中状态不放在这里
 *
 * `projectId` / `chapterId` 已经由 `App.tsx` 的 `useState` 持有，并向下传给
 * 中栏编辑器、生成向导、Phase 8 面板等一大片组件。本 hook 只负责**数据**
 * （项目列表、卷章树、加载中、错误），选中值仍由 App 持有，通过参数传入。
 *
 * 这样做的原因：如果这里也存一份 selectedProjectId，就有了两个真相来源，
 * 迟早出现「顶栏显示 A 项目、编辑器却在读 B 项目的章节」这类不一致。
 *
 * ## 关键行为
 *
 * - 切换项目必须清空 chapterId：上一个项目的章节留在选中态会让中栏
 *   继续显示别的项目的正文，是比置灰更糟的错误；
 * - 加载失败不清空用户已有选择：网络抖一下不该让用户重新选一遍
 *   （规格 18.6 要求耗时操作有明确错误提示，而不是静默重置）。
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import {
  createChapter,
  createProject,
  createVolume,
  listProjects,
  loadVolumeTree,
} from '@/services/novelClient';
import type { ProjectSummary, VolumeWithChapters } from '@/types/novel';

export interface NovelTreeController {
  projects: ProjectSummary[];
  projectsLoading: boolean;
  projectsError: string | null;
  /** 卷章树。未选项目时为空数组。 */
  tree: VolumeWithChapters[];
  treeLoading: boolean;
  treeError: string | null;
  /** 正在创建项目 / 卷 / 章节，用于禁用按钮防重复提交。 */
  creating: boolean;
  createError: string | null;
  reloadProjects: () => Promise<void>;
  reloadTree: () => Promise<void>;
  /**
   * 新建项目并自动选中。
   *
   * 返回是否成功。调用方靠它决定要不要清空输入框——失败时必须**保留**
   * 用户刚输入的标题，否则用户得重新打一遍。
   */
  addProject: (title: string) => Promise<boolean>;
  /** 在当前项目下新建卷。 */
  addVolume: (title: string) => Promise<boolean>;
  /** 在指定卷下新建章节，并自动选中它——建完就能直接开始写。 */
  addChapter: (volumeId: string, title: string) => Promise<boolean>;
}

interface UseNovelTreeOptions {
  projectId: string;
  onSelectProject: (projectId: string) => void;
  onSelectChapter: (chapterId: string) => void;
}

function messageOf(caught: unknown, fallback: string): string {
  return caught instanceof Error ? caught.message : fallback;
}

export function useNovelTree({
  projectId,
  onSelectProject,
  onSelectChapter,
}: UseNovelTreeOptions): NovelTreeController {
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectsLoading, setProjectsLoading] = useState(true);
  const [projectsError, setProjectsError] = useState<string | null>(null);
  const [tree, setTree] = useState<VolumeWithChapters[]>([]);
  const [treeProjectId, setTreeProjectId] = useState('');
  const [treeLoading, setTreeLoading] = useState(false);
  const [treeError, setTreeError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  // 记录当前正在加载哪个项目的树。切项目切得快时，先发的请求可能后回来，
  // 用它把过期响应丢掉，避免把上一个项目的树画到新项目下。
  const treeRequestRef = useRef(0);

  const reloadProjects = useCallback(async () => {
    setProjectsLoading(true);
    try {
      setProjects(await listProjects());
      setProjectsError(null);
    } catch (caught) {
      // 不清 projects：上次成功取到的列表仍然比空列表有用，
      // 空列表会让界面显示「还没有项目」，那是错误的事实陈述。
      setProjectsError(messageOf(caught, '读取项目列表失败。'));
    } finally {
      setProjectsLoading(false);
    }
  }, []);

  const reloadTree = useCallback(async () => {
    // 清空项目也要使旧请求失效，否则迟到的响应会重新带回旧作品目录。
    const ticket = ++treeRequestRef.current;
    setTreeError(null);
    if (!projectId) {
      setTree([]);
      setTreeProjectId('');
      setTreeError(null);
      setTreeLoading(false);
      return;
    }
    setTreeLoading(true);
    try {
      const loaded = await loadVolumeTree(projectId);
      if (treeRequestRef.current !== ticket) return;
      setTree(loaded);
      setTreeProjectId(projectId);
      setTreeError(null);
    } catch (caught) {
      if (treeRequestRef.current !== ticket) return;
      setTreeError(messageOf(caught, '读取卷章结构失败。'));
    } finally {
      if (treeRequestRef.current === ticket) setTreeLoading(false);
    }
  }, [projectId]);

  useEffect(() => { void reloadProjects(); }, [reloadProjects]);
  useEffect(() => { void reloadTree(); }, [reloadTree]);

  const addProject = useCallback(async (title: string): Promise<boolean> => {
    setCreating(true);
    setCreateError(null);
    try {
      const created = await createProject(title);
      // 先选中再刷新列表：选中不依赖列表请求成功，
      // 万一刷新失败用户至少已经进到新项目里了。
      onSelectProject(created.project_id);
      onSelectChapter('');
      await reloadProjects();
      return true;
    } catch (caught) {
      setCreateError(messageOf(caught, '新建项目失败。'));
      return false;
    } finally {
      setCreating(false);
    }
  }, [onSelectProject, onSelectChapter, reloadProjects]);

  const addVolume = useCallback(async (title: string): Promise<boolean> => {
    if (!projectId) return false;
    setCreating(true);
    setCreateError(null);
    try {
      await createVolume(projectId, title);
      await reloadTree();
      return true;
    } catch (caught) {
      setCreateError(messageOf(caught, '新建卷失败。'));
      return false;
    } finally {
      setCreating(false);
    }
  }, [projectId, reloadTree]);

  const addChapter = useCallback(async (
    volumeId: string, title: string,
  ): Promise<boolean> => {
    setCreating(true);
    setCreateError(null);
    try {
      const created = await createChapter(volumeId, title);
      onSelectChapter(created.chapter_id);
      await reloadTree();
      return true;
    } catch (caught) {
      setCreateError(messageOf(caught, '新建章节失败。'));
      return false;
    } finally {
      setCreating(false);
    }
  }, [onSelectChapter, reloadTree]);

  return {
    projects, projectsLoading, projectsError,
    // 数据保留用于本作品刷新失败后的恢复，跨作品时绝不暴露旧树及其写入入口。
    tree: treeProjectId === projectId ? tree : [], treeLoading, treeError,
    creating, createError,
    reloadProjects, reloadTree,
    addProject, addVolume, addChapter,
  };
}
