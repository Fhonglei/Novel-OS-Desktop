/**
 * 字数口径的跨语言守卫。
 *
 * ## 它守的是哪一类缺陷
 *
 * 2026-09-06 走查实测：同一章的字数在界面上有三个值，三处都写着「字数」——
 * 左栏卷章树角标 **96**、纸面「当前字数 **107**」、底部状态线「本章 **107** 字」。
 * 数据库侧 `word_count=96`、`length(content)=107`。三套算法：
 *
 * | 位置 | 算法 |
 * |---|---|
 * | 左栏树角标 | 后端 `count_chinese_words`：去空白**去标点**（规格 29.3 的权威口径） |
 * | 底部状态线 | 只去空白（`draft.replace(/\s/g, '').length`） |
 * | 纸面 sheet-meta | 裸 `draft.length` |
 *
 * 作者按字数结算、按字数定目标，而 `identity.target_words` 的进度拿哪个数比，
 * 决定了「达标」这个判断本身。这类缺陷不会让任何测试变红——三处各自的断言
 * 都在各自的口径下成立，只有把三处放在一起看才发现它们互相矛盾。
 *
 * ## 四条断言各防一类漏法
 *
 * | 断言组 | 防的漏法 |
 * |---|---|
 * | 排除表 vs 后端源码 | 后端改了口径（加一个标点），前端镜像原地不动，界面又开始分叉 |
 * | 黄金样本 | 镜像自己写错（漏全角空格、按 UTF-16 码元切） |
 * | 反向扫描 | 新写一处显示又自己算一遍——正是 C1 的成因 |
 * | 唯一定义 | 把排除表复制到第二个文件，两份从此各自漂 |
 *
 * 第三条是这里的主要价值。前两条守的是「现有这一份对不对」，而 C1 的形状是
 * **又长出来一份**：`CandBar.tsx` 与 `CandidateCards.tsx` 曾各有一个私有
 * `countWords`，注释都写着「与全项目一致」，而它们和权威口径差 11%。
 *
 * ## 为什么是镜像加守卫，而不是运行时共享一份表
 *
 * 三条路都想过：
 *
 * 1. **运行时读一份共享 JSON**。sidecar 是 PyInstaller 打包的，数据文件漏进
 *    spec 就是 import 期崩溃——为一张标点表把后端的启动可靠性押上去，不值。
 * 2. **构建期代码生成**。要多一步 CI 必须记得跑的机器，漏跑时生成物过期而
 *    两边都是绿的。
 * 3. **镜像 + 静态守卫**（本文件）。表在 TS 里写死，由这条守卫读 Python 源码
 *    逐字比对。部署期零风险，代价是这个文件必须存在——它红了就是两边分叉了。
 *
 * 黄金样本走的是另一条：它是**纯测试资产**，前后端两侧的测试都读
 * `shared/word-count-samples.json`，谁也不打包进产物，所以没有第 1 条的风险。
 *
 * ## 覆盖不到的部分（如实记下来）
 *
 * - 反向扫描认的是**已经出现过的三种写法**：`replace(/\\s/g,'').length`、
 *   本地 `function countWords`、纸面 `当前字数 {draft.length}`。有人发明
 *   第四种算法，扫不到。兜底靠的是「后端那个数就在同屏的左栏里」——
 *   两个数不一样，用户会看见。
 * - 文风蒸馏页的「当前 N 字」用的是 `sample.trim().length`。那是「这段样章
 *   有没有内容」的门槛，不是章节字数，不在 C1 的三处里，本守卫也不扫它。
 * - 本守卫只回答「口径一致吗」，不回答「这个数该显示在哪」。
 */

import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import { EXCLUDED, countWords } from '@/features/manuscript/wordCount';

const SRC_DIR = dirname(dirname(fileURLToPath(import.meta.url)));
/** 仓库根。`src/test/x.test.ts` → src → frontend → 仓库根。 */
const REPO = dirname(dirname(SRC_DIR));

const STATE_MANAGER = join(REPO, 'backend', 'database', 'state_manager.py');
const SAMPLES = join(REPO, 'shared', 'word-count-samples.json');

interface Sample {
  text: string;
  words: number;
  why: string;
}

function samples(): Sample[] {
  const parsed = JSON.parse(readFileSync(SAMPLES, 'utf8')) as { samples: Sample[] };
  return parsed.samples;
}

/**
 * 从 Python 源码里取出 `名字 = set("……")` 那个字面量的字符集合。
 *
 * 手写一个极小的解析而不是 `eval` 或跨进程调 Python：这条守卫要在前端全量里
 * 毫秒级跑完，起一个 Python 进程会让它变成「有时候环境不对就红」的那种测试。
 *
 * 转义必须自己解：那份标点表里有 `\"`，正则里 `"([^"]*)"` 会在它那里提前收尾，
 * 于是解出来的表少了后半段——而少掉的那一段正好都是半角标点，两边比对
 * 反而「通过」了。所以这里逐字符走，遇到反斜杠就查转义表。
 */
function pythonCharSet(source: string, variable: string): Set<string> {
  const head = new RegExp(`${variable}\\s*=\\s*set\\(\\s*(["'])`).exec(source);
  if (head === null) throw new Error(`后端源码里找不到 ${variable} = set("…")。`);

  const quote = head[1] as string;
  const found = new Set<string>();
  const escapes: Record<string, string> = {
    t: '\t', n: '\n', r: '\r', '\\': '\\', '"': '"', "'": "'", '0': '\0',
  };

  let index = (head.index as number) + head[0].length;
  while (index < source.length) {
    const ch = source[index] as string;
    if (ch === quote) return found;
    if (ch === '\n') break; // 字面量没闭合就撞到行尾，说明形状变了。
    if (ch === '\\') {
      const next = source[index + 1] as string;
      const decoded = escapes[next];
      if (decoded === undefined) throw new Error(`${variable} 里有未知转义 \\${next}。`);
      found.add(decoded);
      index += 2;
      continue;
    }
    found.add(ch);
    index += 1;
  }
  throw new Error(`${variable} 的字面量没有正常闭合，后端那个函数的形状变了。`);
}

describe('排除表与后端 count_chinese_words 逐字一致', () => {
  const python = readFileSync(STATE_MANAGER, 'utf8');

  it('后端那个函数还在，且还是「排除两张表」的形状', () => {
    /*
     * 地基断言。函数改名或改写法（比如换成 `unicodedata.category`）之后，
     * 下面的比对会拿不到表——那时该红的是这一条，报「形状变了」，
     * 而不是让别的断言报一个看不懂的差集。
     */
    expect(python).toContain('def count_chinese_words(');
    expect(python).toMatch(/ch not in excluded and ch not in punctuation/);
  });

  it('并集完全相同——多一个字符或少一个字符都红', () => {
    /*
     * 比**并集**而不是分别比 `excluded` 与 `punctuation`：哪个字符归哪张表
     * 不影响任何行为（两张表在实现里是「或」的关系），把间隔号从标点表挪到
     * 空白表是重构，不是回归。而并集变了一定是行为变了。
     */
    const backend = new Set([
      ...pythonCharSet(python, 'excluded'),
      ...pythonCharSet(python, 'punctuation'),
    ]);

    const missing = [...backend].filter(ch => !EXCLUDED.has(ch));
    const extra = [...EXCLUDED].filter(ch => !backend.has(ch));

    // 报具体差在哪个字符，附码点——「，」和「,」在等宽字体里也难分。
    const show = (list: string[]) =>
      list.map(ch => `${JSON.stringify(ch)}(U+${ch.codePointAt(0)!.toString(16).toUpperCase().padStart(4, '0')})`);
    expect({ 前端漏排除: show(missing), 前端多排除: show(extra) })
      .toEqual({ 前端漏排除: [], 前端多排除: [] });
  });

  it('两张表都非空，否则上面那条是空转', () => {
    expect(pythonCharSet(python, 'excluded').size).toBeGreaterThan(0);
    expect(pythonCharSet(python, 'punctuation').size).toBeGreaterThan(10);
  });

  it('全角空格在表里——中文排版最常见的缩进', () => {
    // 单独钉一条：它在源码里是个看不见的字符，删掉不会有人注意到。
    expect(EXCLUDED.has('　')).toBe(true);
  });
});

describe('黄金样本（与后端测试读同一份）', () => {
  const all = samples();

  it('样本文件读得到且非空，否则下面整组是空转', () => {
    expect(all.length).toBeGreaterThan(8);
  });

  it.each(all)('「$text」= $words 字（$why）', ({ text, words }) => {
    expect(countWords(text)).toBe(words);
  });

  it('样本里确实有「三种算法各不相同」的那一条', () => {
    /*
     * 这一条守的是样本集本身的有效性。若所有样本都只含空白（不含标点），
     * 那么权威口径与「只去空白」在每一条上同值——整组断言会在**旧实现下
     * 也全绿**，于是它守不住 C1。
     */
    const discriminating = all.filter(sample => {
      const stripped = sample.text.replace(/\s/g, '').length;
      return sample.words !== stripped && stripped !== sample.text.length;
    });
    expect(discriminating.length).toBeGreaterThan(0);
  });

  it('样本里确实有「标点不在表里所以计入」的反向条目', () => {
    // 防的是实现被改成按 Unicode 标点类判断：那样 `%`、`／`、`~` 会跟着被排除。
    expect(countWords('进度 50%／已完成~')).toBe(10);
  });
});

/** 递归收集生产源文件（跳过测试与本守卫所在的 test 目录）。 */
function productionFiles(): string[] {
  const found: string[] = [];
  const walk = (dir: string) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = join(dir, entry.name);
      if (entry.isDirectory()) {
        if (entry.name !== 'test' && entry.name !== 'node_modules') walk(full);
      } else if (/\.tsx?$/.test(entry.name) && !entry.name.includes('.test.')) {
        found.push(full);
      }
    }
  };
  walk(SRC_DIR);
  return found;
}

/** 剥注释，避免注释里举例的写法被当成真的实现。 */
function code(file: string): string {
  return readFileSync(file, 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/\/\/.*$/gm, ' ');
}

function rel(file: string): string {
  return relative(SRC_DIR, file).replace(/\\/g, '/');
}

describe('不许再长出第二套算法（反向扫描）', () => {
  const files = productionFiles();

  it('扫到了源文件，否则整组是空转', () => {
    expect(files.length).toBeGreaterThan(50);
  });

  it('没有任何生产文件用 replace(/\\s/g, "").length 当字数', () => {
    /*
     * 这就是 C1 里那两套错口径的写法，三处各写了一份。它读起来非常像对的
     * ——「字数当然不含空白」——所以不能靠 review 拦，得靠这一条。
     */
    const idiom = /replace\(\s*\/\\s\/g\s*,\s*(''|"")\s*\)\s*\.length/;
    const offenders = files.filter(file => idiom.test(code(file))).map(rel);
    expect(offenders).toEqual([]);
  });

  it('排除表只在 wordCount.ts 里出现一份', () => {
    /*
     * 判据取表里几个不会出现在别处的字符连写（`，。！？`）。有人把这张表
     * 复制到第二个文件时，那份副本从此不受上面「与后端逐字一致」的约束，
     * 而两份表长得一样会让人以为它们会一起改。
     */
    const owners = files
      .filter(file => code(file).includes('，。！？'))
      .map(rel);
    expect(owners).toEqual(['features/manuscript/wordCount.ts']);
  });

  it('没有第二个 countWords 定义', () => {
    /*
     * C1 的实际形状不是「算错了」而是「又长出来一份」：`CandBar.tsx` 与
     * `CandidateCards.tsx` 各有一个私有 `countWords`，注释都写着「与全项目
     * 一致」，而两份都与权威口径差 11%。同名同注释，最像已经统一过。
     */
    const defs = files
      .filter(file => /function\s+countWords\b|const\s+countWords\s*=/.test(code(file)))
      .map(rel);
    expect(defs).toEqual(['features/manuscript/wordCount.ts']);
  });

  it('纸面「当前字数」走 countWords，不用串长冒充', () => {
    /*
     * C1 的第三处：`<span>当前字数 {draft.length.toLocaleString(...)}</span>`。
     * 这句连空白都没去，同一章会比左栏多出标点加换行的那一截。
     *
     * 钉的是这句具体写法，不发明「`.length` 当字数」的泛扫描——那种扫法会把
     * 「本章共有意见 N 条」「没有匹配的名字」一起报红，那种红会让人去改
     * 一处没坏的代码。新长出来的错口径由上面两条（replace 写法、第二个
     * countWords）去抓。
     */
    const pane = readFileSync(join(SRC_DIR, 'features/manuscript/ManuscriptPane.tsx'), 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, ' ')
      .replace(/\/\/.*$/gm, ' ');
    /*
     * 参数钉 `sheetContent` 而不是 `draft`，这一条比口径本身更容易错。
     *
     * 预览别章时纸上显示的是被预览那一章（`sheetContent`），而 `draft` 是编辑
     * 缓冲区里本章的正文。数 `draft` 会得到一个口径正确、对象却不是纸上这篇的
     * 数字——比用串长更难发现：串长至少偏得明显，这个偏差看着完全合理。
     */
    expect(pane).toMatch(/当前字数 \{countWords\(sheetContent\)/);
    expect(pane).not.toMatch(/当前字数 \{sheetContent\.length/);
    expect(pane).not.toMatch(/当前字数 \{countWords\(draft\)/);
  });
});
