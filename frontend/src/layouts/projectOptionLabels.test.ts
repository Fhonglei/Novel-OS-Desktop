/**
 * 顶栏项目下拉的选项文本。
 *
 * ## 为什么值得单独一组用例
 *
 * 实机上有四个项目都叫「选区分支真机验证」（同一批脚本造的），下拉里四行文本
 * 逐字相同、只有 value 不同——用户没有任何依据判断该选哪一个，只能挨个试。
 * 原生 `<option>` 不能排版，区分信息只能拼进文本里，所以这个函数是那个问题
 * 唯一的修法。
 *
 * 逐级加料的分寸是这里主要锁的东西：标题唯一时多加一个字都是噪音，
 * 而撞到最后必须保证任意两行不同——否则等于没修。
 */

import { describe, expect, it } from 'vitest';

import { projectOptionLabels } from '@/layouts/TopBar';
import { projectStub } from '@/test/novelTreeFixture';

describe('项目下拉的选项文本', () => {
  it('标题唯一时只显示标题，不加任何噪音', () => {
    const labels = projectOptionLabels([
      projectStub({ project_id: 'a', title: '九天剑主', volume_count: 3 }),
      projectStub({ project_id: 'b', title: '血月纪年', volume_count: 1 }),
    ]);

    expect(labels.get('a')).toBe('九天剑主');
    expect(labels.get('b')).toBe('血月纪年');
  });

  it('同名时用卷章与字数区分', () => {
    const labels = projectOptionLabels([
      projectStub({
        project_id: 'a', title: '同名', volume_count: 3, chapter_count: 40,
        committed_word_count: 123_000,
      }),
      projectStub({
        project_id: 'b', title: '同名', volume_count: 1, chapter_count: 2,
        committed_word_count: 800,
      }),
    ]);

    expect(labels.get('a')).toBe('同名（3 卷 40 章 · 12.3 万字）');
    expect(labels.get('b')).toBe('同名（1 卷 2 章 · 800字）');
  });

  it('卷章字数也一样时补更新时间', () => {
    const labels = projectOptionLabels([
      projectStub({
        project_id: 'a', title: '同名', committed_word_count: 0,
        updated_at: '2026-08-22T11:57:00',
      }),
      projectStub({
        project_id: 'b', title: '同名', committed_word_count: 0,
        updated_at: '2026-08-19T17:07:00',
      }),
    ]);

    expect(labels.get('a')).toContain('08-22 11:57');
    expect(labels.get('b')).toContain('08-19 17:07');
    expect(labels.get('a')).not.toBe(labels.get('b'));
  });

  /*
    这是最关键的一条：同一批脚本造出来的项目，统计与更新时间可以全都一样。
    此时内容上确实不可区分，唯一诚实的依据只剩身份本身——但无论如何，
    任意两行必须不同，否则这个函数就没有意义。
  */
  it('全都一样时补 id，保证任意两行不同', () => {
    const same = {
      title: '选区分支真机验证',
      volume_count: 1,
      chapter_count: 1,
      committed_word_count: 0,
      updated_at: '2026-08-22T11:57:00',
    };
    const labels = projectOptionLabels([
      projectStub({ ...same, project_id: 'cb26535a18f0' }),
      projectStub({ ...same, project_id: 'e37b998fe1d1' }),
      projectStub({ ...same, project_id: 'af93477e5501' }),
      projectStub({ ...same, project_id: '7e936e076da2' }),
    ]);

    const texts = [...labels.values()];
    expect(texts).toHaveLength(4);
    expect(new Set(texts).size).toBe(4);
  });

  it('id 前缀撞了会自动加长，不是写死 6 位', () => {
    const same = {
      title: '同名',
      volume_count: 0,
      chapter_count: 0,
      committed_word_count: 0,
      updated_at: '2026-08-22T11:57:00',
    };
    // 前 8 位相同，第 9 位才分开：写死 6 位的实现会让这两行完全一样。
    const labels = projectOptionLabels([
      projectStub({ ...same, project_id: 'aaaaaaaa1111' }),
      projectStub({ ...same, project_id: 'aaaaaaaa2222' }),
    ]);

    expect(labels.get('aaaaaaaa1111')).not.toBe(labels.get('aaaaaaaa2222'));
  });

  it('缺 updated_at 时不显示 Invalid Date', () => {
    const same = { title: '同名', volume_count: 0, chapter_count: 0 };
    const labels = projectOptionLabels([
      projectStub({ ...same, project_id: 'a' }),
      projectStub({ ...same, project_id: 'b' }),
    ]);

    for (const text of labels.values()) {
      expect(text).not.toContain('Invalid');
      expect(text).not.toContain('NaN');
    }
  });

  it('committed_word_count 缺席时只报卷章，不显示 undefined', () => {
    const labels = projectOptionLabels([
      projectStub({ project_id: 'a', title: '同名', volume_count: 2, chapter_count: 5 }),
      projectStub({ project_id: 'b', title: '同名', volume_count: 1, chapter_count: 1 }),
    ]);

    expect(labels.get('a')).toBe('同名（2 卷 5 章）');
    expect(labels.get('b')).toBe('同名（1 卷 1 章）');
  });

  it('空列表不炸', () => {
    expect(projectOptionLabels([]).size).toBe(0);
  });
});
