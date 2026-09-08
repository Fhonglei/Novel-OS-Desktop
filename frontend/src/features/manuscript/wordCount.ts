/**
 * 字数口径。全前端只有这一份。
 *
 * ## 权威在后端
 *
 * 规格 29.3：「字数是确定性任务，用代码统计，不做成 Agent」，且「中文字数按
 * 字符数计，排除空白与常见标点」。这条口径的权威实现是
 * `backend/database/state_manager.py` 的 `count_chinese_words`——它算出的数
 * 落进 `chapters.word_count`，而那一列是左栏卷章树的角标、统计页的总字数、
 * 今日新增差分、完成率进度条共同的来源。
 *
 * 前端要在用户打字时立刻显示字数，等不了一次往返，所以这里必须有一份镜像。
 * 镜像的代价由 `test/wordCountCaliber.test.ts` 付：它读后端那个函数的源码，
 * 把两侧的字符表逐字比对，不一致就红。黄金样本也不在两侧各写一份，
 * 两边一起读 `shared/word-count-samples.json`。
 *
 * ## 为什么要较真到这一步
 *
 * 改之前同一章的字数在界面上有三个值（缺陷 C1）：左栏树 96（后端口径）、
 * 底部状态线 107（只去空白）、纸面「当前字数」107（裸 `draft.length`）。
 * 作者按字数结算、按字数定目标，差 11% 且三处不一致时他无法知道该信哪个；
 * 而「达标」这个判断本身取决于拿哪个数去比 `target_words`。
 *
 * ## 排除表是一份具体清单，不是「所有标点」
 *
 * 不要改成按 Unicode 标点类判断。那样 `%`、`／`、`~` 会跟着被排除，而后端
 * 没排除它们——两边就又分叉了，且分叉的方向是「前端显示得比入库的少」。
 * 要动这份表，先改后端那个权威实现。
 */

/** 空白。与后端 `count_chinese_words` 的 `excluded` 同源，含全角空格。 */
const EXCLUDED_WHITESPACE = ' \t\n\r　';

/** 常见标点。与后端 `count_chinese_words` 的 `punctuation` 同源。 */
const EXCLUDED_PUNCTUATION = '，。！？；：、“”‘’（）《》〈〉—…·「」『』【】,.!?;:"\'()<>-[]{}';

/**
 * 两张表的并集。导出是给 `test/wordCountCaliber.test.ts` 逐字比对后端源码用的。
 *
 * 导出并集而不是两张表：哪个字符归哪张表不影响行为（实现里是「或」的关系），
 * 而并集变了一定是行为变了。
 */
export const EXCLUDED: ReadonlySet<string> = new Set([
  ...EXCLUDED_WHITESPACE, ...EXCLUDED_PUNCTUATION,
]);

/**
 * 中文字数。
 *
 * 用 `for...of` 而不是 `text.split('')`：后者按 UTF-16 码元切，emoji 与
 * 部分生僻字（CJK 扩展 B 区，`𠮷` 这类）是代理对，会被算成两个字符。
 * Python 那侧按码点迭代，所以这里也必须按码点。
 */
export function countWords(text: string): number {
  let count = 0;
  for (const ch of text) {
    if (!EXCLUDED.has(ch)) count += 1;
  }
  return count;
}
