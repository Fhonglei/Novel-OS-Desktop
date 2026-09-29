/**
 * 覆盖层容器。
 *
 * 所有从中栏标签移出来的界面都在这里显示：向导、Prompt 编辑器、
 * 写作手法参考、文风档案、修订记录、Canon 确认、导出与还原点、
 * 设定、上下文明细、运行日志。
 *
 * 手稿在底下继续存在——覆盖层关掉就回到原来那一段，不需要重新找章节。
 *
 * ## 标题行照设计稿的 `.ov-h` 搭，不再另造一套
 *
 * 设计稿这一行是六件东西：图标、页名、一条竖分隔线、当前工作对象、
 * 右端状态、关闭按钮。此前这里是 `.overlay-head` + `.head-bar` /
 * `.head-work` / `.head-spacer`——名字一一对应设计稿的 `.bar` / `.work` /
 * `.sp`，只是各自换了个说法。三个里有两个从来没有任何组件用过，也就是说
 * 那条分隔线和工作对象在屏幕上根本没出现过：改版前它就只是「一个字加一个叉」。
 *
 * 类名一律取设计稿的，这里的 `MkScope` 只包这一行——**因为这一行只需要这么多**，
 * 不是因为包整屏被禁止。
 *
 * ## 包整屏是允许的，但要先付一笔代价
 *
 * 设计稿 `#scrModels` 把 `.ov-split` 放在最外层元素上，而 `.mk` 必须是祖先
 * （见 `MkScope` 的文档），所以那一屏只能整屏包 —— `ModelSettingsPanel` 就是
 * 这么做的，那不是疏漏。
 *
 * 代价是真的：mockup.css 编译成 `.mk X`（0,2,0），会盖过本项目的裸修饰类
 * （0,1,0）。实测（真浏览器 `getComputedStyle`，把同一对类名分别插进 `.mk`
 * 内外来比）在模型配置屏上撞了 5 处，其中 1 处是缺陷：
 *
 * ```
 * .tag.tag-warn  内 rgb(156,163,175) 灰   外 rgb(234,179,107) 琥珀   ← 警示色被删
 * .tag.tag-bad   内 rgb(156,163,175) 灰   外 rgb(239,131,143) 红     ← 同上
 * .tag.tag-mono  字号/内距变成设计稿的   （预期：面板内就该长成设计稿的标签）
 * .tag.num       同上                     （预期）
 * .hint          11px vs 11.5px           （预期）
 * ```
 *
 * 结论不是「别包整屏」，而是：**包整屏之后，屏内靠颜色传递信息的标签要改用
 * 设计稿自己的修饰类**（`.tag.amber` / `.tag.red` / `.tag.purple` / `.tag.green`，
 * 编译后 0,3,0，稳赢）。已改的四处见 `ProviderSection` / `BindingMatrix` /
 * `ModelSection` / `ModelSettingsPanel`；`LeftRail` 的 `mk side-pane-body` 里
 * 也有一处同因。
 *
 * 这类缺陷三层测试都看不见：typecheck 看不见字符串 className，样式覆盖守卫只问
 * 「类名有没有定义」，jsdom 不做层叠。静态守卫见 `mkTagModifier.test.ts`。
 */

import { useEffect, useRef } from 'react';

import { OVERLAY_TITLES, type OverlayView } from '@/types/ui';
import { Icon, type IconName } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';

/**
 * 每个覆盖层的标题图标。取自设计稿各屏 `.ov-h` 里那枚 `<use href>`。
 *
 * 没有兜底图标：漏一项就该在这里被看见，而不是十几屏都显示同一个齿轮。
 */
const VIEW_ICONS: Record<OverlayView, IconName> = {
  /* 逐屏对着设计稿的 `.ov-h` 抄的，不是凭感觉挑的。 */
  coldstart: 'plus',   // #scrColdstart
  /*
   * 章节生成向导在设计稿里没有独立屏（`#scrColdstart` 是新建**项目**，
   * 已经归 coldstart 了）。取 play：这一屏的动作是「开始跑一次生成」。
   * 这一项此前挂着 `plus` 并注着 `#scrColdstart`，那个注是错的——
   * 两个向导一个建项目一个写一章，名字近，别再混。
   */
  wizard: 'play',
  prompts: 'file',     // #scrPrompts
  craft: 'layers',     // #scrCraft
  style: 'book',       // #scrStyle
  patches: 'diff',     // #scrPatches
  archive: 'restore',  // #scrArchive
  bible: 'globe',      // #scrBible
  'asset-proposals': 'shield',
  context: 'layers',   // #scrContext
  console: 'file',     // #scrConsole
  agents: 'users',     // #scrAgents
  stats: 'chart',      // #scrStats
  knowledge: 'db',     // #scrKnowledge
  settings: 'cpu',     // #scrModels
  prefs: 'settings',   // #scrSet
  'project-settings': 'book',
  /*
   * Canon 确认在设计稿里是手稿区内的确认流，没有独立屏，所以没有现成图标。
   * 取盾牌：这一屏的作用就是拦住未经确认的设定写入。
   */
  canon: 'shield',
  /* 导入旧稿在设计稿里没有独立屏。取 upload：这一屏的动作就是把文件搬进来。 */
  'manuscript-import': 'upload',
};

interface Props {
  view: OverlayView | null;
  onClose: () => void;
  /** is-wide 给设置与设定这类两栏内容，is-narrow 给单栏表单。 */
  width?: 'narrow' | 'default' | 'wide';
  /**
   * 标题右边那句「当前在处理什么」（设计稿 `.ov-h .work`）。
   *
   * 由各屏经路由传进来，因为只有屏自己知道对象是什么（第几章、哪个项目、
   * 多少个 Agent）。为空时连那条竖分隔线一起不渲染——一条悬空的竖线
   * 比没有更难解释。
   */
  work?: string | null;
  /**
   * 标题行右端的状态（设计稿 `.ov-h .r`）。
   *
   * 设计稿每一屏这里都有一到两句，内容各不相同（「2 个必需槽位未绑定」
   * 「31 个 Agent · 9 个槽位」）。所以是插槽而不是字符串。
   */
  status?: React.ReactNode;
  /** 跨页处理配置后返回原任务，不必重新寻找入口。 */
  back?: { label: string; onBack: () => void } | null;
  children: React.ReactNode;
}

export function OverlayHost({
  view, onClose, width = 'default', work = null, status, back = null, children,
}: Props) {
  const panelRef = useRef<HTMLDivElement | null>(null);
  // 父组件更新时 onClose 闭包会变化，不能因此重新夺取输入框焦点。
  const onCloseRef = useRef(onClose);
  useEffect(() => { onCloseRef.current = onClose; }, [onClose]);

  useEffect(() => {
    if (view === null) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    function handleKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented) return;
      if (event.key === 'Escape') { event.preventDefault(); onCloseRef.current(); return; }
      if (event.key !== 'Tab') return;
      const panel = panelRef.current;
      if (!panel) return;
      const controls = [...panel.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), a[href], summary, [tabindex="0"]')]
        .filter(el => {
          for (let parent: HTMLElement | null = el; parent && parent !== panel; parent = parent.parentElement) {
            const style = getComputedStyle(parent);
            if (parent.hidden || style.display === 'none' || style.visibility === 'hidden') return false;
            if (parent.tagName === 'DETAILS' && !parent.hasAttribute('open') && !parent.querySelector('summary')?.contains(el)) return false;
          }
          return true;
        });
      const first = controls[0], last = controls.at(-1);
      if (!first || !last) { event.preventDefault(); panel.focus(); return; }
      if (event.shiftKey && (document.activeElement === first || document.activeElement === panel)) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && (document.activeElement === last || !panel.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
    }
    window.addEventListener('keydown', handleKeyDown);
    // 打开时把焦点移进面板，否则键盘用户还留在下面的手稿里。
    panelRef.current?.focus();
    return () => { window.removeEventListener('keydown', handleKeyDown); if (previous?.isConnected) previous.focus(); };
  }, [view]);

  if (view === null) return null;

  const widthClass = width === 'wide' ? 'is-wide' : width === 'narrow' ? 'is-narrow' : '';

  return <div
    className="overlay-backdrop"
    role="presentation"
    onPointerDown={event => { if (event.target === event.currentTarget) onClose(); }}
  >
    <div
      className={`overlay-panel ${widthClass}`}
      role="dialog"
      aria-modal="true"
      aria-label={OVERLAY_TITLES[view]}
      tabIndex={-1}
      ref={panelRef}
    >
      <MkScope><div className="ov-h">
        {back !== null && <button type="button" className="btn small" onClick={back.onBack}>
          ← {back.label}
        </button>}
        {/* 图标是装饰：页名紧跟在后面，读屏再读一遍图标名是噪音。 */}
        <Icon name={VIEW_ICONS[view]} small style={{ color: 'var(--muted)' }} />
        <h2>{OVERLAY_TITLES[view]}</h2>
        {work !== null && work !== '' && <>
          <span className="bar" aria-hidden="true" />
          <span className="work">{work}</span>
        </>}
        {/*
          `.sp` 就是 `margin-left:auto`。状态为空时也要留这个占位，
          否则关闭按钮会贴到页名后面而不是待在右端。
        */}
        <div className="r sp">{status}</div>
        <button type="button" className="icon-btn" aria-label="关闭" onClick={onClose}>
          <Icon name="close" />
        </button>
      </div></MkScope>
      <div className="overlay-body">{children}</div>
    </div>
  </div>;
}
