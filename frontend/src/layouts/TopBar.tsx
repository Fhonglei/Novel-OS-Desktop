/**
 * 顶栏（规格 18.1）。
 *
 * ## 为什么四个状态灯压成一个点
 *
 * 改版前这里同时挂着：后端连接 chip、「重新检查」按钮、模型状态 chip、
 * 任务状态 chip、主题切换、设置，再加一个 `0.1.0-phase0` 版本号。
 * 七个东西争同一块地方，结果是没有一个被看见。
 *
 * 现在：左边是身份（项目 · 卷章），右边是一个状态点加一句话，
 * 加常驻的模型名。详情、「重新检查」、主题切换进浮层。
 * 内部版本号不上主界面——用户不需要它，它只是在占地方。
 *
 * ## 模型名必须常驻可见
 *
 * 改版前用户完全不知道在跟哪个模型说话。模型名是这一屏最该常驻的
 * 一条元信息：它决定输出质量与花费。
 */

import { useEffect, useMemo, useRef, useState } from 'react';

import { useOptionalChapterContext } from '@/features/chapter/ChapterContextProvider';
import { resolveReadiness } from '@/features/settings/readinessState';
import { formatCost, formatTokens, type TopBarStats } from '@/hooks/useTopBarStats';
import { NavRail } from '@/layouts/NavRail';
import type { NavDestination } from '@/layouts/navDestinations';
import type { NovelTreeController } from '@/hooks/useNovelTree';
import type { ReadinessReport } from '@/types/models';
import type { ProjectSummary, VolumeWithChapters } from '@/types/novel';
import type { OperationState, Theme } from '@/types/ui';
import type { SidecarStatus } from '@/stores/sidecarStore';

interface TopBarProps {
  projectId: string;
  chapterId: string;
  onProjectIdChange: (value: string) => void;
  onChapterIdChange: (value: string) => void;
  novelTree: NovelTreeController;
  sidecarStatus: SidecarStatus;
  sidecarVersion: string | null;
  sidecarError: string | null;
  onRecheck: () => void;
  readiness: ReadinessReport | null;
  readinessLoading: boolean;
  readinessError: string | null;
  /** 去「模型与设置」。给模型状态胶囊与「去绑定」这类提示用。 */
  onOpenSettings: () => void;
  onOpenUsage?: () => void;
  /** 去「设置」（主题、排版、默认行为）。只有那颗齿轮用它。 */
  onOpenPrefs: () => void;
  onOpenProjectSettings?: () => void;
  operation: OperationState;
  theme: Theme;
  onToggleTheme: () => void;
  /** 当前生效的模型 wire ID。取不到时为 null，不能编一个出来。 */
  activeModelName: string | null;
  /**
   * 右侧那几个状态胶囊的数据。
   *
   * 由调用方持有、往下传，不在本组件里调 `useTopBarStats`——顶栏有**两个**渲染点
   * （首页的 `App` 与工作区的 `DesktopShell`），树里位置不同，每次首页↔工作区
   * 切换都会让它卸载重挂。hook 在组件里的话，重挂就重拉一遍 dashboard 与 usage，
   * 而 dashboard 要扫全部项目。跟 `novelTree` 同一个理由、同一个形状。
   */
  stats: TopBarStats;
  /**
   * 外部要求新建项目（纸内空态的「新建项目」按钮）。
   *
   * 与 `VolumeTree` 的 `createVolumeRequested` 同一个套路：新建项目的输入框在
   * 这个浮层里，纸面按钮只能提一个请求，由这里把浮层展开并进入输入态。
   * 不这样接的话，纸上那个按钮点了没有任何反应——那是新用户看到的第一个按钮。
   */
  createProjectRequested?: boolean;
  onCreateProjectHandled?: () => void;
  /** 回驾驶舱。 */
  onGoHome: () => void;
  /**
   * 主导航当前落在哪一项，以及点了要去哪。
   *
   * 由外层决定而不是顶栏自己算：「当前在哪」取决于顶层位置与覆盖层两个状态，
   * 而它们都由 App 与 DesktopShell 持有。顶栏自己推一份会和真实状态分叉。
   */
  navCurrent: NavDestination;
  onNavigate: (id: NavDestination) => void;
  /** 打开命令面板（设计稿顶栏的放大镜）。 */
  onOpenPalette: () => void;
  /** 打开 Canon 变更确认（Canon 胶囊）。 */
  onOpenCanon: () => void;
}

/**
 * 后端状态的两套文案：胶囊上的短标签，浮层里的长说明。
 *
 * 分成两份是因为两处的读者处境不一样。胶囊常驻顶栏、旁边还有五六枚同宽的
 * 胶囊，设计稿在这里写的是「已连接 / 连接中」——两三个字，扫一眼就过；
 * 主语「后端」由那枚点和 title 承担。浮层是排障面，用户是**专门点开**来看
 * 到底哪一层坏了的，那里必须写全「后端连接失败」，否则「失败」两个字悬空。
 *
 * 之前两处共用一份长文案，胶囊上就成了「后端已连接」「正在连接后端服务…」，
 * 比设计稿宽出一截，把后面的用量胶囊挤掉。
 */
const PILL_TEXT: Record<SidecarStatus, string> = {
  idle: '未连接',
  connecting: '连接中',
  ready: '已连接',
  error: '后端未连接',
};

const STATUS_TEXT: Record<SidecarStatus, string> = {
  idle: '未连接',
  connecting: '正在连接后端服务…',
  ready: '后端已连接',
  error: '后端连接失败',
};

/**
 * 后端胶囊上那枚点：只反映后端连通性，不掺别的。
 *
 * 不能用 `summarizeStatus` 的点——那一份是把后端、模型就绪、正在跑的操作
 * 三件事压成一句话用的。拿它点这枚胶囊会出现「文字写着已连接、点是红的」：
 * 红是因为上一个生成任务失败了，跟后端连没连没关系。
 */
const PILL_DOT: Record<SidecarStatus, string> = {
  idle: 'dot-warn',
  connecting: 'dot-warn',
  ready: 'dot-ready',
  error: 'dot-error',
};

/**
 * 项目选择器文案。
 *
 * 必须区分「还没取到列表」与「取到了，确实一个项目都没有」。
 */
function projectPlaceholder(tree: NovelTreeController): string {
  if (tree.projectsLoading) return '正在读取项目…';
  if (tree.projectsError !== null) return '项目列表读取失败';
  if (tree.projects.length === 0) return '还没有项目，请新建';
  return '请选择项目';
}

/**
 * 下拉里每个项目显示成什么。
 *
 * ## 为什么不能只显示标题
 *
 * 实机上有四个项目都叫「选区分支真机验证」（同一批脚本造的），下拉里四行文本
 * 逐字相同、只有 value 不同——用户没有任何依据判断该选哪一个。原生 `<option>`
 * 不能排版，所以区分信息只能拼进这一行文本里。
 *
 * ## 只给撞名的加，不是所有行都加
 *
 * 标题唯一时补上「3 卷 · 12 万字」只是噪音，还会把长标题挤出可视宽度。
 * 逐级加料，每级都只在上一级还分不开时才出现：
 *
 *   标题 → + 卷章与字数 → + 更新时间 → + id 前缀
 *
 * 最后一级不是偷懒：卷数、章数、字数、更新时间全都一样的两个项目，在内容上就是
 * 不可区分的，此时唯一诚实的依据只剩身份本身。id 长度取「够用的最短」而不是写死
 * ——真实 id 是 32 位 hex，写死 6 位等于取一个数然后祈祷不撞，而一旦撞了这两行
 * 就退回到完全一样，恰好是这个函数要解决的问题。
 */
export function projectOptionLabels(
  projects: readonly ProjectSummary[],
): Map<string, string> {
  const labels = new Map<string, string>();

  const byTitle = new Map<string, ProjectSummary[]>();
  for (const project of projects) {
    const group = byTitle.get(project.title);
    if (group) group.push(project); else byTitle.set(project.title, [project]);
  }

  for (const [title, group] of byTitle) {
    if (group.length < 2) {
      labels.set(group[0]!.project_id, title);
      continue;
    }

    // 第一级：卷章与字数。多数「同名」其实内容差得很远，这一级就够分。
    const scale = (project: ProjectSummary): string => {
      const parts = [`${project.volume_count} 卷 ${project.chapter_count} 章`];
      if (project.committed_word_count !== undefined) {
        parts.push(`${formatWordCount(project.committed_word_count)}字`);
      }
      return parts.join(' · ');
    };
    const withScale = group.map(project => ({ project, extra: scale(project) }));
    const scaleCounts = countBy(withScale.map(one => one.extra));

    // 第二级：更新时间。同一批造出来的项目常落在同一分钟，所以带到分钟还可能撞。
    const withTime = withScale.map(one => ({
      ...one,
      extra: scaleCounts.get(one.extra) === 1
        ? one.extra
        : `${one.extra} · ${formatShortTime(one.project.updated_at)}`,
    }));
    const timeCounts = countBy(withTime.map(one => one.extra));

    // 第三级：id 前缀，只给到这里还撞的那些。
    const collided = withTime.filter(one => (timeCounts.get(one.extra) ?? 0) > 1);
    let idLen = 6;
    while (idLen < 32) {
      const cut = new Set(collided.map(one => one.project.project_id.slice(0, idLen)));
      if (cut.size === collided.length) break;
      idLen += 2;
    }

    for (const one of withTime) {
      const extra = timeCounts.get(one.extra) === 1
        ? one.extra
        : `${one.extra} · ${one.project.project_id.slice(0, idLen)}`;
      labels.set(one.project.project_id, `${title}（${extra}）`);
    }
  }

  return labels;
}

function countBy(values: readonly string[]): Map<string, number> {
  const counts = new Map<string, number>();
  for (const value of values) counts.set(value, (counts.get(value) ?? 0) + 1);
  return counts;
}

/** 「12.3 万」这种。下拉一行放不下完整数字，而这里只需要量级可比。 */
function formatWordCount(words: number): string {
  if (words >= 10_000) return `${(words / 10_000).toFixed(1)} 万`;
  return String(words);
}

/** 「08-22 11:57」。同名项目常在同一天造出来，所以要带到分钟。 */
function formatShortTime(iso: string | undefined): string {
  if (iso === undefined) return '时间未知';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '时间未知';
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} `
    + `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** 当前章节在树里的位置，用于顶栏显示「第 N 卷 · 第 M 章 标题」。 */
export function locateChapter(
  tree: VolumeWithChapters[],
  chapterId: string,
): { volumeNumber: number; chapterNumber: number; title: string } | null {
  if (!chapterId) return null;
  for (const entry of tree) {
    const chapter = entry.chapters.find(item => item.chapter_id === chapterId);
    if (chapter) {
      return {
        volumeNumber: entry.volume.volume_number,
        chapterNumber: chapter.chapter_number,
        title: chapter.title,
      };
    }
  }
  return null;
}

/*
 * 这里原来有个 `summarizeStatus`：把后端连通性、模型就绪、正在跑的操作三件事
 * 按严重度压成「一个点加一句话」。删掉了，因为设计稿的顶栏不是这个结构——
 * 它是一枚胶囊管一件事（后端 / 主创模型 / 未绑定槽位 / Canon / Token / 费用），
 * 谁出问题谁自己变色，不存在一个替所有人发言的摘要位。
 *
 * 而且那份摘要只有点的颜色真被用上，文字从来没渲染过。后果是文不对图：
 * 上一个生成任务失败时，后端胶囊写着「已连接」而点是红的——红的是任务，
 * 跟后端连没连无关。
 *
 * 它压的三件事各自都有常驻去处，没有信息丢失：
 *   · 后端连通性 → 后端胶囊本身（`PILL_TEXT` / `PILL_DOT`）
 *   · 未绑定必需槽位 → 琥珀色的「N 槽位未绑定」胶囊
 *   · 正在跑 / 跑失败的操作 → 底部状态线与运行日志覆盖层
 */

export function TopBar({
  projectId, chapterId, onProjectIdChange, onChapterIdChange, novelTree,
  sidecarStatus, sidecarVersion, sidecarError, onRecheck,
  readiness, readinessLoading, readinessError, onOpenSettings, onOpenUsage, onOpenPrefs, onOpenProjectSettings,
  operation, theme, onToggleTheme, activeModelName, stats,
  createProjectRequested = false, onCreateProjectHandled, onGoHome,
  navCurrent, onNavigate, onOpenPalette, onOpenCanon,
}: TopBarProps) {
  const unboundRequired = readiness?.unbound_required_slots.length ?? 0;
  /*
   * 切章要经手稿区的 flush，所以走 Provider 的 `open()` 而不是直接改
   * 选中态。首页那份顶栏在 Provider 之外（没有手稿区），拿到 null 就退回
   * 直接改——那里没有待保存内容可言。
   *
   * 曾经两个选择器都直接 `onChapterIdChange(...)`，于是「敲几个字、从顶栏
   * 换一章」会把那几个字丢掉：自动保存要空闲 1.2 秒才动，而换章会让手稿区
   * 的读章 effect 清掉缓冲与定时器。与单击预览那个缺陷是同一条缝，
   * 只是入口不同。保存失败时 `open()` 还会拦住切换并给出提示。
   */
  const chapter = useOptionalChapterContext();
  const [detailOpen, setDetailOpen] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [newProjectTitle, setNewProjectTitle] = useState('');
  const [composingProject, setComposingProject] = useState(false);
  const wrapRef = useRef<HTMLElement | null>(null);

  async function leaveWorkspace(action: () => void) {
    if (chapter !== null && !await chapter.prepareToLeave()) return;
    action();
  }

  const located = locateChapter(novelTree.tree, chapterId);
  // 五态判定与设置面板共用一份，避免两处各写一遍再次分叉。
  const readinessState = resolveReadiness(readiness, readinessLoading, readinessError);
  const currentProject = novelTree.projects.find(item => item.project_id === projectId);
  // 同名项目要能区分，理由见 projectOptionLabels。
  const projectLabels = useMemo(
    () => projectOptionLabels(novelTree.projects), [novelTree.projects],
  );

  /** 换一章。经 Provider 走 flush；拿不到 Provider（首页）就直接改。 */
  async function switchChapter(next: string) {
    if (chapter === null) {
      onChapterIdChange(next);
      return true;
    }
    return chapter.open(next);
  }

  /**
   * 换项目。项目与章节是一个整体：项目变了，上个项目的章节必须一起离开，
   * 否则手稿会拿别的项目的正文当这一章的正文（顺带把 AI 命令、在场探测、
   * 保存全指到那一章上）。
   *
   * 先离开章节再换项目，且离不开就整件事都不做：反了的话项目已经换过去，
   * 而章节还留在旧项目里——那正是要避免的状态，而且此时用户看到的是
   * 「保存失败，已停在这一章」，却已经站在另一个项目里了。
   */
  async function switchProject(next: string) {
    if (next === projectId) return;
    if (!await switchChapter('')) return;
    onProjectIdChange(next);
  }

  // 纸内空态点「新建项目」时，把浮层展开并直接进入输入态——
  // 让用户点一次就能开始打标题，而不是再自己找到浮层里的那个按钮。
  useEffect(() => {
    if (!createProjectRequested) return;
    setPickerOpen(true);
    setDetailOpen(false);
    setComposingProject(true);
    setNewProjectTitle('');
    onCreateProjectHandled?.();
  }, [createProjectRequested, onCreateProjectHandled]);

  // 点外面关浮层。两个浮层共用一个监听，避免两份互相不知道对方开着。
  useEffect(() => {
    if (!detailOpen && !pickerOpen) return;
    function handlePointerDown(event: PointerEvent) {
      if (wrapRef.current?.contains(event.target as Node)) return;
      setDetailOpen(false);
      setPickerOpen(false);
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') { setDetailOpen(false); setPickerOpen(false); }
    }
    window.addEventListener('pointerdown', handlePointerDown);
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('pointerdown', handlePointerDown);
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [detailOpen, pickerOpen]);

  function submitNewProject() {
    const title = newProjectTitle.trim();
    if (!title || novelTree.creating) return;
    void novelTree.addProject(title).then(created => {
      // 失败时保留输入框与标题，让用户直接重试，不必重打一遍。
      if (created) {
        setNewProjectTitle('');
        setComposingProject(false);
        setPickerOpen(false);
      }
    });
  }

  return <header className="top-bar" ref={wrapRef} style={{ position: 'relative' }}>
    {/*
      品牌标。设计稿 `.brand`：一个圆角紫块加产品名，常驻最左。
      它同时是「回驾驶舱」——与浏览器点 logo 回首页同一习惯，
      比一个孤立的 ⌂ 图标更好认。
    */}
    <button
      type="button"
      className="brand"
      aria-label="回首页"
      title="回首页"
      onClick={() => void leaveWorkspace(onGoHome)}
    >
      <span className="brand-mark" aria-hidden="true">N</span>
      <span className="brand-name">AI小说创作工作台</span>
    </button>

    <button
      type="button"
      className="proj-btn"
      aria-expanded={pickerOpen}
      aria-label="切换项目与章节"
      /*
        title 带上区分信息：钮面只放得下标题，而有四个项目都叫
        「选区分支真机验证」时，光看钮面无法确认当前在哪一个。
        悬停能读到卷章、字数与更新时间就够了，不必把它挤进钮面。
      */
      title={currentProject
        ? `当前项目：${projectLabels.get(currentProject.project_id) ?? currentProject.title}`
        : '切换项目与章节'}
      onClick={() => { setPickerOpen(!pickerOpen); setDetailOpen(false); }}
    >
      {currentProject ? `《${currentProject.title}》` : '未选择项目'}
      <span className="chev" aria-hidden="true">▾</span>
    </button>

    <NavRail current={navCurrent} onNavigate={id => {
      if (id === 'home') void leaveWorkspace(() => onNavigate(id));
      else onNavigate(id);
    }} />

    <div className="top-actions">
      {located !== null && <span className="top-bar-chapter">
        第 {located.volumeNumber} 卷 · 第 {located.chapterNumber} 章 {located.title}
      </span>}

      <button
        type="button"
        className="btn-icon"
        aria-label="命令面板 Ctrl+K"
        title="命令面板 Ctrl+K"
        onClick={onOpenPalette}
      >⌕</button>

      {/*
        后端连接。设计稿把它做成第一个胶囊——后端不通时下面几个数都没意义。

        title 兜住短标签省掉的信息：胶囊上只有「已连接」两三个字，鼠标停上去
        才是完整那句（出错时优先给后端自己报的原因，那比通用文案有用）。
      */}
      <button
        type="button"
        className={`status-pill ${sidecarStatus === 'error' ? 'is-down' : ''}`}
        aria-expanded={detailOpen}
        title={sidecarError ?? STATUS_TEXT[sidecarStatus]}
        onClick={() => { setDetailOpen(!detailOpen); setPickerOpen(false); }}
      >
        <span className={`dot ${PILL_DOT[sidecarStatus]}`} aria-hidden="true" />
        {PILL_TEXT[sidecarStatus]}
      </button>

      {/*
        模型胶囊。设计稿是「主创模型 / 已绑定」两行——上行是角色，下行是状态。
        刻意不把 wire model id 当主标题：它是一串给机器看的字符串，
        而用户想知道的是「主创这个位置有没有模型」。完整 id 挂在 title 上。
      */}
      <button
        type="button"
        className="status-pill"
        title={activeModelName ?? '尚未绑定模型，或模型状态未取到'}
        onClick={onOpenSettings}
      >
        <b>主创模型</b>
        <small>{activeModelName === null ? '未绑定' : '已绑定'}</small>
      </button>

      {/* 未绑定必需槽位：设计稿用琥珀色，且文案要说清「点它去哪」。 */}
      {unboundRequired > 0 && !readiness?.operations && <button
        type="button"
        className="status-pill is-warn"
        title={`${unboundRequired} 个高级默认槽位尚未绑定，实际操作还会检查角色独立绑定`}
        onClick={onOpenSettings}
      >
        <b>{unboundRequired} 槽位未绑定</b>
        <small>点击前往模型配置</small>
      </button>}

      {/* Canon 待确认。设计稿 `.status-pill.alert`——它是唯一需要用户拍板的一项。 */}
      {stats.pendingCanon !== null && stats.pendingCanon > 0 && <button
        type="button"
        className="status-pill is-alert"
        title={`${stats.pendingCanon} 条设定变更等你确认`}
        onClick={onOpenCanon}
      >
        待确认 <span className="pill-count">{stats.pendingCanon}</span>
      </button>}

      <button type="button" onClick={onOpenUsage ?? onOpenSettings}
        className="status-pill is-usage"
        title={stats.totalTokens === null ? '还没有模型调用记录' : '累计 token'}
      >
        Token<b>{stats.totalTokens === null ? '—' : formatTokens(stats.totalTokens)}</b>
      </button>
      <button type="button" onClick={onOpenUsage ?? onOpenSettings}
        className="status-pill is-usage"
        title={stats.cost === null ? '还没有模型调用记录'
          : stats.costIsPartial ? '有模型没填价格，实际花费高于这个数' : '累计费用'}
      >
        费用<b className={stats.costIsPartial ? 'pill-warn' : undefined}>{stats.costIsPartial ? '未完整计价' : stats.cost === null ? '—' : formatCost(stats.cost)}</b>
      </button>

      <button
        type="button"
        className="btn-icon"
        aria-label={`切换到${theme === 'dark' ? '浅色' : '深色'}主题`}
        title={`切换到${theme === 'dark' ? '浅色' : '深色'}主题`}
        onClick={onToggleTheme}
      >{theme === 'dark' ? '☀' : '☾'}</button>

      {/*
        齿轮进「设置」（主题、排版、默认行为），不是「模型与设置」。

        设计稿在 top-actions 那颗齿轮旁边写着：「设置是第七个平行屏。导航栏保持
        六项，设置从这里进。」而模型配置本来就是顶栏六项之一——齿轮再指过去就是
        一个重复入口，同时把真正的偏好设置挤成只有 Ctrl+K 能找到的东西。

        上面那两个 status-pill 仍然指向模型配置，那是对的：设计稿给它们的也是
        `data-ov="models"`，它们回答的是「模型绑好了没」。
      */}
      <button
        type="button"
        className="btn-icon"
        aria-label="设置"
        title="设置（主题、排版、默认行为）"
        onClick={onOpenPrefs}
      >⚙</button>
    </div>

    {pickerOpen && <div className="status-popover" style={{ right: 'auto', left: 'var(--s3)' }}>
      {projectId && onOpenProjectSettings && <button type="button" className="btn small"
        onClick={() => { setPickerOpen(false); onOpenProjectSettings(); }}>作品设置</button>}
      <label className="field">
        <span>项目</span>
        <select
          value={projectId}
          aria-label="选择项目"
          onChange={event => { void switchProject(event.target.value); }}
        >
          <option value="">{projectPlaceholder(novelTree)}</option>
          {novelTree.projects.map(project => (
            <option key={project.project_id} value={project.project_id}>
              {projectLabels.get(project.project_id) ?? project.title}
            </option>
          ))}
        </select>
      </label>

      {composingProject
        ? <span className="inline-field">
            <input
              value={newProjectTitle}
              aria-label="新项目标题"
              placeholder="项目标题"
              autoFocus
              onChange={event => setNewProjectTitle(event.target.value)}
              onKeyDown={event => { if (event.key === 'Enter') submitNewProject(); }}
            />
            <button
              type="button"
              disabled={novelTree.creating || newProjectTitle.trim() === ''}
              onClick={submitNewProject}
            >{novelTree.creating ? '创建中…' : '创建'}</button>
            <button
              type="button"
              onClick={() => { setComposingProject(false); setNewProjectTitle(''); }}
            >取消</button>
          </span>
        : <button type="button" onClick={() => setComposingProject(true)}>新建项目</button>}

      <label className="field">
        <span>卷 / 章</span>
        <select
          value={chapterId}
          aria-label="选择章节"
          disabled={!projectId || novelTree.tree.length === 0}
          onChange={event => { void switchChapter(event.target.value); }}
        >
          <option value="">
            {!projectId ? '请先选择项目'
              : novelTree.treeLoading ? '正在读取卷章…'
              : novelTree.treeError !== null ? '卷章读取失败'
              : novelTree.tree.length === 0 ? '本项目还没有卷'
              : '未选择章节'}
          </option>
          {novelTree.tree.map(entry => (
            <optgroup
              key={entry.volume.volume_id}
              label={`第 ${entry.volume.volume_number} 卷 ${entry.volume.title}`}
            >
              {entry.chapters.map(chapter => (
                <option key={chapter.chapter_id} value={chapter.chapter_id}>
                  第 {chapter.chapter_number} 章 {chapter.title}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
      </label>

      {/* 错误必须可见。放在浮层里而不是只挂 title：
          用户不会去 hover 一个他不知道有问题的控件（规格 23.1）。 */}
      {novelTree.projectsError !== null
        && <span className="op-error" role="alert">{novelTree.projectsError}</span>}
      {novelTree.createError !== null
        && <span className="op-error" role="alert">{novelTree.createError}</span>}
    </div>}

    {detailOpen && <div className="status-popover">
      <div className="status-popover-row">
        <span
          className={`status-chip status-${sidecarStatus}`}
          title={sidecarError ?? undefined}
        >{STATUS_TEXT[sidecarStatus]}</span>
        <button type="button" onClick={onRecheck}>重新检查</button>
      </div>

      <div className="status-popover-row">
        <span
          className={`status-chip ${readinessState.chipClass}`}
          title={readinessError ?? readiness?.blocked_features.join('；') ?? undefined}
        >{readinessState.label}</span>
        <button type="button" onClick={() => { setDetailOpen(false); onOpenSettings(); }}>
          去配置
        </button>
      </div>

      <div className="status-popover-row">
        <span
          className={`status-chip ${operation.status === 'error' ? 'status-error'
            : operation.status === 'idle' ? 'status-idle' : 'status-connecting'}`}
          aria-live="polite"
        >
          任务：{operation.status === 'idle' ? '空闲'
            : `${operation.label ?? '进行中'}（${operation.status === 'cancelling' ? '正在取消'
              : operation.status === 'error' ? '失败' : '进行中'}）`}
        </span>
      </div>

      {operation.error !== null && <span className="op-error" role="alert">{operation.error}</span>}

      <div className="status-popover-row">
        <span className="hint">主题</span>
        <button
          type="button"
          onClick={onToggleTheme}
          aria-label={`切换到${theme === 'dark' ? '浅色' : '深色'}主题`}
        >{theme === 'dark' ? '浅色主题' : '深色主题'}</button>
      </div>

      {/* 版本号留在浮层里：排障时要用，但不该占主界面。 */}
      {sidecarVersion !== null && <span className="hint">后端版本 {sidecarVersion}</span>}
    </div>}
  </header>;
}
