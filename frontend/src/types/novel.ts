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
  /**
   * 已入库字数与更新时间。
   *
   * 后端 `/api/projects` 一直在返回这两个字段（`ProjectView`），这里补上声明是
   * 为了让顶栏切换器能区分同名项目——实机上有四个项目都叫「选区分支真机验证」，
   * 下拉里四行文本完全相同，只有 value 不同，用户没有任何依据选哪一个。
   *
   * 可选是因为这两个字段对切换器不是必需品：取不到时退化成只显示标题，
   * 而不是让整个下拉报错。
   */
  committed_word_count?: number;
  updated_at?: string;
}

/**
 * 会管住这一轮生成的项目级参数（后端 `ProjectView` 的子集）。
 *
 * 只列真正会传进 `intent_request` 的那几项——
 * `chapter_operations_service.py` 里显式补进 payload 的就是这五个。
 * 别在这里加别的字段：向导第 4 步拿它告诉用户「这一轮按什么跑」，
 * 多列一个不生效的参数等于给出一条假承诺。
 */
export interface GenerationParams {
  candidate_count: number;
  revision_max_rounds: number;
  chapter_token_budget: number | null;
  chapter_target_words: number;
  /** 允许偏差比例。0.2 表示 ±20%。 */
  chapter_word_tolerance: number;
}

/**
 * 项目级创作参数（规格 29.2 的十项），新建项目时可一并提交。
 *
 * 全部可选，而且**没填的字段要整个缺席**，不能传 null：后端用「字段在不在」
 * 区分「用数据库默认值」与「显式设成这个值」。字段名与后端
 * `schemas/project.py::CreationParams` 一一对应，取值范围也在那边校验——
 * 前端只做能当场告诉用户的那几条（见冷启动向导）。
 */
export interface CreationParamsInput {
  /** 题材。影响审校权重与节奏标准（规格 29.4）。 */
  genre?: string;
  target_total_words?: number;
  chapter_target_words?: number;
  /** 允许偏差比例。0.2 表示 ±20%，不是 20。 */
  chapter_word_tolerance?: number;
  scenes_per_chapter_min?: number;
  scenes_per_chapter_max?: number;
  hook_required?: boolean;
  pov_mode?: string;
  revision_max_rounds?: number;
  candidate_count?: number;
  chapter_token_budget?: number;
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
