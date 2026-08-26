/**
 * 顶栏导航的六个去处（信息架构）。
 *
 * ## 为什么需要这张表
 *
 * 两张设计稿的顶栏导航项**不一致**：图 1 是「首页/模型中心/Agent中心/知识库/
 * 设置」，图 2 是「首页/创作/知识库/AI编辑部/数据统计/模型配置」。同一个位置
 * 两套清单，说明那不是两个设计而是一个还没定的信息架构。这张表是定下来的那一版。
 *
 * ## 四条边界，逐条写下来
 *
 * 1. **设定 ≠ 知识库**。设定是小说本体的结构化数据（世界观 / 人物 / 势力 /
 *    伏笔），住在左栏项目树与 `bible` 覆盖层里；知识库是**外部资料**——
 *    用户拖进来的 docx / pdf / txt，经解析、切分、向量化后供检索。
 *    两者的写入闸门完全不同：设定改动要走 Canon 确认（原则 11、12、13），
 *    外部资料只是检索材料，本身不进小说记忆（原则 17）。混成一个入口，
 *    用户会以为导进去的参考小说自动成了自己的设定。
 *
 * 2. **Agent 中心 ≠ 右坞的编辑部**。前者是后台管理：建 / 删 Agent、改 Prompt、
 *    指定模型与权限、看 Agent 日志。后者是创作页的实时面板，只回答一件事——
 *    「现在编辑部在干什么」。一个管人，一个看他们干活。合成一个会让「改
 *    Prompt」这种影响所有后续章节的动作，出现在一个用户每天盯着看进度的面板里。
 *
 * 3. **数据统计 ≠ 调用统计**。前者是作者视角的小说数据（总字数、章节完成率、
 *    每日产出趋势），后者是基础设施数据（token、费用、成功率），已经在
 *    模型中心里。放一起会让「我写了多少」和「我花了多少钱」共用一屏，
 *    而这两件事的使用时机完全不同。
 *
 * 4. **创作 = 工作台本身**。手稿常驻中栏、永不被替换（shell.css 原则 1），
 *    所以「创作」不是一个可跳转的目标页，它是三栏工作区这个位置本身。
 *    导航里保留这一项是为了让用户从别的顶层位置**回到**工作台。
 *
 * ## pending 这套机制现在没有在用的项，但不要删
 *
 * 知识库、Agent 中心、数据统计原先都是 `pending`（可点、点开说明为什么还没有，
 * 沿用 `features/settings/modelCenterPages.ts` 的惯例），现在三项都有真实现了。
 *
 * 惯例本身仍然有效：下一个还没做的去处该继续走「可点、点开说明原因」，
 * 而不是留一个点了没反应的死按钮。去掉某项的 `pending` 时必须同步改
 * `OverlayRouter` 的 `PENDING_VIEWS`——漏改的话一个做好的页面会被占位说明
 * 盖住。有一条测试钉住这两处的一致性。
 *
 * ## 数据统计放了什么、没放什么
 *
 * 放的是作者视角：字数、章节完成率、日产出、审校意见分布、AI 改写接受率。
 * **没放**「AI 生成字数 / 人工修改字数」——那不是遗漏而是一个决定：
 * AI 改写不在版本表留版本，所以它与手工编辑无法区分（理由见
 * `backend/schemas/stats.py` 的 `StatsUnavailable`）。改写的贡献改用接受率衡量。
 */

import type { OverlayView } from '@/types/ui';

export type NavDestination =
  | 'home'
  | 'write'
  | 'knowledge'
  | 'agents'
  | 'stats'
  | 'models';

export interface NavDestinationMeta {
  id: NavDestination;
  label: string;
  /** 这一项管什么。hover 与 pending 说明共用。 */
  hint: string;
  /**
   * 点它去哪。
   *
   * - `place`：切换顶层位置（驾驶舱 / 工作区）。
   * - `overlay`：在工作区里打开某个覆盖层。
   * - 都没有且有 `pending`：只显示说明。
   */
  place?: 'home' | 'workspace';
  overlay?: OverlayView;
  /** 尚未实现：点开只说明为什么，不给控件。 */
  pending?: string;
}

export const NAV_DESTINATIONS: NavDestinationMeta[] = [
  {
    id: 'home',
    label: '首页',
    hint: '驾驶舱：项目卡、待办与最近任务',
    place: 'home',
  },
  {
    id: 'write',
    label: '创作',
    hint: '三栏工作台：左栏卷章、中栏手稿、右坞编辑部',
    // 手稿常驻中栏，所以「创作」就是回到工作区这个位置本身。
    place: 'workspace',
  },
  {
    id: 'knowledge',
    label: '知识库',
    hint: '导入外部资料，解析切分后供检索',
    place: 'workspace',
    overlay: 'knowledge',
  },
  {
    id: 'agents',
    /*
     * 阶段 8 已落地，但**只读**：看职责、槽位、当前模型与解析来源。
     *
     * hint 里刻意不再写「与权限」——建 / 删 Agent 与权限编辑不在这一页。
     * 权限规则（规格 7.5）没有对应库表，做成可编辑就会出现「改完存不进去」，
     * 那比不做更糟。改 Prompt 与改模型绑定各有自己的页面，这一页只提供跳转。
     *
     * 它与右坞的「编辑部」不是一回事：这里看 Agent 的静态定义，
     * 那里看他们正在干活。
     */
    label: 'Agent 中心',
    hint: '三十个 Agent 的职责、槽位与当前模型（只读）',
    /*
     * 这两行曾经漏掉：阶段 8 摘掉 pending 时只删没补。后果不是报错——
     * navigate() 的兜底分支把 id 当 OverlayView 打开，恰好 'agents' 也是
     * 合法的覆盖层名，所以界面上看不出问题。但兜底分支是给「未实现项」
     * 走的路，已实现的项走它，等于这一项的去处靠巧合成立。
     */
    place: 'workspace',
    overlay: 'agents',
  },
  {
    id: 'stats',
    label: '数据统计',
    hint: '作者视角的小说数据：字数、章节完成率、产出趋势、审校与改写处置',
    place: 'workspace',
    overlay: 'stats',
  },
  {
    id: 'models',
    label: '模型配置',
    hint: '七项：模型管理、任务分配、调用统计、备用策略、API、记忆系统',
    place: 'workspace',
    overlay: 'settings',
  },
];

export function navMetaOf(id: NavDestination): NavDestinationMeta {
  const found = NAV_DESTINATIONS.find(item => item.id === id);
  if (found === undefined) {
    // 不静默回落：id 是联合类型，走到这里说明清单与类型脱节了。
    throw new Error(`导航里没有 ${id}。NAV_DESTINATIONS 与类型不一致。`);
  }
  return found;
}
