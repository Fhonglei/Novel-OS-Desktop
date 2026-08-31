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

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { Composer, type SendIntent } from '@/features/dock/Composer';
import { ContextBar } from '@/features/dock/ContextBar';
import { ProposalCard, type Proposal } from '@/features/dock/ProposalCard';
import { RUN_STATES, type RunState } from '@/features/dock/runStates';
import {
  confirmAction, createSession, deleteSession, executeAction,
  listMessages, listSessions, rejectAction, streamMessage,
} from '@/services/chatClient';
import type { MessageSendResponse } from '@/types/chat';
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
  /**
   * 选区偏移。润色/重写卡的契约要 `span_start`/`span_end`，光知道
   * 「有没有选区」造不出合法 payload。
   *
   * 与 `hasSelection` 并存而不是合并：那个布尔在没有选区时也要用来禁用
   * 「选区」提及项，合并成可空对象会让每个用点都要先判空。
   */
  selection: { start: number; end: number } | null;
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
  projectId, readiness, consented, providerType, hasSelection, selection,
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
  /**
   * 正在流式显示的那段字。
   *
   * **它不是消息**，只是一个临时气泡：流一结束就清空，界面回到按
   * `messages` 渲染。这条纪律来自审计 P0-1 —— 把攒下来的文本追加进
   * `messages`，就会与随后 `listMessages()` 读回来的同一条回复并存，
   * 于是每条回复显示两次。
   */
  const [streamingText, setStreamingText] = useState('');
  /** 用于中断进行中的流。停止按钮要真的能停，不能只改本地状态。 */
  const abortRef = useRef<AbortController | null>(null);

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
      /*
        章节与选区一并发过去：后端造审校/润色/重写/Canon 确认卡时要它们，
        缺了就只能造出违反自身契约的空 payload（见 chatClient.sendMessage）。

        章节取 `contextChapterId` 而不是 `displayChapterId`：钉住上下文后纸面
        可以切到别的章，而这次请求的对象应当是被钉住的那一章——否则用户钉了
        第 3 章、翻到第 9 章问「审一下这章」，审的会是第 9 章。
      */
      /*
        档位作为 `requestedAction` 单独发，不再塞进 `tags`。

        原先发的是 `intent:${intent}`，而 tags 的去向是 Lorebook 按标签检索 ——
        档位到不了意图分发那一层，于是「写正文」这个档位其实决定不了任何事：
        写不写正文全凭这句话的措辞。一个看起来能决定行为的控件决定不了行为，
        比没有这个控件更糟。
      */
      /*
        流式接收。`delta` 只喂那个临时气泡，`done` 才是事实。

        这里刻意**不**把攒起来的文本写进 `messages`：那正是审计 P0-1 的
        形状（流式气泡与持久化历史各渲染一遍，每条回复显示两次）。
        收到 done 之后丢掉气泡、整体替换历史。
      */
      const controller = new AbortController();
      abortRef.current = controller;
      setStreamingText('');
      let result: MessageSendResponse | null = null;
      let failure = '';

      await streamMessage(
        target.session_id, content, tags,
        event => {
          if (event.type === 'delta') {
            setRunState('streaming');
            setStreamingText(current => current + event.text);
          } else if (event.type === 'done') {
            result = event.result;
          } else {
            failure = event.error;
          }
        },
        {
          ...(chapter.contextChapterId ? { chapter_id: chapter.contextChapterId } : {}),
          ...(selection ? { span_start: selection.start, span_end: selection.end } : {}),
        },
        intent,
        controller.signal,
      );

      abortRef.current = null;
      setStreamingText('');

      if (result === null) {
        /*
          没有 done：后端没有落 assistant 消息，这一轮不算发出去。
          返回 false 让输入框保留用户打的字（他要么重发，要么改一改）。
        */
        report(failure || '生成中断，这一轮没有存入历史，输入内容已保留。', true);
        setRunState('failed');
        return false;
      }

      const settled: MessageSendResponse = result;
      const updated = await listMessages(target.session_id);
      setMessages(updated);
      setMessageChapters(current => ({
        ...current,
        [settled.message_id]: chapter.contextChapterId,
      }));
      if (settled.needs_clarification && settled.clarifying_question) {
        setMessages(current => [...current, {
          message_id: `system-${settled.message_id}`, role: 'system',
          content: settled.clarifying_question ?? '', cards: [],
        }]);
        report('意图不明确，请先回答系统反问；不会自动执行任何操作卡。');
        setRunState('awaiting-input');
        return true;
      }
      report('');
      setRunState('succeeded');
      return true;
    } catch (error) {
      abortRef.current = null;
      setStreamingText('');
      /*
       * 用户按了停止：那是他自己的动作，不是失败。`stop()` 已经把状态与
       * 提示写好了，这里再报一次会把它盖成红色的「发送失败」。
       */
      if (error instanceof DOMException && error.name === 'AbortError') return false;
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
   * 现在它真的能停：流式是一次进行中的请求，abort 掉连接就中断了生成。
   * 后端那一轮不会落 assistant 消息（落库在流的末尾），所以中断之后
   * 历史里不会留下半截回复。
   *
   * 非流式的那条路（模型未标记支持流式时的回退）仍然停不掉：那是一次
   * 同步调用，abort 只断本地等待，上游那一次生成会跑完。如实说明，
   * 不假装停住了。
   */
  function stop() {
    const inflight = abortRef.current;
    abortRef.current = null;
    setStreamingText('');
    setRunState('stopped');
    if (inflight === null) {
      report('当前没有进行中的生成。');
      return;
    }
    inflight.abort();
    report('已停止生成。这一轮没有存入历史。');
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

    {/*
      这个弹出菜单里的钮**刻意不转** `.btn` 那套（其余各处已统一到它）：
      容器是 `flex-direction:column` 的竖向菜单，而 `.btn` 带
      `justify-content:center`，套上去会把菜单项文字居中——菜单项该左对齐。
      裸 `button` 与 `.btn-danger` 同为 26px，这一组内部本来就是齐的。
    */}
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
      {/* 内联在文字流里的钮保持 `.btn-quiet`：`.btn` 是 34px 的块级片，
          塞进 `<p class="hint">` 会把这行的行高顶开。 */}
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
      {/* 流式气泡也算「有内容」：第一句话就流式时，`messages` 还是空的，
          光看它会把起手示例留在屏幕上，正在生成的字反而没有地方显示。 */}
      {session === null || (messages.length === 0 && streamingText === '')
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
            {/*
              正在生成的那段字。**不在 `messages` 里**，所以流一结束它就消失，
              随后由持久化历史接管显示 —— 同一条回复只会有一个来源。

              `aria-live="polite"` 而不是 `assertive`：逐字追加会触发大量
              更新，assertive 会让读屏软件打断自己上一句，读出来是一串
              被截断的碎片。
            */}
            {streamingText !== '' && <article
              className="run-step"
              aria-live="polite"
              aria-busy="true"
            >
              <span className="step-dot" aria-hidden="true" />
              <div className="step-head">
                <span className="step-role">编辑部</span>
              </div>
              <p className="step-body">{streamingText}</p>
            </article>}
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
    //: 卡片自己的说明。没有 note 时留空，**不再回落到 message.content** ——
    //: 回复正文已经在卡片上方渲染了（见下方注释），再灌进卡片就是同一段话
    //: 出现两次。
    body: card.note ?? '',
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

    {/*
      回复正文只要非空就渲染，**不再因为「有卡片」而藏起来**。

      原先的条件是 `cards.length === 0`。那在当时说得通：带卡片的回复正文
      都是「要围绕这个话题生成几个剧情方向吗？」这类问句，跟卡片标题重复，
      藏掉更干净。

      但「讨论剧情」现在回的是实质意见（后端迁移 019 起，讨论不再被确认闸门
      挡住——讨论是只读的，规格 4.2），同时仍带一张「存成 Candidate」的卡。
      继续藏就等于把用户要的那段话藏进卡片里：他问「这一章的冲突怎么写」，
      看到的却只是一个按钮。
    */}
    {message.content.trim() !== '' && <p className="step-body">{message.content}</p>}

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
