/**
 * 设定详情右栏的字段映射（交接文档阶段 2）。
 *
 * ## 为什么要一张显式的表
 *
 * payload 是 `Record<string, unknown>`，直接遍历键渲染会把 `role_type`、
 * `parent_asset_id` 这种内部引用当成人能读的字段显示出来——用户看到的是
 * `parent_asset_id: a-7f3c`，而那对写小说的人毫无意义。
 *
 * 所以逐类列出「哪些字段该给人看、叫什么名字」。字段名与后端
 * `schemas/bible.py` 的 payload 模型逐项对应，**不许凭猜**：写错一个键不会
 * 报错，只会让那一行永远空着，而用户明明填过。
 *
 * ## 引用类字段刻意不列
 *
 * `parent_asset_id` / `controlled_by_asset_id` / `leader_asset_id` 这些是
 * asset_id 引用，显示原始 id 没有价值，要显示名字就得再发请求解析。
 * 阶段 2 不做解析，所以不列——留一个空行比显示一串 id 更诚实。
 */

import { enumLabel } from '@/features/browser/assetFormFields';

/** 一个可显示字段：payload 键 → 中文标签。 */
export interface AssetField {
  key: string;
  label: string;
}

/**
 * 枚举值的中文映射。
 *
 * 后端存的是英文枚举值（`protagonist` / `alive` / `power_system`），
 * 界面文案一律中文（规格 30.5）。没有映射的取值原样显示——那说明后端加了
 * 新枚举值而这里没跟上，显示原值比显示空白更容易被发现。
 */
export const ENUM_LABELS: Record<string, string> = {
  // CharacterRole
  protagonist: '主角',
  deuteragonist: '主要配角',
  supporting: '配角',
  antagonist: '反派',
  minor: '龙套',
  // VitalStatus
  alive: '在世',
  dead: '已死',
  missing: '失踪',
  unknown: '不明',
  // WorldRuleType
  power_system: '力量体系',
  natural_law: '自然法则',
  social_rule: '社会规则',
  taboo: '禁忌',
  other: '其他',
  // ForeshadowState
  planned: '已规划',
  planted: '已埋设',
  reinforced: '已强化',
  paid_off: '已回收',
  abandoned: '已放弃',
  /*
   * NarrativeLineType / NarrativeLineState。
   *
   * 这里原来有三个后端不存在的键：`character_arc`（后端是 `character`）、
   * `stalled`（后端是 `paused`），以及漏掉的 `open` / `hidden` / `faction` /
   * `foreshadow` / `payoff`。写错的键不会报错，只会让那个取值原样显示英文。
   *
   * 人物线与红线的「针对某角色」在后端都是 `character`，扁平表装不下两个——
   * 所以叙事线与红线的枚举现在走 `enumLabel()` 的分组表，这里不再重复它们，
   * 免得又出现「两处都有、以后只改一处」。
   */
  main: '主线',
  sub: '支线',
  romance: '感情线',
  not_started: '未开始',
  active: '推进中',
  paused: '暂停',
  resolved: '已收束',
  /*
   * RedlineScope。`character` 刻意不放这里：它与叙事线的人物线同名，
   * 两者都走分组表。放回来就会重新盖掉人物线。
   */
  global: '全书',
  volume: '本卷',
  plot: '针对情节',
  // RelationType
  family: '血亲',
  master_disciple: '师徒',
  ally: '结盟',
  friend: '友人',
  rival: '竞争',
  enemy: '敌对',
  superior: '上下级',
  stranger: '陌生',
};

/**
 * 「当前状态」组：会随剧情变化的字段，排在最前。
 *
 * 与下面的「设定」组分开是因为它们的时效不同：修为、位置、生死会随章节推进
 * 改变，是连续性检查最常出问题的地方；而动机、背景、说话风格基本恒定。
 * 混在一列里，用户扫不出「哪些是当前值」。
 */
export const STATE_FIELDS: Record<string, AssetField[]> = {
  character_relation: [
    { key: 'relation_type', label: '关系类型' }, { key: 'current_state', label: '关系现状' },
    { key: 'established_in_chapter', label: '建立关系章节' }, { key: 'last_changed_in_chapter', label: '最近变化章节' },
  ],
  character: [
    { key: 'power_level', label: '修为' },
    { key: 'vital_status', label: '生死' },
    { key: 'identity', label: '身份' },
    { key: 'role_type', label: '角色定位' },
  ],
  location: [
    { key: 'location_type', label: '地点类型' },
  ],
  faction: [
    { key: 'faction_type', label: '势力类型' },
    { key: 'scale', label: '规模' },
    { key: 'influence', label: '影响力' },
  ],
  world_rule: [
    { key: 'rule_type', label: '规则类型' },
    { key: 'applies_to', label: '适用范围' },
  ],
  foreshadow: [
    { key: 'state', label: '当前状态' },
    { key: 'planted_in_chapter', label: '埋设章节' },
    { key: 'expected_payoff_chapter', label: '预期回收' },
    { key: 'paid_off_in_chapter', label: '实际回收' },
  ],
  narrative_line: [
    { key: 'line_type', label: '线类型' },
    { key: 'state', label: '当前状态' },
    { key: 'current_stage', label: '当前阶段' },
    { key: 'target_stage', label: '目标阶段' },
    { key: 'last_active_chapter', label: '最近推进' },
  ],
  redline: [
    { key: 'scope', label: '适用范围' },
    { key: 'applies_until_chapter', label: '生效至' },
  ],
};

/** 「设定」组：基本不变的设定内容。 */
export const PROFILE_FIELDS: Record<string, AssetField[]> = {
  character_relation: [
    { key: 'description', label: '关系与变化原因' }, { key: 'is_mutual', label: '双向关系' },
    { key: 'known_to_from', label: '起点人物知情' }, { key: 'known_to_to', label: '终点人物知情' },
  ],
  character: [
    { key: 'appearance', label: '外貌' },
    { key: 'personality', label: '性格' },
    { key: 'motivation', label: '核心动机' },
    { key: 'background', label: '背景' },
    { key: 'speech_style', label: '说话风格' },
    { key: 'growth_arc', label: '成长曲线' },
    { key: 'abilities', label: '能力' },
    { key: 'goals', label: '目标' },
    { key: 'aliases', label: '别名' },
    { key: 'first_appearance_chapter', label: '首次出场' },
    { key: 'exit_chapter', label: '退场章节' },
  ],
  location: [
    { key: 'description', label: '描述' },
    { key: 'atmosphere', label: '氛围' },
    { key: 'notable_features', label: '显著特征' },
    { key: 'first_appearance_chapter', label: '首次出场' },
  ],
  faction: [
    { key: 'description', label: '描述' },
    { key: 'goals', label: '目标' },
    { key: 'ranks', label: '内部等级' },
    { key: 'first_appearance_chapter', label: '首次出场' },
  ],
  world_rule: [
    { key: 'description', label: '规则描述' },
    { key: 'constraints', label: '约束' },
    { key: 'power_levels', label: '等级序列' },
    { key: 'exceptions', label: '例外' },
  ],
  foreshadow: [
    { key: 'foreshadow_type', label: '伏笔类型' },
    { key: 'hint_description', label: '线索内容' },
    { key: 'payoff_description', label: '回收方式' },
    { key: 'is_visible_to_reader', label: '读者可见' },
  ],
  narrative_line: [
    { key: 'description', label: '描述' },
    { key: 'stall_threshold', label: '停滞阈值（章）' },
  ],
  redline: [
    { key: 'redline_type', label: '红线类型' },
    { key: 'statement', label: '禁止内容' },
    { key: 'rationale', label: '理由' },
    { key: 'violation_examples', label: '违规示例' },
  ],
  author_preference: [
    { key: 'observed_pattern', label: '偏好' },
    { key: 'suggested_action', label: '希望怎么写' },
    { key: 'preference_type', label: '分类' },
  ],
};

/**
 * 把一个 payload 值渲染成人能读的字符串。
 *
 * 返回 `null` 表示「这个字段没填」，调用方据此跳过整行——显示一行
 * 「外貌：」后面空着，比不显示这一行更像是出了故障。
 *
 * ## `scope` 为什么要传
 *
 * 不传时枚举值走下面那张扁平的 `ENUM_LABELS`，而它跨枚举撞键：叙事线的
 * `character`（人物线）与红线的 `character`（针对某角色）是同一个键，
 * 后写的那个赢，于是人物线一直显示成「针对某角色」。
 *
 * 传了 `scope`（资产类型 + 字段名）就按该字段自己的选项表翻译，撞不了。
 * 参数可选是为了不动 `character_relation` 那种还没有录入表单的类型的调用，
 * 它们继续走扁平表——那些类型的取值目前没有冲突。
 */
export function formatFieldValue(
  raw: unknown,
  scope?: { assetType: string; key: string },
): string | null {
  if (raw === null || raw === undefined || raw === '') return null;
  if (typeof raw === 'boolean') return raw ? '是' : '否';
  if (typeof raw === 'number') return String(raw);
  if (typeof raw === 'string') {
    if (scope !== undefined) {
      const scoped = enumLabel(scope.assetType, scope.key, raw);
      if (scoped !== null) return scoped;
    }
    return ENUM_LABELS[raw] ?? raw;
  }
  if (Array.isArray(raw)) {
    const parts = raw
      .map(item => (typeof item === 'string' ? ENUM_LABELS[item] ?? item : String(item)))
      .filter(text => text !== '');
    return parts.length > 0 ? parts.join('、') : null;
  }
  // 对象类字段（travel_notes 那种字典）阶段 2 不展开，不硬塞 JSON 给用户看。
  return null;
}

/** 取某类资产该显示的两组字段。未列出的类型两组都空，只显示摘要。 */
export function fieldsFor(assetType: string): { state: AssetField[]; profile: AssetField[] } {
  return {
    state: STATE_FIELDS[assetType] ?? [],
    profile: PROFILE_FIELDS[assetType] ?? [],
  };
}
