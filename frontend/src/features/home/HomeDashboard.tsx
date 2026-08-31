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

import { useEffect } from 'react';

import { StateBlock } from '@/components/StateBlock';
import { usePanelData } from '@/hooks/usePanelData';
import { fetchDashboard } from '@/services/dashboardClient';
import type { DashboardProjectCard, DashboardTask } from '@/types/dashboard';
import type { CapabilitySlot, ReadinessReport } from '@/types/models';
import type { SidecarStatus } from '@/stores/sidecarStore';
import type { OverlayView } from '@/types/ui';

interface HomeDashboardProps {
  /** 进工作区。带上项目与章节，让用户落地即在正确的位置。 */
  onEnterWorkspace: (projectId: string, chapterId: string) => void;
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
  review_reasoning: { label: '审校推理', impact: '三视角审校不可用' },
  extraction_structured: { label: '结构化抽取', impact: '记忆提取与结构化抽取不可用' },
  continuity_check: { label: '连续性检查', impact: '前后矛盾检查不可用' },
  ai_style_detection: { label: 'AI 味检测', impact: '降级运行，不产出整改项' },
  embedding: { label: '语义检索', impact: '知识库退回关键词检索' },
};

export function HomeDashboard(props: HomeDashboardProps) {
  const { data, loading, error, reload } = usePanelData(
    () => fetchDashboard(), [], '读取首页数据失败。',
  );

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
    return <FirstLaunch
      readiness={props.readiness}
      onOpenSettings={props.onOpenSettings}
      onCreateProject={props.onCreateProject}
      onOpenOverlay={props.onOpenOverlay}
    />;
  }

  const card = data.projects.find(
    item => item.project_id === data.suggested_project_id,
  ) ?? data.projects[0] as DashboardProjectCard;
  const others = data.projects.filter(item => item.project_id !== card.project_id);
  const isEmptyProject = card.chapter_count === 0;
  const needsCount = data.tasks.filter(task => task.needs_user).length;
  const runningCount = data.tasks.length - needsCount;

  return <div className="home-page"><div className="home-in">
    <header className="home-head">
      <div>
        <p className="home-eyebrow">项目驾驶舱 / {todayLabel()}</p>
        <h1 className="home-title">《{card.title}》</h1>
        <p className="home-sub">
          {card.genre} · {card.volume_count} 卷 · {isEmptyProject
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
        {/*
          进工作区不设模型门禁：手打正文不依赖任何模型（规格 18.5 的
          「编辑器本身可用」）。AI 门禁在工作区内部的每个 AI 入口上。
        */}
        {data.suggested_chapter_id === null
          ? <button
              type="button"
              className="btn primary small"
              onClick={() => props.onOpenInProject(card.project_id, 'wizard')}
            >写第一章</button>
          : <button
              type="button"
              className="btn primary small"
              onClick={() => props.onEnterWorkspace(card.project_id, data.suggested_chapter_id ?? '')}
            >继续创作</button>}
      </div>
    </header>

    {data.suggested_chapter_label !== null && <p className="home-next">
      下一步:{' '}{data.suggested_chapter_label}
    </p>}

    <section className="metric-grid">
      <div className="metric">
        <p className="metric-label">总字数</p>
        <p className="metric-value">{formatNumber(card.committed_words)}</p>
        <p className="metric-note">已提交入库的正文，草稿不计</p>
      </div>
      <div className="metric">
        <p className="metric-label">章节</p>
        <p className="metric-value">{card.committed_chapter_count}/{card.chapter_count}</p>
        <p className="metric-note">已提交 / 已建章节</p>
      </div>
      <div className="metric">
        <p className="metric-label">今日产出</p>
        {data.today_words_total === null
          ? <p className="metric-value is-empty">暂不可用</p>
          : <p className="metric-value">{formatDelta(data.today_words_total)}</p>}
        <p className="metric-note">
          {formatNumber(data.today_run_count)} 次模型调用 · {data.today_cost >= 1
            ? `$${data.today_cost.toFixed(2)}`
            : `$${data.today_cost.toFixed(4)}`}
        </p>
      </div>
      <div className="metric">
        <p className="metric-label">编辑部状态</p>
        <p className="metric-value is-text">
          {data.tasks.length === 0 ? '空闲'
            : needsCount > 0 ? `${needsCount} 项等你`
            : `${runningCount} 在跑`}
        </p>
        {data.readiness.ready
          ? <p className="metric-note">九个能力槽位已配置</p>
          : <p className="metric-note is-warn">
              {data.readiness.unbound_required_count} 个必需槽位未绑定
            </p>}
      </div>
    </section>

    {data.today_cost_is_partial && <p className="hint">
      有模型没填价格，上面的金额低于实际花费。
    </p>}
    {data.today_words_total === null && <p className="hint">
      还没有正文版本记录，算不出今日产出。只统计落到正文的字数，草稿不计。
    </p>}

    <div className="home-main">
      <section className="home-panel">
        <header className="home-panel-head">
          <h2>当前项目</h2>
          <span className="home-panel-aside">最近活动 {formatTime(card.last_activity_at)}</span>
        </header>
        <div className="home-panel-body">
          <div className="home-cover-row">
            {/* 封面是字符排版而不是图片：项目没有封面资源，别放一张假的。 */}
            <div className="home-cover" aria-hidden="true">
              <span className="home-cover-label">
                {card.title.slice(0, 2)}{card.title.length > 2 && <br />}{card.title.slice(2, 4)}
              </span>
            </div>
            <div className="home-book">
              <p className="home-book-title">{card.title}</p>
              <div className="home-book-tags">
                <span className="tag tag-accent">{card.genre}</span>
                <span className="tag">{card.volume_count} 卷</span>
                <span className="tag">{isEmptyProject ? '新项目' : '连载中'}</span>
              </div>
              <div className="home-book-flags">
                {card.overdue_foreshadow_count > 0 && <span className="tag tag-warn">
                  ⚠ {card.overdue_foreshadow_count} 条伏笔已过期
                </span>}
                {card.pending_foreshadow_count > 0 && <span className="tag">
                  {card.pending_foreshadow_count} 条伏笔待回收
                </span>}
                {card.pending_proposal_count > 0 && <span className="tag tag-accent">
                  {card.pending_proposal_count} 条设定等你确认
                </span>}
                {(card.unresolved_findings.blocker ?? 0) > 0 && <span className="tag tag-down">
                  {card.unresolved_findings.blocker} 条必须解决的审校意见
                </span>}
              </div>
            </div>
          </div>

          {/* 进度条只在填了目标总字数时出现：没有分母就没有百分比。 */}
          {card.progress_ratio === null
            ? <p className="hint">没设目标总字数，所以不显示整体进度。可在项目设置里补上。</p>
            : <div className="home-progress">
                <div className="home-progress-track">
                  <div
                    className="home-progress-fill"
                    style={{ width: `${Math.round(card.progress_ratio * 100)}%` }}
                  />
                </div>
                <span className="home-progress-label">
                  {Math.round(card.progress_ratio * 100)}%
                  · 目标 {formatNumber(card.target_total_words ?? 0)} 字
                </span>
              </div>}

          <div className="home-quick">
            <button
              type="button"
              className="btn primary small"
              onClick={() => props.onEnterWorkspace(card.project_id, data.suggested_chapter_id ?? '')}
            >打开编辑器</button>
            <button
              type="button"
              className="btn small"
              onClick={() => props.onOpenInProject(card.project_id, 'bible')}
            >查看设定</button>
          </div>
        </div>
      </section>

      <section className="home-panel">
        <header className="home-panel-head"><h2>待你处理</h2></header>
        <div className="home-panel-body">
          <PendingList
            card={card}
            tasks={data.tasks}
            readinessReady={data.readiness.ready}
            readinessMessage={data.readiness.message}
            unboundRequiredCount={data.readiness.unbound_required_count}
            onOpenSettings={props.onOpenSettings}
            onOpenInProject={props.onOpenInProject}
            onEnterWorkspace={props.onEnterWorkspace}
          />
        </div>
      </section>
    </div>

    {/*
      其它项目保留直接入口。设计稿把切换收进顶栏项目选择器，但那是「换当前
      项目」的语义；从首页一步进到另一个项目，少一次弹层。只有一个项目时
      不渲染——一张卡重复两遍没有信息量。
    */}
    {others.length > 0 && <section className="home-panel">
      <header className="home-panel-head"><h2>其它项目</h2></header>
      <div className="home-panel-body">
        <ul className="home-project-list">
          {others.map(item => <li key={item.project_id}>
            <button
              type="button"
              className="home-project-row"
              onClick={() => props.onEnterWorkspace(item.project_id, '')}
            >
              <span className="home-project-title">{item.title}</span>
              <span className="home-project-meta">
                {item.genre} · {formatNumber(item.committed_words)} 字
                · {item.committed_chapter_count}/{item.chapter_count} 章
              </span>
              {item.overdue_foreshadow_count > 0 && <span className="tag tag-warn">
                ⚠ {item.overdue_foreshadow_count} 伏笔过期
              </span>}
            </button>
          </li>)}
        </ul>
      </div>
    </section>}
  </div></div>;
}

/**
 * 待你处理列表。来源有四类，按「需要人」优先排序：
 * 等用户的任务 → 未绑定槽位 → Canon 待确认 → 过期伏笔 → 在跑的任务（灰调）。
 */
function PendingList(props: {
  card: DashboardProjectCard;
  tasks: DashboardTask[];
  readinessReady: boolean;
  readinessMessage: string;
  unboundRequiredCount: number;
  onOpenSettings: () => void;
  onOpenInProject: (projectId: string, view: OverlayView) => void;
  onEnterWorkspace: (projectId: string, chapterId: string) => void;
}) {
  const needs = props.tasks.filter(task => task.needs_user);
  const running = props.tasks.filter(task => !task.needs_user);
  const { card } = props;

  const hasAny = needs.length > 0 || running.length > 0 || !props.readinessReady
    || card.pending_proposal_count > 0 || card.overdue_foreshadow_count > 0;

  if (!hasAny) {
    return <StateBlock
      size="mini"
      type="empty"
      icon="✓"
      title="没有待处理项"
      description="待办来自写作过程：Canon 变更、到期伏笔、审校问题。现在没有等你的事。"
    />;
  }

  return <ul className="home-task-list">
    {needs.map(task => <li key={`${task.kind}-${task.ref_id}`}>
      <button
        type="button"
        className="home-task-row is-needs"
        onClick={() => props.onEnterWorkspace(task.project_id ?? '', task.chapter_id ?? '')}
      >
        <span className="home-task-ico" aria-hidden="true">!</span>
        <span className="home-task-main">
          <b>{task.label}</b>
          <span>{formatTime(task.updated_at)}</span>
        </span>
        <span className="home-task-act">处理</span>
      </button>
    </li>)}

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
        onClick={() => props.onOpenInProject(card.project_id, 'canon')}
      >
        <span className="home-task-ico" aria-hidden="true">◈</span>
        <span className="home-task-main">
          <b>{card.pending_proposal_count} 条 Canon 变更待确认</b>
          <span>确认后才会写入正式设定</span>
        </span>
        <span className="home-task-act">确认</span>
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
        onClick={() => props.onEnterWorkspace(task.project_id ?? '', task.chapter_id ?? '')}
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
  const modelReady = readiness?.ready === true;

  return <div className="home-page"><div className="home-in">
    <header className="home-head">
      <div>
        <p className="home-eyebrow">开始之前</p>
        <h1 className="home-title">欢迎使用 AI 小说创作工作台</h1>
        <p className="home-sub">还没有项目。在开始写之前，有两件事要先做完。</p>
      </div>
    </header>

    <section className="home-panel">
      <header className="home-panel-head">
        <h2>第 1 步 · 配置模型</h2>
        {modelReady
          ? <span className="tag tag-up home-panel-aside">已就绪</span>
          : <span className="tag tag-down home-panel-aside">必须先做</span>}
      </header>
      <div className="home-panel-body">
        {readiness === null
          ? <p className="hint">正在读取模型配置……</p>
          : modelReady
            ? <p className="home-copy">能力槽位已全部绑定，AI 功能可用。下一步建项目。</p>
            : <>
                <p className="home-copy">
                  {readiness.unbound_required_slots.length} 个必需槽位现在
                  <b className="is-down">未绑定</b>。系统不会替你选模型，也不会回退到任何
                  内置模型——没绑定就是不能跑。所有 AI 功能在配置完成前都是灰的。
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
                <div className="home-quick" style={{ marginTop: 0 }}>
                  {/* 稿 1874 的「前往模型中心配置」是 `btn small` 满宽，这里主动作故取 primary。 */}
                  <button type="button" className="btn primary small" onClick={props.onOpenSettings}>
                    前往模型中心配置
                  </button>
                </div>
                <p className="hint" style={{ marginTop: 10 }}>
                  配置需要你自己的 API Key 与 Base URL。Key 经 DPAPI 加密存本地，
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
