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

    {/*
      三个钮整组用 `.btn small` 一套（稿 1534 的「应用」就是 `btn small primary`）。
      整组一起改是必须的：主钮单独换套会变成 29px 站在两个 26px 裸钮旁边，
      修掉一处不统一反而造出一处新的不齐。

      `requestId === null` 时接受/拒绝**必须置灰**。原先它们照常渲染，而
      `AiDock` 的回调里是 `if (proposal.requestId !== null)`——点下去不发请求、
      不报错、界面无任何变化。用户会以为生效了。这类「按钮看着能用、点了什么
      都不发生」的洞能潜很久，因为它不产生任何可观测信号；置灰加原因是唯一
      能让它在下次出现时立刻暴露的做法（规格 18.5、3.2 对未配置槽位是同一条
      处置：置灰并说明，不静默失败）。

      为什么不干脆隐藏：卡片有两类会走到这里。一类是只读卡
      （`view_character` 等，`CARD_TO_ACTION` 映射 `None`），它本来就不该有
      审批钮；另一类是本该有 `request_id` 却没拿到，那是后端的问题。隐藏会
      把后者也一起藏掉，于是故障表现为「审批钮时有时无」，比置灰难查得多。
    */}
    <div className="proposal-actions">
      <button
        type="button"
        className="btn small primary"
        disabled={proposal.requestId === null}
        title={proposal.requestId === null ? actionlessReason : undefined}
        onClick={onAccept}
      >批准并继续</button>
      {/* 改一改不是可选项：只给接受/拒绝会逼用户为改一个参数重跑整轮，
          结果是他学会接受本该改的东西。
          它纯本地（把正文送回输入框），不依赖 request_id，所以不置灰。 */}
      <button type="button" className="btn small" onClick={onEdit}>改一改</button>
      <button
        type="button"
        className="btn small"
        disabled={proposal.requestId === null}
        title={proposal.requestId === null ? actionlessReason : undefined}
        onClick={onReject}
      >拒绝</button>
      <span style={{ flex: 1 }} />
      <span className="receipt" style={{ padding: 0 }}>
        {proposal.cost ?? 'token 与费用暂不可用'}
      </span>
    </div>
  </article>;
}

/**
 * 置灰时的 title。写清「为什么点不了」而不是只说「不可用」（规格 23.1）。
 *
 * 原文末句是「若是后者，重发一次这句话即可」，而当时走到这里的卡里就有
 * `open_chapter_wizard`——它**设计上**没有操作编号（`CARD_TO_ACTION` 映射
 * `None`，确认发生在向导里），于是那句话让用户对着一张永远不会有编号的卡
 * 反复重发。跳转卡现在由 `AiDock` 按 `card_type` 分出去单独渲染，不再经过
 * 这里；剩下会落到这条文案的只有两类，措辞因此可以更准。
 */
const actionlessReason =
  '这张卡没有待确认的操作。若它是查看类卡片（比如查看人物、打开相关章节），'
  + '本来就不需要审批，点标题即可。若它看起来该有审批动作，'
  + '那是后端没有下发操作编号，重发一次这句话即可。';
