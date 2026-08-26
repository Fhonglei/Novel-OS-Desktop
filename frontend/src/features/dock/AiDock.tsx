/**
 * 右侧 AI 坞。
 *
 * ## 会话属于项目，上下文属于消息
 *
 * 切章不换会话（否则跨章的问题没法问），但输入框上方常驻一行上下文条，
 * 切章时跟随变化，点锁定则钉住不再跟随。每条已发送消息记下它当时的章节，
 * 角落显示小字「第 3 章」——三天后回看会话不会搞不清在说哪一章。
 *
 * ## 一个会话流，不是两个模式
 *
 * 「对话模式 / 创作模式」合并了。这两件事在实际使用中是连续的：
 * 聊清楚怎么写，然后让它写出来。切模式意味着丢上下文或重复说一遍。
 */

import { useCallback, useEffect, useMemo, useState } from 'react';

import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { Composer, type SendIntent } from '@/features/dock/Composer';
import { ContextBar } from '@/features/dock/ContextBar';
import { ProposalCard, type Proposal } from '@/features/dock/ProposalCard';
import { RUN_STATES, type RunState } from '@/features/dock/runStates';
import {
  confirmAction, createSession, deleteSession, executeAction,
  listMessages, listSessions, rejectAction, sendMessage,
} from '@/services/chatClient';
import type { ChatMessage, ChatSession } from '@/types/chat';
import type { ProviderType, ReadinessReport } from '@/types/models';

export function requiresCloudConsent(providerType: ProviderType | null): boolean {
  return providerType !== 'local';
}

/**
 * 起手示例。可点击直接发送，不是产品说明。
 *
 * 改版前空态写「这里会按步骤显示编辑部做了什么」——那是在解释产品设计。
 */
const STARTERS: { label: string; intent: SendIntent }[] = [
  { label: '帮我想这一章的冲突', intent: 'answer' },
  { label: '按大纲写下一段', intent: 'prose' },
  { label: '检查这段有没有 AI 味', intent: 'answer' },
  { label: '这一章和前情有没有矛盾', intent: 'answer' },
];

interface Props {
  projectId: string;
  readiness: ReadinessReport | null;
  consented: boolean;
  providerType: ProviderType | null;
  /** 当前选区。@提及的「选区」项与选中即问都要它。 */
  hasSelection: boolean;
  /** 选中即问送进来的种子内容。 */
  seed: { content: string; tags: string[] } | null;
  onSeedConsumed: () => void;
  /** 待确认数量变化时通知状态线。 */
  onPendingCountChange: (count: number) => void;
  onOpenSettings: () => void;
  /** 打开上下文明细覆盖层。 */
  onOpenContext: () => void;
}

export function AiDock({
  projectId, readiness, consented, providerType, hasSelection,
  seed, onSeedConsumed, onPendingCountChange, onOpenSettings, onOpenContext,
}: Props) {
  const chapter = useChapterContext();
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [session, setSession] = useState<ChatSession | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [confirmedRequests, setConfirmedRequests] = useState<Set<string>>(new Set());
  const [notice, setNotice] = useState('');
  const [isError, setIsError] = useState(false);
  const [runState, setRunState] = useState<RunState | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [composerSeed, setComposerSeed] = useState<{ content: string; tags: string[] } | null>(null);
  /** 每条消息发出时所在的章节。会话是项目级的，章节是消息级的。 */
  const [messageChapters, setMessageChapters] = useState<Record<string, string>>({});

  const needsConsent = requiresCloudConsent(providerType);
  const blocked = !readiness?.ready
    ? `需要先绑定必需槽位：${readiness?.unbound_required_slots.join('、') ?? '未读取'}`
    : needsConsent && !consented ? '请先在设置中同意云端传输告知。' : '';

  const report = useCallback((message: string, failed = false) => {
    setNotice(message);
    setIsError(failed);
  }, []);

  // 会话按项目取，不按模式——模式已经合并了。
  useEffect(() => {
    if (!projectId) { setSessions([]); setSession(null); setMessages([]); return; }
    void listSessions(projectId, 'chat').then(setSessions)
      .catch(error => report(error instanceof Error ? error.message : '读取会话列表失败。', true));
  }, [projectId, report]);

  useEffect(() => {
    if (seed !== null) { setComposerSeed(seed); onSeedConsumed(); }
  }, [seed, onSeedConsumed]);

  const pendingCount = useMemo(() => messages.reduce(
    (total, message) => total + message.cards.filter(
      card => typeof card.request_id === 'string' && !confirmedRequests.has(card.request_id),
    ).length,
    0,
  ), [messages, confirmedRequests]);

  useEffect(() => { onPendingCountChange(pendingCount); }, [pendingCount, onPendingCountChange]);

  async function choose(next: ChatSession) {
    // 先落选中态：会话选择必须立即生效，否则输入框会在消息加载完成前
    // 一直处于「未选会话」的禁用状态。
    setSession(next);
    report('');
    try {
      setMessages(await listMessages(next.session_id));
    } catch (error) {
      setMessages([]);
      report(error instanceof Error ? error.message : '读取会话消息失败。', true);
    }
  }

  async function start(): Promise<ChatSession | null> {
    if (!projectId) { report('请先在顶栏选择项目。', true); return null; }
    try {
      const next = await createSession(projectId, 'chat');
      setSessions(current => [next, ...current]);
      await choose(next);
      return next;
    } catch (error) {
      report(error instanceof Error ? error.message : '创建会话失败。', true);
      return null;
    }
  }

  /**
   * 发送。返回值告诉 Composer 能不能清空输入框。
   *
   * `false` 的三种情形：建会话失败、被门禁拦下、请求本身失败。这三种下用户
   * 打的字都必须留在框里——原先这里是 `=> void`，Composer 提交后立刻清空，
   * 于是发送失败时屏幕上是一句红字加一个空输入框。
   *
   * 反问（needs_clarification）返回 `true`：那条消息**已经送达**，后端要的是
   * 下一句回答，不是重发上一句。
   */
  async function submit(
    content: string, tags: string[], intent: SendIntent,
  ): Promise<boolean> {
    /*
     * 门禁检查必须排在建会话**之前**（规格 18.5）。
     *
     * 原先的顺序是先 `session ?? await start()` 再判 `blocked`：被拦下时
     * 返回值确实是 false、没发出请求，但会话已经建出来了——用户在未绑定
     * 槽位的状态下每按一次发送，库里多一条空会话。这一层是 UI 禁用之外的
     * 最后一道防线，它自己不能有副作用。
     */
    if (blocked) return false;
    // 没有会话就先建一个：让用户为了发第一句话先点「新建会话」是多一道手续。
    const target = session ?? await start();
    if (target === null) return false;
    setRunState('thinking');
    try {
      const result = await sendMessage(target.session_id, content, [...tags, `intent:${intent}`]);
      const updated = await listMessages(target.session_id);
      setMessages(updated);
      setMessageChapters(current => ({
        ...current,
        [result.message_id]: chapter.contextChapterId,
      }));
      if (result.needs_clarification && result.clarifying_question) {
        setMessages(current => [...current, {
          message_id: `system-${result.message_id}`, role: 'system',
          content: result.clarifying_question ?? '', cards: [],
        }]);
        report('意图不明确，请先回答系统反问；不会自动执行任何操作卡。');
        setRunState('awaiting-input');
        return true;
      }
      report('');
      setRunState('succeeded');
      return true;
    } catch (error) {
      report(error instanceof Error ? error.message : '发送失败，输入内容已保留，可重试。', true);
      setRunState('failed');
      return false;
    }
  }

  /**
   * 停止。
   *
   * UI 状态一帧内就变（乐观），再去和后端对账。等服务端往返才改界面，
   * 与「停止没生效」在用户看来是一回事，他会再按四次。
   *
   * 后端当前没有中断进行中会话的接口，所以这里只停本地状态并如实说明。
   */
  function stop() {
    setRunState('stopped');
    report('已停止本地等待。后端没有中断进行中会话的接口，那一轮可能仍在服务端跑完。');
  }

  const currentChapterLabel = chapter.context === null
    ? null
    : `第 ${chapter.context.identity.chapter_number} 章`;

  return <div className="dock">
    <div className="dock-head">
      <span className="tree-head-title" style={{ flex: 1 }}>AI 助手</span>
      <button type="button" onClick={() => void start()} disabled={!projectId}>新建会话</button>
      {/* 清空与导出收进 ⋯ 菜单。清空是破坏性动作，不该一直亮着。 */}
      <button
        type="button"
        className="btn-icon"
        aria-label="更多操作"
        aria-expanded={menuOpen}
        onClick={() => setMenuOpen(!menuOpen)}
      >⋯</button>
    </div>

    {menuOpen && <div className="status-popover" style={{ top: 68, right: 'var(--s2)', width: 220 }}>
      <button
        type="button"
        disabled={!session}
        onClick={() => {
          if (!session) return;
          const blob = new Blob([JSON.stringify(messages, null, 2)], { type: 'application/json' });
          const url = URL.createObjectURL(blob);
          const anchor = document.createElement('a');
          anchor.href = url; anchor.download = 'novel-os-chat.json'; anchor.click();
          URL.revokeObjectURL(url);
          setMenuOpen(false);
        }}
      >导出这个会话</button>
      <button
        type="button"
        className="btn-danger"
        disabled={!session}
        onClick={() => {
          if (!session) return;
          // 破坏性动作要确认，且文案讲后果而不是「确定吗」。
          if (!window.confirm('删除这个会话的全部记录，不可恢复。继续？')) return;
          void deleteSession(session.session_id).then(() => {
            setSessions(current => current.filter(item => item.session_id !== session.session_id));
            setSession(null); setMessages([]); setMenuOpen(false);
            report('会话已删除。');
          }).catch(error => report(
            error instanceof Error ? error.message : '删除会话失败。', true,
          ));
        }}
      >删除这个会话</button>
      <p className="hint">模型：{readiness?.ready ? '按槽位绑定' : '未绑定'}
        <button type="button" className="btn-quiet" onClick={onOpenSettings}>去设置</button>
      </p>
    </div>}

    {sessions.length > 0 && <div className="session-rail">
      {sessions.map(item => <button
        type="button"
        className={`session-row ${session?.session_id === item.session_id ? 'is-active' : ''}`}
        key={item.session_id}
        aria-current={session?.session_id === item.session_id ? 'true' : undefined}
        onClick={() => void choose(item)}
      >
        <span>会话</span>
        <span className="session-time">{item.created_at.slice(5, 16)}</span>
      </button>)}
    </div>}

    <div className="dock-body">
      {session === null || messages.length === 0
        ? <div className="dock-starter">
            <span className="empty-mark" aria-hidden="true">◇</span>
            <strong style={{ color: 'var(--ink-1)', fontSize: 13 }}>
              {session === null ? '开始一个会话' : '这个会话还没有记录'}
            </strong>
            <div className="starter-examples">
              {STARTERS.map(item => <button
                key={item.label}
                type="button"
                disabled={blocked !== '' || !projectId}
                title={blocked || undefined}
                onClick={() => void submit(item.label, [], item.intent)}
              >{item.label}</button>)}
            </div>
            {blocked !== '' && <p className="helper is-error">{blocked}</p>}
          </div>
        : <div className="run-stream">
            {messages.map(message => <RunStep
              key={message.message_id}
              message={message}
              chapterLabel={messageChapters[message.message_id] === chapter.contextChapterId
                ? currentChapterLabel
                : null}
              confirmed={confirmedRequests}
              onConfirm={async requestId => {
                try {
                  await confirmAction(requestId);
                  setConfirmedRequests(current => new Set([...current, requestId]));
                  const result = await executeAction(requestId);
                  report(
                    result.status === 'completed' ? '操作已执行。' : result.error ?? '操作失败。',
                    result.status !== 'completed',
                  );
                  if (session) setMessages(await listMessages(session.session_id));
                } catch (error) {
                  report(error instanceof Error ? error.message : '确认操作失败。', true);
                }
              }}
              onReject={async requestId => {
                try {
                  await rejectAction(requestId);
                  report('已拒绝该操作。');
                } catch (error) {
                  report(error instanceof Error ? error.message : '拒绝操作失败。', true);
                }
              }}
              onEdit={content => setComposerSeed({ content, tags: [] })}
            />)}
          </div>}
    </div>

    {/* 回执一行等宽小字。后端不返回 token 与费用就如实说不可用。 */}
    <p className="receipt">
      {runState !== null && <span>{RUN_STATES[runState].glyph} {RUN_STATES[runState].label}</span>}
      <span>待确认 {pendingCount}</span>
      <span>token 与费用暂不可用</span>
    </p>

    {notice !== '' && <p
      className={isError ? 'op-error' : 'hint'}
      role={isError ? 'alert' : 'status'}
      style={{ padding: '0 var(--s2)' }}
    >{notice}</p>}

    <ContextBar onOpenDetail={onOpenContext} />

    <Composer
      context={chapter.context}
      hasSelection={hasSelection}
      running={runState === 'thinking' || runState === 'streaming' || runState === 'tool'}
      blockedReason={blocked}
      onSend={submit}
      onStop={stop}
      seed={composerSeed}
      onSeedConsumed={() => setComposerSeed(null)}
    />
  </div>;
}

/** 运行流的一行。一条消息就是一步。 */
function RunStep({ message, chapterLabel, confirmed, onConfirm, onReject, onEdit }: {
  message: ChatMessage;
  chapterLabel: string | null;
  confirmed: Set<string>;
  onConfirm: (requestId: string) => Promise<void>;
  onReject: (requestId: string) => Promise<void>;
  onEdit: (content: string) => void;
}) {
  const pendingCards = message.cards.filter(card => typeof card.request_id === 'string');
  const hasPending = pendingCards.some(
    card => !confirmed.has(card.request_id as string),
  );
  const stateClass = message.role === 'user' ? 'is-user' : hasPending ? 'is-needs' : '';

  const proposals: Proposal[] = message.cards.map(card => ({
    id: `${message.message_id}-${card.title}`,
    title: card.title,
    body: card.note ?? message.content,
    segments: [],
    basis: null,
    requestId: typeof card.request_id === 'string' ? card.request_id : null,
    impact: null,
    cost: null,
  }));

  return <article className={`run-step ${stateClass}`}>
    <span className="step-dot" aria-hidden="true" />
    <div className="step-head">
      <span className="step-role">
        {message.role === 'user' ? '你' : message.role === 'system' ? '系统' : '编辑部'}
      </span>
      {hasPending && <span className="tag tag-accent">等你拍板</span>}
      {chapterLabel !== null && <span className="step-chapter">{chapterLabel}</span>}
    </div>

    {message.cards.length === 0 && <p className="step-body">{message.content}</p>}

    {proposals.map(proposal => <ProposalCard
      key={proposal.id}
      proposal={proposal}
      confirmed={proposal.requestId !== null && confirmed.has(proposal.requestId)}
      onAccept={() => { if (proposal.requestId !== null) void onConfirm(proposal.requestId); }}
      onReject={() => { if (proposal.requestId !== null) void onReject(proposal.requestId); }}
      onAcceptSegment={() => {
        if (proposal.requestId !== null) void onConfirm(proposal.requestId);
      }}
      onEdit={() => onEdit(proposal.body)}
    />)}
  </article>;
}
