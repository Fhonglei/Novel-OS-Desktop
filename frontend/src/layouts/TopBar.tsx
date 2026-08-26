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

import { useEffect, useRef, useState } from 'react';

import { resolveReadiness } from '@/features/settings/readinessState';
import { formatCost, formatTokens, useTopBarStats } from '@/hooks/useTopBarStats';
import { NavRail } from '@/layouts/NavRail';
import type { NavDestination } from '@/layouts/navDestinations';
import type { NovelTreeController } from '@/hooks/useNovelTree';
import type { ReadinessReport } from '@/types/models';
import type { VolumeWithChapters } from '@/types/novel';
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
  onOpenSettings: () => void;
  operation: OperationState;
  theme: Theme;
  onToggleTheme: () => void;
  /** 当前生效的模型 wire ID。取不到时为 null，不能编一个出来。 */
  activeModelName: string | null;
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

const STATUS_TEXT: Record<SidecarStatus, string> = {
  idle: '未连接',
  connecting: '正在连接后端服务…',
  ready: '后端已连接',
  error: '后端连接失败',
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

/**
 * 状态摘要：一个点加一句话。
 *
 * 优先级即严重度顺序——同时有后端问题和模型问题时，先说后端：
 * 后端不通的话模型状态本身就取不到，先让用户去修那个。
 */
export function summarizeStatus(options: {
  sidecarStatus: SidecarStatus;
  readinessPhase: string;
  readinessLabel: string;
  operation: OperationState;
}): { dotClass: string; text: string } {
  const { sidecarStatus, readinessPhase, readinessLabel, operation } = options;
  if (sidecarStatus === 'error') {
    return { dotClass: 'dot-error', text: '后端连接失败' };
  }
  if (sidecarStatus === 'connecting' || sidecarStatus === 'idle') {
    return { dotClass: 'dot-warn', text: STATUS_TEXT[sidecarStatus] };
  }
  if (operation.status === 'error') {
    return { dotClass: 'dot-error', text: '上一个操作失败' };
  }
  if (operation.status === 'running' || operation.status === 'cancelling') {
    return {
      dotClass: 'dot-busy is-live',
      text: operation.status === 'cancelling' ? '正在取消' : operation.label ?? '正在运行',
    };
  }
  if (readinessPhase === 'failed' || readinessPhase === 'unknown') {
    return { dotClass: 'dot-error', text: readinessLabel };
  }
  if (readinessPhase === 'loading' || readinessPhase === 'unbound') {
    return { dotClass: 'dot-warn', text: readinessLabel };
  }
  return { dotClass: 'dot-ready', text: '就绪' };
}

export function TopBar({
  projectId, chapterId, onProjectIdChange, onChapterIdChange, novelTree,
  sidecarStatus, sidecarVersion, sidecarError, onRecheck,
  readiness, readinessLoading, readinessError, onOpenSettings,
  operation, theme, onToggleTheme, activeModelName,
  createProjectRequested = false, onCreateProjectHandled, onGoHome,
  navCurrent, onNavigate, onOpenPalette, onOpenCanon,
}: TopBarProps) {
  const stats = useTopBarStats(projectId);
  const unboundRequired = readiness?.unbound_required_slots.length ?? 0;
  const [detailOpen, setDetailOpen] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [newProjectTitle, setNewProjectTitle] = useState('');
  const [composingProject, setComposingProject] = useState(false);
  const wrapRef = useRef<HTMLElement | null>(null);

  const located = locateChapter(novelTree.tree, chapterId);
  // 五态判定与设置面板共用一份，避免两处各写一遍再次分叉。
  const readinessState = resolveReadiness(readiness, readinessLoading, readinessError);
  const summary = summarizeStatus({
    sidecarStatus,
    readinessPhase: readinessState.phase,
    readinessLabel: readinessState.label,
    operation,
  });

  const currentProject = novelTree.projects.find(item => item.project_id === projectId);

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
      onClick={onGoHome}
    >
      <span className="brand-mark" aria-hidden="true">N</span>
      <span className="brand-name">AI小说创作工作台</span>
    </button>

    <button
      type="button"
      className="proj-btn"
      aria-expanded={pickerOpen}
      aria-label="切换项目与章节"
      onClick={() => { setPickerOpen(!pickerOpen); setDetailOpen(false); }}
    >
      {currentProject ? `《${currentProject.title}》` : '未选择项目'}
      <span className="chev" aria-hidden="true">▾</span>
    </button>

    <NavRail current={navCurrent} onNavigate={onNavigate} />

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

      {/* 后端连接。设计稿把它做成第一个胶囊——后端不通时下面几个数都没意义。 */}
      <button
        type="button"
        className={`status-pill ${sidecarStatus === 'error' ? 'is-down' : ''}`}
        aria-expanded={detailOpen}
        title={sidecarError ?? STATUS_TEXT[sidecarStatus]}
        onClick={() => { setDetailOpen(!detailOpen); setPickerOpen(false); }}
      >
        <span className={`dot ${summary.dotClass}`} aria-hidden="true" />
        {STATUS_TEXT[sidecarStatus]}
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
      {unboundRequired > 0 && <button
        type="button"
        className="status-pill is-warn"
        title={`${unboundRequired} 个必需能力槽位还没绑定模型，相关功能会被阻断`}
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
        Canon <span className="pill-count">{stats.pendingCanon}</span>
      </button>}

      <span
        className="status-pill is-usage"
        title={stats.totalTokens === null ? '还没有模型调用记录' : '累计 token'}
      >
        Token<b>{stats.totalTokens === null ? '—' : formatTokens(stats.totalTokens)}</b>
      </span>
      <span
        className="status-pill is-usage"
        title={stats.cost === null ? '还没有模型调用记录'
          : stats.costIsPartial ? '有模型没填价格，实际花费高于这个数' : '累计费用'}
      >
        费用<b>{stats.cost === null ? '—' : formatCost(stats.cost)}</b>
        {stats.costIsPartial && <span className="pill-warn" aria-hidden="true">*</span>}
      </span>

      <button
        type="button"
        className="btn-icon"
        aria-label={`切换到${theme === 'dark' ? '浅色' : '深色'}主题`}
        title={`切换到${theme === 'dark' ? '浅色' : '深色'}主题`}
        onClick={onToggleTheme}
      >{theme === 'dark' ? '☀' : '☾'}</button>

      <button
        type="button"
        className="btn-icon"
        aria-label="设置"
        title="设置"
        onClick={onOpenSettings}
      >⚙</button>
    </div>

    {pickerOpen && <div className="status-popover" style={{ right: 'auto', left: 'var(--s3)' }}>
      <label className="field">
        <span>项目</span>
        <select
          value={projectId}
          aria-label="选择项目"
          onChange={event => {
            onProjectIdChange(event.target.value);
            // 切项目必须清空章节：上个项目的章节留着，手稿会继续显示
            // 别的项目的正文，比置灰更糟。
            onChapterIdChange('');
          }}
        >
          <option value="">{projectPlaceholder(novelTree)}</option>
          {novelTree.projects.map(project => (
            <option key={project.project_id} value={project.project_id}>{project.title}</option>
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
          onChange={event => onChapterIdChange(event.target.value)}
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
