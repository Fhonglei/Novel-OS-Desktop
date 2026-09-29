/**
 * 导入旧稿（后端 `schemas/manuscript_import.py`）。
 *
 * 与 `settingImport.ts` 是两件事：那边调模型抽设定提案；这边按章节标题把
 * 旧文切开、写成草稿章节，全程不调模型。
 */

export type ManuscriptSegmentKind =
  | 'chapter' | 'prologue' | 'epilogue' | 'extra' | 'note' | 'preface' | 'heading';

export interface ManuscriptIssue {
  code: string;
  severity: 'warning' | 'info';
  message: string;
}

export interface ManuscriptChapterPreview {
  /** 写入时 `excluded` 引用的段号。 */
  index: number;
  kind: ManuscriptSegmentKind;
  kind_label: string;
  heading: string | null;
  title: string;
  /** 标题里识别到的章号，只作诊断；入库章号按顺序排。 */
  detected_number: number | null;
  volume_index: number | null;
  line: number;
  word_count: number;
  excerpt: string;
  /** 复选框初始状态。前言与作者的话默认不导入。 */
  default_included: boolean;
  issues: ManuscriptIssue[];
}

export interface ManuscriptVolumePreview {
  index: number;
  heading: string;
  title: string;
  detected_number: number | null;
  line: number;
}

export interface ManuscriptAppendTarget {
  volume_id: string;
  volume_number: number;
  title: string;
  chapter_count: number;
  allowed: boolean;
  reason: string | null;
}

export interface ManuscriptImportPreview {
  project_id: string;
  filename: string;
  encoding: string;
  heading_style: 'numbered' | 'markdown' | 'none';
  fingerprint: string;
  total_words: number;
  chapters: ManuscriptChapterPreview[];
  volumes: ManuscriptVolumePreview[];
  issues: ManuscriptIssue[];
  notes: string[];
  append_targets: ManuscriptAppendTarget[];
  start_chapter_number: number;
  message: string;
}

export interface ManuscriptImportResult {
  project_id: string;
  created_volume_ids: string[];
  target_volume_id: string | null;
  chapter_ids: string[];
  chapter_count: number;
  first_chapter_number: number;
  last_chapter_number: number;
  drafted_count: number;
  empty_count: number;
  /** 一律是草稿。界面上的状态说明照这个字段与 `next_steps` 写，不另编。 */
  chapter_status: 'drafting';
  message: string;
  next_steps: string[];
}

export interface ManuscriptImportChoice {
  fingerprint: string;
  /** 追加到这个已有卷；`null` 表示新建卷（原文有卷标题就按卷标题分卷）。 */
  volumeId: string | null;
  newVolumeTitle: string;
  excluded: number[];
}
