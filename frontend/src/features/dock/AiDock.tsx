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
import { isRunActive, RUN_STATES, type RunState } from '@/features/dock/runStates';
import {
  confirmAction, createSession, deleteSession, executeAction,
  listMessages, listSessions, rejectAction, streamMessage, structureMessage,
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
  /*
    原先这里写「按大纲写下一段」，配 `intent: 'prose'`。

    16 个意图里**没有「续写下一段」**（见 `schemas/chat.py::IntentType`）：
    这句话只会落到 `start_chapter_creation`（给一张向导卡）或 `unknown`
    （反问）。也就是说这个示例承诺了一件系统做不到的事，而它是新用户最可能
    先点的那个——第一次点击就得到一个「不是我要的东西」。

    换成如实描述会发生什么的说法。整章生成走向导那条链是刻意的
    （规格 18.3：不允许一键黑盒生成后直接入库）。
  */
  { label: '开始写这一章', intent: 'prose' },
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
  /**
   * 打开章节生成向导，并把当前章切到 `chapterId`。
   *
   * 只有 `open_chapter_wizard` 那张卡会调它。这张卡**没有 request_id**
   * （`CARD_TO_ACTION` 里它映射 `None`：确认动作发生在向导里，
   * 规格 18.3 不允许一键黑盒生成后直接入库），所以它不能走审批钮那条路，
   * 必须靠 `card_type` 分派——而这个分派原先整个不存在，那张卡是个死钮。
   */
  onOpenWizard: (chapterId: string) => void;
  /**
   * 打开设定库并定位到某个角色。`view_character` 卡用。
   *
   * `assetId` 是卡片的 `target_id`。`BibleOverlay` 按它单取一次详情，
   * 所以不必等中栏把那一页列表拉出来——目标未必在第一页。
   *
   * 传 null 表示只跳到角色分类：卡片契约要求 `target_id` 非空
   * （min_length=1），所以这只会出现在极旧的历史消息上。
   */
  onOpenCharacters: (assetId: string | null) => void;
}

export function AiDock({
  projectId, readiness, consented, providerType, hasSelection, selection,
  seed, onSeedConsumed, onPendingCountChange, onOpenSettings, onOpenContext,
  onOpenWizard, onOpenCharacters,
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
  /** ⋯ 菜单的锚。菜单挂在它下面，不用魔数 top。 */
  const menuAnchorRef = useRef<HTMLDivElement | null>(null);

  const needsConsent = requiresCloudConsent(providerType);
  const blocked = !readiness?.ready
    ? `需要先绑定必需槽位：${readiness?.unbound_required_slots.join('、') ?? '未读取'}`
    : needsConsent && !consented ? '请先在设置中同意云端传输告知。' : '';

  const report = useCallback((message: string, failed = false) => {
    setNotice(message);
    setIsError(failed);
  }, []);

  /*
    点菜单外面或按 Esc 就关掉。

    原先只能靠再点一次 ⋯ 关闭——而这个菜单浮在会话列表上面，
    于是「想选另一段会话」得先想起来去关菜单。菜单盖住的正好是
    用户下一步要点的东西，这是最糟的一种。
  */
  useEffect(() => {
    if (!menuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!menuAnchorRef.current?.contains(event.target as Node)) setMenuOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenuOpen(false);
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [menuOpen]);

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
        档位到不了意图分发那一层，于是「派活」这个档位其实决定不了任何事：
        写不写全凭这句话的措辞。一个看起来能决定行为的控件决定不了行为，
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

  /*
    ⋯ 菜单的内容。

    这里的钮**刻意不转** `.btn` 那套（其余各处已统一到它）：容器是
    `flex-direction:column` 的竖向菜单，而 `.btn` 带 `justify-content:center`，
    套上去会把菜单项文字居中——菜单项该左对齐。裸 `button` 与 `.btn-danger`
    同为 26px，这一组内部本来就是齐的。
  */
  const menuItems = <>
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
  </>;

  const running = isRunActive(runState);

  return <div className="dock">
    {/*
      不用 `.dock-head`：外壳已经用它承载五态标签。这里是助手自己的工具行
      （会话 + 更多），做成次级栏头，避免两个 45px 高的栏头把对话区挤没。
    */}
    <div className="dock-subhead">
      <span className="tree-head-title">AI 助手</span>
      <button
        type="button"
        className="btn small"
        onClick={() => void start()}
        disabled={!projectId}
      >新建会话</button>
      {/*
        ⋯ 与它的菜单包在同一个定位锚里。

        原先菜单用的是 `top: 68` 这个魔数——`.status-popover` 本来是给顶栏写的
        （`top: calc(var(--nav-h) + 2px)`），搬到这里只能靠手调数字对齐，
        而且 `position: absolute` 找的是更外层的定位祖先，栏高一变就错位。
        锚在这里之后位置由布局决定，同时「点外面关闭」也有了判定范围。
      */}
      <div className="dock-menu-anchor" ref={menuAnchorRef}>
        {/* 清空与导出收进 ⋯ 菜单。清空是破坏性动作，不该一直亮着。 */}
        <button
          type="button"
          className="btn-icon"
          aria-label="更多操作"
          aria-expanded={menuOpen}
          onClick={() => setMenuOpen(!menuOpen)}
        >⋯</button>
        {/*
          刻意**不**加 `role="menu"` / `role="menuitem"`：那套 role 意味着
          方向键导航，而这里没有实现——读屏会宣告成菜单、用户按方向键却没反应，
          比不加更糟。而且这层里还有一行说明文字（`<p class="hint">`），
          它不是合法的 menuitem。它就是一个浮层加几个按钮，如实这么标。
        */}
        {menuOpen && <div className="dock-menu">{menuItems}</div>}
      </div>
    </div>

    {/*
      会话行显示标题。原先这里写死「会话」两个字，于是列表里每一行长得
      一模一样、只有时间戳不同——有三段对话时就分不清哪段在说什么，
      而 `chat_sessions.title` 那一列从迁移 006 起一直存在、没人用。

      标题由后端用第一句话起名。老会话（自动起名之前建的）标题是 NULL，
      回落成「未命名会话」而不是「会话」：前者说明「它就是没名字」，
      后者看起来像所有会话都叫这个。
    */}
    {sessions.length > 0 && <div className="session-rail">
      {sessions.map(item => {
        const name = (item.title ?? '').trim() || '未命名会话';
        return <button
          type="button"
          className={`session-row ${session?.session_id === item.session_id ? 'is-active' : ''}`}
          key={item.session_id}
          aria-current={session?.session_id === item.session_id ? 'true' : undefined}
          // 标题被截断时鼠标悬停能看全，同时给出时间——列表里只显示日期时分。
          title={`${name}\n${item.created_at.slice(0, 16).replace('T', ' ')}`}
          onClick={() => void choose(item)}
        >
          <span className="session-name">{name}</span>
          <span className="session-time">{item.created_at.slice(5, 16)}</span>
        </button>;
      })}
    </div>}

    {running && runState !== null && <div className="dock-run" role="status">
      {/*
        点不拼状态类：这一条只在运行中出现，语义就是「机器正在跑」。
        失败 / 等待审批走回执行，不走这里。
      */}
      <span className="dock-run-dot" aria-hidden="true" />
      <span className="dock-run-label">{RUN_STATES[runState].label}</span>
      {/*
        停止在栏头再放一次：Composer 里也有，但滚动对话时输入区可能被键盘
        顶出视口。运行中必须随时能停（token 按量计费），不能只靠滚到底。
        aria-label 写成「停止生成」，与输入区那个「停止」区分开，避免
        getByRole({name:'停止'}) 命中两个。
      */}
      <button
        type="button"
        className="btn danger small"
        aria-label="停止生成"
        onClick={stop}
      >停止</button>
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
            {/*
              拦截提示旁边必须有能点的东西。

              原先这里只有一行红字「请先在设置中同意云端传输告知」——说清了原因，
              却没给去处：右坞四个建议钮加发送钮全禁用，用户看着一句正确的话却
              不知道往哪走。而 `onOpenSettings` 早就传进来了，只是那个入口藏在
              ⋯ 菜单里的一行 hint 里，得先想到去开菜单。

              两种拦截成因（槽位未绑定 / 未同意云端传输）的落点都在设置面板，
              所以一个钮就够，不必按成因分叉。
            */}
            {blocked !== '' && <p className="helper is-error">
              {blocked}
              <button type="button" className="btn-quiet" onClick={onOpenSettings}>
                去设置
              </button>
            </p>}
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
              onStructure={async messageId => {
                try {
                  await structureMessage(messageId);
                  if (session) setMessages(await listMessages(session.session_id));
                  report('已整理为待确认的设定提案。');
                } catch (error) {
                  report(error instanceof Error ? error.message : '整理设定失败。', true);
                }
              }}
              onOpenWizard={onOpenWizard}
              onOpenCharacters={onOpenCharacters}
            />)}
            {/*
              正在生成的那段字。**不在 `messages` 里**，所以流一结束它就消失，
              随后由持久化历史接管显示 —— 同一条回复只会有一个来源。

              `aria-live="polite"` 而不是 `assertive`：逐字追加会触发大量
              更新，assertive 会让读屏软件打断自己上一句，读出来是一串
              被截断的碎片。
            */}
            {streamingText !== '' && <article
              className="run-step is-live"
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
      running={running}
      blockedReason={blocked}
      onOpenSettings={onOpenSettings}
      onSend={submit}
      onStop={stop}
      seed={composerSeed}
      onSeedConsumed={() => setComposerSeed(null)}
    />
  </div>;
}

/** 运行流的一行。一条消息就是一步。 */
function RunStep({
  message, chapterLabel, confirmed, onConfirm, onReject, onEdit, onStructure,
  onOpenWizard, onOpenCharacters,
}: {
  message: ChatMessage;
  chapterLabel: string | null;
  confirmed: Set<string>;
  onConfirm: (requestId: string) => Promise<void>;
  onReject: (requestId: string) => Promise<void>;
  onEdit: (content: string) => void;
  onStructure: (messageId: string) => Promise<void>;
  onOpenWizard: (chapterId: string) => void;
  onOpenCharacters: (assetId: string | null) => void;
}) {
  const pendingCards = message.cards.filter(card => typeof card.request_id === 'string');
  const hasPending = pendingCards.some(
    card => !confirmed.has(card.request_id as string),
  );
  const stateClass = message.role === 'user' ? 'is-user' : hasPending ? 'is-needs' : '';

  /*
    跳转卡从提案里分出来。

    `ProposalCard` 的语义是「接受 / 拒绝」，而跳转没有可拒绝的东西——
    「拒绝进入向导」不是一个动作，用户不想去就不点。原先它们跟提案混在一起
    渲染，两个按钮还都是灰的（这些卡没有 request_id），看起来像坏了。

    按 `card_type` 分派：这是前端第一处真正读这个字段的地方。
    `CARD_TO_ACTION` 里映射 `None` 的卡都归这里——它们拿不到 request_id，
    留在提案里必然是死钮。
  */
  const jumpCards = message.cards.filter(card => isJumpCard(card.card_type));
  const proposals: Proposal[] = message.cards
    .filter(card => !isJumpCard(card.card_type))
    .map(card => ({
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

    {/*
      这不是「保存」按钮：点它只请后端把**这条 AI 回复**拆成待确认的设定卡。
      后面仍要先批准卡片，再在设定库批准 candidate；所以不因来源是 AI 就绕过
      双重确认闸门（最高原则 17）。用户自己的话已有 `input_setting` 通路，
      不显示入口，避免两条等价路径的语义漂移。

      无正文的 assistant 消息（例如某些旧系统提示）没有可整理的文本，后端会
      400；前端提前不画这个按钮，让无效操作不成为用户可见的选择。

      裸 `.btn` 就是次要档：这套按钮只有 primary / subtle / danger 三个变体，
      没有 `secondary`。写了它不报错，只是那个类名永远没样式——样式守卫会红。
    */}
    {message.role === 'assistant' && message.content.trim() !== '' && <div className="step-jump">
      <button
        type="button"
        className="btn small"
        onClick={() => { void onStructure(message.message_id); }}
      >整理为设定</button>
    </div>}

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

    {/*
      跳转按钮。

      向导卡的 `chapter_id` 由后端 `_open_wizard_card()` 填好——它解析不到
      目标章节时**根本不发这张卡**（改在回复正文里说清要先建章），所以这里
      拿不到 id 的情况只会出现在旧消息上：改动之前落库的卡 payload 是 `{}`。
      对那些卡置灰并说明，而不是渲染一个点了没反应的钮。

      角色卡带的是 `target_id`（契约里 min_length=1）。它即使缺了也照样可点，
      只是落到角色分类而不是那一条——去到列表仍然有用，不像向导卡那样
      没有章号就无事可做。
    */}
    {jumpCards.map((card, index) => {
      const wizard = card.card_type === 'open_chapter_wizard';
      const target = typeof card.chapter_id === 'string' ? card.chapter_id : null;
      const assetId = typeof card.target_id === 'string' ? card.target_id : null;
      const dead = wizard && target === null;
      return <div className="step-jump" key={`${message.message_id}-jump-${index}`}>
        <button
          type="button"
          className="btn primary small"
          disabled={dead}
          title={dead
            ? '这条历史消息里没有记下目标章节。请重新说一次要写第几章。'
            : undefined}
          onClick={() => {
            if (wizard) { if (target !== null) onOpenWizard(target); }
            else onOpenCharacters(assetId);
          }}
        >{card.title}</button>
      </div>;
    })}
  </article>;
}

/**
 * 这张卡是「跳过去」而不是「等审批」吗。
 *
 * 与后端 `CARD_TO_ACTION` 里映射 `None` 的那几张对应。两处是两份手写清单，
 * 漂移由 `backend/tests/test_seam_guards.py` 的接缝守卫钉住：那里遍历
 * `CARD_TO_ACTION`，要求每张无动作卡的字面量都出现在前端的分派语境里。
 *
 * `open_related_chapter` 不在这里，因为它**没有生产者**：章节查询目前返回
 * `chapter_number` 而不是 `chapter_id`，构造不出合法的卡（见后端
 * `_cards_for_query_result` 的说明）。等它有生产者时要同时加到这里。
 */
function isJumpCard(cardType: string): boolean {
  return cardType === 'open_chapter_wizard' || cardType === 'view_character';
}
