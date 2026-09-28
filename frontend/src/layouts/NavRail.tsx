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

import { useEffect, useId, useRef, useState } from 'react';
import { NAV_DESTINATIONS, type NavDestination } from '@/layouts/navDestinations';
import { useNarrowViewport } from '@/hooks/useNarrowViewport';

interface Props {
  /** 当前在哪一项。工作区里没开覆盖层时是 `write`。 */
  current: NavDestination;
  onNavigate: (id: NavDestination) => void;
}

export function NavRail({ current, onNavigate }: Props) {
  const compact = useNarrowViewport('(max-width: 1499px)');
  const [moreOpen, setMoreOpen] = useState(false);
  const anchor = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const primaryIds = new Set<NavDestination>(['home', 'write', 'knowledge']);
  const visible = compact ? NAV_DESTINATIONS.filter(item => primaryIds.has(item.id)) : NAV_DESTINATIONS;
  const overflow = compact ? NAV_DESTINATIONS.filter(item => !primaryIds.has(item.id)) : [];

  useEffect(() => {
    if (!moreOpen) return;
    const dismiss = (event: PointerEvent) => {
      if (!anchor.current?.contains(event.target as Node)) setMoreOpen(false);
    };
    document.addEventListener('pointerdown', dismiss);
    anchor.current?.querySelector<HTMLButtonElement>('.nav-overflow-panel button')?.focus();
    return () => document.removeEventListener('pointerdown', dismiss);
  }, [moreOpen]);

  useEffect(() => { setMoreOpen(false); }, [current, compact]);

  return <nav className="nav-rail" aria-label="主导航">
    {visible.map(item => {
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
    {overflow.length > 0 && <div className="nav-overflow" ref={anchor} onKeyDown={event => {
      if (event.key === 'Escape') {
        setMoreOpen(false);
        anchor.current?.querySelector<HTMLButtonElement>('.nav-overflow-toggle')?.focus();
        event.stopPropagation();
      }
    }}>
      <button type="button" className={`nav-item nav-overflow-toggle ${overflow.some(item => item.id === current) ? 'is-active' : ''}`}
        aria-label="更多导航" aria-expanded={moreOpen} aria-controls={menuId}
        onClick={() => setMoreOpen(open => !open)}>更多 <span aria-hidden="true">▾</span></button>
      {moreOpen && <div id={menuId} className="nav-overflow-panel" aria-label="更多页面">
        {overflow.map(item => <button key={item.id} type="button"
          aria-current={item.id === current ? 'page' : undefined}
          onClick={() => { setMoreOpen(false); onNavigate(item.id); }}>{item.label}</button>)}
      </div>}
    </div>}
  </nav>;
}
