/**
 * 章节目标的前端类型（迁移 014）。
 *
 * 字段照抄后端 `schemas/project.py` 的 `GoalItemView` / `ChapterGoalView`。
 *
 * ## 刻意没有「AI 判定」类字段
 *
 * 「这条目标写到了没有」是判断，不是确定性计算。做成自动勾选就是把模型
 * 意见显示成事实，用户会据此认为某条已经交代过、然后不再检查。所以这里
 * 没有 `detected_by` / `confidence` —— 后端有一条测试钉住这件事。
 */

export interface GoalItem {
  item_id: string;
  chapter_id: string;
  /** 显示顺序，0 起连续。后端已归一化，前端按数组顺序渲染即可。 */
  position: number;
  text: string;
  done: boolean;
  /** 勾上的时间。取消勾选时回到 null，不留旧值。 */
  done_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ChapterGoal {
  chapter_id: string;
  /** 自由文本目标。与清单并存，不是二选一。 */
  goal_text: string | null;
  items: GoalItem[];
  done_count: number;
  total_count: number;
  /** 自由文本有内容但还没有条目。界面据此提供「拆成清单项」。 */
  can_split_text: boolean;
  message: string;
}
