/**
 * 左栏。
 *
 * ## 两层，不是九个平级手风琴
 *
 * 导航层：卷章树常驻，占满侧栏主体，不可被资料面板挤掉。
 * 资料层：八类设定收成底部一排入口，点开是覆盖层。
 *
 * 改版前九个同级折叠面板抢同一块空间——展开「角色」时卷章树自动收起，
 * 查一个角色就丢失了「我在第几卷第几章」的坐标。
 *
 * 「小说浏览器」这个标题也去掉了：浏览器是文件管理器的词，
 * 这些是设定不是文件。那一行现在给内容。
 */

import { useMemo, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { BIBLE_SECTIONS } from '@/features/browser/bibleSections';
import { RecycleBin } from '@/features/browser/RecycleBin';
import { VolumeTree } from '@/features/browser/VolumeTree';
import type { NovelTreeController } from '@/hooks/useNovelTree';

/**
 * 设定的三个分组（设计稿左栏：世界观 / 人物 / 剧情）。
 *
 * 分组不是随手归的：**写入闸门相同的归一组**。世界观三项是背景设定，
 * 人物是出场对象，剧情三项（大纲 / 叙事线 / 伏笔）是随章节推进而变的。
 * 红线不在树里——它降级成了下面那个常驻标记（见那里的注释）。
 *
 * 从 BIBLE_SECTIONS 取 label，不在这里重写一份：写死的那份必然与
 * bibleSections.ts 漂移，而漂移的表现是「点开的页面和名字对不上」。
 */
const BIBLE_GROUPS: { id: string; label: string; ids: string[] }[] = [
  { id: 'world', label: '世界观', ids: ['rules', 'locations', 'factions'] },
  { id: 'people', label: '人物', ids: ['characters'] },
  { id: 'plot', label: '剧情', ids: ['outline', 'threads', 'foreshadow'] },
];

const BIBLE_TREE = BIBLE_GROUPS.map(group => ({
  ...group,
  sections: group.ids
    .map(id => BIBLE_SECTIONS.find(item => item.id === id))
    .filter((item): item is NonNullable<typeof item> => item !== undefined),
}));

interface Props {
  projectId: string;
  novelTree: NovelTreeController;
  /** 打开设定覆盖层，定位到某一类。 */
  onOpenBible: (sectionId: string) => void;
  /** 打开设置的红线管理页。 */
  onOpenRedlines: () => void;
  createVolumeRequested: boolean;
  onCreateVolumeHandled: () => void;
  /** 纸面要求新建章节时的目标卷 id；`''` 表示只展开树不弹输入框。 */
  createChapterRequested?: string | null;
  onCreateChapterHandled?: () => void;
  /** 打开「导入旧稿」。透传给卷章树标题栏。 */
  onImportManuscript?: () => void;
}

export function LeftRail({
  projectId, novelTree, onOpenBible, onOpenRedlines,
  createVolumeRequested, onCreateVolumeHandled,
  createChapterRequested = null, onCreateChapterHandled, onImportManuscript,
}: Props) {
  const chapter = useChapterContext();
  const context = chapter.context;
  /** 回收站是否展开。收起时不挂载它，因此不发请求。见下面那段说明。 */
  const [binOpen, setBinOpen] = useState(false);
  /* 设定三组默认全展开：八个入口本来就该一眼看全，收起是给长列表用的。 */
  const [openBibleGroups, setOpenBibleGroups] = useState<Set<string>>(
    () => new Set(BIBLE_GROUPS.map(group => group.id)),
  );
  /** 同时查卷章标题与设定分类；全文检索仍通过命令面板进入。 */
  const [treeQuery, setTreeQuery] = useState('');

  // 过期伏笔数。它必须刺眼：伏笔到期回收是本产品的差异点（规格 24.3），
  // 而它原先躺在折叠列表第五位，等于自我埋葬。
  /** 按过滤词收窄的设定树。空组不显示——一列空标题比不显示更难读。 */
  const filteredBibleTree = useMemo(() => {
    const needle = treeQuery.trim().toLowerCase();
    if (needle === '') return BIBLE_TREE;
    return BIBLE_TREE
      .map(group => ({
        ...group,
        sections: group.sections.filter(section =>
          section.label.toLowerCase().includes(needle)
          || group.label.toLowerCase().includes(needle)),
      }))
      .filter(group => group.sections.length > 0);
  }, [treeQuery]);

  const overdueCount = context?.foreshadows.filter(item => item.overdue).length ?? 0;
  /**
   * 待回收（尚未过期）的伏笔数，只驱动一个 CSS class。
   *
   * 原先还带一个 `item.status !== 'paid'` 条件，那个条件恒真、从未起过作用：
   * `status` 承载的是资产状态（canon / plan），回收状态在 payload.state 里，
   * 值是 `paid_off`。而已回收的伏笔根本进不到这个响应——后端
   * `list_due_foreshadows` 在 SQL 层就把 paid_off / abandoned 排除了。
   * 所以缩成 `!item.overdue` 语义完全不变，少一个会让人误以为
   * 前端在兜底过滤的死条件。
   */
  const pendingForeshadow = context?.foreshadows.filter(item => !item.overdue).length ?? 0;

  return <nav className="mk side-pane-body" aria-label="卷章与设定">
    {/*
      `mk` 只加在这个 nav 上，**不能加在 `.shell` 上**。

      设计稿的 `.shell` 是三列栅格（268px / 1fr / 360px），而本项目的 `.shell`
      是五列（左栏 · 分隔条 · 手稿 · 分隔条 · 坞）——多出来的两条是可拖拽的
      分隔条，设计稿没有。给 `.shell` 加 `mk` 会让设计稿那条规则以更高特异性
      压过来，两条分隔条所在的列直接消失，侧栏宽度也不再可拖。
      这正是 `mockup.css` 文件头记的那个「顶栏塌掉」的同一类事故。

      所以工作区按栏迁移：`mk` 加在每一栏的内层容器上。
    */}

    {/*
      栏头「项目管理」已上收到外壳的 `.pane-chrome`（项目名 + 卷章数）。
      这里只留搜索：再写一遍栏头会与上面那条摘要叠成两行标题。
      新建卷/章入口在 VolumeTree 内部，不在这里再放「更多」。
    */}
    <div className="tree-search">
      <Icon name="search" small />
      <input
        value={treeQuery}
        onChange={event => setTreeQuery(event.target.value)}
        placeholder="搜索卷章标题 / 设定分类"
        aria-label="搜索卷章标题或设定分类"
      />
    </div>

    <VolumeTree
      query={treeQuery}
      projectId={projectId}
      novelTree={novelTree}
      createVolumeRequested={createVolumeRequested}
      onCreateVolumeHandled={onCreateVolumeHandled}
      createChapterRequested={createChapterRequested}
      {...(onCreateChapterHandled === undefined ? {} : { onCreateChapterHandled })}
      {...(onImportManuscript === undefined ? {} : { onImportManuscript })}
    />

    {/*
      树以下的次级区，整叠共用一个滚动条。

      不是为了排版分组。这一叠原先与卷章树平级，各自按内容高把可用高度先分完，
      而树是 `flex: 1`（基准 0），于是树从 0 起步、无可长——09-08 评审第 3 条
      实测树高就是 0，章节列表整个看不见。两个区各自的收缩规则与「为什么只给
      树加下限不够」见 browser.css 的 `.tree-pane` 与 `.rail-aside`。
    */}
    <div className="rail-aside">
      <button type="button" className="btn rail-bible-entry" disabled={!projectId} onClick={() => onOpenBible('characters')}>
        <Icon name="book" small />设定库
      </button>
      {/* 本章相关。跟着当前章变，是章节联动在左栏的落点。 */}
      {chapter.displayChapterId !== '' && <ChapterContextBlock />}

      {/*
        设定按三组进同一棵树（设计稿左栏：世界观 / 人物 / 剧情 与「章节」并列）。
        此前是一排等宽按钮（`.bible-strip`），八个词平铺——看不出「地点」和
        「叙事线」根本不是一类东西，也没有层级可收起。
      */}
      {filteredBibleTree.map(group => {
        /*
         * 搜索时强制展开：过滤出结果却留在收起的组里，看起来像没搜到。
         * 不改 `openBibleGroups` 本身——清空搜索后要回到用户自己的展开状态。
         */
        const open = treeQuery.trim() !== '' || openBibleGroups.has(group.id);
        return <div className="tree-group" key={group.id}>
          <button
            type="button"
            className="tree-group-h"
            aria-expanded={open}
            onClick={() => setOpenBibleGroups(current => {
              const next = new Set(current);
              if (next.has(group.id)) next.delete(group.id); else next.add(group.id);
              return next;
            })}
          >
            <span className="chev" aria-hidden="true">{open ? '▾' : '▸'}</span>
            <span className="tree-group-name">{group.label}</span>
            <span className="tree-count">{group.sections.length} 类</span>
          </button>
          {open && <div className="tree-kids">
            {group.sections.map(section => {
              const isForeshadow = section.id === 'foreshadow';
              const badgeClass = isForeshadow && overdueCount > 0 ? ' has-overdue'
                : isForeshadow && pendingForeshadow > 0 ? ' has-pending' : '';
              return <button
                key={section.id}
                type="button"
                className={`tree-child${badgeClass}`}
                onClick={() => onOpenBible(section.id)}
              >
                <span className="nm">{section.label}</span>
                {/* 过期伏笔的数字必须刺眼：它是要求用户做决定的（规格 24.3）。 */}
                {isForeshadow && overdueCount > 0
                  && <span className="tree-count is-overdue">⚠{overdueCount}</span>}
              </button>;
            })}
          </div>}
        </div>;
      })}

      {/*
        红线降级为标记。放第八个折叠面板永远不会有人打开。
        它真正该生效的三个地方是：写的时候行内提示、生成前注入 prompt、
        生成后由 Findings 报违规。前两项后端已实现（REDLINE 是 UNTRIMMABLE
        第 1 项），UI 只需让用户知道它在生效。
      */}
      {/*
        三档，不是两档。

        上下文包按章拉，所以「没选章节」时 context 必然是 null——那是正常状态。
        原先以 `context === null` 作唯一判据，于是没选章节时显示「红线条数未取到」，
        读起来像接口挂了，用户会去查一个不存在的问题。

        但也不能反过来把读取失败一并说成正常：红线是会拦住生成的硬约束，
        「以为在生效、实际一条都没注入」比一句「未取到」危险得多。
        所以真失败时仍然明说未取到。
      */}
      <button type="button" className="redline-mark" onClick={onOpenRedlines}>
        <span aria-hidden="true">▲</span>
        {chapter.displayChapterId === ''
          ? '选中章节后显示生效的红线'
          : context !== null
            ? `${context.redline_count} 条红线生效中`
            : chapter.contextLoading
              ? '正在读取红线'
              : '红线条数未取到'}
      </button>

      {/*
        回收站（K-3）。默认收起放在最底：它是「出问题时才去的地方」，
        不是日常导航的一环。
      */}
      <details
        className="recycle-strip"
        onToggle={event => setBinOpen((event.currentTarget as HTMLDetailsElement).open)}
      >
        <summary>回收站</summary>
        {/*
          只在展开后才挂载 RecycleBin，因此收起时不发请求。

          `<details>` 只是视觉折叠——里面的组件照常挂载、effect 照常跑。
          不做这个条件渲染的话，每次打开左栏都会白取一次回收站列表，
          而且取失败时会在左栏底部冒出一个 role="alert"。
        */}
        {binOpen && <RecycleBin
          projectId={projectId}
          onRestored={() => void novelTree.reloadTree()}
          onOpenChapter={id => { void chapter.open(id); }}
        />}
      </details>
    </div>
  </nav>;
}

/**
 * 本章出场角色 / 本章伏笔 / 本章大纲 / 适用红线。
 *
 * 数据来自一次聚合请求，不是四个面板各自拉——各自拉会出现四个 loading
 * 依次闪烁，切快了还会有竞态。
 */
function ChapterContextBlock() {
  const chapter = useChapterContext();

  if (chapter.contextLoading && chapter.context === null) {
    return <div className="chapter-context" aria-busy="true">
      <div className="skeleton skeleton-line" />
      <div className="skeleton skeleton-line" />
    </div>;
  }
  if (chapter.contextError !== null && chapter.context === null) {
    return <div className="chapter-context">
      <p className="op-error" role="alert">{chapter.contextError}</p>
      <button type="button" onClick={() => void chapter.refresh()}>重试</button>
    </div>;
  }
  const context = chapter.context;
  if (context === null) return null;

  const unavailable = new Map(context.unavailable.map(item => [item.block, item.reason]));
  const entitiesReason = unavailable.get('entities');
  const outlinesReason = unavailable.get('outlines');

  return <div className="chapter-context">
    <div className="chapter-context-group">
      <p className="chapter-context-title">
        <span>本章出场</span>
        <span className="hint">{context.entities.length || ''}</span>
      </p>
      {entitiesReason !== undefined
        ? <p className="hint">暂不可用：{entitiesReason}</p>
        : context.entities.length === 0
          ? <p className="hint">这一章还没有已确认的角色事实。</p>
          : <div className="chapter-context-items">
              {context.entities.slice(0, 12).map(item => (
                <span className="tag" key={item.asset_id} title={`来源：本章已确认事实`}>
                  {item.name}
                </span>
              ))}
            </div>}
    </div>

    <div className="chapter-context-group">
      <p className="chapter-context-title">
        <span>本章伏笔</span>
        {/*
          .amber 而不是 .tag-warn：这个块渲染在上面那个 `mk side-pane-body` 里面，
          `.mk .tag`（0,2,0）会压过 .tag-warn（0,1,0），标签会变中性灰。
          「已过期」靠颜色才成为警示，灰掉就只是一句陈述。
        */}
        {context.foreshadows.some(item => item.overdue)
          && <span className="tag amber">
            ⚠ {context.foreshadows.filter(item => item.overdue).length} 已过期
          </span>}
      </p>
      {context.foreshadows.length === 0
        ? <p className="hint">这一章没有关联的伏笔。</p>
        : <div className="chapter-context-items">
            {context.foreshadows.map(item => (
              <span
                /* 同上：amber 而不是 tag-warn。这一行里「过期」与否只由颜色区分。 */
                className={`tag ${item.overdue ? 'amber' : ''}`}
                key={item.asset_id}
                title={item.due_chapter === null
                  ? '未设置回收章节'
                  : `计划第 ${item.due_chapter} 章回收`}
              >{item.name}</span>
            ))}
          </div>}
    </div>

    <div className="chapter-context-group">
      <p className="chapter-context-title"><span>本章大纲</span></p>
      {outlinesReason !== undefined
        ? <p className="hint">暂不可用：{outlinesReason}</p>
        : context.outlines.length === 0
          ? <p className="hint">这一章还没有大纲。</p>
          : context.outlines.map(item => (
              <p className="hint" key={item.outline_id} style={{ color: 'var(--ink-2)' }}>
                {item.content.slice(0, 90)}{item.content.length > 90 ? '…' : ''}
              </p>
            ))}
    </div>
  </div>;
}
