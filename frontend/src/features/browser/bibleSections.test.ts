/**
 * 资产类型中文名与后端对齐的守卫。
 *
 * ## 为什么要跨语言读文件
 *
 * `ASSET_TYPE_LABEL` 是后端 `ASSET_TYPE_LABELS`（`backend/schemas/bible.py`）
 * 的第二份拷贝。两份拷贝会漂：后端新增一类，前端不改也不报错，只是详情页那行
 * 显示 `character_knowledge` 这种英文枚举值。typecheck 管不到（键是 string），
 * 任何单元测试也管不到（没人断言过那行的内容）。
 *
 * 所以这条守卫直接去读后端那个文件。做法与 `styleCoverage.test.ts` 一致：
 * 用 `node:fs` 读源文件做静态比对。**不是**去起后端进程问接口——那会把一条
 * 静态一致性检查变成集成测试，还会因为后端没跑就红。
 *
 * ## 只对齐键集，不对齐译法
 *
 * 断言的是「两边的类型集合完全一致」，不断言中文字面相同：同一个 `outline`
 * 在后端错误信息里叫「卷纲 / 近纲 / 单章纲」，在界面上未必要用同一串。
 * 漂移的代价在**键**上——键漏了会露英文，译法不同只是措辞选择。
 */

import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

import {
  ASSET_TYPE_LABEL, assetTypeLabel, BIBLE_SECTIONS, bibleSectionForAssetType,
} from '@/features/browser/bibleSections';

const HERE = dirname(fileURLToPath(import.meta.url));
const BIBLE_PY = join(HERE, '..', '..', '..', '..', 'backend', 'schemas', 'bible.py');

/** 从 `ASSET_TYPE_LABELS: dict[AssetType, str] = { ... }` 里抠出枚举成员名。 */
function backendLabelKeys(): string[] {
  const text = readFileSync(BIBLE_PY, 'utf8');
  const start = text.indexOf('ASSET_TYPE_LABELS');
  expect(start).toBeGreaterThan(-1);
  const body = text.slice(start, text.indexOf('\n}', start));
  // AssetType.CHARACTER_KNOWLEDGE: "角色知识状态" → character_knowledge
  // 捕获组在 noUncheckedIndexedAccess 下是 string | undefined，用 ?? '' 兜住：
  // 正则匹配上了就一定有第 1 组，但类型系统不知道，而空串会让下面的数量断言红。
  return [...body.matchAll(/AssetType\.([A-Z_]+):/g)]
    .map(match => (match[1] ?? '').toLowerCase());
}

describe('资产类型中文名不许与后端漂移', () => {
  it('两边的类型集合完全一致', () => {
    const backend = backendLabelKeys();
    // 抠不到就是正则失配（后端改了写法），不能让空集合悄悄通过。
    expect(backend.length).toBeGreaterThanOrEqual(17);
    expect([...backend].sort()).toEqual(Object.keys(ASSET_TYPE_LABEL).sort());
  });

  it('每一类都有非空中文名，且不是英文键名原样照抄', () => {
    for (const [key, label] of Object.entries(ASSET_TYPE_LABEL)) {
      expect(label.trim().length).toBeGreaterThan(0);
      expect(label).not.toBe(key);
    }
  });

  it('未知类型原样返回，便于用户报出问题', () => {
    // 后端加了新类型而这张表还没跟上时，宁可露英文也不能显示空白：
    // 空白让用户既看不懂也报不出是哪一类。
    expect(assetTypeLabel('brand_new_type')).toBe('brand_new_type');
  });

  it('左栏八个分类用的 assetType 都在这张表里', () => {
    // 两张表各管一件事，但分类用的枚举值必须是合法类型——写错一个不会报错，
    // 只会让那个分类永远显示「还没有数据」（BIBLE_SECTIONS 顶部注释那条坑）。
    for (const section of BIBLE_SECTIONS) {
      if (section.assetType === null) continue;
      expect(ASSET_TYPE_LABEL[section.assetType]).toBeDefined();
    }
  });
});

describe('bibleSectionForAssetType', () => {
  it('命名一致性检查的五类里，只有有分类页的三类能跳转', () => {
    // 这张表决定命名面板给不给「点进这条设定」按钮：给了却跳到一个
    // 显示不出它的分类，比不给更糟。
    expect(bibleSectionForAssetType('character')?.id).toBe('characters');
    expect(bibleSectionForAssetType('location')?.id).toBe('locations');
    expect(bibleSectionForAssetType('faction')?.id).toBe('factions');
    expect(bibleSectionForAssetType('item')).toBeUndefined();
    expect(bibleSectionForAssetType('term')).toBeUndefined();
  });
});
