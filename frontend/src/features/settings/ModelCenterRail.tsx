/**
 * 模型配置屏的左栏导航（设计稿 `#scrModels` 的 `.ov-nav`）。
 *
 * ## 只有八项菜单，没有别的
 *
 * 此前这里还挂着两块东西：「供应商」列表与「用量」小结。两块都搬走了。
 *
 * - **供应商**：它是一组**选择器**，不是去处。混在导航里的后果是同一列里
 *   有两种点击语义——上面八项换页，下面几项换的是「当前 Provider」，
 *   而页面并不跟着变。它属于「API 管理」页，那一页本来就在管 Provider。
 * - **用量**：它是数据，且「调用统计」页整页就是讲它的。在导航里放一份
 *   摘要，等于让同一个数字有两个来源，其中一个还是缩水版。
 *
 * 设计稿这一栏就是八个 `.ov-nav-item`，一项一行、一个图标一句话。
 *
 * ## 类名与状态类一律取设计稿的
 *
 * 选中态是 `.on`，不是 `.is-active`。这不是同义词之争：`.on` 在
 * mockup.css:399 有定义（紫底 + 左侧 2px 紫条），`.is-active` 只在本项目的
 * overlay.css 里有一份形状不同的实现。全项目另外五处 `.ov-nav-item` 用的都是
 * `.on`，只有这里用 `.is-active`，于是这一栏的选中态跟别处不一样。
 *
 * 另一处更隐蔽：此前这里把 `mk` 和 `ov-nav-item` 写在**同一个元素**的
 * class 上。mockup.css 用 CSS 嵌套，编译出来是
 * `.mk .ov-nav-item`（后代选择器），所以那样写整栏根本没拿到设计稿样式。
 * 详见 components/MkScope.tsx 的文件头。这里靠 ModelSettingsPanel 外层的
 * MkScope 提供祖先，本组件自己不再加 `mk`。
 */

import { Icon, type IconName } from '@/components/IconSprite';
import {
  MODEL_CENTER_PAGES, type ModelCenterPage,
} from '@/features/settings/modelCenterPages';

interface Props {
  page: ModelCenterPage;
  onPageChange: (page: ModelCenterPage) => void;
  /**
   * 未绑定的必需槽位数。
   *
   * 用来在「模型路由」那一项上挂一个琥珀 ⚠（设计稿 `.warn-i`）：
   * 这一栏里唯一需要用户马上去做点什么的项就是它，标出来省一次点击。
   */
  unboundRequiredCount: number;
}

/**
 * 每一项的图标，逐个对着设计稿 `#scrModels` 的左栏抄的。
 *
 * 图标不是装饰：八项都是名词短语，扫一眼分不出「模型管理」「模型路由」
 * 「模型验真」，图形差异比文字差异更快被认出来。
 */
const PAGE_ICONS: Record<ModelCenterPage, IconName> = {
  models: 'cpu',
  assignment: 'layers',
  verify: 'shield',
  fallback: 'restore',
  api: 'cloud',
  usage: 'chart',
  memory: 'db',
  redline: 'warn',
  consent: 'cloud',
};

export function ModelCenterRail({ page, onPageChange, unboundRequiredCount }: Props) {
  return <nav className="ov-nav" aria-label="模型配置导航">
    {MODEL_CENTER_PAGES.filter(item => item.pending === undefined).map(item => {
      /* 「模型路由」上的告警：有必需槽位没绑，AI 功能就是停着的。 */
      const warn = item.id === 'assignment' && unboundRequiredCount > 0;
      return <button
        key={item.id}
        type="button"
        className={`ov-nav-item${item.id === page ? ' on' : ''}`}
        aria-current={item.id === page ? 'page' : undefined}
        title={item.hint}
        onClick={() => onPageChange(item.id)}
      >
        <Icon name={PAGE_ICONS[item.id]} small />
        <span>{item.label}</span>
        {/*
          未实现的项标出来但**仍然可点**：点开会说明为什么还没做。
          设计稿把「模型验真」做成 disabled，这里刻意不照抄——
          一个点不动的灰字，用户会当成功能坏了。`.count` 是设计稿里
          这个位置的类名（`margin-left:auto`，右对齐）。
        */}
        {item.pending !== undefined && <span className="count" title="这一项还没做">未做</span>}
        {warn && <span
          className="warn-i"
          title={`${unboundRequiredCount} 个必需槽位还没绑定模型`}
        >⚠</span>}
      </button>;
    })}
    <details className="model-center-pending">
      <summary>尚未开放</summary>
      <p>{MODEL_CENTER_PAGES.find(item => item.id === 'verify')?.pending}</p>
    </details>
  </nav>;
}
