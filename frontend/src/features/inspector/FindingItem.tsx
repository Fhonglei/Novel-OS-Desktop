/**
 * 一条审校意见的展示，以及面板共用的外壳。
 *
 * ## 严重度不用颜色单独承载
 *
 * blocker / major / minor 用中文标签加样式类一起表示。只靠颜色区分会让
 * 色觉障碍用户完全读不出优先级（无障碍要求），而这三档的区别恰恰决定
 * 用户先处理哪一条——blocker 会挡住提交。
 *
 * ## 建议与依据默认收起
 *
 * 一条意见的 `description` 是结论，`evidence` 与 `suggestion` 可能各有
 * 几百字。七个面板同屏时全展开会把右栏挤成一堵墙，用户反而找不到重点。
 * 收起但可展开，且展开状态由用户控制、不自动重置。
 */

import { useState } from 'react';

import {
  findingCategoryLabel, findingSeverityLabel,
} from '@/features/inspector/findingLabels';
import { reviewSourceLabel, reviewVersionLabel } from '@/features/inspector/reviewScope';
import type { Finding } from '@/types/inspector';

/*
 * 严重度与类别的文案来自共用表，不在这里另写一份。
 *
 * 原先这里写的是 阻塞 / 重要 / 次要，`style` 写的是「文字」——与状态矩阵
 * 和统计屏各不相同，于是同一条意见在相邻两屏上叫两个名字。理由与权威取值
 * 见 `findingLabels.ts` 文件头。
 */

export interface FindingActions {
  onLocate?: ((finding: Finding) => void) | undefined;
  onRevise?: ((finding: Finding) => void) | undefined;
  readOnly?: boolean;
}

export function FindingItem({ finding, sourceLabel, onLocate, onRevise, readOnly = false }: {
  finding: Finding;
  sourceLabel?: string;
} & FindingActions) {
  const [open, setOpen] = useState(false);
  const hasMore = Boolean(finding.evidence) || Boolean(finding.suggestion);
  const historical = readOnly || finding.resolved || Boolean(finding.superseded_at);

  return <li className={`finding-row severity-${finding.severity}`}>
    <p className="finding-head">
      <span className={`finding-severity severity-${finding.severity}`}>
        {findingSeverityLabel(finding.severity)}
      </span>
      <span className="finding-category">
        {findingCategoryLabel(finding.category)}
      </span>
      {finding.superseded_at
        ? <span className="round-tag" title={finding.superseded_reason ?? undefined}>已失效 · 历史</span>
        : finding.resolved ? <span className="round-tag">已处理 · 历史</span>
          : readOnly && <span className="round-tag">当前待办 · 仅回看</span>}
      {finding.auto_fixable && !historical && <span className="tag">可自动修复</span>}
      {finding.revision_round > 0
        && <span className="chapter-meta">第 {finding.revision_round} 轮</span>}
    </p>

    <p className="finding-desc">{finding.description}</p>
    <p className="chapter-meta finding-provenance" title={finding.source_draft_hash ?? undefined}>
      {sourceLabel ?? reviewSourceLabel(finding.source_agent)} · {reviewVersionLabel(finding)}
    </p>

    {/* 能定位到原文的才显示位置。定位不到的意见（例如「整章节奏偏慢」）
        不该显示一个假的区间。 */}
    {finding.span_start !== null && finding.span_end !== null
      && <p className="chapter-meta">来源稿第 {finding.span_start + 1}–{finding.span_end} 字</p>}
    <div className="finding-actions">
      {onLocate && (finding.span_start !== null || finding.evidence) && <button
        type="button" className="btn small" onClick={() => onLocate(finding)}
      >定位原文</button>}
      {onRevise && !historical && <button type="button" className="btn small" onClick={() => onRevise(finding)}>
        查看修订
      </button>}
    </div>

    {/*
      展开/收起开关**刻意留在 `.btn-quiet btn-sm`**，没跟着统一到 `.btn` 那套：
      它是披露控件而不是动作钮，套上 29px 的按钮片会让它看起来像可执行的操作，
      和同项里真正的动作钮抢注意力。稿的 `.finding` 里也没有这个控件可参照。
    */}
    {hasMore && <>
      <button type="button" className="btn-quiet btn-sm" onClick={() => setOpen(!open)}>
        {open ? '收起依据' : '查看依据与建议'}
      </button>
      {open && <div className="finding-detail">
        {finding.evidence && <p className="finding-evidence">依据：{finding.evidence}</p>}
        {finding.suggestion && <p className="finding-suggestion">建议：{finding.suggestion}</p>}
      </div>}
    </>}
  </li>;
}

interface PanelShellProps {
  title: string;
  /** 面板级状态：加载中、失败、以及后端给的说明文案。 */
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  /** 前置条件未满足时的提示，例如未选章节。给了就只显示它。 */
  blockedHint?: string | null;
  children?: React.ReactNode;
  /** 标题右侧的计数徽标。 */
  badge?: React.ReactNode;
  controls?: React.ReactNode;
}

/**
 * 面板外壳：统一标题、加载态、错误态与重试。
 *
 * 错误必须带重试按钮：只显示一句「读取失败」会让用户唯一的选择是重启应用。
 */
export function PanelShell({
  title, loading, error, onRetry, blockedHint, children, badge, controls,
}: PanelShellProps) {
  return <section className="inspector-block">
    <h3>
      {title}
      {badge}
    </h3>
    {controls}

    {blockedHint
      ? <p className="hint">{blockedHint}</p>
      : <>
          {loading && <p className="hint">正在读取……</p>}
          {error !== null && <div className="error-note" role="alert">
            <p>{error}</p>
            {/* `.btn small`：全局「错误+重试」统一到这一档，见 UsageTab / LogDock。 */}
            <button type="button" className="btn small" onClick={onRetry}>重试</button>
          </div>}
          {!loading && error === null && children}
        </>}
  </section>;
}
