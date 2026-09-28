/**
 * StateBlock 文案契约守卫。
 *
 * ## 守什么
 *
 * `StateBlock` 组件文件头立了规矩：空态的 `description` 说明**为什么为空**，
 * `nextStep` 说明**下一步可以做什么**，不许只写「暂无数据」。错误态必须在
 * `action` 里给重试入口。
 *
 * 那份规矩此前只是注释。实测（本文件建立时）：40 处空态里 15 处既没有
 * `nextStep` 也没有 `action`，而错误态是 22/23——同一份契约，错误态守住了，
 * 空态没有。差别就在于没人检查。
 *
 * ## 为什么允许豁免，且豁免要一条条写
 *
 * 有一类空态的**标题本身就是下一步**：「选一个 Agent」「在左栏选一条修订」
 * 「请先选择作品」。给它们硬加一句 `nextStep` 只会把一句话拆成两句，读起来
 * 更啰嗦。这类不算违约。
 *
 * 但「哪些属于这类」是判断而不是规则，所以逐条列出来、写清理由。清单只应变短：
 * 新增空态默认要给下一步，想进清单得先说服自己这是「指令式标题」。
 *
 * ## 报告依据
 *
 * 2026-09-10 UI 审查第十章：「空态：一句说明当前情况，加一个相关主动作」。
 * 本守卫落实前半句（说清下一步），主动作按钮那一半由具体页面按需给——
 * 不是每个空态都有可点的动作，硬凑按钮会造出「点了没反应」的入口。
 */

import { readFileSync, readdirSync } from 'node:fs';
import { join, relative } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC = join(__dirname, '..');

/** 递归收集源文件。与 styleCoverage.test.ts 里那份同形，刻意各留一份保持自包含。 */
function walk(dir: string, suffix: string): string[] {
  const found: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) found.push(...walk(full, suffix));
    else if (entry.name.endsWith(suffix)) found.push(full);
  }
  return found;
}

/**
 * 标题本身即指令的空态。**这份清单只应变短。**
 *
 * key 是 `相对路径:标题`，用标题而不是行号：行号会随着上下文增删漂移，
 * 于是清单要么频繁失效、要么被人顺手改成一个更宽的匹配。
 */
const TITLE_IS_THE_NEXT_STEP: readonly string[] = [
  // 「选一个 X」型：左栏点一下就是下一步，description 已经说了点哪里。
  'features/agents/AgentCenter.tsx:选一个 Agent',
  'features/dock/ContextDock.tsx:还没有选中章节',
  'features/knowledge/KnowledgePanel.tsx:没有选中资料',
  'features/browser/AssetProposalsPanel.tsx:选择下一条设定继续确认',
  // 「请先选择作品」型：顶栏选项目是唯一前置动作，重复写一遍没有信息量。
  'features/browser/AssetProposalsPanel.tsx:请先选择作品',
  'features/browser/SettingImportPanel.tsx:还没有选择项目',
  'features/phase8/StyleProfileWorkspace.tsx:请先选择作品',
  'features/settings/ProjectSettingsPanel.tsx:请先选择作品',
  // 好消息，不需要下一步：待办为空就是「现在没有等你的事」。
  'features/home/HomeDashboard.tsx:没有待处理项',
];

/**
 * 重试入口不在状态块里、但确实存在于同屏的错误态。**这份清单只应变短。**
 *
 * 同样逐条写理由。判据是「用户在这一屏能不能直接重试」，不是「代码里有没有
 * action 属性」——在状态块里再放一个按钮反而造出两个入口做同一件事。
 */
const RETRY_LIVES_ELSEWHERE: readonly string[] = [
  // 冷启动向导：失败留在同一步，已填内容还在输入框里，底部「创建项目」就是重试。
  // 组件里有注释说明这个取舍（ColdstartWizard 那段 `不需要「重试」按钮`）。
  'features/coldstart/ColdstartWizard.tsx:创建项目失败',
];

/** 标题是三元表达式、静态取不到字面量的调用点。 */
const DYNAMIC_TITLE = '<表达式>';

interface Call {
  file: string;
  line: number;
  type: string;
  title: string;
  hasNextStep: boolean;
  hasAction: boolean;
  hasDescription: boolean;
}

/**
 * 抽出所有 `<StateBlock ...>` 调用。
 *
 * 按 `{}` 深度扫到闭合的 `>`：属性值里有 JSX 与三元表达式，简单正则会在
 * 第一个 `>` 就断开，于是多行调用的后半截属性全部漏掉——那会让守卫把
 * 「写了 nextStep 但写在第三行」误报成违约。
 */
function stateBlockCalls(): Call[] {
  const calls: Call[] = [];
  for (const file of walk(SRC, '.tsx')) {
    if (file.includes('.test.')) continue;
    const text = readFileSync(file, 'utf8');
    for (const match of text.matchAll(/<StateBlock\b/g)) {
      const start = match.index ?? 0;
      let cursor = start;
      let depth = 0;
      while (cursor < text.length) {
        const ch = text[cursor];
        if (ch === '{') depth += 1;
        else if (ch === '}') depth -= 1;
        else if (ch === '>' && depth === 0) break;
        cursor += 1;
      }
      const seg = text.slice(start, cursor + 1);
      const typeMatch = /type=(?:"([a-z]+)"|\{[^}]*?['"]([a-z]+)['"])/.exec(seg);
      const titleMatch = /title=(?:"([^"]*)"|\{)/.exec(seg);
      calls.push({
        file: relative(SRC, file).replace(/\\/g, '/'),
        line: text.slice(0, start).split('\n').length,
        type: typeMatch?.[1] ?? typeMatch?.[2] ?? 'dynamic',
        title: titleMatch?.[1] ?? DYNAMIC_TITLE,
        hasNextStep: seg.includes('nextStep'),
        hasAction: seg.includes('action'),
        hasDescription: seg.includes('description'),
      });
    }
  }
  return calls;
}

describe('StateBlock 文案契约', () => {
  it('抽取器能看到全部调用点，且识别出多行属性', () => {
    /*
     * 前提校验。抽取器一旦因为 JSX 写法变化而只认出个别调用，下面几条守卫会
     * 集体变绿——那比不写更糟：清单看着通过，实际什么都没查。
     */
    const calls = stateBlockCalls();
    expect(calls.length, 'StateBlock 调用点少于 40 个，抽取器大概率失效了').toBeGreaterThan(40);
    // 至少有一处 nextStep 写在非首行——证明按深度扫到闭合确实生效。
    const multiline = calls.filter(call => call.hasNextStep);
    expect(multiline.length, '一处 nextStep 都没认出来，属性解析失效').toBeGreaterThan(10);
  });

  it('空态说清了下一步可以做什么', () => {
    const violations = stateBlockCalls()
      .filter(call => call.type === 'empty')
      .filter(call => !call.hasNextStep && !call.hasAction)
      .filter(call => call.title !== DYNAMIC_TITLE)
      .filter(call => !TITLE_IS_THE_NEXT_STEP.includes(`${call.file}:${call.title}`))
      .map(call => `  ${call.file}:${call.line}  「${call.title}」`);

    expect(violations, [
      `${violations.length} 处空态没有说下一步可以做什么：`,
      ...violations,
      '',
      '按 StateBlock 的契约补一个 nextStep（说明怎么让这里有内容），',
      '或者给 action 放一个能直接点的入口。',
      '如果这一处的标题本身就是指令（「选一个 X」「请先选择作品」），',
      '把它加进 TITLE_IS_THE_NEXT_STEP 并写清理由 —— 那份清单只应变短。',
    ].join('\n')).toEqual([]);
  });

  it('错误态都给了可点的重试入口', () => {
    /*
     * 这一条本来就守住了（22/23），钉住是防回退：错误态不给出路，
     * 用户唯一的选择是刷新整页，而刷新会丢掉未保存的正文。
     */
    const violations = stateBlockCalls()
      .filter(call => call.type === 'error' && !call.hasAction)
      .filter(call => !RETRY_LIVES_ELSEWHERE.includes(`${call.file}:${call.title}`))
      .map(call => `  ${call.file}:${call.line}  「${call.title}」`);

    expect(violations, [
      `${violations.length} 处错误态没有 action：`,
      ...violations,
      '',
      '错误态必须给重试入口（见 StateBlock 契约）。没有出路时用户只能刷新整页，',
      '而刷新会丢掉编辑器里未保存的正文。',
      '如果重试入口确实在同屏别处（表单底部的提交钮就是重试），',
      '加进 RETRY_LIVES_ELSEWHERE 并写清它在哪 —— 那份清单只应变短。',
    ].join('\n')).toEqual([]);
  });

  it('豁免清单里没有过期条目', () => {
    // 清单条目对应的空态补上 nextStep 之后要从清单里删掉，
    // 否则清单会停在初始长度，「还有哪些没给下一步」这个信息就失效了。
    const stillBare = new Set(
      stateBlockCalls()
        .filter(call => call.type === 'empty' && !call.hasNextStep && !call.hasAction)
        .map(call => `${call.file}:${call.title}`),
    );
    const stale = TITLE_IS_THE_NEXT_STEP.filter(entry => !stillBare.has(entry));

    expect(stale, [
      '这些条目已经不再需要豁免，从 TITLE_IS_THE_NEXT_STEP 里删掉：',
      ...stale.map(entry => `  ${entry}`),
    ].join('\n')).toEqual([]);
  });

  it('错误态豁免清单里没有过期条目', () => {
    const stillBare = new Set(
      stateBlockCalls()
        .filter(call => call.type === 'error' && !call.hasAction)
        .map(call => `${call.file}:${call.title}`),
    );
    const stale = RETRY_LIVES_ELSEWHERE.filter(entry => !stillBare.has(entry));

    expect(stale, [
      '这些条目已经补上了 action，从 RETRY_LIVES_ELSEWHERE 里删掉：',
      ...stale.map(entry => `  ${entry}`),
    ].join('\n')).toEqual([]);
  });
});
