/**
 * 模型中心的页面清单（设计稿模型配置屏左栏八项菜单）。
 *
 * 顺序与项数必须与 ui-mockup-redesign.html 的 `#scrModels` 左栏一致：
 * 模型管理 / 模型路由 / 模型验真 / 备用策略 / API 管理 / 调用统计 /
 * 记忆系统 / 红线管理。改顺序请同时改稿，别只改一边。
 *
 * ## 为什么单独一个文件
 *
 * 页面 id、菜单文案、以及「这一项现在能不能点」这三件事被三处代码用到：
 * 左栏菜单、内容区的分派、以及测试。放在组件里会让测试为了断言文案而
 * 去 import 一个渲染组件。
 *
 * ## 一项刻意不可用
 *
 * **模型验真**还没做。查证过图里那九项探针（流式/JSON/工具调用/长文本…）测的是
 * **能力不是身份**——一个换了壳的模型能全过，当验真用会给虚假安心。
 * 真正可判的是分词器差分（发两次长短不同的请求，比对上游 input_tokens
 * 差值与本地分词器算出的差值），且只能单边判定：明显偏离是硬证据，
 * 落在容差内不能证明是真的。这条通路本身可行但工作量独立，暂缓。
 *
 * **备用策略已经落地**（`FallbackPage`）：只登记候选与优先级，失败时弹确认、
 * 用户点了才换，不静默切模型。文件头曾经把它和验真并列成「还没做」，
 * 清单里却已经没有 `pending`——读注释的人会以为这一页是空的。
 *
 * 置灰项点开后必须说清「为什么还没有」，不能只是一个点不动的字。
 * 一个没有解释的灰色菜单项，用户会当成功能坏了。
 */

export type ModelCenterPage =
  | 'models'
  | 'assignment'
  | 'verify'
  | 'fallback'
  | 'api'
  | 'usage'
  | 'memory'
  | 'redline';

export interface ModelCenterPageMeta {
  id: ModelCenterPage;
  label: string;
  /** 菜单项下的一行说明。让用户不点开也知道这一页管什么。 */
  hint: string;
  /** 尚未实现的页面：点开只显示原因，不给任何控件。 */
  pending?: string;
}

export const MODEL_CENTER_PAGES: ModelCenterPageMeta[] = [
  {
    id: 'models',
    label: '模型管理',
    hint: '每个 Provider 下有哪些模型、上下文长度与能力',
  },
  {
    /*
     * 设计稿这一项叫「模型路由」。id 保持 `assignment` 不改——它是
     * localStorage 里记住的「上次停在哪一页」的键值，改了会让老用户
     * 下次打开落到一个不存在的页上。显示名与 id 本来就该分开。
     */
    id: 'assignment',
    label: '模型路由',
    hint: '九个能力槽位与三十个 Agent 各用哪个模型',
  },
  {
    id: 'verify',
    label: '模型验真',
    hint: '确认上游给的是不是它声称的那个模型',
    pending:
      '这一项还没做，因为最直观的做法是错的。'
      + '按「发九种探针看支持哪些能力」来验真，测的是能力而不是身份——'
      + '一个换了壳的模型能全部通过，于是给出虚假安心。'
      + '真正可判的是分词器差分：发两次正文长短不同、其余相同的请求，'
      + '上游返回的 input_tokens 差值必须等于该分词器算出的差值。'
      + '这条通路只能单边判定（明显偏离是硬证据，落在容差内不能证明是真的），'
      + '工作量独立，所以单独做。',
  },
  {
    id: 'fallback',
    label: '备用策略',
    hint: '主模型调用失败时，可以换哪些模型重试',
  },
  {
    id: 'api',
    label: 'API 管理',
    hint: 'Provider、Base URL、API Key 与连接测试',
  },
  {
    id: 'usage',
    label: '调用统计',
    hint: 'token、费用、按 Agent 与按天的分布',
  },
  {
    id: 'memory',
    label: '记忆系统',
    hint: '向量化用哪个模型，语义检索是否可用',
  },
  {
    /*
     * 红线管理（设计稿左栏第八项）。
     *
     * 与设定页的「红线」分类看同一批数据，但这一页回答的是「红线这套机制
     * 现在生不生效」——它必须和 redline_checker 的槽位绑定状态放在一起。
     * 详见 RedlinePage.tsx 的文件头。
     */
    id: 'redline',
    label: '红线管理',
    hint: '绝对不能出现的内容，以及检测是否真的生效',
  },
];

/** 默认落在哪一页。模型管理是这一屏最常来的地方。 */
export const DEFAULT_MODEL_CENTER_PAGE: ModelCenterPage = 'models';

export function pageMetaOf(id: ModelCenterPage): ModelCenterPageMeta {
  const found = MODEL_CENTER_PAGES.find(page => page.id === id);
  if (found === undefined) {
    // 不静默回落：id 是联合类型，走到这里说明清单与类型脱节了。
    throw new Error(`模型中心没有页面 ${id}。MODEL_CENTER_PAGES 与类型不一致。`);
  }
  return found;
}
