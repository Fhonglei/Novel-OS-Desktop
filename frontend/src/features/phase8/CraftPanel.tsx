/**
 * 写作手法参考（设计稿 `#scrCraft`，第 2962–3034 行）。
 *
 * ## 设计稿画的东西后端没有，但结构可以用
 *
 * 设计稿画的是一个**手法库**：28 条可复用手法分 6 类（悬念与钩子、场景转换、
 * 对白技巧……），每条带「被引用 17 次」的运行统计。后端**没有这个东西**——
 * 没有手法表、没有分类、没有引用计数。
 *
 * 真实存在的是 `CraftReference`（`craft_router` 两个端点）：它是**作品设定**
 * ——题材、核心爽点、金手指及其限制、主角弧线、节奏配比、角色配置、
 * 伏笔跨度、钩子分布、开篇、硬约束。这些是写作 Agent 生成时读的参数，
 * 与「手法库」是两种东西。
 *
 * 所以这一屏保留设计稿的**布局**（左分类导航 + 右主区），但分类换成
 * `CraftReference` 真实的字段组。照抄那 28 条手法只能编出来，
 * 而编出来的东西存不进去、也没人读。
 *
 * ## 迁移前这一块是整个项目最欠开发的
 *
 * 原实现是一行压缩代码，12 个字段只暴露了 5 个（题材、爽点、爽点间隔、
 * 伏笔跨度、钩子连用）。金手指、主角弧线、角色配置、开篇、硬约束这些
 * 后端存得下、Agent 也会读的字段，界面上根本填不了——用户只能通过
 * 别的途径写进去，或者永远是空的。
 *
 * ## 它是参考，不是 Canon
 *
 * `craft_reference` 是一条 `status` 为 canon/plan/candidate 的资产，但这一页
 * 改的是「怎么写」的参数，不是「故事里发生了什么」的事实。
 * 顶部那句边界说明要留着。
 */

import { useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';
import type { CraftReference } from '@/types/phase8';

/** 一组字段。`id` 用于左栏导航定位。 */
interface CraftGroup {
  id: string;
  label: string;
  /** 这一组回答什么问题。写在主区标题下，不是装饰。 */
  desc: string;
}

/**
 * 字段分组。顺序＝从大到小：先定题材与爽点，再定金手指与主角，
 * 最后才是节奏、伏笔这些执行层参数。
 */
const GROUPS: CraftGroup[] = [
  { id: 'genre', label: '题材与爽点', desc: '这本书是什么类型，读者为什么追。' },
  { id: 'finger', label: '金手指', desc: '主角的核心优势、它的限制，以及第一次失效在第几章。' },
  { id: 'arc', label: '主角弧线', desc: '主角要什么、被什么挡着、每卷付出什么代价。' },
  { id: 'pacing', label: '节奏', desc: '多少字给一次爽点，冲突来源怎么配比。' },
  { id: 'cast', label: '角色配置', desc: '女主数量、登场章节、角色之间怎么区分开。' },
  { id: 'foreshadow', label: '伏笔', desc: '典型跨度多少章，同时最多留几条未回收。' },
  { id: 'hook', label: '钩子', desc: '章末钩子的类型分布与同类型最多连用几次。' },
  { id: 'opening', label: '开篇', desc: '前 200 字。它决定读者留不留下来。' },
  { id: 'rules', label: '硬约束', desc: '绝对不能违反的写作规则。' },
];

interface Props {
  craft: CraftReference;
  setCraft: (value: CraftReference) => void;
  onLoad: () => void;
  onSave: () => void;
  disabled: boolean;
  /** 去知识库。设计稿「从知识库提取」的出口。 */
  onOpenKnowledge?: (() => void) | undefined;
}

export function CraftPanel({
  craft, setCraft, onLoad, onSave, disabled, onOpenKnowledge,
}: Props) {
  const [groupId, setGroupId] = useState(GROUPS[0]!.id);
  const group = GROUPS.find(item => item.id === groupId) ?? GROUPS[0]!;

  /** 每组填了多少项。左栏用它标出哪些还是空的。 */
  const filled = countFilled(craft);

  return <MkScope><div className="ov-split">
    <nav className="ov-nav" aria-label="创作基线分类">
      {GROUPS.map(item => {
        const stat = filled[item.id] ?? { done: 0, total: 0 };
        const active = item.id === groupId;
        return <button
          key={item.id}
          type="button"
          className={`ov-nav-item${active ? ' on' : ''}`}
          aria-current={active ? 'true' : undefined}
          onClick={() => setGroupId(item.id)}
        >
          {item.label}
          {/*
            计数是「填了几项 / 共几项」，不是设计稿的「被引用 17 次」——
            后者需要运行统计，后端没有。这个数字的用处是让用户看出
            哪几组还空着，而空着的组 Agent 就少一层参数。
          */}
          <span className={`count${stat.done === 0 ? '' : ' amber'}`}>
            {stat.done}/{stat.total}
          </span>
        </button>;
      })}
      <div className="ag-foot" style={{ marginTop: 14 }}>
        <Icon name="shield" small />
        <span>当前作品的写作参数</span>
      </div>
    </nav>

    <div className="ov-main">
      <div style={{ display: 'flex', gap: 8, marginBottom: 14, alignItems: 'center' }}>
        <button type="button" className="btn small" onClick={onLoad} disabled={disabled}>
          读取
        </button>
        <button type="button" className="btn small primary" onClick={onSave} disabled={disabled}>
          保存
        </button>
        {onOpenKnowledge !== undefined && <button
          type="button"
          className="btn small"
          onClick={onOpenKnowledge}
        >打开知识库</button>}
        <span className="hint" style={{ marginLeft: 'auto' }}>
          创作基线供写作参考，正式设定仍需单独确认
        </span>
      </div>

      <div className="sec-h" style={{ marginBottom: 4 }}>{group.label}</div>
      <p className="sec-desc">{group.desc}</p>

      {groupId === 'genre' && <>
        <Text
          label="题材"
          value={craft.genre}
          placeholder="例如：东方修仙、都市异能"
          disabled={disabled}
          onChange={value => setCraft({ ...craft, genre: value })}
        />
        <Area
          label="核心爽点"
          value={craft.core_appeal}
          placeholder="读者追这本书的根本原因。写具体，不要写「主角很强」。"
          disabled={disabled}
          onChange={value => setCraft({ ...craft, core_appeal: value })}
        />
      </>}

      {groupId === 'finger' && <>
        <Area
          label="金手指是什么"
          value={craft.golden_finger.what}
          placeholder="主角的核心优势。"
          disabled={disabled}
          onChange={value => setCraft({
            ...craft, golden_finger: { ...craft.golden_finger, what: value },
          })}
        />
        {/*
          限制这一项比「是什么」更重要：没有限制的金手指会让所有冲突失效，
          而 Agent 会照着写，结果是几十章之后故事没有张力。
        */}
        <Area
          label="它的限制"
          value={craft.golden_finger.limits}
          placeholder="没有限制的金手指会让所有冲突失效。写清它做不到什么、代价是什么。"
          disabled={disabled}
          onChange={value => setCraft({
            ...craft, golden_finger: { ...craft.golden_finger, limits: value },
          })}
        />
        <Num
          label="第一次失效在第几章"
          value={craft.golden_finger.first_failure_chapter}
          hint="金手指第一次不管用的章节。让它早点失效一次，读者才会相信后面的危机。"
          disabled={disabled}
          onChange={value => setCraft({
            ...craft, golden_finger: { ...craft.golden_finger, first_failure_chapter: value },
          })}
        />
      </>}

      {groupId === 'arc' && <>
        <Area
          label="主角想要什么"
          value={craft.protagonist_arc.wants}
          disabled={disabled}
          onChange={value => setCraft({
            ...craft, protagonist_arc: { ...craft.protagonist_arc, wants: value },
          })}
        />
        <Area
          label="被什么挡着"
          value={craft.protagonist_arc.obstacle}
          disabled={disabled}
          onChange={value => setCraft({
            ...craft, protagonist_arc: { ...craft.protagonist_arc, obstacle: value },
          })}
        />
        <Area
          label="每卷付出的代价"
          value={craft.protagonist_arc.cost_per_volume}
          placeholder="不付代价的成长读起来是流水账。"
          disabled={disabled}
          onChange={value => setCraft({
            ...craft, protagonist_arc: { ...craft.protagonist_arc, cost_per_volume: value },
          })}
        />
      </>}

      {groupId === 'pacing' && <>
        <Num
          label="爽点间隔（字）"
          value={craft.pacing.payoff_interval_words}
          hint="多少字给一次回报。连载题材通常在两千到四千之间。"
          disabled={disabled}
          onChange={value => setCraft({
            ...craft, pacing: { ...craft.pacing, payoff_interval_words: value },
          })}
        />
        <Num
          label="单卷长度（字）"
          value={craft.pacing.volume_length}
          disabled={disabled}
          onChange={value => setCraft({
            ...craft, pacing: { ...craft.pacing, volume_length: value },
          })}
        />
        <div className="sec-h" style={{ margin: '18px 0 4px' }}>冲突来源配比</div>
        <p className="sec-desc">
          三项之和不必是 100——它们是相对权重，Agent 按比例安排冲突来源。
        </p>
        <Num
          label="人物冲突"
          value={craft.pacing.conflict_mix.character}
          disabled={disabled}
          onChange={value => setCraft({
            ...craft,
            pacing: {
              ...craft.pacing,
              conflict_mix: { ...craft.pacing.conflict_mix, character: value },
            },
          })}
        />
        <Num
          label="环境冲突"
          value={craft.pacing.conflict_mix.environment}
          disabled={disabled}
          onChange={value => setCraft({
            ...craft,
            pacing: {
              ...craft.pacing,
              conflict_mix: { ...craft.pacing.conflict_mix, environment: value },
            },
          })}
        />
        <Num
          label="自我冲突"
          value={craft.pacing.conflict_mix.self_conflict}
          disabled={disabled}
          onChange={value => setCraft({
            ...craft,
            pacing: {
              ...craft.pacing,
              conflict_mix: { ...craft.pacing.conflict_mix, self_conflict: value },
            },
          })}
        />
      </>}

      {groupId === 'cast' && <>
        <Num
          label="女主数量"
          value={craft.cast.female_lead_count}
          disabled={disabled}
          onChange={value => setCraft({
            ...craft, cast: { ...craft.cast, female_lead_count: value },
          })}
        />
        <List
          label="登场章节"
          values={craft.cast.debut_chapters.map(String)}
          placeholder="章号，一行一个"
          hint="重要角色各自第一次出场的章号。"
          disabled={disabled}
          onChange={values => setCraft({
            ...craft,
            cast: {
              ...craft.cast,
              /* 只收能解析成正整数的：一个 NaN 会让后端校验整条失败。 */
              debut_chapters: values
                .map(item => Number.parseInt(item, 10))
                .filter(item => Number.isFinite(item) && item > 0),
            },
          })}
        />
        <List
          label="角色区分方式"
          values={craft.cast.role_differentiation}
          placeholder="一行一条"
          hint="每个重要角色靠什么与其他人区分开——说话方式、行为准则、想要的东西。"
          disabled={disabled}
          onChange={values => setCraft({
            ...craft, cast: { ...craft.cast, role_differentiation: values },
          })}
        />
      </>}

      {groupId === 'foreshadow' && <>
        <Num
          label="典型跨度（章）"
          value={craft.foreshadow.typical_span}
          hint="埋下到回收之间通常隔多少章。"
          disabled={disabled}
          onChange={value => setCraft({
            ...craft, foreshadow: { ...craft.foreshadow, typical_span: value },
          })}
        />
        <Num
          label="同时最多未回收"
          value={craft.foreshadow.max_open_count}
          hint="超过这个数，读者会记不住哪条线还开着。"
          disabled={disabled}
          onChange={value => setCraft({
            ...craft, foreshadow: { ...craft.foreshadow, max_open_count: value },
          })}
        />
      </>}

      {groupId === 'hook' && <>
        <Num
          label="同类型最多连用"
          value={craft.hook.max_same_type_streak}
          hint="连着几章用同一种章末钩子，读者就会预判到，钩子失效。"
          disabled={disabled}
          onChange={value => setCraft({
            ...craft, hook: { ...craft.hook, max_same_type_streak: value },
          })}
        />
        {/*
          类型分布是 Record<string, number>。这里只读展示：它由钩子类型的
          实际使用统计得出，手填一份权重会与实际用法脱节。
        */}
        {Object.keys(craft.hook.type_distribution).length > 0
          ? <>
              <div className="sec-h" style={{ margin: '18px 0 9px' }}>类型分布</div>
              <div className="cx-tbl">
                {Object.entries(craft.hook.type_distribution).map(([type, weight]) => <div
                  key={type}
                  className="cx-r"
                  style={{ gridTemplateColumns: 'minmax(0,1fr) 92px' }}
                >
                  <span className="nm">{type}</span>
                  <span className="mono">{weight}</span>
                </div>)}
              </div>
            </>
          : <p className="hint">
              还没有钩子类型分布。它由实际用法统计得出，不在这里手填——
              手填一份权重会与正文里真正用的钩子脱节。
            </p>}
      </>}

      {groupId === 'opening' && <Area
        label="前 200 字"
        value={craft.opening.first_200_words}
        rows={8}
        placeholder="开篇前 200 字。它决定读者留不留下来，值得单独打磨。"
        disabled={disabled}
        onChange={value => setCraft({
          ...craft, opening: { ...craft.opening, first_200_words: value },
        })}
      />}

      {groupId === 'rules' && <>
        <List
          label="硬约束"
          values={craft.hard_constraints}
          placeholder="一行一条"
          hint="绝对不能违反的写作规则。它们会随上下文注入，写的时候也会行内提示。"
          disabled={disabled}
          onChange={values => setCraft({ ...craft, hard_constraints: values })}
        />
        <p className="note" style={{ marginTop: 12 }}>
          <b>硬约束与「红线」不是一回事。</b>
          这里的硬约束是**写法**上的（例如「不写全知视角」「不用现代词汇」）；
          红线是**内容**上绝对不能出现的东西，它在设定那一屏，属于 Canon。
        </p>
      </>}

      <p className="hint" style={{ marginTop: 18 }}>
        {craft.version !== null && `当前版本 v${craft.version}`}
        {craft.updated_at !== null && ` · 更新于 ${craft.updated_at}`}
        {craft.version === null && '还没有保存过。填完点「保存」。'}
      </p>
    </div>
  </div></MkScope>;
}

/** 单行文本。 */
function Text({ label, value, placeholder, disabled, onChange }: {
  label: string;
  value: string | null;
  placeholder?: string;
  disabled: boolean;
  onChange: (value: string | null) => void;
}) {
  return <label className="field">
    <span>{label}</span>
    <input
      value={value ?? ''}
      placeholder={placeholder}
      disabled={disabled}
      onChange={event => onChange(event.target.value || null)}
    />
  </label>;
}

/** 多行文本。 */
function Area({ label, value, placeholder, rows = 3, disabled, onChange }: {
  label: string;
  value: string | null;
  placeholder?: string;
  rows?: number;
  disabled: boolean;
  onChange: (value: string | null) => void;
}) {
  return <label className="field">
    <span>{label}</span>
    <textarea
      value={value ?? ''}
      rows={rows}
      placeholder={placeholder}
      disabled={disabled}
      onChange={event => onChange(event.target.value || null)}
    />
  </label>;
}

/**
 * 数字。
 *
 * 空串映射成 `null` 而不是 0：这些字段的「没填」与「填了 0」含义不同——
 * 「爽点间隔 0 字」是个荒谬的值，而「还没定」是正常状态。
 */
function Num({ label, value, hint, disabled, onChange }: {
  label: string;
  value: number | null;
  hint?: string;
  disabled: boolean;
  onChange: (value: number | null) => void;
}) {
  return <label className="field">
    <span>{label}</span>
    <input
      type="number"
      min="1"
      value={value ?? ''}
      disabled={disabled}
      onChange={event => onChange(event.target.value ? Number(event.target.value) : null)}
    />
    {hint !== undefined && <span className="hint">{hint}</span>}
  </label>;
}

/**
 * 字符串数组，用换行分隔编辑。
 *
 * 不做「加一行 / 删一行」的按钮组：那种控件在这里没有收益，而换行分隔
 * 让用户可以直接从别处整段粘贴进来——填这几项时通常就是这么干的。
 */
function List({ label, values, placeholder, hint, disabled, onChange }: {
  label: string;
  values: string[];
  placeholder?: string;
  hint?: string;
  disabled: boolean;
  onChange: (values: string[]) => void;
}) {
  return <label className="field">
    <span>{label}</span>
    <textarea
      value={values.join('\n')}
      rows={Math.max(3, Math.min(10, values.length + 1))}
      placeholder={placeholder}
      disabled={disabled}
      onChange={event => onChange(
        event.target.value.split('\n').map(item => item.trim()).filter(item => item !== ''),
      )}
    />
    {hint !== undefined && <span className="hint">{hint}</span>}
  </label>;
}

/**
 * 每组填了几项。
 *
 * 用途是让左栏标出哪几组还空着——空着的组 Agent 就少一层参数，
 * 而那不会报错，只会让生成结果少一层约束。
 */
function countFilled(craft: CraftReference): Record<string, { done: number; total: number }> {
  const has = (value: unknown) =>
    value !== null && value !== undefined && value !== ''
    && !(Array.isArray(value) && value.length === 0);

  return {
    genre: tally([craft.genre, craft.core_appeal]),
    finger: tally([
      craft.golden_finger.what,
      craft.golden_finger.limits,
      craft.golden_finger.first_failure_chapter,
    ]),
    arc: tally([
      craft.protagonist_arc.wants,
      craft.protagonist_arc.obstacle,
      craft.protagonist_arc.cost_per_volume,
    ]),
    pacing: tally([
      craft.pacing.payoff_interval_words,
      craft.pacing.volume_length,
      craft.pacing.conflict_mix.character,
      craft.pacing.conflict_mix.environment,
      craft.pacing.conflict_mix.self_conflict,
    ]),
    cast: tally([
      craft.cast.female_lead_count,
      craft.cast.debut_chapters,
      craft.cast.role_differentiation,
    ]),
    foreshadow: tally([craft.foreshadow.typical_span, craft.foreshadow.max_open_count]),
    hook: tally([craft.hook.max_same_type_streak, Object.keys(craft.hook.type_distribution)]),
    opening: tally([craft.opening.first_200_words]),
    rules: tally([craft.hard_constraints]),
  };

  function tally(items: unknown[]) {
    return { done: items.filter(has).length, total: items.length };
  }
}
