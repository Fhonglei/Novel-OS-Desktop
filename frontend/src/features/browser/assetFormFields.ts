/**
 * 七类设定的**录入**字段规格。
 *
 * ## 为什么不复用 `assetFields.ts`
 *
 * 那张表回答「这个值该怎么显示给人看」，只需要键与标签。录入要回答的是
 * 另外四件事：这个字段是什么控件、填错了后端会不会 400、枚举有哪些合法值、
 * 以及为什么要填它。两件事塞进一张表，会让显示端被迫携带录入才需要的元数据。
 *
 * ## 键名与枚举值一个都不能猜
 *
 * payload 模型是 `extra="forbid"`（`schemas/bible.py:182`）。多一个键、
 * 键名拼错，整次提交都会 422，而错误信息指向的是 Pydantic 字段路径，
 * 不是用户填的那一栏——用户只会看到「保存失败」而不知道是哪里。
 * 所以下面每个 key 都对着 `schemas/bible.py` 的 payload 模型逐字核过。
 *
 * ## 枚举选项为什么按类型分组，而不是共用一张扁平表
 *
 * `assetFields.ts` 的 `ENUM_LABELS` 是全局扁平的，于是不同枚举里的同名值会
 * 互相覆盖：叙事线的 `character`（人物线）和红线的 `character`（针对角色）
 * 是同一个键。显示端撞了只是标签串味，录入端撞了会把错误的选项列给用户。
 * 所以这里的选项挂在字段上，各自独立。
 */

/** 控件类型。决定渲染成什么，以及提交前怎么转换值。 */
export type FieldKind =
  /** 单行文本。 */
  | 'text'
  /** 多行文本。 */
  | 'textarea'
  /** 下拉单选，取值来自 `options`。 */
  | 'enum'
  /** 章节号。1 起算的正整数，空表示不填。 */
  | 'chapter'
  /** 正整数（非章节号，例如停滞阈值）。 */
  | 'int'
  /** 勾选框。 */
  | 'bool'
  /** 逗号或换行分隔的字符串数组。 */
  | 'list';

export interface EnumOption {
  value: string;
  label: string;
}

export interface FormField {
  key: string;
  label: string;
  kind: FieldKind;
  /** 后端有 `min_length=1` 约束的字段。空值提交必定 422，所以前端先拦。 */
  required?: boolean;
  /** `kind: 'enum'` 时的合法取值。 */
  options?: EnumOption[];
  /**
   * 字段说明。只写「填了会怎样、不填会怎样」，不重复标签名——
   * 「名称：请输入名称」这种说明等于没有。
   */
  help?: string;
  /** 占位符。给一个真实例子比给一句抽象描述有用。 */
  placeholder?: string;
}

/*
 * 以下枚举选项与 `backend/schemas/bible.py` 的 Enum 类逐值对应。
 * 后端加了新取值而这里没跟上，症状是用户选不到那个值——不会报错。
 */

const ROLE_TYPE: EnumOption[] = [
  { value: 'protagonist', label: '主角' },
  { value: 'deuteragonist', label: '主要配角' },
  { value: 'supporting', label: '配角' },
  { value: 'antagonist', label: '反派' },
  { value: 'minor', label: '龙套' },
];

const VITAL_STATUS: EnumOption[] = [
  { value: 'alive', label: '在世' },
  { value: 'dead', label: '已死' },
  { value: 'missing', label: '失踪' },
  { value: 'unknown', label: '不明' },
];

const WORLD_RULE_TYPE: EnumOption[] = [
  { value: 'power_system', label: '力量体系' },
  { value: 'natural_law', label: '自然法则' },
  { value: 'social_rule', label: '社会规则' },
  { value: 'taboo', label: '禁忌' },
  { value: 'other', label: '其他' },
];

/* `hinted` 在 `assetFields.ts` 的扁平表里漏了，这里补上。 */
const FORESHADOW_STATE: EnumOption[] = [
  { value: 'planned', label: '已规划' },
  { value: 'planted', label: '已埋设' },
  { value: 'hinted', label: '已暗示' },
  { value: 'reinforced', label: '已强化' },
  { value: 'paid_off', label: '已回收' },
  { value: 'abandoned', label: '已放弃' },
];

/*
 * 规格 12.1 的 9 种线类型。注意 `character` 是「人物线」——
 * 扁平表里它被红线的「针对角色」占了，人物线因此一直显示成「针对角色」。
 * 选项挂在字段上就不会串。
 */
const LINE_TYPE: EnumOption[] = [
  { value: 'main', label: '主线' },
  { value: 'sub', label: '支线' },
  { value: 'open', label: '明线' },
  { value: 'hidden', label: '暗线' },
  { value: 'character', label: '人物线' },
  { value: 'romance', label: '感情线' },
  { value: 'faction', label: '势力线' },
  { value: 'foreshadow', label: '伏笔线' },
  { value: 'payoff', label: '爽点线' },
];

/* 后端是 `paused`，不是扁平表写的 `stalled`。 */
const LINE_STATE: EnumOption[] = [
  { value: 'not_started', label: '未启动' },
  { value: 'active', label: '进行中' },
  { value: 'paused', label: '暂停' },
  { value: 'resolved', label: '已收束' },
  { value: 'abandoned', label: '已废弃' },
];

const REDLINE_SCOPE: EnumOption[] = [
  { value: 'global', label: '全书' },
  { value: 'volume', label: '本卷' },
  { value: 'character', label: '针对某角色' },
  { value: 'plot', label: '针对某情节' },
];

/*
 * 引用类字段（`parent_asset_id` / `leader_asset_id` / `from_asset_id` 等）
 * 一律不放进表单。要让用户填一串 `a-7f3c` 是不可能的，要给下拉就得先拉那一类
 * 的全部资产——那是另一件事（跨类型引用选择器）。少一个可填字段比给一个
 * 填不对的字段好：这些字段都可空，留空不影响这条设定成立。
 *
 * 例外是红线的 `scope_ref_id`：范围选了「本卷 / 针对某角色 / 针对某情节」时
 * 后端强制要求它（`bible.py:737` 的校验器）。所以它在表单里是文本框，
 * 并且只在需要时出现——见 `visibleFields()`。
 */

const CHARACTER_FIELDS: FormField[] = [
  {
    key: 'role_type', label: '角色定位', kind: 'enum', options: ROLE_TYPE,
    help: '影响这个角色在上下文里的权重：主角的设定会被优先注入。',
  },
  {
    key: 'identity', label: '身份', kind: 'text',
    placeholder: '被青岚宗放逐的前任少主',
  },
  {
    key: 'appearance', label: '外貌特征', kind: 'textarea',
    placeholder: '左眼有黑焰印记',
    help: '写手会照这里描写。留空则每次外貌可能不一致。',
  },
  { key: 'personality', label: '性格', kind: 'textarea' },
  {
    key: 'motivation', label: '核心动机', kind: 'textarea',
    help: '人物 Agent 判断「他会不会这么做」的主要依据。',
  },
  { key: 'background', label: '背景', kind: 'textarea' },
  {
    key: 'speech_style', label: '说话风格', kind: 'textarea',
    help: '写手用它保持对白一致。留空时对白口吻会随章节漂移。',
  },
  { key: 'growth_arc', label: '成长曲线', kind: 'textarea' },
  {
    key: 'aliases', label: '别名', kind: 'list',
    help: '化名、绰号都填。命名一致性检查会用它认出「同一个人被登记成了两条」。',
    placeholder: '云无羁、黑焰公子',
  },
  { key: 'goals', label: '目标', kind: 'list' },
  {
    key: 'abilities', label: '能力', kind: 'list',
    placeholder: '御剑术、焚天诀',
  },
  {
    key: 'power_level', label: '修为', kind: 'text',
    help: '连续性检查会拿它判断「能力等级倒退且无解释」。',
    placeholder: '筑基后期',
  },
  { key: 'vital_status', label: '生死', kind: 'enum', options: VITAL_STATUS },
  { key: 'first_appearance_chapter', label: '首次出场章节', kind: 'chapter' },
  {
    key: 'exit_chapter', label: '退场章节', kind: 'chapter',
    help: '填了就意味着此章之后不该再出场。必须不早于首次出场章节。',
  },
];

const LOCATION_FIELDS: FormField[] = [
  {
    key: 'location_type', label: '地点类型', kind: 'text',
    placeholder: '宗门 / 城池 / 秘境',
  },
  { key: 'description', label: '描述', kind: 'textarea' },
  {
    key: 'atmosphere', label: '氛围', kind: 'textarea',
    help: '环境氛围写手的主要输入。',
  },
  { key: 'notable_features', label: '显著特征', kind: 'list' },
  { key: 'first_appearance_chapter', label: '首次出场章节', kind: 'chapter' },
];

const FACTION_FIELDS: FormField[] = [
  {
    key: 'faction_type', label: '势力类型', kind: 'text',
    placeholder: '宗门 / 家族 / 商会',
  },
  { key: 'description', label: '描述', kind: 'textarea' },
  { key: 'scale', label: '规模', kind: 'text', placeholder: '弟子三千' },
  { key: 'influence', label: '影响力', kind: 'text', placeholder: '雄踞东域' },
  { key: 'goals', label: '目标', kind: 'list' },
  {
    key: 'ranks', label: '内部等级', kind: 'list',
    help: '从低到高填。顺序决定「越级行事」能不能被判出来。',
    placeholder: '外门弟子、内门弟子、真传、长老',
  },
  { key: 'first_appearance_chapter', label: '首次出场章节', kind: 'chapter' },
];

const WORLD_RULE_FIELDS: FormField[] = [
  { key: 'rule_type', label: '规则类型', kind: 'enum', options: WORLD_RULE_TYPE },
  {
    key: 'description', label: '规则描述', kind: 'textarea', required: true,
    help: '这一栏是必填的。规则说不清，写手就无从遵守。',
  },
  {
    key: 'constraints', label: '硬性约束', kind: 'list',
    help: '写手不得违反的具体条目，会进上下文。写成能直接判定的形式。',
    placeholder: '筑基期不能御空飞行',
  },
  {
    key: 'power_levels', label: '等级序列', kind: 'list',
    help: '从低到高。没有这个有序清单，「等级倒退」就判不出来。',
    placeholder: '炼气、筑基、金丹、元婴',
  },
  {
    key: 'exceptions', label: '例外情况', kind: 'list',
    help: '有例外要写清，否则审校会把合理的破例判成矛盾。',
  },
  { key: 'applies_to', label: '适用范围', kind: 'text', placeholder: '全大陆' },
];

const FORESHADOW_FIELDS: FormField[] = [
  { key: 'foreshadow_type', label: '伏笔类型', kind: 'text', placeholder: '身世 / 物品 / 预言' },
  {
    key: 'hint_description', label: '线索内容', kind: 'textarea', required: true,
    help: '这一栏是必填的：埋的到底是什么。',
    placeholder: '主角胸口的胎记与宗门壁画上的纹样相同',
  },
  {
    key: 'payoff_description', label: '回收方式', kind: 'textarea',
    help: '埋的时候就想清楚怎么收，否则容易变成填不上的坑。',
  },
  {
    key: 'state', label: '当前状态', kind: 'enum', options: FORESHADOW_STATE,
    help: '选「已回收」时必须填实际回收章节，两者不一致后端会拒绝。',
  },
  { key: 'planted_in_chapter', label: '埋设章节', kind: 'chapter' },
  {
    key: 'expected_payoff_chapter', label: '预计回收章节', kind: 'chapter',
    help: '到期提醒靠它。留空则不会提醒你回收。',
  },
  {
    key: 'paid_off_in_chapter', label: '实际回收章节', kind: 'chapter',
    help: '只有状态是「已回收」时才填。不得早于埋设章节。',
  },
  {
    key: 'is_visible_to_reader', label: '读者能察觉', kind: 'bool',
    help: '明伏笔读者当场能察觉，暗伏笔事后才恍然。影响提示强度。',
  },
];

const NARRATIVE_LINE_FIELDS: FormField[] = [
  {
    key: 'line_type', label: '线类型', kind: 'enum', options: LINE_TYPE,
    required: true,
    help: '这一栏必选：后端没有默认值。',
  },
  { key: 'description', label: '描述', kind: 'textarea' },
  { key: 'state', label: '当前状态', kind: 'enum', options: LINE_STATE },
  { key: 'current_stage', label: '当前阶段', kind: 'text', placeholder: '主角刚察觉宗门内乱' },
  { key: 'target_stage', label: '目标阶段', kind: 'text', placeholder: '揭穿长老、夺回少主之位' },
  { key: 'last_active_chapter', label: '最近推进章节', kind: 'chapter' },
  {
    key: 'stall_threshold', label: '停滞阈值（章）', kind: 'int',
    help: '超过这么多章没推进就告警。不填按 10 章。',
  },
];

const REDLINE_FIELDS: FormField[] = [
  { key: 'redline_type', label: '红线类型', kind: 'text', placeholder: '设定保护 / 人物底线' },
  {
    key: 'statement', label: '禁止内容', kind: 'textarea', required: true,
    help: '这一栏必填。写成「不得……」这种能直接判定的形式，'
      + '「注意……」这类措辞机器校验不了。',
    placeholder: '不得让任何角色在第 50 章前说出主角的真实血脉',
  },
  {
    key: 'scope', label: '适用范围', kind: 'enum', options: REDLINE_SCOPE,
    help: '选了「全书」之外的范围，下面会多出一栏要求指明约束对象。',
  },
  {
    key: 'scope_ref_id', label: '约束对象', kind: 'text',
    help: '范围不是「全书」时后端强制要求：不填就判断不出这条红线约束的是谁。'
      + '填对象的名称或 id 都可以，它只作标记用。',
  },
  {
    key: 'applies_until_chapter', label: '生效至第几章', kind: 'chapter',
    help: '留空表示全程有效。',
  },
  {
    key: 'rationale', label: '为什么设这条', kind: 'textarea',
    help: '几十章后你会忘。写下来能避免自己误删。',
  },
  {
    key: 'violation_examples', label: '违规示例', kind: 'list',
    help: '注入 prompt 时，给具体例子比给抽象要求有效。',
  },
];

/*
 * 作者偏好（规格第 10 章第 14 类）。转正为正式设定后，写手每章都会看到
 * （`backend/services/author_preferences.py`）。只放作者真正要填的：置信度、
 * 证据章节是给将来「从修订行为推断偏好」用的，手动录入的条目不需要。
 */
const AUTHOR_PREFERENCE_FIELDS: FormField[] = [
  {
    key: 'observed_pattern', label: '偏好', kind: 'textarea', required: true,
    help: '写下你的写作习惯或禁忌。写得越具体，写手越能照做。',
    placeholder: '对白只用「说」「问」，不用「冷笑道」「沉声道」这类说话动词',
  },
  {
    key: 'suggested_action', label: '希望怎么写', kind: 'textarea',
    help: '可选。给出替代做法比只说「不要」有效。',
    placeholder: '情绪靠动作和对白内容表现，不靠说话动词',
  },
  { key: 'preference_type', label: '分类', kind: 'text', placeholder: '对白 / 叙述 / 节奏' },
];

/** asset_type → 录入字段。大纲（`assetType` 为 null）走独立组件，不在这里。 */
export const FORM_FIELDS: Record<string, FormField[]> = {
  character_relation: [
    { key: 'from_asset_id', label: '关系起点人物', kind: 'text', required: true },
    { key: 'to_asset_id', label: '关系终点人物', kind: 'text', required: true },
    { key: 'relation_type', label: '关系类型', kind: 'enum', required: true, options: [
      { value: 'family', label: '血亲' }, { value: 'master_disciple', label: '师徒' },
      { value: 'ally', label: '结盟' }, { value: 'friend', label: '友人' }, { value: 'romance', label: '情感' },
      { value: 'rival', label: '竞争' }, { value: 'enemy', label: '敌对' }, { value: 'superior', label: '上下级' },
      { value: 'stranger', label: '陌生' }, { value: 'other', label: '其他' },
    ] },
    { key: 'current_state', label: '关系现状', kind: 'textarea' },
    { key: 'description', label: '关系与变化原因', kind: 'textarea' },
    { key: 'is_mutual', label: '双向关系', kind: 'bool' },
    { key: 'established_in_chapter', label: '建立关系的章节', kind: 'chapter' },
    { key: 'last_changed_in_chapter', label: '最近变化章节', kind: 'chapter' },
    { key: 'known_to_from', label: '起点人物知情', kind: 'bool' },
    { key: 'known_to_to', label: '终点人物知情', kind: 'bool' },
  ],
  character: CHARACTER_FIELDS,
  location: LOCATION_FIELDS,
  faction: FACTION_FIELDS,
  world_rule: WORLD_RULE_FIELDS,
  foreshadow: FORESHADOW_FIELDS,
  narrative_line: NARRATIVE_LINE_FIELDS,
  redline: REDLINE_FIELDS,
  author_preference: AUTHOR_PREFERENCE_FIELDS,
};

/** 这一类能不能用表单录入。不能的类型不该显示新建按钮。 */
export function isFormSupported(assetType: string): boolean {
  return assetType in FORM_FIELDS;
}

/**
 * 某类某字段的枚举中文名。不是枚举字段、或没有这个取值时返回 null。
 *
 * 显示端（`assetFields.ts` 的 `formatFieldValue`）也要用这个，而不是那张扁平的
 * `ENUM_LABELS`：扁平表里 `character` 被红线的「针对某角色」占着，叙事线的
 * 人物线因此一直显示成「针对某角色」。带上类型才能分开。
 */
export function enumLabel(assetType: string, key: string, value: string): string | null {
  const field = (FORM_FIELDS[assetType] ?? []).find(item => item.key === key);
  if (field === undefined || field.kind !== 'enum') return null;
  return field.options?.find(option => option.value === value)?.label ?? null;
}

/**
 * 当前取值下该显示哪些字段。
 *
 * 只有红线的 `scope_ref_id` 是条件字段：范围是「全书」时它必须不填，
 * 其余三种范围后端强制要求（`schemas/bible.py:737`）。始终显示会让用户
 * 在全书范围下也填一个没人用的值；始终隐藏会让另外三种范围永远提交失败。
 */
export function visibleFields(assetType: string, values: FormValues): FormField[] {
  const fields = FORM_FIELDS[assetType] ?? [];
  if (assetType !== 'redline') return fields;
  const scope = values['scope'];
  const needsRef = typeof scope === 'string' && scope !== '' && scope !== 'global';
  return needsRef ? fields : fields.filter(field => field.key !== 'scope_ref_id');
}

/**
 * 表单内部取值。
 *
 * 全部存成字符串或布尔，**不在输入过程中转成数字**：转换要求随时是合法数字，
 * 而用户打字的中间态（空串、只输了个「-」）不合法。边打边转会让输入框
 * 在打到一半时自己跳变或清空，这是很难用的输入体验。转换只在提交时做一次。
 */
export type FormValues = Record<string, string | boolean>;

/** 一类资产的空表单。枚举给后端的默认值，避免提交出「空字符串不是合法枚举」。 */
export function emptyValues(assetType: string): FormValues {
  const values: FormValues = {};
  for (const field of FORM_FIELDS[assetType] ?? []) {
    if (field.kind === 'bool') {
      // 伏笔的「读者能察觉」后端默认 true，表单初值要跟它一致，
      // 否则用户不动这个勾选框，存进去的值就和默认值相反。
      values[field.key] = field.key === 'is_visible_to_reader';
    } else {
      values[field.key] = '';
    }
  }
  return values;
}

/** 逗号、中文逗号、换行、顿号都当分隔符——用户不会记得该用哪一个。 */
export function parseList(raw: string): string[] {
  return raw
    .split(/[,，、\n]/)
    .map(item => item.trim())
    .filter(item => item !== '');
}

/**
 * 把表单值转成后端 payload。
 *
 * ## 空值必须**整键省略**，不能传空串
 *
 * payload 模型是 `extra="forbid"` 且多数字段是 `str | None`。传 `''` 给
 * `power_level` 这类字段虽然能过校验，但存进去之后「没填」和「填了空」
 * 就分不出来了——详情页那边靠 `formatFieldValue` 返回 null 来跳过整行，
 * 空串会被当成填过而显示一行空白。
 *
 * 章节号更严格：`ChapterNumber` 是 `int` 且 `ge=1`，传 `''` 直接 422。
 */
export function buildPayload(assetType: string, values: FormValues): Record<string, unknown> {
  const payload: Record<string, unknown> = {};
  for (const field of visibleFields(assetType, values)) {
    const raw = values[field.key];
    if (field.kind === 'bool') {
      payload[field.key] = raw === true;
      continue;
    }
    const text = typeof raw === 'string' ? raw.trim() : '';
    if (text === '') continue;
    if (field.kind === 'list') {
      const items = parseList(text);
      if (items.length > 0) payload[field.key] = items;
      continue;
    }
    if (field.kind === 'chapter' || field.kind === 'int') {
      const parsed = Number(text);
      // 非法数字不塞进 payload：前端已在 validate() 里拦过并给了提示，
      // 这里再塞一个 NaN 会变成 `null`，让后端报一个用户看不懂的类型错误。
      if (Number.isInteger(parsed) && parsed >= 1) payload[field.key] = parsed;
      continue;
    }
    payload[field.key] = text;
  }
  return payload;
}

/** 校验结果：字段键 → 中文错误。`name` 用保留键 `__name__`。 */
export type FormErrors = Record<string, string>;

/** 名称的保留错误键。payload 里没有 `name`，它是外层字段。 */
export const NAME_ERROR_KEY = '__name__';

/**
 * 提交前校验。
 *
 * ## 为什么要在前端重做一遍后端的跨字段校验
 *
 * 后端的校验器（`schemas/bible.py` 里那几个 `model_validator`）报错时，
 * FastAPI 返回的是 422 加一个指向 Pydantic 字段路径的结构。那个结构对用户
 * 毫无意义——他看到的是「保存失败」，却不知道是「退场章节早于出场章节」。
 *
 * 所以这里镜像同样的规则，把错误挂到具体那一栏上。这不是替代后端校验：
 * 后端仍然是权威，前端只是让错误可读、可定位。两边规则若哪天不一致，
 * 表现是「前端放过、后端拒绝」，仍然安全，只是提示会退化成整体错误。
 */
export function validate(assetType: string, name: string, values: FormValues): FormErrors {
  const errors: FormErrors = {};
  if (assetType === 'character_relation' && values.from_asset_id && values.from_asset_id === values.to_asset_id) {
    errors.to_asset_id = '关系双方必须是不同的人物。';
  }

  if (name.trim() === '') {
    errors[NAME_ERROR_KEY] = '名称必填：设定库里靠它找到这一条。';
  } else if (name.trim().length > 200) {
    errors[NAME_ERROR_KEY] = '名称最多 200 字。';
  }

  const fields = visibleFields(assetType, values);
  for (const field of fields) {
    const raw = values[field.key];
    const text = typeof raw === 'string' ? raw.trim() : '';
    if (field.required === true && text === '') {
      errors[field.key] = `${field.label}必填。`;
      continue;
    }
    if (text === '') continue;
    if (field.kind === 'chapter' || field.kind === 'int') {
      const parsed = Number(text);
      if (!Number.isInteger(parsed) || parsed < 1) {
        errors[field.key] = '要填 1 以上的整数章节号。';
      }
    }
  }

  return { ...errors, ...crossFieldErrors(assetType, values, errors) };
}

/** 取一个章节号字段的数值。空或非法返回 null——跨字段比较对这两种一律跳过。 */
function chapterOf(values: FormValues, key: string): number | null {
  const raw = values[key];
  if (typeof raw !== 'string' || raw.trim() === '') return null;
  const parsed = Number(raw.trim());
  return Number.isInteger(parsed) && parsed >= 1 ? parsed : null;
}

/**
 * 镜像后端的三组跨字段校验器。
 *
 * `existing` 是单字段校验已经发现的错误：某一栏本身就填错了（比如章节号
 * 不是整数），就不该再给它叠一条跨字段错误——用户会看到两条互相矛盾的提示。
 */
function crossFieldErrors(
  assetType: string, values: FormValues, existing: FormErrors,
): FormErrors {
  const errors: FormErrors = {};

  if (assetType === 'character') {
    // 后端：`check_exit_after_first_appearance`。
    const first = chapterOf(values, 'first_appearance_chapter');
    const exit = chapterOf(values, 'exit_chapter');
    if (first !== null && exit !== null && exit < first
      && existing['exit_chapter'] === undefined) {
      errors['exit_chapter'] = `退场章节（第 ${exit} 章）不能早于首次出场（第 ${first} 章）。`;
    }
  }

  if (assetType === 'foreshadow') {
    // 后端：`check_state_matches_chapters`。三条规则一条不落。
    const state = values['state'];
    const paid = chapterOf(values, 'paid_off_in_chapter');
    const planted = chapterOf(values, 'planted_in_chapter');
    const paidRaw = values['paid_off_in_chapter'];
    const paidFilled = typeof paidRaw === 'string' && paidRaw.trim() !== '';
    if (state === 'paid_off' && !paidFilled) {
      errors['paid_off_in_chapter'] = '状态是「已回收」就必须填回收章节，'
        + '否则无法校验回收是否发生在埋设之后。';
    } else if (state !== 'paid_off' && paidFilled && existing['paid_off_in_chapter'] === undefined) {
      errors['state'] = '填了实际回收章节，状态却不是「已回收」。请把状态改成「已回收」。';
    } else if (paid !== null && planted !== null && paid < planted
      && existing['paid_off_in_chapter'] === undefined) {
      errors['paid_off_in_chapter'] = `回收章节（第 ${paid} 章）不能早于埋设章节（第 ${planted} 章）。`;
    }
  }

  if (assetType === 'redline') {
    // 后端：`check_scope_ref_present`。
    const scope = values['scope'];
    const ref = values['scope_ref_id'];
    const needsRef = typeof scope === 'string' && scope !== '' && scope !== 'global';
    if (needsRef && (typeof ref !== 'string' || ref.trim() === '')) {
      errors['scope_ref_id'] = '范围不是「全书」时必须指明约束对象，否则判断不出这条红线约束的是谁。';
    }
  }

  return errors;
}

/**
 * 把已有资产的 payload 读回表单（编辑态）。
 *
 * ## 未识别的键会被保留在别处，不在这里丢掉
 *
 * PUT 的 payload 是**整体替换**（`inspectorClient.ts:224` 说明）。如果这里
 * 只读回表单认识的键，提交时就会把 `custom_fields`、`notes` 以及 Agent 写入
 * 的引用类字段（`parent_asset_id` 等）全部清掉——用户只改了一栏描述，
 * 却把别的字段静默删了。这是最危险的一种数据丢失：没有报错，几十章后才发现。
 *
 * 所以调用方要拿 `unmappedKeys()` 的结果，在提交时合并回去。
 */
export function valuesFromPayload(
  assetType: string, payload: Record<string, unknown>,
): FormValues {
  const values = emptyValues(assetType);
  for (const field of FORM_FIELDS[assetType] ?? []) {
    const raw = payload[field.key];
    if (raw === null || raw === undefined) continue;
    if (field.kind === 'bool') {
      values[field.key] = raw === true;
    } else if (field.kind === 'list') {
      values[field.key] = Array.isArray(raw)
        ? raw.filter(item => typeof item === 'string').join('、')
        : '';
    } else if (typeof raw === 'number') {
      values[field.key] = String(raw);
    } else if (typeof raw === 'string') {
      values[field.key] = raw;
    }
  }
  return values;
}

/**
 * payload 里表单不管的键。提交时要原样带回去，见 `valuesFromPayload` 的说明。
 */
export function unmappedPayload(
  assetType: string, payload: Record<string, unknown>,
): Record<string, unknown> {
  const known = new Set((FORM_FIELDS[assetType] ?? []).map(field => field.key));
  const rest: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(payload)) {
    if (!known.has(key)) rest[key] = value;
  }
  return rest;
}
