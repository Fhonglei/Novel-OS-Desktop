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

import type { Finding, FindingSeverity } from '@/types/inspector';

const SEVERITY_LABEL: Record<FindingSeverity, string> = {
  blocker: '阻塞',
  major: '重要',
  minor: '次要',
};

/** findings 的 8 个类别（迁移 002 的 CHECK 约束），中文标签。 */
const CATEGORY_LABEL: Record<string, string> = {
  logic: '逻辑',
  character: '人物',
  pacing: '节奏',
  style: '文字',
  fact: '事实',
  redline: '红线',
  ai_style: 'AI 味',
  naming: '命名',
};

export function FindingItem({ finding }: { finding: Finding }) {
  const [open, setOpen] = useState(false);
  const hasMore = Boolean(finding.evidence) || Boolean(finding.suggestion);

  return <li className={`finding-row severity-${finding.severity}`}>
    <p className="finding-head">
      <span className={`finding-severity severity-${finding.severity}`}>
        {SEVERITY_LABEL[finding.severity]}
      </span>
      <span className="finding-category">
        {CATEGORY_LABEL[finding.category] ?? finding.category}
      </span>
      {finding.auto_fixable && <span className="tag">可自动修复</span>}
      {finding.revision_round > 0
        && <span className="chapter-meta">第 {finding.revision_round} 轮</span>}
    </p>

    <p className="finding-desc">{finding.description}</p>

    {/* 能定位到原文的才显示位置。定位不到的意见（例如「整章节奏偏慢」）
        不该显示一个假的区间。 */}
    {finding.span_start !== null && finding.span_end !== null
      && <p className="chapter-meta">原文第 {finding.span_start}-{finding.span_end} 字</p>}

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
}

/**
 * 面板外壳：统一标题、加载态、错误态与重试。
 *
 * 错误必须带重试按钮：只显示一句「读取失败」会让用户唯一的选择是重启应用。
 */
export function PanelShell({
  title, loading, error, onRetry, blockedHint, children, badge,
}: PanelShellProps) {
  return <section className="inspector-block">
    <h3>
      {title}
      {badge}
    </h3>

    {blockedHint
      ? <p className="hint">{blockedHint}</p>
      : <>
          {loading && <p className="hint">正在读取……</p>}
          {error !== null && <div className="error-note" role="alert">
            <p>{error}</p>
            <button type="button" className="btn-sm" onClick={onRetry}>重试</button>
          </div>}
          {!loading && error === null && children}
        </>}
  </section>;
}
