/**
 * 通用设置的分页清单。
 *
 * ## 为什么与模型中心分开
 *
 * 模型中心（`modelCenterPages.ts`）管的是「用哪个模型」——Provider、能力槽位、
 * 路由、备用策略。这里管的是「软件怎么表现」——主题、排版、默认行为、通知。
 * 两者的读者不同：前者配一次就不动，后者会反复调。
 *
 * ## `backend` 字段是这张表存在的主要理由
 *
 * 每一页都要回答「这一页里的项现在真能生效吗」。没有后端支撑却给个能点的开关，
 * 用户会以为配好了，实际什么也没发生——那比置灰更糟。所以每页显式标注：
 *
 * - `ready`：现在就能生效
 * - `partial`：部分项能生效，页内逐项标注
 * - `pending`：整页都还没接，全部置灰并说明原因
 *
 * 与 `modelCenterPages.ts` 的 `pending` 是同一套惯例。
 */

export type GeneralSettingsPage =
  | 'general' | 'write' | 'editor' | 'ai' | 'flow' | 'notify' | 'keys' | 'data' | 'adv';

export type BackendReadiness = 'ready' | 'partial' | 'pending';

export interface GeneralSettingsPageMeta {
  id: GeneralSettingsPage;
  label: string;
  /** 这一页管什么。菜单 hover 与页头共用。 */
  hint: string;
  backend: BackendReadiness;
  /** `pending` 时必填：为什么还没接。置灰项点开要说清原因。 */
  pendingReason?: string;
}

export const GENERAL_SETTINGS_PAGES: GeneralSettingsPageMeta[] = [
  {
    id: 'general',
    label: '常规',
    hint: '主题、语言与启动行为',
    backend: 'partial',
  },
  {
    id: 'write',
    label: '创作',
    hint: '新建章节与生成正文的默认值',
    backend: 'partial',
  },
  {
    id: 'editor',
    label: '编辑器',
    hint: '正文字体、字号、行距与版面宽度',
    // 这一页最完整：useProsePreferences 已有持久化与范围钳制，接上就生效。
    backend: 'ready',
  },
  {
    id: 'ai',
    label: 'AI 行为',
    hint: 'AI 的介入方式与主动提示',
    backend: 'partial',
  },
  {
    id: 'flow',
    label: '工作流',
    hint: '审核模式与异常处理',
    backend: 'partial',
  },
  {
    id: 'notify',
    label: '通知',
    hint: '哪些事件需要提醒你',
    backend: 'pending',
    pendingReason:
      '桌面通知要走 Tauri 的通知 API，目前没有实现，所以这一页整体还没接。'
      + '做成可点但无效果的开关会让你以为配好了，所以先全部置灰。',
  },
  {
    id: 'keys',
    label: '快捷键',
    hint: '当前已绑定的快捷键',
    // 只展示，不可改——所以对「展示」这件事它是 ready 的。
    backend: 'ready',
  },
  {
    id: 'data',
    label: '数据',
    hint: '项目信息、导出与还原点',
    backend: 'partial',
  },
  {
    id: 'adv',
    label: '高级',
    hint: '调试日志与实验性开关',
    backend: 'partial',
  },
];

/** 默认落在哪一页。 */
export const DEFAULT_GENERAL_SETTINGS_PAGE: GeneralSettingsPage = 'general';

export function generalPageMetaOf(id: GeneralSettingsPage): GeneralSettingsPageMeta {
  const found = GENERAL_SETTINGS_PAGES.find(page => page.id === id);
  if (found === undefined) {
    // 不静默回落：id 是联合类型，走到这里说明清单与类型脱节了。
    throw new Error(`通用设置没有页面 ${id}。GENERAL_SETTINGS_PAGES 与类型不一致。`);
  }
  return found;
}
