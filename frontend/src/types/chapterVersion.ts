/**
 * 章节历史版本与 diff 的前端类型。
 *
 * 字段照抄后端 `schemas/project.py` 的 `ChapterVersionView` /
 * `ChapterVersionDetailView` / `ChapterDiffView`。
 */

/** 版本产生的来源。四种在界面上要说成不同的话，不能都写「已保存」。 */
export type VersionSource = 'user' | 'agent' | 'commit' | 'import';

/** 版本列表项。不含正文——列表可能几十条，每条几千字。 */
export interface ChapterVersion {
  version_id: string;
  version_number: number;
  word_count: number;
  source: VersionSource;
  source_detail: string | null;
  created_at: string;
}

/** 单条版本，含完整正文。 */
export interface ChapterVersionDetail extends ChapterVersion {
  chapter_id: string;
  content: string;
}

/**
 * 回滚结果。
 *
 * 后端只写 `draft_content`，不动正式正文——已提交章节的正文是 Canon
 * （最高原则 11、12）。回滚前会把当前内容留成一条版本快照。
 */
export interface ChapterRestoreResult {
  chapter_id: string;
  restored_from_version_number: number;
  /** 回滚前的内容存成了第几版。null 表示没建快照。 */
  snapshot_version_number: number | null;
  /** 没建快照的原因。「悄悄没留」和「不需要留」对用户是两件事。 */
  snapshot_skipped_reason: string | null;
  /** 取回的正文，一并返回，省掉前端再取一次。 */
  content: string;
  word_count: number;
  message: string;
}

/**
 * 比对的一侧。
 *
 * `draft` 与 `content` 必须分开：草稿不是事实（最高原则 13），
 * 合成一个「当前」会让用户分不清自己在和哪一份东西比。
 */
export type DiffSideKind = 'version' | 'draft' | 'content';

export interface DiffSideRef {
  kind: DiffSideKind;
  /** 仅 kind='version' 时有值。 */
  version_id?: string;
}

export type DiffOp = 'equal' | 'insert' | 'delete';

export interface DiffSegment {
  op: DiffOp;
  text: string;
}

export interface DiffLine {
  op: DiffOp | 'replace';
  /** 1 起的行号。纯新增没有左行号，纯删除没有右行号。 */
  left_line: number | null;
  right_line: number | null;
  segments: DiffSegment[];
  /** 这一行太长，后端跳过了字符级比对，只给整段删+整段插。 */
  char_level_skipped: boolean;
}

export interface ChapterDiff {
  chapter_id: string;
  left: DiffSideRef;
  right: DiffSideRef;
  left_word_count: number;
  right_word_count: number;
  lines: DiffLine[];
  lines_added: number;
  lines_removed: number;
  lines_changed: number;
  chars_inserted: number;
  chars_deleted: number;
  /** 两侧完全一致。后端直接给结论，前端不拿三个计数反推。 */
  identical: boolean;
}
