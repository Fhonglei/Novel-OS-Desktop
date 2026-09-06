/**
 * 章节蓝图（后端 `schemas/writing.py` 的 `ChapterBlueprint`）。
 *
 * 字段与后端契约一一对应，别在这里加后端没有的键——向导第 3 步是拿它核对
 * 产物的，多出来的字段永远是 undefined，只会让用户以为「这项没生成」。
 *
 * `scene_list` 的元素在后端是 `dict[str, Any]`，没有固定形状（不同 Planning
 * Crew 版本给的键不一样）。所以这里也不假装它有：渲染时按已知键取，
 * 取不到就退回展示原始键值对。
 */

/** 读者驱动力字段组（后端 `ReaderPull`，B1 要求，必填）。 */
export interface ReaderPull {
  hook_type?: string;
  /** 其余字段随后端演进，不在这里穷举。 */
  [key: string]: unknown;
}

export interface ChapterBlueprint {
  /** 本章目标。后端 min_length=1，所以有蓝图就一定有这句。 */
  chapter_goal: string;
  /** 关键节拍。后端 min_length=1。 */
  key_beats: string[];
  /** 场景表。后端 min_length=1，元素形状不固定。 */
  scene_list: Record<string, unknown>[];
  reader_pull: ReaderPull;
}
