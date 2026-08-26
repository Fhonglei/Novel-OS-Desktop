/**
 * 项目、卷、章节的前端类型（规格 26.2）。
 *
 * 字段照抄后端 `schemas/project.py` 的 `ProjectView` / `VolumeView` /
 * `ChapterView`，只声明左栏卷章树与顶栏选择器真正读取的字段。
 * 不声明全部字段是有意的：多声明的字段一旦后端改名，
 * TypeScript 也发现不了（响应是运行时数据），只会带来虚假的安全感。
 */

/** 项目概览。列表接口已带卷数与章节数，前端不必逐个再查。 */
export interface ProjectSummary {
  project_id: string;
  title: string;
  volume_count: number;
  chapter_count: number;
}

/** 卷。`volume_number` 用于排序与显示「第 N 卷」。 */
export interface VolumeSummary {
  volume_id: string;
  project_id: string;
  volume_number: number;
  title: string;
  chapter_count: number;
}

/**
 * 章节。列表接口不返回正文（规格 26.2：几百章 × 几千字会让响应体到几 MB），
 * 所以这里没有 content 字段——正文由 `chapterClient.getChapter` 单独取。
 */
export interface ChapterSummary {
  chapter_id: string;
  volume_id: string;
  chapter_number: number;
  title: string;
  status: string;
  word_count: number;
  has_draft: boolean;
}

/** 回收站里的一章（K-3）。 */
export interface RecycledChapter {
  chapter_id: string;
  volume_id: string;
  chapter_number: number;
  title: string;
  word_count: number;
  status: string;
  /** 删除原因。可空——删一章往往就是「写废了」，不强制填。 */
  reason: string | null;
  /** 删除时间。 */
  changed_at: string;
}

export interface RecycleBinResponse {
  project_id: string;
  items: RecycledChapter[];
  message: string;
}

/** 一卷连着它的章节。左栏按这个结构渲染两级树。 */
export interface VolumeWithChapters {
  volume: VolumeSummary;
  chapters: ChapterSummary[];
}
