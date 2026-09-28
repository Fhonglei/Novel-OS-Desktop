/**
 * 批量导入设定文档（后端 `schemas/setting_import.py`）。
 *
 * ## 为什么会话与块是两级
 *
 * 一份设定文档要切成几十块，一块一次模型调用。三件事各自要求这个形状：
 * 计划要先给用户看（「这份文件会花 35 次调用」是他有权在开跑前知道的事）、
 * 进度要可见（十二分钟没反馈用户会以为卡死）、第 60 块失败不能让前 59 块白费。
 *
 * ## 四个块状态各有各的下一步动作，不能合并
 *
 * `failed` 该重跑，`skipped` 不该重跑——那一块是索引表或写作说明，
 * 重跑只会再花一次调用换同一个结论。前端的「重跑失败的块」只放回 `failed`。
 */

import type { AssetView, ExtractionSkip } from '@/types/inspector';

/** 会话状态。没有 `failed`：部分块失败是常态，不是整次失败。 */
export type SettingImportStatus = 'planning' | 'running' | 'done' | 'cancelled';

export type SettingImportChunkStatus = 'pending' | 'done' | 'failed' | 'skipped';

/** 一块的计划与状态。列表接口不返回块正文（规格 19.3）。 */
export interface SettingImportChunkView {
  chunk_id: string;
  /** 序号，从 0 起。`-1` 是「没有块可跑了」的占位。 */
  seq: number;
  /** 标题面包屑。文档开头的无标题段是空数组。 */
  heading_path: string[];
  char_count: number;
  /**
   * 这一块是不是因为超硬上限、又没有更深的标题而被按段落硬切的。
   * 硬切块的抽取结果更可能残缺，界面要标出来让用户优先复核。
   */
  was_force_split: boolean;
  status: SettingImportChunkStatus;
  created_count: number;
  /** 本块实际落库的设定编号，用于恢复后定位本批候选。旧服务可不返回。 */
  created_asset_ids?: string[];
  skipped_count: number;
  error: string | null;
  open_questions: string[];
}

export interface SettingImportSession {
  session_id: string;
  project_id: string;
  title: string;
  source_format: string;
  char_count: number;
  target_asset_type: string | null;
  status: SettingImportStatus;
  target_chars: number;
  hard_chars: number;
  chunks: SettingImportChunkView[];
  created_total: number;
  skipped_total: number;
  pending_count: number;
  failed_count: number;
  created_at: string;
  updated_at: string;
  /** 后端拼好的一句总结。前端直接显示，不自己拼——会和后端口径分叉。 */
  message: string;
}

export interface SettingImportChunkResult {
  session_id: string;
  chunk: SettingImportChunkView;
  /** 这一块抽出并存下的提案。全是 candidate。 */
  created: AssetView[];
  skipped: ExtractionSkip[];
  session_status: SettingImportStatus;
  pending_count: number;
  message: string;
}

/** 会话列表里的一行。不含切块明细。 */
export interface SettingImportSummary {
  session_id: string;
  title: string;
  source_format: string;
  char_count: number;
  status: SettingImportStatus;
  chunk_count: number;
  pending_count: number;
  created_total: number;
  created_at: string;
  updated_at: string;
}
