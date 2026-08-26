export type ChatMode = 'chat' | 'create';
export type MessageRole = 'user' | 'assistant' | 'system';

export type CardType =
  | 'view_character' | 'open_related_chapter' | 'save_as_plan' | 'save_as_candidate'
  | 'generate_plot_options' | 'structure_as_character' | 'structure_as_world_rule'
  | 'structure_as_foreshadow' | 'structure_as_redline' | 'open_chapter_wizard'
  | 'review_chapter' | 'polish_selection' | 'rewrite_selection'
  | 'create_canon_change_proposal' | 'open_canon_confirm_ui';

export interface ChatSession { session_id: string; project_id: string; mode: ChatMode; created_at: string; }
export interface ActionCard { card_type: CardType; title: string; note?: string | null; request_id?: string; [key: string]: unknown; }
export interface ChatMessage { message_id: string; role: MessageRole; content: string; tags?: string[]; cards: ActionCard[]; [key: string]: unknown; }
export interface MessageSendResponse { message_id: string; intent: string; confidence: number; content: string; cards: ActionCard[]; needs_clarification: boolean; clarifying_question: string | null; }
