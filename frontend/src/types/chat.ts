export type ChatMode = 'chat' | 'create';
export type MessageRole = 'user' | 'assistant' | 'system';

export type CardType =
  | 'view_character' | 'open_related_chapter' | 'save_as_plan' | 'save_as_candidate'
  | 'generate_plot_options' | 'structure_as_character' | 'structure_as_world_rule'
  | 'structure_as_foreshadow' | 'structure_as_redline' | 'open_chapter_wizard'
  | 'review_chapter' | 'polish_selection' | 'rewrite_selection'
  | 'create_canon_change_proposal' | 'open_canon_confirm_ui';

export interface ChatSession {
  session_id: string;
  project_id: string;
  mode: ChatMode;
  created_at: string;
  /**
   * 会话标题。后端用第一句话自动起名
   * （`StateManager.name_session_from_first_message`）。
   *
   * 可能为空：迁移 006 起就有这一列，但自动起名是后来才加的，
   * 之前建的会话标题是 NULL。列表要为这种老会话留一个回落显示。
   */
  title?: string | null;
  /** 消息条数。列表查询里由子查询算出（`list_sessions`）。 */
  message_count?: number;
}
/**
 * 一张操作卡。
 *
 * `target_id` / `chapter_id` 是跳转卡的落点：前者给 `view_character`
 * （某条设定），后者给 `open_chapter_wizard`（某一章）。声明成可选是因为
 * 15 张卡各带各的字段，索引签名兜住其余的——但这两个用得多，
 * 显式写出来省得每次都靠 `typeof === 'string'` 才知道有没有。
 *
 * ## 字段一律在顶层，没有 `payload`
 *
 * 后端把卡片参数存在一个 `payload` TEXT 列里，但三条出口（非流式响应、
 * 流式 done 帧、历史读取）都会展开成顶层，因为契约（`_CardBase` 的各子类）
 * 里它们就是顶层字段。所以这里不要声明 `payload`，也不要去解它——
 * 那是存储细节。
 *
 * 这一点曾经不成立：服务层把 `chapter_id` 塞进 payload 而前端读顶层，
 * 两侧单测各用手写 fixture 全都绿着，功能却是坏的。后端已统一，
 * `test_seam_guards.py::TestCardShapeSeam` 钉住了。
 */
export interface ActionCard {
  card_type: CardType;
  title: string;
  note?: string | null;
  request_id?: string;
  target_id?: string;
  chapter_id?: string;
  request_status?: 'pending' | 'confirmed' | 'executed' | 'rejected';
  result_note?: string | null;
  reject_reason?: string | null;
  result_ref?: string | null;
  payload_hash?: string;
  batch_results?: { item_index: number; name: string; state: 'approved' | 'rejected' | 'succeeded' | 'failed'; result_ref: string | null; error: string | null }[];
  [key: string]: unknown;
}
export interface BatchApproval {
  selected_item_indices: number[];
  expected_payload_hash: string;
}
export interface ChatMessage { message_id: string; role: MessageRole; content: string; tags?: string[]; cards: ActionCard[]; [key: string]: unknown; }
export interface MessageSendResponse { message_id: string; intent: string; confidence: number; content: string; cards: ActionCard[]; needs_clarification: boolean; clarifying_question: string | null; }

/** 把某条 AI 回复整理成待确认的设定提案卡（没有意图分发字段）。 */
export interface MessageStructureResponse { message_id: string; content: string; cards: ActionCard[]; }

/**
 * 工具对话里 AI 给出的一个候选答案。
 *
 * `fills` 是点选后**代替用户说出的整句话**，不是按钮文字。两者分开的理由在
 * 后端契约里（`ClarifyingOption`）：把按钮文字当成用户的下一句发回去，
 * 模型照样判不出来，用户点一次转一圈回到原地。
 */
export interface ClarifyingOption {
  label: string;
  fills: string;
  description?: string | null;
}

/**
 * 工具循环为什么停下来。前端按它决定读哪些字段，也决定界面显示什么。
 *
 * `max_rounds` 与 `cost_limit` 都必须与 `answered` 区分对待：那两种情况下的
 * 答复基于不完整的信息，而正文本身读起来是完整的——用户没有别的线索知道
 * 这件事。
 *
 * 两者也要彼此区分：撞轮数说明这个问题需要的步骤多，用户可以拆开问；
 * 撞成本说明模型太贵或上限设得太低，要去改配置。给同一句提示会让他在错误的
 * 方向上试。
 */
export type ToolStopReason =
  | 'answered' | 'awaiting_confirmation' | 'awaiting_answer'
  | 'max_rounds' | 'cost_limit' | 'failed' | 'cancelled';

export interface ChatMessageFocus {
  chapter_id?: string;
  span_start?: number;
  span_end?: number;
  selection_text?: string;
}

export interface AgenticMessageOptions extends ChatMessageFocus {
  tags?: string[];
  requested_action?: 'answer' | 'prose' | 'execute';
  turn_id?: string;
  signal?: AbortSignal;
}

/**
 * 工具对话的响应（`POST /api/chat/sessions/{id}/agentic`）。
 *
 * 与 `MessageSendResponse` 刻意不同形：这条路没有意图分发，`intent` 与
 * `confidence` 填什么都是假的。字段少两个、多四个，但每个都成立。
 */
export interface AgenticMessageResponse {
  message_id: string;
  content: string;
  cards: ActionCard[];
  stop_reason: ToolStopReason;
  pending_question?: string | null;
  pending_options: ClarifyingOption[];
  /** 这次跑了几轮模型调用。 */
  rounds: number;
  /** 用了哪些工具，按顺序。让「AI 到底看了什么」可见。 */
  tools_used: string[];
}
