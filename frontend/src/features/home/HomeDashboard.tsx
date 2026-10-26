/**
 * 首页驾驶舱（规格 18.1；设计稿 ui-mockup-redesign.html 的 #placeHome）。
 *
 * ## 四个状态，对应设计稿的四个 .home-in
 *
 * | 状态 | 判定 | 屏幕上是什么 |
 * |---|---|---|
 * | 连不上后端 | sidecarStatus === 'error' | state-box：说明数据没丢 + 重试/看日志 |
 * | 加载中 | 数据未返回 | 骨架屏 + 「正在读取项目与统计……」 |
 * | 首次启动 | 项目数为 0 | 两步引导：先配模型（九槽位表），再建项目 |
 * | 正常 / 空项目 | 有项目 | 指标四格 + 当前项目 + 待你处理 |
 *
 * 首次启动不是边缘情况：迁移 003 把九个槽位全建成 NULL，新装用户看到的
 * 就是这一屏。它必须回答「为什么什么都不能点」和「先做哪件事」。
 *
 * ## 三条呈现规则（沿自旧版，设计稿同样遵守）
 *
 * 1. **null 与 0 分开显示。** 今日产出 null 是「算不出来」（还没有正文版本
 *    记录），0 是「今天确实没写」。进度条同理：没填目标总字数就不画，
 *    画一个 0% 会被读成「一点都没写」。
 * 2. **进工作区不受模型门禁**（规格 18.5 的另一半：「编辑器本身可用，用户
 *    随时能手打正文」）。旧版把「继续写」按未就绪置灰，等于让人以为整个
 *    软件都不能动——AI 门禁在工作区内部的每个 AI 入口上，不在门口。
 *    未就绪在这一屏的表达是：指标警示注 + 「待你处理」里一条去配置。
 * 3. **「等你处理」用强调色，机器自己在跑的用灰调**（--needs / --auto 分工）。
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import { StateBlock } from '@/components/StateBlock';
import { OrganizationPanel } from './OrganizationPanel';
import { usePanelData } from '@/hooks/usePanelData';
import { fetchDashboard } from '@/services/dashboardClient';
import { getChapter } from '@/services/chapterClient';
import { countWords } from '@/features/manuscript/wordCount';
import { dismissJob } from '@/services/inspectorClient';
import { getJob } from '@/services/wizardClient';
import type { DashboardProjectCard, DashboardTask } from '@/types/dashboard';
import type { CapabilitySlot, ReadinessReport } from '@/types/models';
import type { SidecarStatus } from '@/stores/sidecarStore';
import type { OverlayView } from '@/types/ui';

interface HomeDashboardProps {
  /** 整理目录后刷新外层作品选择器与卷章树。 */
  onOrganizationChanged?: (hiddenProjectId?: string) => void;
  /** 进工作区。带上项目与章节，让用户落地即在正确的位置。 */
  onEnterWorkspace: (projectId: string, chapterId: string, jobId?: string) => void;
  /** App 已核对仍存在的作品与章节；章节仅属于 currentProjectId。 */
  currentProjectId?: string;
  currentChapter?: { chapterId: string; label: string } | null;
  /** 打开模型与设置覆盖层。未就绪时的出路。 */
  onOpenSettings: () => void;
  /** 新建项目：请求顶栏弹出新建浮层。 */
  onCreateProject: () => void;
  /** 带着项目上下文进工作区并打开某个覆盖层（新建章节→向导、查看设定→设定页）。 */
  onOpenInProject: (projectId: string, view: OverlayView) => void;
  /** 不挑项目的覆盖层（运行日志、归档恢复）。 */
  onOpenOverlay: (view: OverlayView) => void;
  /** 后端状态。error 时整页换成「连不上后端」，因为此时下面的数据全是取不到的。 */
  sidecarStatus: SidecarStatus;
  sidecarError: string | null;
  onRecheck: () => void;
  /** 首次启动那张九槽位表的数据源。null = 还没读到。 */
  readiness: ReadinessReport | null;
  /**
   * 数据到达后回传主项目 id。
   *
   * 顶栏的项目选择器在首页也渲染，而 App 启动时 projectId 是空串——不回传
   * 的话，驾驶舱正中写着《某某》，顶栏却写「未选择项目」，两处自相矛盾。
   */
  onSuggestedProject?: (projectId: string) => void;
}

function formatNumber(value: number): string {
  return value.toLocaleString('zh-CN');
}

function genreLabel(value: string): string {
  return !value.trim() || value === 'default' ? '题材未设置' : value;
}

/** 带符号的增量。0 也显示为 +0，与「暂不可用」区分开。 */
function formatDelta(value: number): string {
  return value >= 0 ? `+${formatNumber(value)}` : formatNumber(value);
}

function formatTime(iso: string | null): string {
  if (iso === null) return '未记录';
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return '未记录';
  return parsed.toLocaleString('zh-CN', {
    month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit',
  });
}

/**
 * 同名项目的区分标记。返回 project_id → 标记文本，不需要标记的不进表。
 *
 * 为什么需要：真实库里出现过 4 个项目标题完全一样（同一批测试造出来的），
 * 而行上显示的是「标题 + 类型 · 字数 · 章数」——这些也一样，于是 4 行像素级
 * 相同，点哪一行进哪个项目全凭猜。用户给两个项目起同一个名字是完全正常的，
 * 所以这不是脏数据的问题，是这一行给的信息不够。
 *
 * 判据是「整行可见文本」而不是「标题」：同名但字数不同的两行本来就分得开，
 * 给它们加标记只是白添噪声。所以先按可见文本分组，只有真撞了才加。
 */
function ambiguityMarks(items: DashboardProjectCard[]): Map<string, string> {
  const byText = new Map<string, DashboardProjectCard[]>();
  for (const item of items) {
    // JSON.stringify 而不是拼分隔符：标题里可以有任何字符，用 `|` 之类拼接会让
    // 「A|B + C」和「A + B|C」撞成同一个键，把本来能分辨的两行误判成同名。
    const key = JSON.stringify([
      item.title, item.genre, item.committed_words,
      item.committed_chapter_count, item.chapter_count,
      item.overdue_foreshadow_count,
    ]);
    const group = byText.get(key);
    if (group) group.push(item); else byText.set(key, [item]);
  }

  const marks = new Map<string, string>();
  for (const group of byText.values()) {
    if (group.length < 2) continue;
    // last_activity_at 可空，而最需要区分的恰恰是 0 字 0 章、大概率没有活动
    // 记录的那批；updated_at 类型上非空，兜得住。只用前者等于对它们没修。
    const stamped = group.map(item => ({
      item, text: formatTime(item.last_activity_at ?? item.updated_at),
    }));
    const times = new Map<string, number>();
    for (const one of stamped) times.set(one.text, (times.get(one.text) ?? 0) + 1);

    // 时间还撞就补 id。不是偷懒：字数、章数、更新时间全都一样的两个项目，在
    // 内容上就是不可区分的，此时唯一诚实的区分依据只剩身份本身。这一级也自限
    // ——只在前面全撞时才出现（同一批脚本造的项目常落在同一分钟）。
    //
    // id 取「够用的最短长度」而不是写死 6 位：这一级存在的意义就是保证同屏可
    // 区分，写死长度等于取一个数然后祈祷不撞。真实 id 是 32 位 hex，前 6 位撞
    // 的概率虽低但不为零，而一旦撞了，这一行就退回到「两行完全一样」——恰好
    // 是整个函数要解决的那个问题。
    const collided = stamped.filter(one => (times.get(one.text) ?? 0) > 1);
    let idLen = 6;
    while (idLen < 32) {
      const cut = new Set(collided.map(one => one.item.project_id.slice(0, idLen)));
      if (cut.size === collided.length) break;
      idLen += 2;
    }

    for (const one of stamped) {
      marks.set(one.item.project_id, times.get(one.text) === 1
        ? one.text
        : `${one.text} · ${one.item.project_id.slice(0, idLen)}`);
    }
  }
  return marks;
}

/** 眉题里的日期，设计稿格式 2026.08.23。 */
function todayLabel(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${now.getFullYear()}.${pad(now.getMonth() + 1)}.${pad(now.getDate())}`;
}

/**
 * 槽位的中文名与「不绑会失去什么」。
 *
 * 影响文案是这张表的价值所在：槽位英文名对用户是暗号，「正文生成不可用」
 * 才是他关心的事。九个槽位与 types/models.ts 的 CapabilitySlot 一一对应，
 * 新增槽位时 typecheck 会在这里红（Record 要求穷尽）。
 */
const SLOT_INFO: Record<CapabilitySlot, { label: string; impact: string }> = {
  conversation_reasoning: { label: '对话推理', impact: 'AI 对话与头脑风暴不可用' },
  setting_structuring: { label: '设定结构化', impact: '自然语言录入设定不可用' },
  creative_longform: { label: '创作长文', impact: '正文生成、续写、改写全部不可用' },
  planning_reasoning: { label: '规划推理', impact: '剧情规划、大纲、节奏不可用' },
  review_reasoning: { label: '审校推理', impact: '综合审稿默认槽位尚未配置' },
  extraction_structured: { label: '结构化抽取', impact: '记忆提取与结构化抽取不可用' },
  continuity_check: { label: '连续性检查', impact: '前后矛盾检查不可用' },
  ai_style_detection: { label: 'AI 味检测', impact: '降级运行，不产出整改项' },
  embedding: { label: '语义检索', impact: '知识库退回关键词检索' },
};

export function HomeDashboard(props: HomeDashboardProps) {
  const [projectSearch, setProjectSearch] = useState('');
  const [projectSort, setProjectSort] = useState('recent');
  const { data, loading, error, reload } = usePanelData(
    () => fetchDashboard(), [], '读取首页数据失败。',
  );

  /** 正在划掉的 job_id。用来把那个按钮置为进行中，避免连点发两次请求。 */
  const [dismissingJobId, setDismissingJobId] = useState<string | null>(null);
  const [dismissError, setDismissError] = useState<string | null>(null);
  const [openingJobId, setOpeningJobId] = useState<string | null>(null);
  const [openTaskError, setOpenTaskError] = useState<string | null>(null);
  const taskNavigation = useRef(0);
  const previousLocation = useRef({ projectId: props.currentProjectId, chapterId: props.currentChapter?.chapterId });

  // 首页首次读到推荐作品时会补齐空位置，不能把刚点击的任务误当成过期请求。
  // 只有已有位置发生切换才取消导航；卸载时仍拒绝所有迟到响应。
  useEffect(() => {
    const previous = previousLocation.current;
    if ((previous.projectId && previous.projectId !== props.currentProjectId)
      || (previous.chapterId && previous.chapterId !== props.currentChapter?.chapterId)) {
      taskNavigation.current += 1;
      setOpeningJobId(null);
    }
    previousLocation.current = { projectId: props.currentProjectId, chapterId: props.currentChapter?.chapterId };
  }, [props.currentProjectId, props.currentChapter?.chapterId]);
  useEffect(() => () => { taskNavigation.current += 1; }, []);

  const openTask = async (task: DashboardTask) => {
    const intent = ++taskNavigation.current;
    setOpenTaskError(null);
    setOpeningJobId(null);
    if (task.kind === 'chapter') {
      if (!task.project_id || !task.chapter_id) {
        setOpenTaskError('这条待办缺少章节位置，请刷新首页后重试。');
        return;
      }
      props.onEnterWorkspace(task.project_id, task.chapter_id);
      return;
    }

    setOpeningJobId(task.ref_id);
    try {
      // 待办不含任务类型，须读真实任务再决定入口，不能把导入或选区任务当整章流程。
      const job = await getJob(task.ref_id);
      if (intent !== taskNavigation.current) return;
      if (job.job_id !== task.ref_id
        || (task.project_id && job.project_id !== task.project_id)
        || (task.chapter_id && job.chapter_id !== task.chapter_id)) {
        throw new Error('任务位置已变化，请刷新首页后重试。');
      }
      if (!job.project_id) throw new Error('该任务缺少作品位置，请在后台任务中核对。');
      if (job.chapter_id && ['chapter_generate', 'chapter_review', 'chapter_revise'].includes(job.job_type ?? '')) {
        props.onEnterWorkspace(job.project_id, job.chapter_id, job.job_id);
      } else {
        props.onOpenInProject(job.project_id, 'console');
      }
    } catch (caught) {
      if (intent === taskNavigation.current) {
        setOpenTaskError(caught instanceof Error ? caught.message : '打开任务失败，请重试。');
      }
    } finally {
      if (intent === taskNavigation.current) setOpeningJobId(null);
    }
  };

  /**
   * 划掉一条已结束的任务，然后重新拉一次驾驶舱数据。
   *
   * 为什么成功后要 reload 而不是本地把那一行删掉：待办是**取前 8 条**的结果，
   * 划掉一条会让第 9 条浮上来。本地删只会留下一个空格子，用户以为待办变少了，
   * 其实还有没显示的。
   */
  const dismissTask = useCallback(async (jobId: string) => {
    setDismissingJobId(jobId);
    setDismissError(null);
    try {
      await dismissJob(jobId);
      await reload();
    } catch (caught) {
      // 常见的一种是 409：前端以为它已结束，实际它又跑起来了（另一个标签页
      // 重跑过）。此时不该静默——用户点了没反应会一直点。
      setDismissError(caught instanceof Error ? caught.message : '划掉失败，请重试。');
    } finally {
      setDismissingJobId(null);
    }
  }, [reload]);

  // 主项目回传必须在任何 early return 之前（hooks 规则），所以从 data 推导。
  const { onSuggestedProject } = props;
  useEffect(() => {
    if (data === null || onSuggestedProject === undefined) return;
    const primary = data.projects.find(
      item => item.project_id === data.suggested_project_id,
    ) ?? data.projects[0];
    if (primary !== undefined) onSuggestedProject(primary.project_id);
  }, [data, onSuggestedProject]);

  // 后端不通时下面的一切都取不到，先说清这件事，别让四个指标各自报错。
  if (props.sidecarStatus === 'error') {
    return <div className="home-page"><div className="home-in">
      <StateBlock
        type="error"
        title="连不上后端服务"
        description={<>桌面端的数据与 AI 调用都走本地 sidecar 进程。它现在没有响应，
          所以项目、章节、设定都读不出来——<b>数据没有丢</b>，只是这个进程没起来。</>}
        nextStep="通常重试一次就好。反复失败就看日志；端口被占用也会导致连不上。"
        // 这一对照稿 1197 原样：主动作 `.btn primary small` + 次动作 `.btn small`，
        // 稿那处的两个钮就是「重试连接」和「查看日志」。
        action={<>
          <button type="button" className="btn primary small" onClick={props.onRecheck}>重试连接</button>
          <button type="button" className="btn small" onClick={() => props.onOpenOverlay('console')}>
            查看日志
          </button>
        </>}
        {...(props.sidecarError === null ? {} : { detail: props.sidecarError })}
      />
    </div></div>;
  }

  if (loading && data === null) {
    return <div className="home-page" aria-busy="true"><div className="home-in">
      <p className="home-eyebrow">项目驾驶舱</p>
      <div className="skeleton skeleton-line" style={{ width: 220, height: 26 }} />
      <div className="load-hint"><i className="spin" aria-hidden="true" />正在读取项目与统计……</div>
      <div className="metric-grid" aria-hidden="true">
        {[52, 44, 48, 56].map(width => <div className="metric" key={width}>
          <div className="skeleton skeleton-line" style={{ width: `${width}%`, height: 10 }} />
          <div className="skeleton skeleton-line" style={{ width: '70%', height: 22, marginTop: 10 }} />
        </div>)}
      </div>
    </div></div>;
  }

  if (error !== null && data === null) {
    return <div className="home-page"><div className="home-in">
      <StateBlock
        type="error"
        title="读取首页数据失败"
        description={error}
        action={<button type="button" className="btn primary small" onClick={() => void reload()}>
          重试
        </button>}
      />
    </div></div>;
  }

  if (data === null) return null;

  if (data.projects.length === 0) {
    return <><FirstLaunch
      readiness={props.readiness}
      onOpenSettings={props.onOpenSettings}
      onCreateProject={props.onCreateProject}
      onOpenOverlay={props.onOpenOverlay}
    /><div className="home-page"><div className="home-in"><OrganizationPanel onChanged={hiddenId => { void reload(); props.onOrganizationChanged?.(hiddenId); }} /></div></div></>;
  }

  const card = data.projects.find(item => item.project_id === props.currentProjectId)
    ?? data.projects.find(
    item => item.project_id === data.suggested_project_id,
  ) ?? data.projects[0] as DashboardProjectCard;
  const currentChapter = card.project_id === props.currentProjectId ? props.currentChapter : null;
  const nextChapterId = currentChapter?.chapterId
    ?? (card.project_id === data.suggested_project_id ? data.suggested_chapter_id : null);
  const nextChapterLabel = currentChapter?.label
    ?? (card.project_id === data.suggested_project_id ? data.suggested_chapter_label : null);
  const others = data.projects.filter(item => item.project_id !== card.project_id);
  const visibleProjects = others.filter(item => item.title.toLocaleLowerCase().includes(projectSearch.trim().toLocaleLowerCase()))
    .sort((a, b) => projectSort === 'title' ? a.title.localeCompare(b.title, 'zh-CN')
      : projectSort === 'words' ? b.committed_words - a.committed_words
        : (b.last_activity_at ?? b.updated_at ?? '').localeCompare(a.last_activity_at ?? a.updated_at ?? ''));
  // 只在 others 范围内判重：当前项目不在这个列表里，把它算进去会让「只跟当前
  // 项目同名」的那一行凭空多出标记，而它在列表里本来就是独一份。
  //
  // 刻意不用 useMemo：这一行在若干早退分支之后（sidecar error / loading /
  // 空项目等），在这里调 Hook 会让两次渲染的 hook 数量不一致，React 直接渲染
  // 失败。而且 others 是 filter 的新数组，[others] 作依赖每次都变，memo 根本
  // 不生效。others 通常个位数，一次线性分组的成本远低于这些风险。
  const marks = ambiguityMarks(others);
  const isEmptyProject = card.chapter_count === 0;
  const needsCount = data.tasks.filter(task => task.needs_user).length;
  const runningCount = data.tasks.length - needsCount;

  return <div className="home-page"><div className="home-in">
    <header className="home-head">
      <div>
        <p className="home-eyebrow">项目驾驶舱 / {todayLabel()}</p>
        <h1 className="home-title">《{card.title}》</h1>
        <p className="home-sub">
          {genreLabel(card.genre)} · {card.volume_count} 卷 · {isEmptyProject
            ? '项目刚建好，还没有章节'
            : `最近活动 ${formatTime(card.last_activity_at)}`}
        </p>
      </div>
      <div className="home-head-actions">
        {/* 卡片头这一行原先 `.btn-sm`(22px) 配 `.btn-primary`(26px)，两个钮本身
            就差 4px。统一到稿的 29px 档：次动作 `.btn small`、主动作 `.btn primary small`
            （稿 2878 / 4280 的「写第一章」就是后者）。 */}
        <button
          type="button"
          className="btn small"
          onClick={() => props.onOpenInProject(card.project_id, 'wizard')}
        >新建章节</button>
        <button type="button" className="btn small" onClick={() => props.onOpenInProject(card.project_id, 'bible')}>设定库</button>
        <button type="button" className="btn small" onClick={() => props.onOpenInProject(card.project_id, 'knowledge')}>导入资料</button>
        {/*
          进工作区不设模型门禁：手打正文不依赖任何模型（规格 18.5 的
          「编辑器本身可用」）。AI 门禁在工作区内部的每个 AI 入口上。
        */}
        {nextChapterId === null && isEmptyProject
          ? <button
              type="button"
              className="btn primary small"
              onClick={() => props.onOpenInProject(card.project_id, 'wizard')}
            >写第一章</button>
          : <button
              type="button"
              className="btn primary small"
              onClick={() => props.onEnterWorkspace(card.project_id, nextChapterId ?? '')}
            >{nextChapterId ? '继续创作' : '打开工作区'}</button>}
      </div>
    </header>

    {nextChapterLabel !== null && <p className="home-next">
      {currentChapter ? '继续编辑:' : '下一步:'}{' '}{nextChapterLabel}
    </p>}
    {nextChapterId && <ResumeInfo key={nextChapterId} projectId={card.project_id} chapterId={nextChapterId} />}
    {card.progress_ratio === null
      ? <p className="hint">没设目标总字数，可在作品设置中补充。</p>
      : <div className="home-progress">
        <div className="home-progress-track"><div className="home-progress-fill" style={{ width: `${Math.round(card.progress_ratio * 100)}%` }} /></div>
        <span className="home-progress-label">{Math.round(card.progress_ratio * 100)}% · 目标 {formatNumber(card.target_total_words ?? 0)} 字正式正文</span>
      </div>}

    <section className="metric-grid">
      <div className="metric">
        <p className="metric-label">正式正文</p>
        <p className="metric-value">{formatNumber(card.committed_words)}</p>
        <p className="metric-note">已提交入库的正文，草稿不计</p>
      </div>
      <div className="metric">
        <p className="metric-label">草稿字数</p>
        <p className="metric-value">{card.draft_words === undefined ? '待读取' : formatNumber(card.draft_words)}</p>
        <p className="metric-note">当前已保存草稿，独立于正式正文</p>
      </div>
      <div className="metric">
        <p className="metric-label">章节</p>
        <p className="metric-value">{card.committed_chapter_count}/{card.chapter_count}</p>
        <p className="metric-note">已提交 / 已建章节</p>
      </div>
      <div className="metric">
        <p className="metric-label">今日正文净增 · 当前作品</p>
        {card.today_words === null
          ? <p className="metric-value is-empty">暂不可用</p>
          : <p className="metric-value">{formatDelta(card.today_words)}</p>}
        <p className="metric-note">
          全部作品：{formatNumber(data.today_run_count)} 次模型调用 · {data.today_cost_is_partial ? '费用未完整计价' : data.today_cost >= 1
            ? `$${data.today_cost.toFixed(2)}`
            : `$${data.today_cost.toFixed(4)}`}
        </p>
      </div>
      <div className="metric">
        <p className="metric-label">任务状态 · 全部作品</p>
        <p className="metric-value is-text">
          {data.tasks.length === 0 ? '空闲'
            : needsCount > 0 ? `${needsCount} 项等你`
            : `${runningCount} 在跑`}
        </p>
        {data.readiness.ready
          ? <p className="metric-note">常用模型配置已检查，具体功能按实际用途确认</p>
          : <p className="metric-note is-warn">
              {data.readiness.unbound_required_count} 个高级默认槽位尚未绑定
            </p>}
      </div>
    </section>

    {data.today_cost_is_partial && <p className="hint">
      有模型没填价格，上面的金额低于实际花费。
    </p>}
    {card.today_words === null && <p className="hint">
      还没有正文版本记录，算不出今日产出。只统计落到正文的字数，草稿不计。
    </p>}

    <div className="home-main home-main-focused">
      <section className="home-panel">
        <header className="home-panel-head"><h2>待你处理</h2><span className="hint">当前作品事项 · 全部作品的最近任务</span></header>
        <div className="home-panel-body">
          {/* 划掉失败了必须说出来：点了没反应用户只会一直点。
              放在列表上方而不是那一行里——重新拉数据后行的身份可能已经变了。 */}
          {dismissError !== null && <p className="helper is-error" role="alert">{dismissError}</p>}
          {openTaskError !== null && <p className="helper is-error" role="alert">{openTaskError}</p>}
          {openingJobId !== null && <p className="hint" role="status">正在打开任务…</p>}
          <PendingList
            card={card}
            tasks={data.tasks}
            readinessReady={data.readiness.ready}
            readinessMessage={data.readiness.message}
            unboundRequiredCount={data.readiness.unbound_required_count}
            onOpenSettings={props.onOpenSettings}
            onOpenInProject={props.onOpenInProject}
            onOpenTask={task => { void openTask(task); }}
            openingJobId={openingJobId}
            onDismissTask={dismissTask}
            dismissingJobId={dismissingJobId}
          />
        </div>
      </section>
    </div>

    {/*
      其它项目保留直接入口。设计稿把切换收进顶栏项目选择器，但那是「换当前
      项目」的语义；从首页一步进到另一个项目，少一次弹层。只有一个项目时
      不渲染——一张卡重复两遍没有信息量。
    */}
    <section className="home-panel">
      <header className="home-panel-head"><h2>作品切换与整理</h2>
        <button type="button" className="btn small" onClick={props.onCreateProject}>新建作品</button>
      </header>
      <div className="home-project-tools">
        <input type="search" aria-label="搜索作品" placeholder="搜索作品名称" value={projectSearch} onChange={event => setProjectSearch(event.target.value)} />
        <select aria-label="作品排序" value={projectSort} onChange={event => setProjectSort(event.target.value)}>
          <option value="recent">最近活动</option><option value="title">名称排序</option><option value="words">正式正文字数</option>
        </select>
      </div>
      <div className="home-panel-body">
        <ul className="home-project-list">
          {visibleProjects.map(item => <li key={item.project_id}>
            <button
              type="button"
              className="home-project-row"
              /*
               * 悬停能看到完整身份。标记那一段做过截断与取前 6 位的压缩，
               * 真要核对「到底是哪个项目」时得有个地方看全量。
               *
               * 时间必须标明取的是哪个字段。真机上照出过自相矛盾：标记按
               * `last_activity_at ?? updated_at` 兜底显示了「8/19 23:21」，
               * 这里却只读 last_activity_at 写着「最近活动 未记录」——同一行
               * 给了两个互相打脸的说法，用户悬停本来就是为了核对。
               */
              title={item.last_activity_at === null
                ? `${item.title}\n最近活动 未记录 · 更新于 ${formatTime(item.updated_at)}\nID ${item.project_id}`
                : `${item.title}\n最近活动 ${formatTime(item.last_activity_at)}\nID ${item.project_id}`}
              onClick={() => props.onEnterWorkspace(item.project_id, '')}
            >
              <span className="home-project-title">{item.title}</span>
              <span className="home-project-meta">
                {genreLabel(item.genre)} · 正式正文 {formatNumber(item.committed_words)} 字
                · {item.committed_chapter_count}/{item.chapter_count} 章
              </span>
              {/*
                放在 meta 之后、且不参与收缩：meta 是 flex: 1 + 省略号截断，
                标记拼进它末尾的话，空间一紧就是第一个被省略号吃掉的部分——
                而它恰恰是这一行唯一不能丢的信息。宁可让类型与字数先被截断。
              */}
              {marks.has(item.project_id) && <span className="home-project-mark">
                {marks.get(item.project_id)}
              </span>}
              {item.overdue_foreshadow_count > 0 && <span className="tag tag-warn">
                ⚠ {item.overdue_foreshadow_count} 伏笔过期
              </span>}
            </button>
          </li>)}
        </ul>
      </div>
        {visibleProjects.length === 0 && <p className="hint">{projectSearch ? '没有匹配的作品' : '暂无其他作品'}</p>}
      <OrganizationPanel compact onChanged={hiddenId => { void reload(); props.onOrganizationChanged?.(hiddenId); }} />
    </section>
  </div></div>;
}

/**
 * 待你处理列表。来源有四类，按「需要人」优先排序：
 * 等用户的任务 → 未绑定槽位 → Canon 待确认 → 过期伏笔 → 在跑的任务（灰调）。
 */
/**
 * 任务是否已经结束。
 *
 * 与后端 `JobStatus.terminal` 同口径（`schemas/jobs.py`）。这里写成前端自己的
 * 常量而不是从接口读：判断「这一行能不能划掉」只是决定要不要渲染一个按钮，
 * 为它多发一次请求不值得；而真正的权限判断在后端——前端漏判会拿到 409，
 * 那条路径也有处理（见 `dismissTask` 的 catch）。
 */
const TERMINAL_JOB_STATUSES = new Set(['completed', 'failed', 'cancelled']);

function ResumeInfo({ projectId, chapterId }: { projectId: string; chapterId: string }) {
  const { data, error, loading, reload } = usePanelData(() => getChapter(chapterId), [chapterId], '读取最近章节失败。');
  if (error) return <p className="home-resume-info">章节字数暂未读到 <button type="button" className="btn small" onClick={reload}>重试读取</button></p>;
  if (loading || !data || data.project_id !== projectId) return <p className="home-resume-info">正在读取章节字数…</p>;
  return <p className="home-resume-info">
    {data.draft_content === null ? '正文' : '草稿'} {formatNumber(countWords(data.draft_content ?? data.content))} 字
    <span>· 章节更新于 {formatTime(data.updated_at)}</span>
  </p>;
}

function isTerminalJobStatus(status: string): boolean {
  return TERMINAL_JOB_STATUSES.has(status);
}

function PendingList(props: {
  card: DashboardProjectCard;
  tasks: DashboardTask[];
  readinessReady: boolean;
  readinessMessage: string;
  unboundRequiredCount: number;
  onOpenSettings: () => void;
  onOpenInProject: (projectId: string, view: OverlayView) => void;
  onOpenTask: (task: DashboardTask) => void;
  openingJobId: string | null;
  /** 划掉一条任务。完成后由上层重新拉一次驾驶舱数据。 */
  onDismissTask: (jobId: string) => Promise<void>;
  /** 正在划掉的那条 job_id，用来把按钮置为进行中。 */
  dismissingJobId: string | null;
}) {
  const needs = props.tasks.filter(task => task.needs_user);
  const running = props.tasks.filter(task => !task.needs_user);
  const { card } = props;

  const hasAny = needs.length > 0 || running.length > 0 || !props.readinessReady
    || card.pending_proposal_count > 0 || card.overdue_foreshadow_count > 0
    || card.unapplied_memory_patch_count > 0 || (card.unresolved_findings.blocker ?? 0) > 0;

  if (!hasAny) {
    return <StateBlock
      size="mini"
      type="empty"
      icon="✓"
      title="没有待处理项"
      description="当前作品没有待确认设定、过期伏笔或待应用记忆更新；最近任务列表暂无待办。会话内的工具确认请在对应对话中处理。"
    />;
  }

  return <ul className="home-task-list">
    {(card.unresolved_findings.blocker ?? 0) > 0 && <li>
      <button type="button" className="home-task-row is-needs" onClick={() => props.onOpenInProject(card.project_id, 'stats')}>
        <span className="home-task-main"><b>{card.unresolved_findings.blocker} 条历史阻断意见待核对</b><span>当前作品 · 先查看审校统计，再核对对应章节的当前稿</span></span>
        <span className="home-task-act">查看</span>
      </button>
    </li>}
    {needs.map(task => {
      /*
        终态任务多给一个「不用管了」。

        为什么必须有这个出口：failed 是终态，不会自己走掉，而待办只有
        MAX_TASKS = 8 个格子。实机上出现过 7 条同一天调试留下的失败常驻首页，
        新来的待办被挤出上限看不见——待办区的价值全在「这里列的都是还要我做的
        事」，掺进不会消失的历史噪音之后用户就不再读它了。

        只对终态给：pending/running/awaiting_user 那些**真的**还没完，
        划掉只会让人以为它停了而它还在花钱。那几种要的是暂停或取消。
      */
      const dismissible = task.kind === 'job' && isTerminalJobStatus(task.status);
      const row = <>
        <span className="home-task-ico" aria-hidden="true">!</span>
        <span className="home-task-main">
          <b>{task.label}</b>
          <span>{formatTime(task.updated_at)}</span>
        </span>
        <span className="home-task-act">处理</span>
      </>;

      if (!dismissible) {
        return <li key={`${task.kind}-${task.ref_id}`}>
          <button
            type="button"
            className="home-task-row is-needs"
            disabled={props.openingJobId === task.ref_id}
            onClick={() => props.onOpenTask(task)}
          >{row}</button>
        </li>;
      }

      // 按钮不能嵌套按钮，所以这一行退化成 div 承载视觉，里面放两个真按钮。
      return <li key={`${task.kind}-${task.ref_id}`}>
        <div className="home-task-line">
          <button
            type="button"
            className="home-task-row is-needs"
            disabled={props.openingJobId === task.ref_id}
            onClick={() => props.onOpenTask(task)}
          >{row}</button>
          <button
            type="button"
            className="home-task-dismiss"
            disabled={props.dismissingJobId === task.ref_id}
            // 标签要带上是哪一条：一列里会有好几个「不用管了」，
            // 读屏逐个念过去时光说「不用管了」分不出在说哪一行。
            aria-label={`不用管了：${task.label}`}
            title="从待办里划掉。任务记录与失败原因都留着，运行日志仍能查到。"
            onClick={() => { void props.onDismissTask(task.ref_id); }}
          >{props.dismissingJobId === task.ref_id ? '处理中…' : '不用管了'}</button>
        </div>
      </li>;
    })}

    {!props.readinessReady && <li>
      <button type="button" className="home-task-row is-needs" onClick={props.onOpenSettings}>
        <span className="home-task-ico is-warn" aria-hidden="true">⚠</span>
        <span className="home-task-main">
          <b>{props.unboundRequiredCount} 个必需槽位未绑定</b>
          <span>{props.readinessMessage}</span>
        </span>
        <span className="home-task-act">去配置</span>
      </button>
    </li>}

    {card.pending_proposal_count > 0 && <li>
      <button
        type="button"
        className="home-task-row is-needs"
        onClick={() => props.onOpenInProject(card.project_id, 'asset-proposals')}
      >
        <span className="home-task-ico" aria-hidden="true">◈</span>
        <span className="home-task-main">
          <b>{card.pending_proposal_count} 条设定待确认</b>
          <span>确认后才会写入正式设定</span>
        </span>
        <span className="home-task-act">确认</span>
      </button>
    </li>}

    {/*
      设定候选按作品查看；历史记忆补丁仍走正文与设定确认页里的作品积压列表。
    */}
    {card.unapplied_memory_patch_count > 0 && <li>
      <button
        type="button"
        className="home-task-row is-needs"
        onClick={() => props.onOpenInProject(card.project_id, 'canon')}
      >
        <span className="home-task-ico" aria-hidden="true">◇</span>
        <span className="home-task-main">
          <b>{card.unapplied_memory_patch_count} 份记忆更新一直没应用</b>
          <span>来自更早的章节，没应用就等于角色状态停在旧值</span>
        </span>
        <span className="home-task-act">查看</span>
      </button>
    </li>}

    {card.overdue_foreshadow_count > 0 && <li>
      <button
        type="button"
        className="home-task-row is-needs"
        onClick={() => props.onOpenInProject(card.project_id, 'bible')}
      >
        <span className="home-task-ico is-warn" aria-hidden="true">⚑</span>
        <span className="home-task-main">
          <b>{card.overdue_foreshadow_count} 条伏笔已过期</b>
          <span>超过计划回收章节还没回收</span>
        </span>
        <span className="home-task-act">查看</span>
      </button>
    </li>}

    {running.map(task => <li key={`${task.kind}-${task.ref_id}`}>
      <button
        type="button"
        className="home-task-row"
        disabled={props.openingJobId === task.ref_id}
        onClick={() => props.onOpenTask(task)}
      >
        <span className="home-task-ico is-auto" aria-hidden="true">●</span>
        <span className="home-task-main">
          <b>{task.label}</b>
          <span>{formatTime(task.updated_at)}</span>
        </span>
      </button>
    </li>)}
  </ul>;
}

/**
 * 首次启动：0 项目。两步引导，模型配置是硬前置，建项目可以先做。
 *
 * 槽位表按 readiness 真实数据渲染，不写死九行——绑了几个就少几行，
 * 全绑完这一步显示「已就绪」。
 */
function FirstLaunch(props: {
  readiness: ReadinessReport | null;
  onOpenSettings: () => void;
  onCreateProject: () => void;
  onOpenOverlay: (view: OverlayView) => void;
}) {
  const { readiness } = props;
  const modelReady = readiness?.operations?.chapter_generate?.ready ?? readiness?.ready === true;

  return <div className="home-page"><div className="home-in">
    <header className="home-head">
      <div>
        <p className="home-eyebrow">开始之前</p>
        <h1 className="home-title">欢迎使用 AI 小说创作工作台</h1>
        <p className="home-sub">还没有项目。可以先创建作品手写正文，再为需要的 AI 用途配置模型。</p>
      </div>
    </header>

    <section className="home-panel">
      <header className="home-panel-head">
        <h2>第 1 步 · 配置模型</h2>
        {modelReady
          ? <span className="tag tag-up home-panel-aside">已就绪</span>
          : <span className="tag tag-down home-panel-aside">按需配置</span>}
      </header>
      <div className="home-panel-body">
        {readiness === null
          ? <p className="hint">正在读取模型配置……</p>
          : modelReady
            ? <p className="home-copy">章节生成的模型配置可用。具体操作仍会核对本轮的专项与修订模型。</p>
            : <>
                {readiness.operations && <ul className="home-copy">
                  {([['conversation', '对话'], ['chapter_generate', '章节生成'], ['setting_structuring', '设定整理']] as const).map(([id, label]) => {
                    const item = readiness.operations?.[id];
                    return <li key={id}>{label}：{!item ? '待检查' : item.ready ? item.requires_cloud_consent ? '可用 · 含云端模型' : '可用 · 本机模型' : item.issues.join(' ') || '待配置'}</li>;
                  })}
                </ul>}
                <details><summary>高级默认槽位配置</summary>
                <p className="home-copy">
                  {readiness.unbound_required_slots.length} 个必需槽位现在
                  <b className="is-down">未绑定</b>。系统不会替你选模型，也不会回退到任何
                  内置模型。可以先配置本次要用的能力，也可单独给 Agent 绑定模型；每次操作只检查实际会调用的角色。
                </p>
                <div className="home-slot-table">
                  {readiness.unbound_required_slots.map(slot => <div className="home-slot-row" key={slot}>
                    <span className="home-slot-name">
                      <b>{SLOT_INFO[slot].label}</b>
                      <span className="home-slot-slug">{slot}</span>
                    </span>
                    <span className="home-slot-state is-err">未绑定</span>
                    <span className="home-slot-impact">{SLOT_INFO[slot].impact}</span>
                  </div>)}
                  {readiness.unbound_optional_slots.length > 0 && <div className="home-slot-row">
                    <span className="home-slot-name">
                      <b>{readiness.unbound_optional_slots.length} 个可选槽位</b>
                      <span className="home-slot-slug">可留空</span>
                    </span>
                    <span className="home-slot-state is-wait">未绑定</span>
                    <span className="home-slot-impact">
                      {readiness.unbound_optional_slots.map(slot => SLOT_INFO[slot].impact).join('；')}
                    </span>
                  </div>}
                </div>
                </details>
                <div className="home-quick" style={{ marginTop: 0 }}>
                  {/* 稿 1874 的「前往模型中心配置」是 `btn small` 满宽，这里主动作故取 primary。 */}
                  <button type="button" className="btn primary small" onClick={props.onOpenSettings}>
                    前往模型中心配置
                  </button>
                </div>
                <p className="hint" style={{ marginTop: 10 }}>
                  可以连接本机或 API Key 服务；本机无鉴权接口可留空 Key。Key 经 DPAPI 加密存本地，
                  不入库、不进日志、不回传前端。
                </p>
              </>}
      </div>
    </section>

    <section className="home-panel">
      <header className="home-panel-head">
        <h2>第 2 步 · 新建项目</h2>
        {!modelReady && <span className="home-panel-aside hint">可以先建，但写作要等模型配好</span>}
      </header>
      <div className="home-panel-body">
        <p className="home-copy">
          新建项目后，卷章、设定与知识库都归它管。生成卷纲需要模型，其余可以手动填。
        </p>
        <div className="home-quick" style={{ marginTop: 0 }}>
          <button type="button" className="btn primary small" onClick={props.onCreateProject}>
            新建项目
          </button>
          <button type="button" className="btn small" onClick={() => props.onOpenOverlay('archive')}>
            从归档文件恢复
          </button>
        </div>
      </div>
    </section>

    <p className="notice">这一屏在你建好项目之后不再出现。</p>
  </div></div>;
}
