/**
 * 模型管理页顶部的就绪自检条（设计稿 2176-2184 的 `.note`）。
 *
 * ## 为什么它必须在页面最上面
 *
 * 页面底部已经有一张 `ConfigCheck` 逐条列出九个槽位。那张卡是**校对**用的：
 * 用户想确认自己把哪个模型指给了哪个槽位。这一条是**告警**用的：用户刚打开
 * 这一页，还不知道有没有事。
 *
 * 两者不能互相替代。只有底部那张卡时，「两个必需槽位没绑、三个功能已停用」
 * 这个结论要滚过整页模型卡片才看得到——而那恰恰是他现在最需要知道的一件事。
 * 设计稿把它放在 `.ov-hd` 之后、第一个 `.sec` 之前，就是这个道理。
 *
 * ## 判定不在这里做
 *
 * 用 `resolveReadiness` 那一份（`readinessState.ts`）。这一条和顶栏那颗灯、
 * 底部那张卡说的必须是同一件事——三处各判一次，迟早出现「顶栏说未就绪、
 * 这里说一切正常」。
 *
 * ## 三种状态，不是两种
 *
 * 稿上画了三条：未绑定（红）、首次启动九个全未绑定（红，文案不同）、
 * 读不到状态（琥珀）。已就绪时**一条都不画**——没有问题的时候页面顶部
 * 不该有一条横幅，那会训练用户忽略这个位置。
 */

import type { ReadinessReport } from '@/types/models';
import { SLOT_LABELS } from '@/features/settings/slots';
import { resolveReadiness } from '@/features/settings/readinessState';
import type { ModelCenterPage } from '@/features/settings/modelCenterPages';

interface ReadinessNoteProps {
  readiness: ReadinessReport | null;
  loading: boolean;
  error: string | null;
  /** 已配置的模型数。用来区分「首次启动」与「有模型但没绑」。 */
  modelCount: number;
  /** 跳到模型路由页去绑。稿上那个 `data-mp-goto="route"` 按钮。 */
  onGoto: (page: ModelCenterPage) => void;
}

export function ReadinessNote({
  readiness, loading, error, modelCount, onGoto,
}: ReadinessNoteProps) {
  const state = resolveReadiness(readiness, loading, error);
  // 操作就绪结果已在主清单展示，完整槽位诊断只在高级配置保留。
  if (readiness?.operations && !error) return null;

  /*
   * 加载中不画。
   * 这一条是告警，而「正在检查」不是告警——画出来会让页面每次打开都先闪一条
   * 横幅再消失，用户学会的是「顶部那条不用看」。底部那张卡有加载态，够了。
   */
  if (state.phase === 'loading' || state.phase === 'ready') return null;

  // 读不到状态：琥珀。刻意不说「有问题」，因为不知道有没有问题。
  if (state.phase === 'failed' || state.phase === 'unknown') {
    return <p className="note warn" style={{ marginBottom: 16 }}>
      <b>无法确认就绪状态。</b>
      读不到槽位绑定，因此不能判断哪些功能可用。在确认之前，不要假设 AI 功能正常。
      {/*
        失败的具体原因不在这里说，交给下面的「配置检查」块
        （`ConfigCheck.tsx:148` 会写出「读取就绪状态失败：…这是后端连接问题，
        不是模型配置问题」）。两处都说会让同一句话在一屏里出现两遍——用户
        读到第二遍时会去找两者的差别，而并没有差别。

        这一条留「不要假设 AI 功能正常」，那是它独有的作用：它是告警，
        配置检查是诊断。
      */}
    </p>;
  }

  const unbound = readiness?.unbound_required_slots ?? [];
  const blocked = readiness?.blocked_features ?? [];

  /*
   * 一个模型都没有时走「首次启动」那一条。
   * 判据用模型数而不是「未绑定数 == 7」：必需槽位有七个，写死这个数字会在
   * 规格改槽位数时变成一条永不出现的分支（而那时它恰恰最该出现）。
   */
  if (modelCount === 0) {
    return <p className="note red" style={{ marginBottom: 16 }}>
      <b>就绪自检：{unbound.length} 个必需槽位全部未绑定。</b>
      系统不会替你选模型，
      也不回退到内置模型。先添加一个 Provider 与模型，再把模型指给各槽位；
      也可以用下方推荐模板一次配好。
      <button
        type="button"
        className="btn small"
        style={{ marginLeft: 8 }}
        onClick={() => onGoto('assignment')}
      >前往模型路由</button>
    </p>;
  }

  return <p className="note red" style={{ marginBottom: 16 }}>
    <b>就绪自检：{unbound.length} 个必需槽位未绑定。</b>
    {/*
      点名是哪几个槽位，而不是只报数量。
      「2 个必需槽位未绑定」这句话用户没法据它行动——他还得去别处查是哪两个。
      稿上写的是 `extraction_structured 与 continuity_check`，用的是槽位的
      技术名；这里用中文标签加括号里的技术名：中文是给人读的，技术名是他在
      路由表和报错里会看到的那个词。
    */}
    {unbound.length > 0 && <>
      {unbound.map(slot => `${SLOT_LABELS[slot]}（${slot}）`).join('、')}
      {' '}没有绑定模型。
    </>}
    {/*
      被停用的功能来自后端的 `blocked_features`，不在前端从槽位反推。
      一个槽位可能挡住多个功能、一个功能也可能依赖多个槽位，这个映射
      在后端（readiness 报告），前端自己算会算出一份和后端不一样的清单。
    */}
    {blocked.length > 0 && <>「{blocked.join('」「')}」的默认槽位尚不完整；独立角色绑定及实际操作可用性需分别检查。</>}
    <button
      type="button"
      className="btn small"
      style={{ marginLeft: 8 }}
      onClick={() => onGoto('assignment')}
    >前往模型路由</button>
  </p>;
}
