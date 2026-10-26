import { displayTime } from '@/utils/displayTime';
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

import { gateIntercept } from '@/components/InterceptBar';
import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { Composer, type SendIntent } from '@/features/dock/Composer';
import { WorkspaceSteps, WorkspaceAttachment } from '@/features/dock/WorkspaceSteps';
import { WorkspaceTasks } from '@/features/dock/WorkspaceTasks';
import { createAssistantTask, controlAssistantTask, type AssistantTask } from '@/services/workspaceAssistantClient';
import type { NavigateWorkspace } from '@/services/workspaceCommandClient';
import { ContextBar } from '@/features/dock/ContextBar';
import { ProposalCard, proposalFromCard } from '@/features/dock/ProposalCard';
import { isRunActive, RUN_STATES, type RunState } from '@/features/dock/runStates';
import {
  cancelAgenticMessage, confirmAction, createSession, deleteSession, editAction, executeAction,
  listMessages, listSessions, rejectAction, sendMessageAgentic, streamMessage,
  structureMessage,
} from '@/services/chatClient';
import type { MessageSendResponse } from '@/types/chat';
import type { ActionCard, ChatMessage, ChatMessageFocus, ChatSession, ClarifyingOption } from '@/types/chat';
import type { ProviderType, ReadinessReport } from '@/types/models';
import type { SettingsFocus } from '@/types/ui';

/**
 * 工具名 → 给用户看的中文说法。
 *
 * ## 为什么要有这张表
 *
 * 直接显示 `read_settings`、`propose_settings` 等于把内部标识摆给作者看。
 * 而这一行提示的用处恰恰是让他判断「AI 有没有真的去查」——用他看得懂的
 * 词说出来才有这个用处。
 *
 * 表里没有的名字原样显示：那说明后端加了工具而这里没跟上，露出原名比
 * 显示「未知操作」更好排查。
 */
const TOOL_LABELS: Record<string, string> = {
  list_delegations: '查看专业 Agent 与子任务',
  delegate_agent: '委派专业 Agent',
  inspect_delegation: '核对子任务成果',
  update_plan: '更新任务计划',
  discover_operations: '查找功能',
  read_workspace: '读取工作台',
  execute_operation: '执行操作',
  open_workspace_view: '打开页面',
  read_project_info: '看了本书信息',
  read_settings: '查了现有设定',
  read_outline: '看了大纲',
  read_chapter: '读了正文',
  read_redlines: '查了红线',
  read_foreshadows: '查了伏笔',
  search_project: '检索了全书',
  ask_user: '问了你',
  propose_settings: '整理出设定',
};

/**
 * 把这次用过的工具压成一句话。
 *
 * 去重并保序：模型常常连续调同一个读取工具两次（第一次不够）。
 * 「查了现有设定、查了现有设定」读起来像出了 bug。
 */
function describeTools(tools: string[]): string {
  const seen: string[] = [];
  for (const tool of tools) {
    const label = TOOL_LABELS[tool] ?? tool;
    if (!seen.includes(label)) seen.push(label);
  }
  return seen.join('、');
}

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
  { label: '开始写这一章', intent: 'workflow' },
  { label: '检查这段有没有 AI 味', intent: 'answer' },
  { label: '这一章和前情有没有矛盾', intent: 'answer' },
];

interface Props {
  projectId: string;
  readiness: ReadinessReport | null;
  consented: boolean;
  providerType: ProviderType | null;
  activeModelName?: string | null;
  /** 当前选区。@提及的「选区」项与选中即问都要它。 */
  hasSelection: boolean;
  /**
   * 选区偏移使用 Python Unicode 码点，由 ProseSurface 输出时转换。
   * 润色/重写卡的契约要 `span_start`/`span_end`，光知道
   * 「有没有选区」造不出合法 payload。
   *
   * 与 `hasSelection` 并存而不是合并：那个布尔在没有选区时也要用来禁用
   * 「选区」提及项，合并成可空对象会让每个用点都要先判空。
   */
  selection: { start: number; end: number; text?: string; chapterId?: string } | null;
  /** 选中即问送进来的种子内容。 */
  seed: { content: string; tags: string[] } | null;
  onSeedConsumed: () => void;
  /** 待确认数量变化时通知状态线。 */
  onPendingCountChange: (count: number) => void;
  /**
   * 打开设置，并落在指定控件上。
   *
   * 收 `SettingsFocus` 而不是裸的 `() => void`：拦截提示的落点必须跟着
   * 拦截成因走——缺授权去同意区段，缺绑定去模型路由页。只把设置打开
   * 会把用户丢在模型管理页，而同意钮在整屏最底部（缺陷 B2）。
   * 没有特定目标时传 `null`（⋯ 菜单里那条「去设置」就是这一档）。
   */
  onOpenSettings: (focus: SettingsFocus | null) => void;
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
  onActionResult?: (result: Record<string, unknown>) => void;
  onNavigate?: NavigateWorkspace;
}

export function AiDock({
  projectId, readiness, consented, providerType, activeModelName, hasSelection, selection,
  seed, onSeedConsumed, onPendingCountChange, onOpenSettings, onOpenContext,
  onOpenWizard, onOpenCharacters, onActionResult, onNavigate,
}: Props) {
  const chapter = useChapterContext();
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [session, setSession] = useState<ChatSession | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [actionStates, setActionStates] = useState<Record<string, Partial<ActionCard>>>({});
  const [notice, setNotice] = useState('');
  const [isError, setIsError] = useState(false);
  const [runState, setRunState] = useState<RunState | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [composerSeed, setComposerSeed] = useState<{ content: string; tags: string[]; intent?: SendIntent } | null>(null);
  /**
   * 每条消息发出时所在的章节。会话是项目级的，章节是消息级的。
   *
   * 本轮发出的消息记在这里；**历史消息的归属来自后端**
   * （`context_chapter_id`，由 chat_messages.packet_id JOIN context_packets
   * 得来）。原先只有这份内存映射，刷新或换会话后历史消息的章节标签集体消失
   * ——标签不显示不会张冠李戴，但「这句话是对哪一章说的」是读旧对话时的关键
   * 线索，尤其在同一个会话里跨了好几章之后。
   */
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
  const [stopping, setStopping] = useState(false);
  const [assistantTask, setAssistantTask] = useState<AssistantTask | null>(null);
  const [taskRefresh, setTaskRefresh] = useState(0);
  const taskRequest = useRef<{ signature: string; id: string } | null>(null);
  const effectiveSelection = selection && (!selection.chapterId || selection.chapterId === chapter.contextChapterId)
    ? selection : null;
  /**
   * 助手模式：让 AI 自己查设定、提问、提交提案（后端 `POST .../agentic`）。
   *
   * 默认开。这是这个功能存在的理由——关掉它就退回「分类 → 按意图挑分支」，
   * 而那条路模型拿不到项目数据。留开关是因为两条路的产出形状不同，
   * 出问题时要能对照（也因为工具循环一次最多六轮，比单次调用慢）。
   */
  const [agenticMode, setAgenticMode] = useState(true);
  /**
   * AI 正在等你回答的那个问题。
   *
   * ## 为什么是 state 而不是消息的一部分
   *
   * 选项**不落库**（见后端 `ToolOutcome.AWAITING_ANSWER` 的说明）：它们是
   * 当轮的输入辅助，不是待执行的操作。问题正文已经在消息里，所以刷新之后
   * 用户仍看得到问题，只是按钮没了——他可以自己打字回答。
   *
   * 这与操作卡刻意不同：那些必须落库，丢了会出现死钮或凭空消失的提案。
   */
  const [pendingAsk, setPendingAsk] = useState<{
    messageId: string; question: string; options: ClarifyingOption[];
    intent: SendIntent; tags: string[]; focus: ChatMessageFocus;
  } | null>(null);
  /** 用于中断进行中的流。停止按钮要真的能停，不能只改本地状态。 */
  const abortRef = useRef<AbortController | null>(null);
  const agenticTurnRef = useRef<{ sessionId: string; turnId: string; cancelled: boolean } | null>(null);
  const sendGateRef = useRef(false);
  const sessionRequestRef = useRef(0);
  const activeSessionRef = useRef<string | null>(null);
  const [messagesLoading, setMessagesLoading] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [uploading, setUploading] = useState(false);
  /** ⋯ 菜单的锚。菜单挂在它下面，不用魔数 top。 */
  const menuAnchorRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => () => {
    ++sessionRequestRef.current;
    const turn = agenticTurnRef.current;
    if (turn && !turn.cancelled) {
      void cancelAgenticMessage(turn.sessionId, turn.turnId).catch(() => {});
    }
    abortRef.current?.abort();
  }, []);

  const conversationReadiness = readiness?.operations?.conversation;
  const needsConsent = conversationReadiness?.requires_cloud_consent ?? requiresCloudConsent(providerType);
  const intercept = conversationReadiness && !conversationReadiness.ready
    ? { reason: conversationReadiness.issues.join(' ') || '对话模型尚不可用。', focus: 'assignment' as const }
    : gateIntercept({
    readiness, needsConsent, consented, checkModelReadiness: false,
    slotPrefix: '需要先绑定必需槽位：',
  });
  const blocked = intercept?.reason ?? '';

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
    let disposed = false;
    ++sessionRequestRef.current;
    activeSessionRef.current = null;
    setSessions([]); setSession(null); setMessages([]); setAssistantTask(null); setRunState(null);
    if (!projectId) return;
    void listSessions(projectId, 'chat').then(items => {
      if (disposed) return;
      setSessions(items);
      let selected: string | null = null;
      try { selected = localStorage.getItem(`novel-os.chat-session.${projectId}`); } catch { /* 历史列表仍可手动打开。 */ }
      const previous = items.find(item => item.session_id === selected);
      if (previous && !activeSessionRef.current) void choose(previous);
    }).catch(error => { if (!disposed) report(error instanceof Error ? error.message : '读取会话列表失败。', true); });
    return () => { disposed = true; ++sessionRequestRef.current; };
  }, [projectId, report]);

  useEffect(() => {
    if (seed !== null) { setComposerSeed(seed); onSeedConsumed(); }
  }, [seed, onSeedConsumed]);

  const pendingCount = useMemo(() => new Set(messages.flatMap(message => message.cards.filter(card =>
    typeof card.request_id === 'string'
    && (actionStates[card.request_id]?.request_status ?? card.request_status ?? 'pending') === 'pending',
  ).map(card => card.request_id))).size, [messages, actionStates]);

  useEffect(() => { onPendingCountChange(pendingCount); }, [pendingCount, onPendingCountChange]);

  async function choose(next: ChatSession) {
    // 先落选中态：会话选择必须立即生效，否则输入框会在消息加载完成前
    // 一直处于「未选会话」的禁用状态。
    setSession(next);
    activeSessionRef.current = next.session_id;
    setAssistantTask(null); setRunState(null); setActionStates({});
    try { localStorage.setItem(`novel-os.chat-session.${projectId}`, next.session_id); } catch { /* 不影响服务端任务持久化。 */ }
    const request = ++sessionRequestRef.current;
    setMessages([]);
    setPendingAsk(null);
    setMessagesLoading(true);
    setHistoryOpen(false);
    report('');
    try {
      const loaded = await listMessages(next.session_id);
      if (request !== sessionRequestRef.current) return;
      setMessages(loaded);
    } catch (error) {
      if (request !== sessionRequestRef.current) return;
      setMessages([]);
      report(error instanceof Error ? error.message : '读取会话消息失败。', true);
    } finally {
      if (request === sessionRequestRef.current) setMessagesLoading(false);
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
   * 助手模式的发送：一次请求，AI 自己查、自己问、自己提交提案。
   *
   * ## 为什么不流式
   *
   * 工具循环里模型的产出多数是工具调用，逐字推没有意义（用户看到的会是
   * 一串 JSON 参数）。真正该让用户看到进度的是「它在查什么」，而那要等
   * 一轮结束才知道。所以这条路一次返回，用 `tools_used` 事后说明它查了什么。
   *
   * ## 五种停止原因各自要做什么
   *
   * 这个分派是这条路的核心。漏一种的表现是「界面停在思考中」或者更糟——
   * 把不完整的答复当成完整的显示出来。
   */
  async function submitAgentic(
    target: ChatSession, content: string, tags: string[], intent: SendIntent, focus: ChatMessageFocus,
  ): Promise<boolean> {
    if (intent === 'execute' && !await chapter.prepareToLeave()) {
      report('当前正文尚未保存成功，请先处理保存问题再执行任务。', true);
      return false;
    }
    if (intent === 'execute') {
      const signature = JSON.stringify([target.session_id, content, tags, focus]);
      if (taskRequest.current?.signature !== signature) taskRequest.current = { signature, id: crypto.randomUUID() };
      try {
        const result = await createAssistantTask(target.session_id, taskRequest.current.id, content, tags, focus);
        taskRequest.current = null;
        if (activeSessionRef.current !== target.session_id) return true;
        setAssistantTask(result);
        setTaskRefresh(value => value + 1);
        setRunState(result.status === 'running' || result.status === 'pending' ? 'thinking' : result.status === 'completed' ? 'succeeded' : 'awaiting-input');
        // 提交已成功，消息读取失败不能让输入框继续保留并重新创建同一任务。
        void listMessages(target.session_id).then(value => {
          if (activeSessionRef.current === target.session_id) setMessages(value);
        }).catch(() => {});
        report('任务已保存到后台，刷新页面后可以继续查看进度。');
        return true;
      } catch (e) {
        report(e instanceof Error ? e.message : '提交失败，重试会核对原请求。', true);
        return false;
      }
    }
    const controller = new AbortController();
    const turn = { sessionId: target.session_id, turnId: crypto.randomUUID(), cancelled: false };
    abortRef.current = controller;
    agenticTurnRef.current = turn;
    setStopping(false);
    setRunState('thinking');
    try {
      const result = await sendMessageAgentic(target.session_id, content, {
        tags, requested_action: intent === 'answer' ? 'answer' : 'prose', ...focus, turn_id: turn.turnId, signal: controller.signal,
      });

      // 历史是唯一来源：后端已经把 assistant 消息与卡片落库了。
      // 与流式那条同一纪律 —— 不把响应内容自己拼进 messages。
      const updated = await listMessages(target.session_id);
      setMessages(updated);
      if (result.stop_reason === 'cancelled') {
        setRunState('stopped');
        report('服务端已停止本轮后续操作。已完成的操作保留在执行记录中；已启动的后台任务可在任务面板停止。');
        return false;
      }
      setMessageChapters(current => ({
        ...current,
        [result.message_id]: focus.chapter_id ?? '',
      }));

      const steps = result.tools_used.length > 0
        ? `（查了 ${result.rounds} 步：${describeTools(result.tools_used)}）`
        : '';

      if (result.stop_reason === 'awaiting_answer' && result.pending_question) {
        setPendingAsk({
          messageId: result.message_id,
          question: result.pending_question,
          options: result.pending_options,
          intent, tags, focus,
        });
        report(`需要你定一下${steps}`);
        setRunState('awaiting-input');
        return true;
      }

      if (result.stop_reason === 'awaiting_confirmation') {
        report(`有内容等你确认${steps}`);
        setRunState('awaiting-input');
        return true;
      }

      if (result.stop_reason === 'max_rounds') {
        /*
          撞轮数上限：答复基于不完整的信息。

          后端已经在消息正文末尾加了说明，这里再给一条**红色**提示——
          正文里那句话在一段长文末尾容易被跳过，而用户需要知道这个答复
          不完整。两处都说不算重复：一处是记录，一处是当下的警示。
        */
        report(`这次步骤较多，上面的答复可能不完整${steps}`, true);
        setRunState('partial');
        return true;
      }

      if (result.stop_reason === 'cost_limit') {
        // 与撞轮数分开提示：这个要去改配置，那个是拆开问。
        report('达到成本上限，答复可能不完整。可在模型设置里调整上限。', true);
        setRunState('partial');
        return true;
      }

      if (result.stop_reason === 'failed') {
        report('这轮未完成，输入内容已保留，请查看原因后重试。', true);
        setRunState('failed');
        return false;
      }

      report(turn.cancelled ? `回复已在停止生效前完成，请核对上方结果。${steps}` : steps);
      setRunState('succeeded');
      return true;
    } catch (error) {
      if (error instanceof Error && error.name === 'AbortError') return false;
      report(
        error instanceof Error ? error.message : '发送失败，输入内容已保留，可重试。',
        true,
      );
      setRunState('failed');
      return false;
    } finally {
      if (agenticTurnRef.current === turn) {
        agenticTurnRef.current = null;
        abortRef.current = null;
        setStopping(false);
      }
    }
  }

  /**
   * 点了某个选项：把它的 `fills` 当成用户的下一句话发出去。
   *
   * 发的是 `fills` 而不是 `label`——按钮文字发回去模型照样判不出来，
   * 用户点一次转一圈回到同一个问题（见后端 `ClarifyingOption` 的说明）。
   */
  async function chooseOption(option: ClarifyingOption): Promise<void> {
    const previous = pendingAsk;
    setPendingAsk(null);
    await submit(option.fills, previous?.tags ?? [], previous?.intent ?? 'answer', previous?.focus);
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
    focusOverride?: ChatMessageFocus,
  ): Promise<boolean> {
    if (sendGateRef.current || blocked || messagesLoading) return false;
    sendGateRef.current = true;
    try { return await performSubmit(content, tags, intent, focusOverride); }
    finally { sendGateRef.current = false; }
  }

  async function performSubmit(
    content: string, tags: string[], intent: SendIntent,
    focusOverride?: ChatMessageFocus,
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

    /*
      发出新的一句话就清掉上一个待回答的问题。

      不清的后果：用户没点选项、自己打字回答了，而那组按钮还留在界面上。
      他之后再点一下，就会把一句已经过时的回填话术发出去 —— 而界面上没有
      任何迹象表明那组按钮属于上一轮。
    */
    setPendingAsk(null);

    const focus: ChatMessageFocus = focusOverride ?? {
      ...(chapter.contextChapterId ? { chapter_id: chapter.contextChapterId } : {}),
      ...(effectiveSelection ? { span_start: effectiveSelection.start, span_end: effectiveSelection.end } : {}),
      ...(effectiveSelection?.text !== undefined ? { selection_text: effectiveSelection.text } : {}),
    };
    // 写作操作复用完整意图分发；协作提案继续保留工具循环的自主查询与提案能力。
    if (intent === 'execute' || (agenticMode && intent !== 'workflow')) return submitAgentic(target, content, tags, intent, focus);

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
          ...(effectiveSelection ? { span_start: effectiveSelection.start, span_end: effectiveSelection.end } : {}),
        },
        intent === 'answer' ? 'answer' : 'prose',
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
  async function stop() {
    if (assistantTask && assistantTask.session_id === session?.session_id && assistantTask.status === 'running') {
      try {
        const result = await controlAssistantTask(assistantTask.session_id, assistantTask.task_id, 'pause');
        setAssistantTask(result);
        report(result.message ?? '已请求暂停，等待当前步骤结束。');
      } catch (e) { report(e instanceof Error ? e.message : '暂停失败，请重试。', true); }
      return;
    }
    const turn = agenticTurnRef.current;
    if (turn !== null) {
      if (turn.cancelled) return;
      turn.cancelled = true;
      setStopping(true);
      report('已请求停止，正在等待服务端确认。在途模型调用返回后结束，不再继续下一步。');
      try {
        const result = await cancelAgenticMessage(turn.sessionId, turn.turnId);
        if (agenticTurnRef.current !== turn) return;
        if (result.status === 'completed') report('这轮已完成，正在读取最终结果。');
      } catch (error) {
        if (agenticTurnRef.current !== turn) return;
        turn.cancelled = false;
        setStopping(false);
        report(error instanceof Error ? error.message : '停止请求未送达，请重试。', true);
      }
      return;
    }
    const inflight = abortRef.current;
    abortRef.current = null;
    setStreamingText('');
    setRunState('stopped');
    if (inflight === null) {
      report('当前没有进行中的生成。');
      return;
    }
    inflight.abort();
    report('已停止接收回复。已发出的模型调用可能仍在结束，可重新打开会话核对最终记录。');
  }

  const currentChapterLabel = chapter.aiContext === null
    ? null
    : `第 ${chapter.aiContext.identity.chapter_number} 章`;

  /*
    ⋯ 菜单的内容。

    这里的钮**刻意不转** `.btn` 那套（其余各处已统一到它）：容器是
    `flex-direction:column` 的竖向菜单，而 `.btn` 带 `justify-content:center`，
    套上去会把菜单项文字居中——菜单项该左对齐。裸 `button` 与 `.btn-danger`
    同为 26px，这一组内部本来就是齐的。
  */
  const menuItems = <>
    <button type="button" onClick={() => { setMenuOpen(false); onOpenSettings('assignment'); }}>配置助手模型</button>
    <p className="hint">助手模型：{conversationReadiness?.consumers.find(item => item.agent_id === 'conversation_responder')?.wire_model_id ?? activeModelName ?? '尚未解析'}</p>
    <button type="button" disabled={isRunActive(runState)} onClick={() => {
      setMenuOpen(false);
      setComposerSeed({ content: '请围绕当前章节进行圆桌讨论：结合已有设定，给出两到三个不同的后续方案，比较收益、代价和主要分歧，再说明推荐理由。只讨论建议，暂不提交设定或改写正文。', tags: [] });
    }}>圆桌讨论</button>
    {/*
      助手模式开关。

      ## 为什么给用户这个开关

      两条路的行为差别很大：助手模式下 AI 会先查设定、可能反问，一次交互
      最多六轮模型调用，慢且贵；关掉之后是单次调用，快但它拿不到项目数据。

      默认开——那是这个功能存在的理由。留开关的实际用途是出问题时能对照：
      「关掉之后还这样吗」是判断问题出在循环还是在别处的第一步。

      ## 为什么不叫「Agentic 模式」

      那是实现词。作者关心的是行为差别，所以文案说的是它会做什么。
    */}
    <button
      type="button"
      disabled={isRunActive(runState)}
      onClick={() => {
        setAgenticMode(current => !current);
        setPendingAsk(null);
        setMenuOpen(false);
        report(agenticMode
          ? '已关闭助手模式：AI 不再自己查设定，回复更快但看不到你的项目内容。'
          : '已开启助手模式：AI 会先查你的设定，需要你定的地方它会问。');
      }}
    >{agenticMode ? '关闭助手模式（AI 自己查设定）' : '开启助手模式（AI 自己查设定）'}</button>
    <button
      type="button"
      disabled={!session || messagesLoading || isRunActive(runState)}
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
      disabled={!session || messagesLoading || isRunActive(runState)}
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
    {/*
      菜单里这条不是拦截提示，是「顺便去看一下模型配置」，所以不带落点：
      用户没有被挡住，把他的焦点拽到某个控件上等于替他决定要看哪里。
      不能直接 `onClick={onOpenSettings}`——那会把 click 事件当成 focus 传下去。
    */}
    <p className="hint">对话模型：{conversationReadiness ? conversationReadiness.ready ? conversationReadiness.requires_cloud_consent ? '含云端服务' : '本机服务' : '配置待检查' : providerType === 'local' ? '本机服务' : providerType ? '已解析模型' : '尚未解析'}
      <button type="button" className="btn-quiet" onClick={() => onOpenSettings(null)}>去设置</button>
    </p>
  </>;

  const running = isRunActive(runState);

  return <div className="dock workspace-agent">
    {/*
      不用 `.dock-head`：外壳已经用它承载五态标签。这里是助手自己的工具行
      （会话 + 更多），做成次级栏头，避免两个 45px 高的栏头把对话区挤没。
    */}
    <div className="dock-subhead">
      <button type="button" className="btn-icon session-picker" aria-label="历史会话" aria-expanded={historyOpen}
        onClick={() => setHistoryOpen(value => !value)} title="展开历史会话">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="3" /><path d="M9 4v16M5.5 8h1M5.5 12h1" /></svg>
      </button>
      <span className="session-current-title" title={session?.title ?? '新会话'}>{session?.title?.trim() || '新会话'}</span>
      <button
        type="button"
        className="btn small"
        onClick={() => void start()}
        disabled={!projectId || running || uploading}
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
    {historyOpen && <div className="session-rail" aria-label="历史会话">
      {sessions.length === 0 && <p className="hint">还没有历史会话。</p>}
      {sessions.map(item => {
        const name = (item.title ?? '').trim() || '未命名会话';
        return <button
          type="button"
          className={`session-row ${session?.session_id === item.session_id ? 'is-active' : ''}`}
          key={item.session_id}
          aria-current={session?.session_id === item.session_id ? 'true' : undefined}
          // 标题被截断时鼠标悬停能看全，同时给出时间——列表里只显示日期时分。
          title={`${name}\n${displayTime(item.created_at, true)}`}
          disabled={running || uploading}
          onClick={() => void choose(item)}
        >
          <span className="session-name">{name}</span>
          <span className="session-time">{displayTime(item.created_at)}</span>
        </button>;
      })}
    </div>}

    {running && runState !== null && <div className="dock-run" role="status">
      {/*
        点不拼状态类：这一条只在运行中出现，语义就是「机器正在跑」。
        失败 / 等待审批走回执行，不走这里。
      */}
      <span className="dock-run-dot" aria-hidden="true" />
      <span className="dock-run-label">{stopping ? '正在停止，等待服务端确认' : RUN_STATES[runState].label}</span>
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
        disabled={stopping}
        onClick={stop}
      >停止</button>
    </div>}

    <div className="dock-body">
      {session && <WorkspaceTasks sessionId={session.session_id} refreshKey={taskRefresh} onNavigate={onNavigate} onChange={task => {
        if (task && task.session_id !== activeSessionRef.current) return;
        setAssistantTask(task);
        if (!task) return;
        setRunState(task.status === 'running' || task.status === 'pending' ? 'thinking'
          : task.status === 'completed' ? 'succeeded' : task.status === 'awaiting_user' ? 'awaiting-input' : 'partial');
        const targetSession = session.session_id;
        const generation = sessionRequestRef.current;
        void listMessages(targetSession).then(value => {
          if (generation === sessionRequestRef.current) setMessages(value);
        }).catch(() => {});
      }} />}
      {session && <WorkspaceSteps sessionId={session.session_id} running={running}
        followTask={assistantTask?.session_id === session.session_id && ['pending', 'running', 'awaiting_user'].includes(assistantTask.status)}
        onNavigate={onNavigate}
        taskId={assistantTask?.session_id === session.session_id ? assistantTask.task_id : undefined}
        onResume={assistantTask?.session_id === session.session_id ? undefined : () => setComposerSeed({ content: '请继续上次未完成的任务。先读取执行记录并核对当前对象和后台任务状态，跳过已经完成的步骤；对结果未知的操作先核实，不要重复提交。', tags: [], intent: 'execute' })}
        onChanged={result => { onActionResult?.({ ...result, workspace_changed: true }); }} />}
      {/* 流式气泡也算「有内容」：第一句话就流式时，`messages` 还是空的，
          光看它会把起手示例留在屏幕上，正在生成的字反而没有地方显示。 */}
      {messagesLoading ? <p role="status">正在读取会话…</p> : session === null || (messages.length === 0 && streamingText === '')
        ? <div className="dock-starter">
            <span className="empty-mark" aria-hidden="true">◇</span>
            <strong style={{ color: 'var(--ink-1)', fontSize: 13 }}>
              {session === null ? '开始一个会话' : '这个会话还没有记录'}
            </strong>
            <div className="starter-examples">
              {STARTERS.map(item => <button
                key={item.label}
                type="button"
                disabled={blocked !== '' || !projectId || running}
                title={blocked || undefined}
                onClick={() => void submit(item.label, [], item.intent)}
              >{item.label}</button>)}
            </div>
            {/*
              这里**不再**复述一遍拦截原因。

              曾经起始区与输入区各渲染一条，同一句红字在一屏上出现两次，
              中间只隔着四个灰掉的建议钮——读起来像出了两个不同的问题
              （缺陷 B3）。留在输入区那一条：它紧贴发送钮，也就是用户真正
              被挡住的那个动作。建议钮的原因仍然给得出来，挂在各自的 title 上。
            */}
          </div>
        : <div className="run-stream">
            {messages.map(message => <RunStep
              key={message.message_id}
              message={message}
              chapterLabel={stepChapterLabel(message, messageChapters, chapter.contextChapterId, currentChapterLabel)}
              actionStates={actionStates}
              onConfirm={async (requestId, selection) => {
                try {
                  const card = messages.flatMap(item => item.cards).find(item => item.request_id === requestId);
                  const status = actionStates[requestId]?.request_status ?? card?.request_status ?? 'pending';
                  if (status === 'pending') {
                    if (selection) await confirmAction(requestId, selection);
                    else await confirmAction(requestId);
                    setActionStates(current => ({ ...current, [requestId]: { request_status: 'confirmed' } }));
                  }
                  const result = await executeAction(requestId);
                  const succeeded = result.status === 'completed';
                  const partial = result.status === 'partial';
                  const resultData = result.result && typeof result.result === 'object'
                    ? result.result as Record<string, unknown> : null;
                  setActionStates(current => ({ ...current, [requestId]: {
                    request_status: succeeded ? 'executed' : 'confirmed',
                    ...(succeeded || partial ? {
                      ...(typeof resultData?.result_note === 'string' ? { result_note: resultData.result_note } : {}),
                      ...(typeof resultData?.result_ref === 'string' ? { result_ref: resultData.result_ref } : {}),
                    } : { result_note: result.error ?? '操作失败，请修复后重试。' }),
                  } }));
                  // 执行失败落在对应提案旁，保留重试入口，不在页尾重复报同一个错误。
                  report(succeeded ? '操作已执行。' : partial ? '成功项已保存，可在原提案中重试失败项。' : '');
                  if (session) setMessages(await listMessages(session.session_id));
                  if ((succeeded || partial) && resultData) {
                    const targetChapterId = typeof resultData.chapter_id === 'string'
                      ? resultData.chapter_id : card?.chapter_id;
                    if (typeof targetChapterId === 'string' && !await chapter.open(targetChapterId)) return;
                    onActionResult?.({ ...resultData, card_type: card?.card_type, chapter_id: targetChapterId });
                  }
                } catch (error) {
                  report(error instanceof Error ? error.message : '确认操作失败。', true);
                }
              }}
              onReject={async requestId => {
                try {
                  await rejectAction(requestId);
                  setActionStates(current => ({ ...current, [requestId]: { request_status: 'rejected', reject_reason: '用户拒绝' } }));
                  if (session) setMessages(await listMessages(session.session_id));
                  report('已拒绝该操作。');
                } catch (error) {
                  report(error instanceof Error ? error.message : '拒绝操作失败。', true);
                }
              }}
              onEdit={async (requestId, changes) => {
                try {
                  await editAction(requestId, changes);
                  if (session) setMessages(await listMessages(session.session_id));
                  report('提案修改已保存，仍需批准后才执行。');
                  return true;
                } catch (error) {
                  report(error instanceof Error ? error.message : '修改未保存，请重试。', true);
                  return false;
                }
              }}
              onStructure={async messageId => {
                try {
                  await structureMessage(messageId);
                  if (session) setMessages(await listMessages(session.session_id));
                  report('已整理为待确认的设定提案。');
                } catch (error) {
                  report(error instanceof Error ? error.message : '整理设定失败。', true);
                }
              }}
              onOpenWizard={target => {
                void chapter.open(target).then(opened => {
                  if (opened) onOpenWizard(target);
                }).catch(error => report(error instanceof Error ? error.message : '未能打开对应章节。', true));
              }}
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
    {(runState !== null || pendingCount > 0) && <p className="receipt">
      {runState !== null && <span>{RUN_STATES[runState].glyph} {stopping ? '正在停止' : pendingAsk ? '等待回答' : RUN_STATES[runState].label}</span>}
      <span>本会话待确认 {pendingCount}</span>
    </p>}

    {notice !== '' && <p
      className={isError ? 'op-error' : 'hint'}
      role={isError ? 'alert' : 'status'}
      style={{ padding: '0 var(--s2)' }}
    >{notice}</p>}

    {/*
      AI 正在等你定的那个问题。

      ## 为什么问题正文在这里也显示一次

      它已经在上面的消息里了（后端把它写进了 assistant 消息正文）。但那条
      消息可能在滚动区上方看不见，而这组按钮就在输入框正上方 —— 一组没有
      问题的按钮，用户不知道自己在回答什么。

      ## 为什么用 fieldset 而不是一排裸按钮

      这是一道单选题，`fieldset` + `legend` 让读屏软件把问题与选项关联起来。
      一排 button 各自孤立，读屏时听到的是四个没有上文的短语。
    */}
    {pendingAsk !== null && <fieldset className="ask-choices">
      <legend>{pendingAsk.question}</legend>
      <div className="ask-choices-options">
        {pendingAsk.options.map(option => <button
          key={option.label}
          type="button"
          className="btn small"
          disabled={running}
          /* 说明进 title：选项多时全部铺在界面上会把输入框挤下去。 */
          title={option.description ?? option.fills}
          onClick={() => { void chooseOption(option); }}
        >{option.label}</button>)}
      </div>
      {/*
        开放问题（后端没给选项）时这里是空的，但问题本身仍然要显示 ——
        用户直接在输入框回答。这种情况不该看起来像「按钮没加载出来」，
        所以明说一句。
      */}
      {pendingAsk.options.length === 0 && <p className="hint ask-choices-open">
        直接在下面输入你的想法。
      </p>}
    </fieldset>}

    <ContextBar onOpenDetail={onOpenContext} />

    <Composer
      attachmentButton={<WorkspaceAttachment disabled={!projectId || running || messagesLoading}
        onBusyChange={setUploading}
        getSession={async () => (session ?? await start())?.session_id ?? null}
        onUploaded={filename => {
          setAgenticMode(true);
          setComposerSeed({ content: `请读取并分析附件《${filename}》的正文，把人物、地点、势力、世界观、大纲、叙事线和伏笔分类整理，注明来源与不确定项，先给我可审查的设定提案，等我同意后再加入当前作品的候选设定。`, tags: [], intent: 'prose' });
        }} />}
      draftKey={`novel-os:chat-draft:${projectId}`}
      context={chapter.aiContext}
      hasSelection={hasSelection && effectiveSelection !== null}
      selectionText={effectiveSelection?.text}
      running={running}
      stopping={stopping}
      intercept={intercept}
      loading={messagesLoading}
      showScope={false}
      onOpenSettings={onOpenSettings}
      onSend={submit}
      onStop={stop}
      seed={composerSeed}
      onSeedConsumed={() => setComposerSeed(null)}
    />
  </div>;
}

/**
 * 这一步是对哪一章说的。
 *
 * 两个来源，本轮内存映射优先：它记的是「发出时纸面停在哪」，比后端那条更贴近
 * 用户当时的意图。后端 `context_chapter_id` 由 `chat_messages.packet_id` JOIN
 * `context_packets` 得来，管的是刷新之后——原先只有内存映射，刷新一次历史消息
 * 的章节标签全部消失。
 *
 * 归属不是当前章时只说「其他章节」，不编章号：这个坞拿不到章节树，
 * 由 id 猜章号会显示错的数字，而错的章号比没有标签更坏。
 */
function stepChapterLabel(
  message: ChatMessage,
  inMemory: Record<string, string>,
  currentChapterId: string,
  currentLabel: string | null,
): string | null {
  const fromBackend = typeof message.context_chapter_id === 'string'
    ? message.context_chapter_id : '';
  const owner = inMemory[message.message_id] ?? fromBackend;
  if (!owner) return null;
  return owner === currentChapterId ? currentLabel : '其他章节';
}

/** 运行流的一行。一条消息就是一步。 */
function RunStep({
  message, chapterLabel, actionStates, onConfirm, onReject, onEdit, onStructure,
  onOpenWizard, onOpenCharacters,
}: {
  message: ChatMessage;
  chapterLabel: string | null;
  actionStates: Record<string, Partial<ActionCard>>;
  onConfirm: (requestId: string, selection?: import('@/types/chat').BatchApproval) => Promise<void>;
  onReject: (requestId: string) => Promise<void>;
  onEdit: (requestId: string, changes: Record<string, unknown>) => Promise<boolean>;
  onStructure: (messageId: string) => Promise<void>;
  onOpenWizard: (chapterId: string) => void;
  onOpenCharacters: (assetId: string | null) => void;
}) {
  const [structuring, setStructuring] = useState(false);
  const cards = message.cards.map(card => ({ ...card, ...(card.request_id ? actionStates[card.request_id] : {}) }));
  const pendingCards = cards.filter(card => typeof card.request_id === 'string');
  const hasPending = pendingCards.some(
    card => (card.request_status ?? 'pending') === 'pending',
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
  const jumpCards = cards.filter(card => isJumpCard(card.card_type));
  const proposals = cards
    .filter(card => !isJumpCard(card.card_type))
    .map(card => proposalFromCard(card, message.message_id));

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
    {canStructureMessage(message) && <div className="step-jump">
      <button
        type="button"
        className="btn small"
        disabled={structuring}
        onClick={() => {
          setStructuring(true);
          void onStructure(message.message_id).finally(() => setStructuring(false));
        }}
      >{structuring ? '正在整理…' : '整理为设定'}</button>
    </div>}

    {proposals.map(proposal => <ProposalCard
      key={proposal.id}
      proposal={proposal}
      onAccept={async selection => { if (proposal.requestId !== null) await onConfirm(proposal.requestId, selection); }}
      onReject={async () => { if (proposal.requestId !== null) await onReject(proposal.requestId); }}
      onEdit={changes => proposal.requestId !== null ? onEdit(proposal.requestId, changes) : Promise.resolve(false)}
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

/** 系统进度、澄清和已附设定提案无需再次调用模型整理。历史回复仍可按正文判断。 */
export function canStructureMessage(message: ChatMessage): boolean {
  if (message.role !== 'assistant' || !message.content.trim()) return false;
  if (message.clarifying_question || message.intent === 'unknown') return false;
  if (message.cards.some(card => card.card_type.startsWith('structure_as_') || Array.isArray(card.items))) return false;
  if (message.cards.some(card => isJumpCard(card.card_type)) && message.content.trim().length < 100) return false;
  return !/^(准备创作|已开始|已停止|已取消|正在|请先|要审校|将此|我整理了一批设定|已从这段话里整理出|已整理为|这段话里没有可整理)/.test(message.content.trim());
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
