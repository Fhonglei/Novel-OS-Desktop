/**
 * 提案卡。
 *
 * ## AI 永远不直接写进正文
 *
 * 每份输出都是提案，接受后才落地。Canon 确认已经是这个哲学
 * （冲突项默认不勾选、不自动提交），正文用同一条规则。
 *
 * 长输出折叠成标题 + 前三行 + 展开：两千字草稿塞进气泡不可读。
 * 改写类提案必须原文与建议并排——只给建议就是「相信我」而不是「你来检查」。
 */

import { useState } from 'react';

export interface ProposalSegment {
  id: string;
  /** 原文。新增段落时为 null。 */
  before: string | null;
  after: string;
}

export interface Proposal {
  id: string;
  title: string;
  /** 提案正文。长输出走折叠。 */
  body: string;
  /** 逐段接受用。为空则整份接受。 */
  segments: ProposalSegment[];
  /**
   * 依据。审批卡没有依据链接就是让用户信任一个陌生人。
   * 后端不给依据时如实说明，不假造一个「查看依据」按钮。
   */
  basis: string | null;
  /** 需要用户拍板才能执行的操作 id。为 null 表示纯文本回答。 */
  requestId: string | null;
  /** 影响面：条数、金额、是否不可撤回。 */
  impact: string | null;
  /** 这次花了多少。取不到时为 null，显示为暂不可用。 */
  cost: string | null;
}

interface Props {
  proposal: Proposal;
  /** 已确认过的操作 id 集合。确认前「执行」保持禁用。 */
  confirmed: boolean;
  onAccept: () => void;
  onReject: () => void;
  /** 接受某一段。逐段接受用。 */
  onAcceptSegment: (segmentId: string) => void;
  /** 改一改再接受：把提案内容送回输入框。 */
  onEdit: () => void;
}

export function ProposalCard({
  proposal, confirmed, onAccept, onReject, onAcceptSegment, onEdit,
}: Props) {
  const [open, setOpen] = useState(false);
  const pending = proposal.requestId !== null && !confirmed;
  const long = proposal.body.length > 160;

  return <article className={`proposal ${pending ? 'is-pending' : ''} ${open ? 'is-open' : ''}`}>
    <div className="proposal-head">
      <strong className="proposal-title">{proposal.title}</strong>
      {pending && <span className="tag tag-accent">等你拍板</span>}
      {long && <button
        type="button"
        className="btn-icon"
        aria-expanded={open}
        aria-label={open ? '折叠内容' : '展开内容'}
        onClick={() => setOpen(!open)}
      >{open ? '▴' : '▾'}</button>}
    </div>

    {proposal.impact !== null && <p className="proposal-basis">
      影响：<span className="proposal-impact">{proposal.impact}</span>
    </p>}

    <p className="proposal-preview">{proposal.body}</p>

    {/* 原文与建议并排。改写类提案的价值就在这个对照上。 */}
    {proposal.segments.length > 0 && proposal.segments.map(segment => (
      <div key={segment.id}>
        {segment.before !== null && <div className="proposal-diff">
          <div>
            <p className="diff-label">原文</p>
            <p className="diff-old">{segment.before}</p>
          </div>
          <div>
            <p className="diff-label">建议</p>
            <p className="diff-new">{segment.after}</p>
          </div>
        </div>}
        <div className="proposal-segment">
          {segment.before === null && <p>{segment.after}</p>}
          <button type="button" onClick={() => onAcceptSegment(segment.id)}>接受这段</button>
        </div>
      </div>
    ))}

    <p className="proposal-basis">
      {proposal.basis ?? '后端未提供可追溯的依据链接，请自行核对上面的内容再决定。'}
    </p>

    <div className="proposal-actions">
      <button type="button" className="btn-primary" onClick={onAccept}>
        {proposal.requestId !== null ? '批准并继续' : '接受'}
      </button>
      {/* 改一改不是可选项：只给接受/拒绝会逼用户为改一个参数重跑整轮，
          结果是他学会接受本该改的东西。 */}
      <button type="button" onClick={onEdit}>改一改</button>
      <button type="button" onClick={onReject}>拒绝</button>
      <span style={{ flex: 1 }} />
      <span className="receipt" style={{ padding: 0 }}>
        {proposal.cost ?? 'token 与费用暂不可用'}
      </span>
    </div>
  </article>;
}
