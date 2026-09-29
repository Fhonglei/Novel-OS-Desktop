/**
 * 八类设定的分类名与 asset_type 对应。
 *
 * ## 这张表不能凭猜
 *
 * 左栏的中文分类名是界面词，`asset_type` 是后端枚举值（规格第 10 章 16 类）。
 * 写错一个枚举值不会报错，只会让那个分类永远显示「还没有数据」——
 * 而用户明明录入过。
 */

export interface BibleSection {
  id: string;
  label: string;
  /** 对应后端 AssetType 枚举值；大纲为 null，它走独立组件。 */
  assetType: string | null;
  /**
   * 空态第二句：写作的人不会先填三十张卡再开始写，所以每个空态都要给
   * 「边写边攒」这条路，而不是只给一个新建表单。
   */
  emptyHint: string;
}

export const BIBLE_SECTIONS: BibleSection[] = [
  {
    id: 'characters', label: '角色', assetType: 'character',
    emptyHint: '写的时候用 @ 提到谁，他就会出现在这里。',
  },
  {
    id: 'locations', label: '地点', assetType: 'location',
    emptyHint: '正文里写到的地方，可以从已有章节里提取出来。',
  },
  {
    id: 'factions', label: '势力', assetType: 'faction',
    emptyHint: '门派、家族、组织都算。写到了再补，不用一开始就列全。',
  },
  {
    id: 'rules', label: '世界规则', assetType: 'world_rule',
    emptyHint: '修炼体系、货币、历法这类硬设定。写到哪补到哪。',
  },
  {
    id: 'foreshadow', label: '伏笔', assetType: 'foreshadow',
    emptyHint: '埋下的线索记在这里，到期会提醒你回收。',
  },
  {
    id: 'threads', label: '叙事线', assetType: 'narrative_line',
    emptyHint: '主线与支线各自的推进状态。停滞太久会告警。',
  },
  {
    id: 'redlines', label: '红线', assetType: 'redline',
    emptyHint: '绝对不能写的东西。生成时会注入，写的时候会行内提示。',
  },
  {
    id: 'outline', label: '大纲', assetType: null,
    emptyHint: '卷纲、近纲、单章纲三级。可以先只写单章纲。',
  },
];

export function findBibleSection(id: string): BibleSection | undefined {
  return BIBLE_SECTIONS.find(item => item.id === id);
}

/**
 * 某个资产类型在设定库里对应的分类。`item`、`term` 这类没有独立分类页的
 * 返回 undefined——调用方据此决定能不能「点进这条设定」，而不是跳到一个
 * 显示不出它的分类。
 */
export function bibleSectionForAssetType(assetType: string): BibleSection | undefined {
  return BIBLE_SECTIONS.find(item => item.assetType === assetType);
}

/**
 * 全部资产类型的中文名，逐字对齐后端 `ASSET_TYPE_LABELS`
 * （`backend/schemas/bible.py:126`）。
 *
 * ## 为什么与 BIBLE_SECTIONS 分开
 *
 * `BIBLE_SECTIONS` 是**左栏那八个分类**，是界面分组；这张表是**十七个枚举值**
 * 各自的名字。两者数量不同也不该合并：`character_relation`、`item`、`term`
 * 这些类型没有独立分类入口，但资产详情里照样会显示它们的类型。
 *
 * 新增类型时后端那份注释已经列了要同步改的五处，这张表是第六处。漏改的表现是
 * 详情页那一行显示英文枚举值——不报错，只是难看且看不懂。
 */
export const ASSET_TYPE_LABEL: Record<string, string> = {
  character: '角色',
  character_relation: '角色关系',
  character_knowledge: '角色知识状态',
  location: '地点',
  faction: '势力与组织',
  world_rule: '世界规则与力量体系',
  item: '物品与道具',
  term: '术语与专有名词',
  timeline_event: '时间线事件',
  foreshadow: '伏笔',
  narrative_line: '叙事线',
  redline: '红线与禁止项',
  style_profile: '风格档案',
  author_preference: '作者偏好档案',
  outline: '卷纲 / 近纲 / 单章纲',
  reference: '参考素材与灵感片段',
  craft_reference: '创作基线',
};

/** 类型的中文名；未知类型原样返回，便于用户报出问题。 */
export function assetTypeLabel(assetType: string): string {
  return ASSET_TYPE_LABEL[assetType] ?? assetType;
}
