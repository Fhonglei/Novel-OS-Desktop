import type { ReactNode } from 'react';

/**
 * 四态状态块的统一件（交接文档阶段 1）。
 *
 * mockup 里 292 处状态标记的 React 承载：不抽这个组件，同一套四态
 * 要在每屏重写一遍。样式在 bits.css 的「四态状态块」一节。
 *
 * ## 文案规矩（mockup 已按此写，新调用处必须遵守）
 *
 * - 空态（empty）：`description` 说明**为什么为空**，`nextStep` 说明
 *   **下一步可以做什么**。不许只写「暂无数据」。
 * - 错误态（error）：`description` 说明原因与当前状态，且必须明确
 *   **数据有没有丢**；`action` 里给重试入口；`detail` 放请求行等技术详情。
 * - 首次启动（first）：说明哪些槽位未绑定、去哪配置（规格 18.5）。
 *   用警示黄而非错误红——这不是坏了，是还没配置。
 * - 加载（loading）：`title` 说明在等什么（「正在读取章节列表……」），
 *   骨架行只负责占住高度避免布局跳动。
 */
export type StateBlockType = 'empty' | 'loading' | 'error' | 'first';

export interface StateBlockProps {
  type: StateBlockType;
  /** 一句话标题。loading 态下是「正在等什么」的说明文字。 */
  title: string;
  /** 为什么是这个状态。错误态在这里说清数据有没有丢。 */
  description?: ReactNode;
  /** 下一步可以做什么。 */
  nextStep?: ReactNode;
  /** 动作按钮（调用方自带 onClick 的 .btn），错误态必须含重试入口。 */
  action?: ReactNode;
  /** 技术详情（请求行、时间戳），mono 排版。loading 态不渲染。 */
  detail?: string;
  /**
   * block（默认）＝主区域的大块；mini＝坞与卡片内部的小块。
   * mini 用 <strong> 而非 <h3> 作标题：小空态不该占文档标题层级。
   */
  size?: 'block' | 'mini';
  /** 覆盖默认图标（一个字符或任意节点）。React 侧无 SVG 雪碧图，字符承载。 */
  icon?: ReactNode;
}

/** 默认图标。empty 中性、error 警示、first 齿轮（去配置）。 */
const DEFAULT_ICON: Record<Exclude<StateBlockType, 'loading'>, string> = {
  empty: '◇',
  error: '⚠',
  first: '⚙',
};

/** first 是「待配置」不是「坏了」，所以走 warn 而非 err（黄色降级语义）。 */
const ICO_MODIFIER: Record<Exclude<StateBlockType, 'loading'>, string> = {
  empty: '',
  error: ' is-err',
  first: ' is-warn',
};

export function StateBlock({
  type,
  title,
  description,
  nextStep,
  action,
  detail,
  size = 'block',
  icon,
}: StateBlockProps) {
  const isMini = size === 'mini';
  const boxClass = isMini ? 'state-mini' : 'state-box';

  if (type === 'loading') {
    // 骨架对屏幕阅读器无意义，隐藏；load-hint 的文字由 role=status 播报。
    return (
      <div className={boxClass} role="status" aria-busy="true">
        <div className="load-hint">
          <i className="spin" aria-hidden="true" />
          {title}
        </div>
        {!isMini && (
          <div className="state-loading" aria-hidden="true">
            <div className="skeleton skeleton-line" />
            <div className="skeleton skeleton-line" />
            <div className="skeleton skeleton-line" />
          </div>
        )}
      </div>
    );
  }

  return (
    // 错误态动态出现时应立即播报，其余状态是静态陈述。
    <div className={boxClass} role={type === 'error' ? 'alert' : undefined}>
      <div className={`state-ico${ICO_MODIFIER[type]}`} aria-hidden="true">
        {icon ?? DEFAULT_ICON[type]}
      </div>
      {isMini
        ? <strong className="state-title">{title}</strong>
        : <h3 className="state-title">{title}</h3>}
      {description != null && <p className="state-why">{description}</p>}
      {nextStep != null && <p className="state-next">{nextStep}</p>}
      {action != null && <div className="state-acts">{action}</div>}
      {detail != null && <div className="state-detail">{detail}</div>}
    </div>
  );
}
