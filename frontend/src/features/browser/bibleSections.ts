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
