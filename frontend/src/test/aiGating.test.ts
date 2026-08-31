/**
 * 首次启动门禁守卫（规格 18.5、3.2；交付纪律「不得静默失败或回退到任何内置模型」）。
 *
 * ## 为什么需要它
 *
 * 首次启动是**真实初始状态**——迁移 003 把九个能力槽位全建成 NULL，所以任何
 * 装完就打开软件的用户看到的都是「一个模型都没绑」。此时每个 AI 入口都必须
 * 置灰并说明原因；点下去在服务端才失败，对用户是「这软件坏了」。
 *
 * 各屏自己的测试已经逐个断言过门禁（AiToolbar、AiDock、ChapterWizard、
 * HomeDashboard、Phase8Workspace 都有）。这个文件补的是另一件事：
 * **将来新加一个 AI 入口时，有没有人拦。** 逐屏断言覆盖的是今天存在的按钮，
 * 明天新加的那个按钮不会让任何现有断言变红。
 *
 * ## 两部分，各自防一类漏法
 *
 * | 部分 | 防的漏法 |
 * |---|---|
 * | 表驱动 | 往命令表里加一条 `job` 命令，忘了它要受门禁 |
 * | 静态扫描 | 新写一个组件直接调生成接口，绕过 `commandBlocker` |
 *
 * 第二部分是这个文件的主要价值。`commandBlocker` 是集中的，所以走它的新命令
 * 自动继承门禁；真正危险的是**不走它**的新入口——那种情况下所有现有测试
 * 都是绿的，而产品在首次启动状态下有一个点了会静默失败的按钮。
 *
 * ## 覆盖不到的部分（如实记下来）
 *
 * - 静态扫描只回答「这个文件调了生成接口吗」，不回答「它拦得对不对」。
 *   拦得对不对由该组件自己的测试负责，这里只保证**有人在看**。
 * - 命令表之外的 AI 入口（AI 坞、向导、文风蒸馏）不在表驱动那部分里，
 *   它们由静态扫描那部分点名，门禁断言在各自的测试文件里。
 */

import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import {
  CURSOR_COMMANDS, LOCAL_COMMANDS, SELECTION_COMMANDS, TOOLBAR_COMMANDS,
  commandBlocker, type AiCommand,
} from '@/features/manuscript/aiCommands';

const SRC_DIR = dirname(dirname(fileURLToPath(import.meta.url)));

/** 首次启动时 readiness 给出的原因。九槽位全 NULL，所以必需槽位全在里面。 */
const NOT_READY = '需要先在「模型配置」里绑定这些能力槽位：creative_longform。';

/** 「一切就绪」的状态，用作对照组。 */
const READY_STATE = {
  hasChapter: true, hasSelection: true, readOnly: false,
  running: false, notReady: null,
};

describe('命令表：每条 job 命令都受首次启动门禁（表驱动，新增自动覆盖）', () => {
  /*
   * 用 `it.each(TOOLBAR_COMMANDS)` 而不是手写命令清单。
   *
   * 手写清单的问题是它记录的是「写它那天有哪些命令」：往
   * SELECTION_COMMANDS 里加第四条 job 命令，手写清单不会跟着长，
   * 于是新命令一条断言都没有。用真实表驱动，加命令即加覆盖。
   */
  const jobCommands = TOOLBAR_COMMANDS.filter(command => command.kind === 'job');

  it('命令表里确实有 job 命令，否则下面整组是空转', () => {
    // 表驱动测试的固有风险：表空了，所有用例静默不跑，而套件照绿。
    expect(jobCommands.length).toBeGreaterThan(0);
  });

  it.each(jobCommands)('「$label」在未绑定槽位时被拦，且原因是槽位问题', command => {
    const reason = commandBlocker(command, { ...READY_STATE, notReady: NOT_READY });

    /*
     * 断言原因**就是** readiness 那句话，不只是「非 null」。
     *
     * 非 null 的写法会被别的拦截原因满足——比如有人把 job 命令的 target
     * 写成 selection 又恰好没选区，那时返回的是「请先选中一段文字」，
     * 断言照样通过，而未就绪这条通路根本没被验证。
     */
    expect(reason).toBe(NOT_READY);
  });

  it.each(jobCommands)('「$label」在一切就绪时可点，门禁没有写宽', command => {
    /*
     * 反向守卫。少了它，把 commandBlocker 改成「永远返回一个原因」也能让
     * 上面那组全绿——那是最彻底的「安全」，代价是 AI 功能全都用不了。
     */
    expect(commandBlocker(command, READY_STATE)).toBeNull();
  });
});

describe('编辑器本身不受门禁影响（不能让人以为整个软件都不能动）', () => {
  const localCommands = LOCAL_COMMANDS.filter(command => command.kind !== 'job');

  it('本地命令表非空，否则下面这组是空转', () => {
    expect(localCommands.length).toBeGreaterThan(0);
  });

  it.each(localCommands)('「$label」在未绑定槽位时照样可用', command => {
    /*
     * insert 与 panel 两类不调模型：插入设定是从已有资料里选一条塞到光标处，
     * AI 检查是打开一块已经算好的面板。把它们一起灰掉会让首次启动的界面
     * 看起来整个软件都坏了，而用户此刻最需要的恰恰是「先手打正文」。
     */
    expect(commandBlocker(command, { ...READY_STATE, notReady: NOT_READY })).toBeNull();
  });

  it('未就绪时被拦的命令严格等于 job 那一批', () => {
    /*
     * 这一条把上面两组连起来，防的是分类漂移：有人把「插入设定」的 kind
     * 从 insert 改成 job（或反过来把「续写」改成 insert），上面两组都只在
     * 自己那一半里检查，不会发现分类换了边。
     */
    const bl = (command: AiCommand) =>
      commandBlocker(command, { ...READY_STATE, notReady: NOT_READY });
    const blockedLabels = TOOLBAR_COMMANDS.filter(c => bl(c) === NOT_READY).map(c => c.label);
    const jobLabels = TOOLBAR_COMMANDS.filter(c => c.kind === 'job').map(c => c.label);

    expect(new Set(blockedLabels)).toEqual(new Set(jobLabels));
  });
});

describe('门禁不吃掉更具体的原因（用户要知道先做哪件事）', () => {
  it('功能级受阻优先于未就绪：先说「还没通」', () => {
    /*
     * 受阻是「这个功能还没做通」，未就绪是「你还没配模型」。前者用户无法
     * 解决，后者能。顺序反了的话，用户会去配模型，配完发现按钮还是不能用。
     */
    const probe: AiCommand = {
      id: 'probe', label: '探针', kind: 'job', target: 'cursor',
      hint: '仅用于测试', blocked: '这一项还没通。',
    };
    expect(commandBlocker(probe, { ...READY_STATE, notReady: NOT_READY }))
      .toBe('这一项还没通。');
  });

  it('没选章节优先于未就绪：先说「请先选择一个章节」', () => {
    const command = SELECTION_COMMANDS[0] as AiCommand;
    expect(commandBlocker(command, {
      ...READY_STATE, hasChapter: false, notReady: NOT_READY,
    })).toBe('请先选择一个章节。');
  });

  it('未就绪优先于「已有任务在跑」：没绑模型时那个任务根本发不出去', () => {
    const command = CURSOR_COMMANDS[0] as AiCommand;
    expect(commandBlocker(command, {
      ...READY_STATE, running: true, notReady: NOT_READY,
    })).toBe(NOT_READY);
  });
});

/**
 * 会真的调模型的客户端函数。
 *
 * 判据是「这一次调用会不会花 token」，不是「名字里有没有 generate」：
 *
 * - `pauseJob` / `resumeJob` / `cancelJob` 不在里面——控制操作，而且未就绪时
 *   更需要能取消。
 * - `testProvider` / `discoverModels` 不在里面——它们是配置流程**本身**，
 *   要求「先就绪才能测连接」是死锁：不测通就绑不了，不绑就不就绪。
 * - `importKnowledgeDocument` 不在里面——embedding 是可选槽位，未绑定时按
 *   关键词索引降级运行并在 UI 明示（规格 3.1），这是降级不是静默失败。
 * - `runPostcommitTasks` / `retryPostcommitTask` 不在里面——提交后处理是
 *   数据库侧的聚合，不依赖 Provider。
 */
const AI_TRIGGERS = [
  'sendMessage',
  //: `streamMessage` 与 `sendMessage` 是同一次生成的两种取回方式，花一样的
  //: token，所以两个都得在册。漏了流式那个，本项目最主要的 AI 入口
  //: （AiDock）就会整个从扫描结果里消失 —— 这正是接流式时踩到的：
  //: 门禁没坏，是清单不认识新名字，于是守卫反过来报「清单有过期条目」。
  'streamMessage',
  'generateBlueprint',
  'generateChapter',
  'rerunNode',
  'distillStyleProfile',
  'startSelectionOperation',
  'startContinueProse',
  'startSummarize',
  'retryWithFallback',
];

/**
 * 已知会发起 AI 工作的文件，以及它的门禁在哪里被断言。
 *
 * 这份清单是**闸门**，不是文档：新文件调了上面那些函数就必须在这里登记，
 * 登记时要一并回答「门禁在哪测的」。答不上来，说明门禁还没写。
 */
const GATED: Record<string, string> = {
  // 三个选区操作 + 续写 + 总结。门禁集中在 commandBlocker，本文件上半部分守。
  'hooks/useAiCommand.ts': 'aiGating.test.ts（本文件）+ AiToolbar.test.tsx',
  // 对话与起手示例。门禁：AiDock.tsx 的 blocked。
  'features/dock/AiDock.tsx': 'AiDock.test.tsx「未就绪不得发起 AI 工作」',
  // 生成 Blueprint / 开始生成 / 重跑节点。门禁：ChapterWizard.tsx 的 blocked。
  'features/wizard/ChapterWizard.tsx': 'ChapterWizard.test.tsx + FallbackGate.test.tsx',
  // 文风蒸馏。门禁：Phase8Workspace.tsx 的 blockedReason（含云端告知同意）。
  'features/phase8/Phase8Workspace.tsx': 'Phase8Workspace.test.tsx',
  /*
   * 用备用模型重试。它的前提是「已经有一个跑失败的任务」，而未就绪时任务
   * 根本发不出去，所以这里不再重复判 readiness；备选清单由后端下发，
   * 空清单时界面说明没有可用备选。
   */
  'features/wizard/FallbackGate.tsx': 'FallbackGate.test.tsx',
};

/** 递归收集源文件，跳过测试与 services 层（客户端函数的定义处不算入口）。 */
function sourceFiles(): string[] {
  const found: string[] = [];
  const walk = (dir: string) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = join(dir, entry.name);
      if (entry.isDirectory()) {
        if (entry.name !== 'services' && entry.name !== 'test') walk(full);
      } else if (/\.tsx?$/.test(entry.name) && !entry.name.includes('.test.')) {
        found.push(full);
      }
    }
  };
  walk(SRC_DIR);
  return found;
}

describe('新 AI 入口不得绕过门禁（静态扫描）', () => {
  /**
   * 找出所有发起 AI 工作的文件。
   *
   * 按 import 语句判定而不是搜函数名出现过：注释里提到
   * `startSelectionOperation`（aiCommands.ts 就有一处）不算调用，
   * 按名字搜会把它误判成入口。
   */
  function aiEntryFiles(): Map<string, string[]> {
    const entries = new Map<string, string[]>();
    for (const file of sourceFiles()) {
      const text = readFileSync(file, 'utf8');
      // 只看 import 块里的标识符：`import { a, b } from '@/services/...'`。
      const imported = new Set<string>();
      for (const match of text.matchAll(/import\s*\{([^}]*)\}\s*from\s*'[^']*'/g)) {
        for (const name of (match[1] as string).split(',')) {
          imported.add(name.trim().split(/\s+as\s+/)[0] as string);
        }
      }
      const hits = AI_TRIGGERS.filter(name => imported.has(name));
      if (hits.length > 0) {
        entries.set(relative(SRC_DIR, file).replace(/\\/g, '/'), hits);
      }
    }
    return entries;
  }

  it('每个发起 AI 工作的文件都在门禁清单里登记过', () => {
    const found = aiEntryFiles();
    const unregistered = [...found]
      .filter(([file]) => GATED[file] === undefined)
      .map(([file, hits]) => `  ${file} —— 调用了 ${hits.join('、')}`);

    expect(unregistered, [
      `${unregistered.length} 个文件会发起 AI 工作，但没在 GATED 清单里登记：`,
      ...unregistered,
      '',
      '这不是登记问题，是门禁问题：请先确认未绑定必需槽位时这个入口是',
      '置灰并说明原因的（规格 18.5），为它写一条断言，再登记到 GATED，',
      '并在 value 里写明门禁断言在哪个测试文件。',
      '若这个函数其实不花 token，把它从 AI_TRIGGERS 里去掉并说明理由。',
    ].join('\n')).toEqual([]);
  });

  it('门禁清单里没有过期条目', () => {
    /*
     * 让清单只能反映现状。少了这条，重构掉一个入口之后旧条目会一直留着，
     * 「哪些地方会发起 AI 工作」这个信息就慢慢失真——而那是它唯一的价值。
     */
    const found = aiEntryFiles();
    const stale = Object.keys(GATED).filter(file => !found.has(file));
    expect(stale, `这些文件已不再发起 AI 工作，请从 GATED 里删掉：\n${stale.join('\n')}`)
      .toEqual([]);
  });

  it('扫描器确实扫到了东西，不是空转', () => {
    // 正则写坏时「没有未登记文件」同样成立，那时这个守卫已经死了。
    expect(aiEntryFiles().size).toBeGreaterThanOrEqual(Object.keys(GATED).length);
  });
});
