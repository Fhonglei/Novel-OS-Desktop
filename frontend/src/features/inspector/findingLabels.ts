/**
 * 审校意见的严重度与类别中文名。
 *
 * ## 为什么要抽出来
 *
 * 抽出来之前库里有**三份**，而且互相不一致：同一个 `blocker` 在审阅坞叫
 * 「阻塞」、在状态矩阵叫「阻塞」、在统计屏叫「阻断」；`major` 是
 * 重要 / 较重 / 重要；`minor` 是 次要 / 轻微 / 次要；`style` 是 文字 / 文风 / 文风。
 *
 * 用户看不到这是三个组件，他看到的是同一条意见在两屏上叫两个名字——
 * 于是会以为那是两种不同的东西。修订记录屏要显示同一批意见的严重度，
 * 再加第四份就是再制造一处矛盾，所以先合成一份。
 *
 * ## 取值以后端为准
 *
 * 后端 `api/inspector_router.py:117-133` 的 `CATEGORY_LABELS` /
 * `SEVERITY_LABELS` 是权威：矩阵接口的表头文字由它生成，前端另说一套的话
 * 同一屏上「后端给的列名」与「前端画的行名」会对不上。
 *
 * 键与 `findings.severity` / `findings.category` 的 CHECK 约束一致
 * （迁移 002）。未知取值由调用方**原样显示**——与 `jobLabels` 同一约定：
 * 原样显示才能被发现，悄悄归到「其他」就永远没人知道枚举加了值。
 */

import type { FindingSeverity } from '@/types/inspector';

/** 三档严重度。文字与后端 `SEVERITY_LABELS` 逐字一致。 */
export const FINDING_SEVERITY_LABELS: Record<FindingSeverity, string> = {
  blocker: '阻塞',
  major: '较重',
  minor: '轻微',
};

/** 八个类别（迁移 002 的 CHECK 约束）。文字与后端 `CATEGORY_LABELS` 逐字一致。 */
export const FINDING_CATEGORY_LABELS: Record<string, string> = {
  logic: '逻辑',
  character: '人物',
  pacing: '节奏',
  style: '文风',
  fact: '事实',
  redline: '红线',
  ai_style: 'AI 味',
  naming: '命名',
};

/**
 * 严重度在设计稿 `.tag` 体系里的配色后缀。
 *
 * 只是辅助线索：中文档名始终一起显示，色觉障碍用户读文字即可
 * （product-ui.md §9）。`minor` 不给后缀，落回 `.tag` 的默认灰——
 * 「可以放着的」不该抢眼。
 */
export const FINDING_SEVERITY_TAG: Record<FindingSeverity, string> = {
  blocker: 'red',
  major: 'amber',
  minor: '',
};

/**
 * 严重度对应的强调色变量名，给计数数字用。
 *
 * 与 `FINDING_SEVERITY_TAG` 分开：那个是 `.tag` 的类名后缀，这个是
 * `color` 的值，两者在稿里不共用一套写法（稿 3202-3204 直接写 inline color）。
 */
export const FINDING_SEVERITY_COLOR: Record<FindingSeverity, string> = {
  blocker: 'var(--red)',
  major: 'var(--amber)',
  minor: 'var(--faint)',
};

/** 严重度的固定顺序。重的在前——用户要先处理的排在上面。 */
export const FINDING_SEVERITY_ORDER: FindingSeverity[] = ['blocker', 'major', 'minor'];

/** 类别中文名，未知取值原样返回。 */
export function findingCategoryLabel(category: string): string {
  return FINDING_CATEGORY_LABELS[category] ?? category;
}

/** 严重度中文名，未知取值原样返回。 */
export function findingSeverityLabel(severity: string): string {
  return FINDING_SEVERITY_LABELS[severity as FindingSeverity] ?? severity;
}
