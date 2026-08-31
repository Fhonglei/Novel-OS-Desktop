/**
 * 录入字段规格的测试。
 *
 * ## 这里测的是「与后端契约一致」，不是「函数会跑」
 *
 * 最容易出且最难发现的错误是键名或枚举值和 `backend/schemas/bible.py` 不一致：
 * 不会报错，只会让那一栏永远存不进去，或者让用户选到一个后端不认的值。
 * 所以下面的断言大量在核对具体的字面量——看起来啰嗦，但那正是它的作用。
 */

import { describe, expect, it } from 'vitest';

import {
  FORM_FIELDS,
  NAME_ERROR_KEY,
  buildPayload,
  emptyValues,
  enumLabel,
  isFormSupported,
  parseList,
  unmappedPayload,
  validate,
  valuesFromPayload,
  visibleFields,
} from '@/features/browser/assetFormFields';
import type { FormValues } from '@/features/browser/assetFormFields';

describe('七类字段规格', () => {
  it('七类都有字段表，大纲没有', () => {
    for (const type of [
      'character', 'location', 'faction', 'world_rule',
      'foreshadow', 'narrative_line', 'redline',
    ]) {
      expect(isFormSupported(type), type).toBe(true);
      expect(FORM_FIELDS[type]!.length, type).toBeGreaterThan(0);
    }
    // 大纲走 OutlineList，不该有录入表单。
    expect(isFormSupported('outline')).toBe(false);
  });

  it('后端有 min_length=1 的字段都标了必填', () => {
    /*
     * 这四个字段在 `schemas/bible.py` 里是 `Field(min_length=1)` 或无默认值。
     * 漏标必填的症状是：用户不填就提交，拿到一个 422 和 Pydantic 字段路径。
     */
    const required = (type: string) => FORM_FIELDS[type]!
      .filter(field => field.required === true)
      .map(field => field.key);

    expect(required('world_rule')).toContain('description');
    expect(required('foreshadow')).toContain('hint_description');
    expect(required('redline')).toContain('statement');
    expect(required('narrative_line')).toContain('line_type');
  });

  it('引用类字段不进表单——填 asset_id 是不可能的', () => {
    const allKeys = Object.values(FORM_FIELDS).flat().map(field => field.key);
    for (const key of [
      'parent_asset_id', 'controlled_by_asset_id', 'leader_asset_id',
      'headquarters_asset_id', 'related_character_asset_ids',
      'related_line_asset_ids', 'related_foreshadow_asset_ids',
      'ally_asset_ids', 'enemy_asset_ids', 'travel_notes',
    ]) {
      expect(allKeys, key).not.toContain(key);
    }
    // 红线的 scope_ref_id 是例外：后端在三种范围下强制要求它。
    expect(FORM_FIELDS['redline']!.map(f => f.key)).toContain('scope_ref_id');
  });
});

describe('枚举取值与后端一致', () => {
  const optionsOf = (type: string, key: string) =>
    (FORM_FIELDS[type]!.find(field => field.key === key)?.options ?? [])
      .map(option => option.value);

  it('叙事线的九种线类型齐全，且人物线是 character', () => {
    /*
     * `assetFields.ts` 的扁平表把人物线写成了 `character_arc`——后端没有这个值。
     * 而 `character` 在那张表里被红线的「针对角色」占了，所以人物线一直显示成
     * 「针对某角色」。选项挂在字段上就不会串味，这条断言锁住这一点。
     */
    expect(optionsOf('narrative_line', 'line_type')).toEqual([
      'main', 'sub', 'open', 'hidden', 'character', 'romance',
      'faction', 'foreshadow', 'payoff',
    ]);
    const lineType = FORM_FIELDS['narrative_line']!.find(f => f.key === 'line_type');
    expect(lineType!.options!.find(o => o.value === 'character')!.label).toBe('人物线');

    const scope = FORM_FIELDS['redline']!.find(f => f.key === 'scope');
    expect(scope!.options!.find(o => o.value === 'character')!.label).toBe('针对某角色');
  });

  it('叙事线状态是 paused，不是 stalled', () => {
    expect(optionsOf('narrative_line', 'state')).toEqual([
      'not_started', 'active', 'paused', 'resolved', 'abandoned',
    ]);
  });

  it('伏笔状态六个都在，含容易漏的 hinted', () => {
    expect(optionsOf('foreshadow', 'state')).toEqual([
      'planned', 'planted', 'hinted', 'reinforced', 'paid_off', 'abandoned',
    ]);
  });

  it('角色定位与生死、世界规则类型、红线范围与后端逐值对应', () => {
    expect(optionsOf('character', 'role_type')).toEqual([
      'protagonist', 'deuteragonist', 'supporting', 'antagonist', 'minor',
    ]);
    expect(optionsOf('character', 'vital_status')).toEqual([
      'alive', 'dead', 'missing', 'unknown',
    ]);
    expect(optionsOf('world_rule', 'rule_type')).toEqual([
      'power_system', 'natural_law', 'social_rule', 'taboo', 'other',
    ]);
    expect(optionsOf('redline', 'scope')).toEqual([
      'global', 'volume', 'character', 'plot',
    ]);
  });
});

describe('enumLabel：显示端也要按类型翻译', () => {
  it('同一个枚举值在两类里翻成不同的词', () => {
    /*
     * 这是修掉的一个真实显示缺陷：`assetFields.ts` 的扁平 `ENUM_LABELS` 里
     * `character` 被红线的「针对某角色」占着，于是叙事线的人物线一直显示成
     * 「针对某角色」——用户看到的分类是错的，而且不会有任何报错。
     */
    expect(enumLabel('narrative_line', 'line_type', 'character')).toBe('人物线');
    expect(enumLabel('redline', 'scope', 'character')).toBe('针对某角色');
  });

  it('不是枚举字段、或后端没有这个取值时返回 null', () => {
    // 返回 null 让调用方回退到原样显示——显示英文原值比显示空白更容易被发现。
    expect(enumLabel('character', 'identity', 'protagonist')).toBeNull();
    expect(enumLabel('character', 'role_type', 'nonexistent')).toBeNull();
    expect(enumLabel('unknown_type', 'role_type', 'protagonist')).toBeNull();
  });

  it('叙事线状态在显示端也是 paused 而不是 stalled', () => {
    expect(enumLabel('narrative_line', 'state', 'paused')).toBe('暂停');
  });
});

describe('buildPayload', () => {
  it('空值整键省略，不传空串', () => {
    /*
     * 传 `''` 给 `power_level` 能过校验，但存进去之后「没填」和「填了空」
     * 就分不出来——详情页靠值为 null 跳过整行，空串会显示一行空白。
     */
    const values = emptyValues('character');
    values['identity'] = '  ';
    const payload = buildPayload('character', values);
    expect(payload['identity']).toBeUndefined();
    expect(payload['power_level']).toBeUndefined();
    // 勾选框例外：false 是有意义的取值，必须传。
    expect(Object.keys(payload)).not.toContain('aliases');
  });

  it('章节号转成整数，非法值不塞进 payload', () => {
    const values = emptyValues('character');
    values['first_appearance_chapter'] = '12';
    expect(buildPayload('character', values)['first_appearance_chapter']).toBe(12);

    // 非整数与 0 都不合法（后端 ge=1）。塞 NaN 会变成 null，报一个用户看不懂的类型错。
    for (const bad of ['abc', '0', '-3', '1.5']) {
      values['first_appearance_chapter'] = bad;
      expect(buildPayload('character', values)['first_appearance_chapter'], bad)
        .toBeUndefined();
    }
  });

  it('列表字段按四种分隔符切开，空项丢掉', () => {
    expect(parseList('御剑术，焚天诀、踏云步\n无名剑法, ')).toEqual([
      '御剑术', '焚天诀', '踏云步', '无名剑法',
    ]);
    // 全是分隔符时该得到空数组，而不是一串空字符串。
    expect(parseList('，、\n,')).toEqual([]);
  });

  it('列表为空时整键省略', () => {
    const values = emptyValues('character');
    values['aliases'] = '，、';
    expect(buildPayload('character', values)['aliases']).toBeUndefined();
  });

  it('伏笔的读者可见默认 true，与后端默认一致', () => {
    // 表单初值若与后端默认相反，用户不动这个框，存进去的值就是反的。
    expect(emptyValues('foreshadow')['is_visible_to_reader']).toBe(true);
    expect(buildPayload('foreshadow', emptyValues('foreshadow'))['is_visible_to_reader'])
      .toBe(true);
  });

  it('红线范围是全书时不传 scope_ref_id', () => {
    const values: FormValues = { ...emptyValues('redline'), statement: '不得泄露血脉', scope: 'global', scope_ref_id: '残留值' };
    expect(buildPayload('redline', values)['scope_ref_id']).toBeUndefined();
    values['scope'] = 'volume';
    values['scope_ref_id'] = '第三卷';
    expect(buildPayload('redline', values)['scope_ref_id']).toBe('第三卷');
  });
});

describe('validate：名称与必填', () => {
  it('名称空或超长都拦下', () => {
    expect(validate('character', '   ', emptyValues('character'))[NAME_ERROR_KEY])
      .toContain('必填');
    expect(validate('character', 'x'.repeat(201), emptyValues('character'))[NAME_ERROR_KEY])
      .toContain('200');
    expect(validate('character', '云无羁', emptyValues('character'))[NAME_ERROR_KEY])
      .toBeUndefined();
  });

  it('必填字段空着时错误挂在那一栏上', () => {
    const errors = validate('world_rule', '灵气浓度', emptyValues('world_rule'));
    expect(errors['description']).toContain('必填');
  });

  it('章节号非整数时给的是「填整数」而不是整体失败', () => {
    const values = emptyValues('character');
    values['first_appearance_chapter'] = '第十二章';
    expect(validate('character', '云无羁', values)['first_appearance_chapter'])
      .toContain('整数');
  });
});

describe('validate：镜像后端的跨字段校验器', () => {
  it('退场章节早于首次出场——对应 check_exit_after_first_appearance', () => {
    const values = emptyValues('character');
    values['first_appearance_chapter'] = '20';
    values['exit_chapter'] = '5';
    const errors = validate('character', '云无羁', values);
    expect(errors['exit_chapter']).toContain('不能早于');
    // 消息里要带上两个具体章号，否则用户得自己回去数。
    expect(errors['exit_chapter']).toContain('20');
    expect(errors['exit_chapter']).toContain('5');

    values['exit_chapter'] = '20';
    expect(validate('character', '云无羁', values)['exit_chapter']).toBeUndefined();
  });

  it('伏笔三条状态规则一条不落——对应 check_state_matches_chapters', () => {
    const base = () => ({ ...emptyValues('foreshadow'), hint_description: '胎记与壁画同纹' });

    // 1. 状态已回收却没填回收章节。
    const missing = { ...base(), state: 'paid_off' };
    expect(validate('foreshadow', '血脉伏笔', missing)['paid_off_in_chapter'])
      .toContain('必须填回收章节');

    // 2. 填了回收章节但状态不是已回收。错误挂在 state 上——要改的是状态。
    const mismatch = { ...base(), state: 'planted', paid_off_in_chapter: '40' };
    expect(validate('foreshadow', '血脉伏笔', mismatch)['state'])
      .toContain('已回收');

    // 3. 回收早于埋设。
    const reversed = { ...base(), state: 'paid_off', planted_in_chapter: '30', paid_off_in_chapter: '10' };
    expect(validate('foreshadow', '血脉伏笔', reversed)['paid_off_in_chapter'])
      .toContain('不能早于埋设章节');

    // 合法组合不该报错。
    const ok = { ...base(), state: 'paid_off', planted_in_chapter: '10', paid_off_in_chapter: '30' };
    const errors = validate('foreshadow', '血脉伏笔', ok);
    expect(errors['paid_off_in_chapter']).toBeUndefined();
    expect(errors['state']).toBeUndefined();
  });

  it('红线范围不是全书就必须指明对象——对应 check_scope_ref_present', () => {
    const base = { ...emptyValues('redline'), statement: '不得泄露血脉' };
    for (const scope of ['volume', 'character', 'plot']) {
      const values = { ...base, scope };
      expect(validate('redline', '血脉保护', values)['scope_ref_id'], scope)
        .toContain('必须指明约束对象');
    }
    // 全书范围不需要，也不该因为它空着而报错。
    expect(validate('redline', '血脉保护', { ...base, scope: 'global' })['scope_ref_id'])
      .toBeUndefined();
    // 给了对象就通过。
    expect(validate('redline', '血脉保护', { ...base, scope: 'volume', scope_ref_id: '第三卷' })['scope_ref_id'])
      .toBeUndefined();
  });

  it('同一栏不会同时叠单字段错误与跨字段错误', () => {
    // 章节号本身就不是数字时，只提示「填整数」——再叠一条「早于出场」
    // 会给出两条互相矛盾的提示。
    const values = emptyValues('character');
    values['first_appearance_chapter'] = '20';
    values['exit_chapter'] = 'abc';
    expect(validate('character', '云无羁', values)['exit_chapter']).toContain('整数');
  });
});

describe('编辑态：读回与整体替换', () => {
  it('payload 读回表单后再提交，值不变形', () => {
    const original = {
      role_type: 'protagonist',
      identity: '被青岚宗放逐的前任少主',
      aliases: ['云无羁', '黑焰公子'],
      first_appearance_chapter: 3,
      vital_status: 'alive',
      is_visible_to_reader: false,
    };
    const values = valuesFromPayload('character', original);
    expect(values['role_type']).toBe('protagonist');
    expect(values['aliases']).toBe('云无羁、黑焰公子');
    expect(values['first_appearance_chapter']).toBe('3');

    const rebuilt = buildPayload('character', values);
    expect(rebuilt['role_type']).toBe('protagonist');
    expect(rebuilt['aliases']).toEqual(['云无羁', '黑焰公子']);
    expect(rebuilt['first_appearance_chapter']).toBe(3);
  });

  it('表单不认识的键必须能原样带回——否则 PUT 会静默删掉它们', () => {
    /*
     * 这是最危险的一种数据丢失：PUT 的 payload 是整体替换，用户只改了一栏描述，
     * 却把 `custom_fields`、`notes` 和 Agent 写的引用字段全清了。不报错，
     * 几十章后才发现。所以 unmappedPayload 必须把它们都捞出来。
     */
    const stored = {
      identity: '前任少主',
      notes: '作者自己的备注',
      custom_fields: { 生辰: '冬月初七' },
      parent_asset_id: 'a-7f3c',
      growth_arc: '从放逐到夺回宗门',
    };
    const rest = unmappedPayload('character', stored);
    expect(rest).toEqual({
      notes: '作者自己的备注',
      custom_fields: { 生辰: '冬月初七' },
      parent_asset_id: 'a-7f3c',
    });
    // 表单管的键不该出现在 rest 里，否则合并时会用旧值盖掉用户的修改。
    expect(rest['identity']).toBeUndefined();
    expect(rest['growth_arc']).toBeUndefined();
  });

  it('读回时 null 与缺失都留空，不写成字符串 "null"', () => {
    const values = valuesFromPayload('character', { identity: null, appearance: undefined });
    expect(values['identity']).toBe('');
    expect(values['appearance']).toBe('');
  });
});

describe('visibleFields', () => {
  it('红线的约束对象只在需要时出现', () => {
    const keys = (values: FormValues) =>
      visibleFields('redline', values).map(field => field.key);
    expect(keys({ scope: 'global' })).not.toContain('scope_ref_id');
    // 还没选范围时也不显示：默认是全书。
    expect(keys({ scope: '' })).not.toContain('scope_ref_id');
    expect(keys({ scope: 'character' })).toContain('scope_ref_id');
  });

  it('其余六类的字段集不随取值变化', () => {
    for (const type of ['character', 'location', 'faction', 'world_rule', 'foreshadow', 'narrative_line']) {
      expect(visibleFields(type, {}).length, type).toBe(FORM_FIELDS[type]!.length);
    }
  });
});
