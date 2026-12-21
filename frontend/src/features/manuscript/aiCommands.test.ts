/**
 * AI 命令表与门禁判据测试。
 *
 * ## 为什么这张表值得单独测
 *
 * 它是「改写」这个词在界面上出现两次而通路不同的修法：顶部工具栏与选区浮动栏
 * 共用同一张表，底层只有一条通路。表本身是常量，所以要守的不是它的内容，
 * 而是两件会静默出错的事：
 *
 * 1. **表里的 `operation` 必须是后端真有的三个之一。** 多一个值，前端会拼出
 *    `/api/selection/continue` 这种 404 的 URL——而 404 在这个项目里的高频误诊
 *    是「模型不存在」（见 AGENTS.md Base URL 一节）。
 * 2. **`commandBlocker` 的判定顺序。** 六个条件可能同时成立，而用户只会看到
 *    一句话。顺序错了，界面会告诉他「请先选中一段文字」——他选了，还是不能点，
 *    因为真正的原因是槽位没绑定。
 */

import { describe, expect, it } from 'vitest';

import {
  CURSOR_COMMANDS, LOCAL_COMMANDS, SELECTION_COMMANDS, TOOLBAR_COMMANDS,
  commandBlocker, type AiCommand,
} from '@/features/manuscript/aiCommands';

/** 全部条件都满足的状态。各条用例只把要测的那一项改掉。 */
const READY = {
  hasChapter: true,
  hasSelection: true,
  readOnly: false,
  running: false,
  notReady: null,
} as const;

const rewrite = SELECTION_COMMANDS.find(item => item.id === 'rewrite') as AiCommand;
const continueCommand = CURSOR_COMMANDS.find(item => item.id === 'continue') as AiCommand;
const insertAsset = LOCAL_COMMANDS.find(item => item.id === 'insert-asset') as AiCommand;
const review = LOCAL_COMMANDS.find(item => item.id === 'review') as AiCommand;

describe('命令表本身', () => {
  it('三个选区命令的 operation 与后端真有的端点一一对应', () => {
    /*
     * 后端只有 /api/selection/{polish,rewrite,expand} 三条路由
     * （chapters_router.py 的 build_selection_router）。这里多写一个值，
     * 前端会拼出一个 404 的 URL，而 TypeScript 拦不住字符串拼接。
     */
    expect(SELECTION_COMMANDS.map(item => item.operation).sort())
      .toEqual(['expand', 'polish', 'rewrite']);
  });

  it('续写与总结不再受阻，且不带 operation', () => {
    /*
     * 两者曾经卡在两道关上：`jobs.job_type` 的 CHECK 约束（迁移 017 重建整表
     * 解决），以及图里没有选区分支（现在有了 `_entry_route`）。
     *
     * 不带 `operation` 是另一件事：那个字段专指 `SelectionOperation` 那三个值，
     * 而这两个走自己的端点（`/api/selection/{continue,summarize}`）、请求体
     * 形状也不同。混进来会让类型系统以为它们能走 `startSelectionOperation`，
     * 于是拼出 `/api/selection/continue` 之外的 URL。
     */
    for (const command of CURSOR_COMMANDS) {
      expect(command.blocked, `${command.label} 不该再受阻`).toBeUndefined();
      expect(command.operation, `${command.label} 不该带 operation`).toBeUndefined();
    }
  });

  it('没有任何命令还挂着受阻文案（回归锁）', () => {
    /*
     * 两道关都过了，所以这张表里不该再有 `blocked`。
     *
     * 这条锁住的是「卡点解决了但文案没删」——留着一句已经不成立的解释，
     * 用户会照着它去查一个不存在的问题，比不解释更糟。
     */
    const stillBlocked = TOOLBAR_COMMANDS.filter(item => item.blocked !== undefined);
    expect(stillBlocked.map(item => item.label)).toEqual([]);
  });

  it('提示文案不写成将来时的承诺', () => {
    // devResidue 那条守卫扫的是生产 UI 里的「将在」「敬请期待」。
    // 命令表的文案由常量提供，同一条纪律要在源头上成立。
    for (const command of TOOLBAR_COMMANDS) {
      expect(command.hint).not.toMatch(/敬请期待|即将|将在|后续版本/);
    }
  });

  it('总结的提示说清结果不会被保存', () => {
    /*
     * 摘要只显示不落库：`chapters.summary` 是已提交正文的派生物，而总结跑的是
     * 草稿（最高原则 13）。不说这件事的话，用户会以为章节摘要已经更新了，
     * 而下一次提交后闭环会用另一份覆盖它。
     */
    const summarize = CURSOR_COMMANDS.find(item => item.id === 'summarize');
    expect(summarize?.hint).toMatch(/不会写进|不写进|只给你看/);
  });

  it('不调模型的三个命令都不带 operation', () => {
    // insert / panel 类不产生任务，也就不该有选区端点。
    for (const command of LOCAL_COMMANDS) {
      expect(command.operation, `${command.label} 不该带 operation`).toBeUndefined();
    }
  });

  it('工具栏包含全部三类，且 id 不重复', () => {
    // id 重复会让 AiToolbar 的「一次只展开一个说明」错位——两个按钮同名。
    const ids = TOOLBAR_COMMANDS.map(item => item.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(new Set(TOOLBAR_COMMANDS.map(item => item.kind)))
      .toEqual(new Set(['job', 'insert', 'panel']));
  });
});

describe('commandBlocker 的判定顺序', () => {
  it('全部就绪时可点', () => {
    expect(commandBlocker(rewrite, { ...READY })).toBeNull();
  });

  it('功能级受阻压过其余一切', () => {
    /*
     * 最高优先级。用户解决不了这一条，所以告诉他「请先选中一段文字」是误导：
     * 他选了之后按钮还是不能用。
     *
     * 现在表里没有受阻的命令了（续写与总结都通了），所以用一个合成命令测这条
     * 机制——机制还在，下一个「存在但没通」的功能仍然要走它。删掉这条测试
     * 等于让那个字段变成没人验证过的死代码。
     */
    const blockedCommand: AiCommand = {
      id: 'probe', label: '探针', kind: 'job', target: 'selection',
      hint: '仅用于测试', blocked: '这一项还没通，卡在某处。',
    };
    const blocker = commandBlocker(blockedCommand, {
      hasChapter: false, hasSelection: false, readOnly: true, running: true,
      notReady: '需要先绑定槽位。',
    });
    expect(blocker).toBe(blockedCommand.blocked);
  });

  it('续写不因为没有选区被拦——它的对象是光标', () => {
    /*
     * 续写最常用的场景恰恰是没有选区（光标停在某处接着写）。
     * 把它按 selection 类拦住会让这个功能在最常见的用法下点不动。
     */
    expect(commandBlocker(continueCommand, { ...READY, hasSelection: false }))
      .toBeNull();
  });

  it('总结也不要求选区——没选区就总结整章', () => {
    const summarize = CURSOR_COMMANDS.find(item => item.id === 'summarize') as AiCommand;
    expect(commandBlocker(summarize, { ...READY, hasSelection: false })).toBeNull();
  });

  it('续写与总结仍然受未就绪与并发限制', () => {
    // 它们都是要调模型的 job 类命令，那两条门禁对它们同样成立。
    for (const command of CURSOR_COMMANDS) {
      expect(commandBlocker(command, { ...READY, notReady: '需要先绑定槽位。' }))
        .toContain('绑定');
      expect(commandBlocker(command, { ...READY, running: true }))
        .toContain('已经有一个 AI 任务在跑');
    }
  });

  it('没章节压过没选区', () => {
    // 没有章节时「请先选中一段文字」没有可选的对象。
    expect(commandBlocker(rewrite, { ...READY, hasChapter: false, hasSelection: false }))
      .toBe('请先选择一个章节。');
  });

  it('没选区压过只读、未就绪与已有任务', () => {
    const blocker = commandBlocker(rewrite, {
      ...READY, hasSelection: false, readOnly: true, running: true,
      notReady: '需要先绑定槽位。',
    });
    expect(blocker).toContain('选中一段文字');
  });

  it('只读压过未就绪与已有任务', () => {
    /*
     * 顺序理由：只读态下这个操作根本不该发生，而「去配模型」是一条无用的指路
     * ——配完了在预览态里还是不能改。
     */
    const blocker = commandBlocker(rewrite, {
      ...READY, readOnly: true, running: true, notReady: '需要先绑定槽位。',
    });
    expect(blocker).toContain('预览或只读');
  });

  it('未就绪压过已有任务，且原样透出槽位原因', () => {
    /*
     * 不静默失败、不回退到任何内置模型（规格 18.5、3.2）。原因由 readiness
     * 给出，这里不改写它——改写会丢掉「缺哪个槽位」这个唯一可操作的信息。
     */
    const blocker = commandBlocker(rewrite, {
      ...READY, running: true, notReady: '需要先在「模型配置」里绑定这些能力槽位：creative_longform。',
    });
    expect(blocker).toContain('creative_longform');
  });

  it('已有任务在跑时最后才报，并说明怎么解开', () => {
    const blocker = commandBlocker(rewrite, { ...READY, running: true });
    expect(blocker).toContain('已经有一个 AI 任务在跑');
    // 「等它结束或取消它」是用户唯一能做的两件事，必须说出来。
    expect(blocker).toContain('取消');
  });
});

describe('两类不调模型的命令各自的门禁', () => {
  it('insert 类不受未就绪与已有任务影响', () => {
    /*
     * 它插入的是用户自己选的一条既有设定，没有模型参与。让它跟着模型就绪状态
     * 一起禁用，会变成「模型没配好连插入设定都不能用」——两件无关的事。
     */
    expect(commandBlocker(insertAsset, {
      ...READY, running: true, notReady: '需要先绑定槽位。',
    })).toBeNull();
  });

  it('insert 类在只读态仍被拦住', () => {
    // 它要往正文里写字，预览态的纸不接受写入。
    expect(commandBlocker(insertAsset, { ...READY, readOnly: true }))
      .toContain('预览或只读');
  });

  it('panel 类连只读都不拦——它只是打开一个面板', () => {
    expect(commandBlocker(review, {
      ...READY, readOnly: true, running: true, notReady: '需要先绑定槽位。',
    })).toBeNull();
  });

  it('panel 类没有章节时仍拦住', () => {
    // 审阅面板是「本章的」，没有本章就没有可看的东西。
    expect(commandBlocker(review, { ...READY, hasChapter: false }))
      .toBe('请先选择一个章节。');
  });

  it('两类都不因为没有选区被拦：它们的对象不是选区', () => {
    for (const command of [insertAsset, review]) {
      expect(commandBlocker(command, { ...READY, hasSelection: false }), command.label)
        .toBeNull();
    }
  });
});
