/**
 * 卷章树。
 *
 * ## 单击预览 / 双击编辑
 *
 * 学 VS Code：单击是预览（纸只读，下一次单击替换它），双击或回车才打开编辑
 * 并固定住。编辑中的那一章要有明确标记，不能只靠高亮——预览时高亮也在动，
 * 两者必须长得不一样。
 *
 * ## 内联新建
 *
 * 改版前每个卷下面常驻一个输入框加一个「新建章节」按钮，两行；树底部再来
 * 一组「新卷标题 + 新建卷」。现在：树标题栏一个 +，卷行悬停出 +，
 * 点了在树里内联新建一行直接改名，回车确认 Esc 取消，
 * 像文件管理器新建文件夹。
 */

import { useEffect, useRef, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { StateBlock } from '@/components/StateBlock';
import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import type { NovelTreeController } from '@/hooks/useNovelTree';
import { recycleChapter } from '@/services/novelClient';

/* ============================================================================
 * 章节区间分组（K-2）
 *
 * 纯展示：按 `chapter_number` 每 10 章一折，零后端改动。章内分幕不做。
 *
 * ## 为什么按章号而不是按位置
 *
 * 按位置（每 10 个条目一组）会让组名和章号对不上——删掉第 3 章之后，
 * 「第 1-10 章」这一组里装的是第 1、2、4…11 章。组名一旦撒谎，
 * 它作为导航就没用了。按章号分则组名永远是真的，代价是某一组可能不满 10 条。
 *
 * ## 为什么只在超过一组时才分
 *
 * 十章以内的小说分组只是多一层要点开的东西。阈值就是「分完之后是不是真的
 * 有多组」——不另设一个数字。
 * ========================================================================= */

/** 一段章节区间。`start` 是这一组的起始章号（1、11、21…）。 */
interface ChapterRange<T> {
  start: number;
  end: number;
  items: T[];
}

/** 每组多少章。10 章约等于一周的更新量，也是读者习惯的「一个小段落」。 */
const RANGE_SIZE = 10;

/**
 * 按章号每 10 章折一组。
 *
 * 章号从 1 起，所以第 1–10 章落在同一组：`floor((n - 1) / 10)`。
 * 用 `floor(n / 10)` 会把第 10 章和第 11 章分开，而把第 1 章单独留一组。
 */
export function groupChaptersByRange<T extends { chapter_number: number }>(
  chapters: T[],
): ChapterRange<T>[] {
  const buckets = new Map<number, T[]>();
  for (const item of chapters) {
    const index = Math.floor((item.chapter_number - 1) / RANGE_SIZE);
    const bucket = buckets.get(index);
    if (bucket === undefined) buckets.set(index, [item]);
    else bucket.push(item);
  }
  return [...buckets.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([index, items]) => ({
      start: index * RANGE_SIZE + 1,
      end: (index + 1) * RANGE_SIZE,
      items,
    }));
}

interface Props {
  query?: string;
  projectId: string;
  novelTree: NovelTreeController;
  /** 外部要求新建卷（纸内空态的按钮）。 */
  createVolumeRequested: boolean;
  onCreateVolumeHandled: () => void;
  /**
   * 外部要求新建章节（纸内空态的「新建章节」按钮）。
   *
   * 值是目标卷 id；`''` 表示调用方定不下来该建到哪一卷，此时只展开树，
   * 不弹输入框。`null` 表示没有请求。
   *
   * 原先纸面那个按钮接的是 `createVolumeRequested`，于是点「新建章节」
   * 弹出来的是「新卷标题」输入框——干的是另一件事，不是没反应。
   */
  createChapterRequested?: ChapterTargetVolume | null;
  onCreateChapterHandled?: () => void;
  /**
   * 打开「导入旧稿」（规格 5.3）。放在卷章树标题栏：导入的产物就是这棵树里
   * 的卷与章，用户在这里找「把已写好的搬进来」最自然。不传就不显示入口。
   */
  onImportManuscript?: () => void;
}

/** 正在内联新建什么。null 表示没有。 */
type Composing =
  | { kind: 'volume' }
  | { kind: 'chapter'; volumeId: string };

/**
 * 纸面「新建章节」要把章建到哪一卷下。
 *
 * `''` 表示定不下来（多卷且没有当前章节）——这时不猜，只展开树让用户自己点
 * 卷行的 `+`。替用户挑一卷，挑错了他还得先发现章建错了地方再去挪。
 */
export type ChapterTargetVolume = string;

export function VolumeTree({
  projectId, novelTree, createVolumeRequested, onCreateVolumeHandled,
  createChapterRequested = null, onCreateChapterHandled, onImportManuscript, query = '',
}: Props) {
  const chapter = useChapterContext();
  const [composing, setComposing] = useState<Composing | null>(null);
  const [draftTitle, setDraftTitle] = useState('');
  const [collapsedVolumes, setCollapsedVolumes] = useState<Set<string>>(new Set());
  /*
   * 折起来的章节区间（K-2），键是 `${volumeId}:${起始章号}`。
   *
   * 默认全部展开：折叠状态是用户为了少滚而主动做的动作，
   * 一上来就折起来会让他找不到刚写的那一章。
   */
  const [collapsedRanges, setCollapsedRanges] = useState<Set<string>>(new Set());
  /** 正在移进回收站的那一章。期间禁用所有删除按钮，避免连点。 */
  const [recyclingId, setRecyclingId] = useState<string | null>(null);
  /** 软删失败的原因。已提交章节会被后端拒掉，那句话必须让用户看到。 */
  const [recycleError, setRecycleError] = useState<string | null>(null);

  async function recycle(chapterId: string) {
    setRecyclingId(chapterId);
    setRecycleError(null);
    try {
      await recycleChapter(chapterId);
      await novelTree.reloadTree();
    } catch (caught) {
      /*
       * 失败原文要显示出来。已提交章节的拒绝理由说清了「为什么不行」与
       * 「该走哪条路」（强制删除，代价是一并删掉本章产生的事实）——
       * 折叠成「删除失败」会把这两件事都丢掉。
       */
      setRecycleError(caught instanceof Error ? caught.message : '移进回收站失败。');
    } finally {
      setRecyclingId(null);
    }
  }
  const inputRef = useRef<HTMLInputElement | null>(null);

  // 纸内空态点「新建第一卷」时，把内联新建行开在树里，
  // 而不是在纸上再画一个表单。
  useEffect(() => {
    if (createVolumeRequested) {
      setComposing({ kind: 'volume' });
      setDraftTitle('');
      onCreateVolumeHandled();
    }
  }, [createVolumeRequested, onCreateVolumeHandled]);

  /**
   * 纸内空态点「新建章节」。
   *
   * 目标卷为空串时刻意什么都不做（只消费掉请求）：调用方已经判断过
   * 「多卷且无当前章节」定不下来，这时展开的树本身就是答案——
   * 让用户点他想要的那一卷的 `+`，比替他挑一卷再让他发现挑错了要好。
   */
  useEffect(() => {
    if (createChapterRequested === null) return;
    if (createChapterRequested !== '') {
      setComposing({ kind: 'chapter', volumeId: createChapterRequested });
      setDraftTitle('');
    }
    onCreateChapterHandled?.();
  }, [createChapterRequested, onCreateChapterHandled]);

  useEffect(() => { if (composing !== null) inputRef.current?.focus(); }, [composing]);

  /**
   * 当前章所属的卷自动展开，其余卷保持用户自己的折叠状态。
   * 全部强制展开会让用户每次切章都得重新收一遍。
   */
  const activeVolumeId = novelTree.tree.find(entry =>
    entry.chapters.some(item => item.chapter_id === chapter.displayChapterId),
  )?.volume.volume_id;

  function submit() {
    const title = draftTitle.trim();
    if (title === '' || composing === null || novelTree.creating) return;
    const done = (created: boolean) => {
      if (created) { setComposing(null); setDraftTitle(''); }
    };
    if (composing.kind === 'volume') void novelTree.addVolume(title).then(done);
    else void novelTree.addChapter(composing.volumeId, title).then(done);
  }

  function cancel() { setComposing(null); setDraftTitle(''); }

  if (!projectId) {
    return <p className="tree-empty">先在顶栏选一个项目。</p>;
  }
  if (novelTree.treeLoading) {
    return <div className="tree-empty" aria-busy="true">
      <div className="skeleton skeleton-line" />
      <div className="skeleton skeleton-line" />
      <div className="skeleton skeleton-line" />
    </div>;
  }
  if (novelTree.treeError !== null) {
    return <div className="tree-empty" role="alert">
      <p style={{ color: 'var(--down)' }}>{novelTree.treeError}</p>
      <button type="button" onClick={() => void novelTree.reloadTree()}>重试</button>
    </div>;
  }

  const inlineRow = <div className={`inline-new ${composing?.kind === 'chapter' ? 'is-chapter' : ''}`}>
    <input
      ref={inputRef}
      value={draftTitle}
      aria-label={composing?.kind === 'volume' ? '新卷标题' : '新章节标题'}
      placeholder={composing?.kind === 'volume' ? '卷标题' : '章节标题'}
      onChange={event => setDraftTitle(event.target.value)}
      onKeyDown={event => {
        if (event.key === 'Enter') submit();
        if (event.key === 'Escape') cancel();
      }}
      onBlur={() => { if (draftTitle.trim() === '') cancel(); }}
    />
  </div>;

  return <div className="tree-pane">
    <div className="tree-head">
      <span className="tree-head-title">卷章</span>
      {onImportManuscript !== undefined && <button
        type="button"
        className="btn-icon"
        aria-label="导入旧稿"
        title="导入旧稿：txt / md 自动分章，先预览再写入"
        onClick={onImportManuscript}
      ><Icon name="upload" small /></button>}
      <button
        type="button"
        className="btn-icon"
        aria-label="新建卷"
        disabled={novelTree.creating}
        onClick={() => { setComposing({ kind: 'volume' }); setDraftTitle(''); }}
      >+</button>
    </div>

    <div className="tree-scroll">
      {/*
        改造前这里是旧的三段式 `.empty-state`；它是全项目最后一个还留在旧件上的
        空态（bits.css 里那句「改造完成后再统一清理」指的就是它）。
        换成 StateBlock 的 mini 尺寸——设计稿 `.state-mini` 正是为「坞与卡片内部」
        这种窄位置准备的，而左栏树就是这种位置。
      */}
      {novelTree.tree.length === 0 && composing === null && <StateBlock
        action={<>
          <button
            className="btn primary small"
            type="button"
            onClick={() => { setComposing({ kind: 'volume' }); setDraftTitle(''); }}
          >新建卷</button>
          {onImportManuscript !== undefined && <button
            className="btn small"
            type="button"
            onClick={onImportManuscript}
          >导入旧稿</button>}
        </>}
        description="一卷装若干章。"
        nextStep={onImportManuscript !== undefined
          ? '建一卷之后就能往里加章节；已有写好的旧稿，可以直接导入。'
          : '建一卷之后就能往里加章节。'}
        size="mini"
        title="还没有卷"
        type="empty"
      />}

      <ul>
        {novelTree.tree.map(entry => {
          const needle = query.trim().toLocaleLowerCase();
          const volumeMatches = `第 ${entry.volume.volume_number} 卷 ${entry.volume.title}`.toLocaleLowerCase().includes(needle);
          const chapters = needle && !volumeMatches ? entry.chapters.filter(item =>
            `第 ${item.chapter_number} 章 ${item.title}`.toLocaleLowerCase().includes(needle)) : entry.chapters;
          if (needle && !volumeMatches && chapters.length === 0) return null;
          entry = { ...entry, chapters };
          const volumeId = entry.volume.volume_id;
          const collapsed = !needle && collapsedVolumes.has(volumeId) && volumeId !== activeVolumeId;
          return <li key={volumeId}>
            <div className="volume-row">
              <button
                type="button"
                className="btn-icon volume-caret"
                aria-expanded={!collapsed}
                aria-label={`${collapsed ? '展开' : '折叠'}第 ${entry.volume.volume_number} 卷`}
                onClick={() => setCollapsedVolumes(current => {
                  const next = new Set(current);
                  if (next.has(volumeId)) next.delete(volumeId);
                  else next.add(volumeId);
                  return next;
                })}
              >{collapsed ? '▸' : '▾'}</button>
              <span className="volume-name">
                第 {entry.volume.volume_number} 卷 {entry.volume.title}
              </span>
              <button
                type="button"
                className="row-add"
                aria-label={`在第 ${entry.volume.volume_number} 卷新建章节`}
                disabled={novelTree.creating}
                onClick={() => { setComposing({ kind: 'chapter', volumeId }); setDraftTitle(''); }}
              >+</button>
            </div>

            {!collapsed && (() => {
              const chapterRow = (item: typeof entry.chapters[number]) => {
                const isActive = item.chapter_id === chapter.activeChapterId;
                const isPreview = item.chapter_id === chapter.previewChapterId
                  && item.chapter_id !== chapter.activeChapterId;
                return <li key={item.chapter_id}>
                  <button
                    type="button"
                    className={`chapter-row ${isActive ? 'is-active' : ''} ${isPreview ? 'is-preview' : ''}`}
                    aria-current={isActive ? 'true' : undefined}
                    onClick={() => chapter.preview(item.chapter_id)}
                    onDoubleClick={() => void chapter.open(item.chapter_id)}
                    onKeyDown={event => {
                      if (event.key === 'Enter') {
                        event.preventDefault();
                        void chapter.open(item.chapter_id);
                      }
                    }}
                  >
                    <span className="chapter-name">
                      第 {item.chapter_number} 章 {item.title}
                    </span>
                    <span className="chapter-meta">
                      {item.word_count}{item.has_draft ? ' 草' : ''}
                    </span>
                  </button>
                  {/*
                    移进回收站（K-3）。默认隐形，hover 或键盘聚焦时出现——
                    每一章常驻一个删除按钮，在一部两百章的小说里就是两百个
                    随时可能误点的删除入口。

                    `:focus-within` 不可省：只有 hover 的话键盘用户永远点不到。

                    已提交章节后端会拒掉（返回 409 并说明理由），这里不预先
                    禁用：那样用户看不到「为什么不能删」，只看到一个灰按钮。
                  */}
                  <button
                    type="button"
                    className="chapter-recycle"
                    aria-label={`把第 ${item.chapter_number} 章移进回收站`}
                    title="移进回收站。正文还在，可以随时恢复。"
                    disabled={recyclingId !== null}
                    onClick={() => void recycle(item.chapter_id)}
                  >⌫</button>
                </li>;
              };

              const ranges = groupChaptersByRange(entry.chapters);
              const tail = <>
                {composing?.kind === 'chapter' && composing.volumeId === volumeId
                  && <li>{inlineRow}</li>}
                {entry.chapters.length === 0 && composing?.kind !== 'chapter'
                  && <li><p className="tree-empty" style={{ paddingLeft: 22 }}>本卷还没有章节。</p></li>}
              </>;

              // 只有一组时不分组：十章以内分组只是多一层要点开的东西。
              if (ranges.length <= 1) {
                return <ul>{entry.chapters.map(chapterRow)}{tail}</ul>;
              }

              return <ul className="chapter-ranges">
                {ranges.map(range => {
                  const key = `${volumeId}:${range.start}`;
                  const folded = !needle && collapsedRanges.has(key);
                  /*
                   * 当前章所在的区间不允许折起来。
                   *
                   * 折了会让「我正在写的那一章」从树里消失，而左栏的主要用途
                   * 就是知道自己在哪。用户仍然可以折别的区间。
                   */
                  const hasActive = range.items.some(
                    item => item.chapter_id === chapter.activeChapterId,
                  );
                  const showItems = !folded || hasActive;
                  return <li key={key} className="chapter-range">
                    <div className="chapter-range-head">
                      <button
                        type="button"
                        // 与卷的折叠箭头同一套外观：两者是同一种动作，
                        // 换个样式会让用户以为它们行为不同。
                        className="btn-icon volume-caret"
                        aria-expanded={showItems}
                        aria-label={`${showItems ? '折叠' : '展开'}第 ${range.start} 到 ${range.end} 章`}
                        onClick={() => setCollapsedRanges(current => {
                          const next = new Set(current);
                          if (next.has(key)) next.delete(key);
                          else next.add(key);
                          return next;
                        })}
                      >{showItems ? '▾' : '▸'}</button>
                      <span className="chapter-range-name">
                        第 {range.start}-{range.end} 章
                      </span>
                      <span className="chapter-range-count">{range.items.length}</span>
                    </div>
                    {showItems && <ul>{range.items.map(chapterRow)}</ul>}
                  </li>;
                })}
                {tail}
              </ul>;
            })()}
          </li>;
        })}
        {composing?.kind === 'volume' && <li>{inlineRow}</li>}
      </ul>

      {novelTree.createError !== null
        && <p className="tree-error" role="alert">{novelTree.createError}</p>}

      {/*
        软删失败的原文。已提交章节的拒绝理由里有「为什么不行」与「该走哪条路」，
        两件事都得让用户看到，所以不折叠不截断。
      */}
      {recycleError !== null && <p className="tree-error" role="alert">
        {recycleError}
        <button
          type="button"
          className="btn small"
          onClick={() => setRecycleError(null)}
        >知道了</button>
      </p>}
    </div>
  </div>;
}
