/**
 * 顶栏导航的六项。
 *
 * ## 为什么它不是命令面板的第二套入口
 *
 * 命令面板（Ctrl+K）里有十一个覆盖层，按写作 / 参考 / 配置 / 界面四组归类。
 * 顶栏只提六个**顶层位置**上来，判据是「用户会不会带着『我要去那儿』的念头
 * 主动找它」：驾驶舱、工作台、知识库、Agent 中心、数据统计、模型配置。
 *
 * 反过来说，向导、Canon 确认、上下文明细这些不在这里——它们是「在当前这一章
 * 上做一件事」，起点是手稿而不是导航。把它们也提到顶栏会让六项变成十七项，
 * 那时导航就不再是导航。
 *
 * ## 未实现的三项仍然可点
 *
 * 点开说明为什么还没有（文案在 navDestinations.ts）。一个点不动的灰字，
 * 用户会当成功能坏了——这与模型中心那七项菜单同一条规矩。
 */

import { NAV_DESTINATIONS, type NavDestination } from '@/layouts/navDestinations';

interface Props {
  /** 当前在哪一项。工作区里没开覆盖层时是 `write`。 */
  current: NavDestination;
  onNavigate: (id: NavDestination) => void;
}

export function NavRail({ current, onNavigate }: Props) {
  return <nav className="nav-rail" aria-label="主导航">
    {NAV_DESTINATIONS.map(item => {
      const active = item.id === current;
      return <button
        key={item.id}
        type="button"
        className={`nav-item ${active ? 'is-active' : ''} ${item.pending ? 'is-pending' : ''}`}
        aria-current={active ? 'page' : undefined}
        title={item.hint}
        onClick={() => onNavigate(item.id)}
      >
        {item.label}
        {/* 未做的项标出来但仍可点。 */}
        {item.pending !== undefined && <span className="nav-tag">未做</span>}
      </button>;
    })}
  </nav>;
}
