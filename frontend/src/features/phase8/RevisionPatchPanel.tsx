import { displayTime } from '@/utils/displayTime';
/**
 * 修订记录（交接文档阶段 4a，mockup `#scrPatches`）。
 *
 * ## 修订不是「AI 说过的话」
 *
 * `RevisionPatch.target_finding_id` 是必填的（`schemas/revision_patch.py:12`）。
 * 助手里的对话、头脑风暴、圆桌讨论都不产生修订，也不产生版本（最高原则 17）。
 *
 * 所以这一屏的左栏按修订本身分组，而不是把每条 AI 回复列成一个版本。
 * 把 AI 回复当版本会有两个后果：版本号飞涨到没有意义，以及用户以为
 * 「AI 提过就已经改了」。
 *
 * 但**别把「必填」读成「必定指向一条真意见」**。正文里发起的润色 / 改写 /
 * 扩写 / 续写也落成补丁，而它们的 id 是后端合成的
 * （`adapters.py:466`，形如 `selection_selection_polish`），findings 表里
 * 没有那一行。所以修订有两种来路，界面必须都说得出来——见 `inEditorOrigin`。
 *
 * ## 应用到草稿 ≠ 写入 Canon
 *
 * 「应用到草稿」改的是 `chapters.draft_content`，随时可以再改回来；
 * 而人物、设定、伏笔状态的变更是 Canon，必须单独走 Canon 确认
 * （`revision_patch_service.py:3` 明写「补丁只修改章节 draft_content，
 * 不调用 StateManager 的 Canon 正文写入口」）。
 *
 * 这个区别必须写在界面上：用户点了「应用」之后如果以为设定也跟着变了，
 * 会在后面几十章里一直按错误的设定写。
 *
 * ## diff 用三重编码
 *
 * 颜色 + `−/+` 符号 + 「删除 / 新增 / 未改」文字标签。只靠红绿两种颜色
 * 在灰度打印与色觉障碍下完全读不出差异。
 *
 * ## 补丁必须和它对应的那条意见一起显示
 *
 * `target_finding_id` 是一串 id。光显示 id，用户答不了自己此刻最想问的问题：
 * 这条改动是为了解决什么、有多严重、在第几段。所以这一屏把补丁与
 * `GET /api/chapters/{id}/findings` 的结果联起来，显示严重度、类别、
 * 检出 Agent 与位置。取不到意见时**只退回显示 id**，不猜。
 *
 * 联表用 `includeResolved: true`：不带这个参数后端只返回未解决的意见
 * （`inspector_router.py:335`），而已应用的补丁对应的意见通常已经解决——
 * 于是恰恰是「已改完的那些」会显示成一串裸 id。
 *
 * ## 为什么这一屏不放「对比」与「回退」
 *
 * 设计稿右栏有这两个钮，但它们在手稿区（`ManuscriptPane`）才是安全的：
 * 那两个操作**必须先 `autoSave.flush()`**，否则回退会真的丢掉用户刚打的字
 * （`ManuscriptPane.tsx:554-558`）、对比会拿旧草稿去比
 * （`ManuscriptPane.tsx:523-525`）。这一屏没有编辑器、没有那个缓冲区，
 * 搬过来只能做成「不 flush 版」——那不是同一个功能，是一个会吃掉正文的按钮。
 *
 * 所以这里显示版本时间线（只读，纯 GET），把两个写操作指回手稿区。
 */

import { useEffect, useMemo, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import { JOB_TYPE_LABELS } from '@/features/console/jobLabels';
import {
  FINDING_SEVERITY_COLOR, FINDING_SEVERITY_ORDER, FINDING_SEVERITY_TAG,
  findingCategoryLabel, findingSeverityLabel,
} from '@/features/inspector/findingLabels';
import { VERSION_SOURCE_LABELS } from '@/services/chapterVersionClient';
import type { ChapterVersion } from '@/types/chapterVersion';
import type { Finding } from '@/types/inspector';
import type { RevisionPatch } from '@/types/phase8';

/**
 * 你在正文里发起的那类修订，来源说成人话。
 *
 * ## 为什么需要这个
 *
 * 正文里的润色 / 改写 / 扩写 / 续写也会落成 RevisionPatch，但它们的
 * `target_finding_id` 是**合成**的：`adapters.py:466` 写的是
 * `f"selection_{operation}"`，而传进去的 operation 本身已经带了前缀
 * （`chapter_operations_service.py:212`），所以真实取值形如
 * `selection_selection_polish`——双前缀。`findings` 表里永远没有这一行。
 *
 * 于是这一整类补丁（也是用户最常产生的一类）联不上任何意见。不认它的话，
 * 界面上就是一串 `意见 selection_selection_polish`，而这一屏的标题还写着
 * 「挂在 Finding 上」——用户正对着一个反例。
 *
 * ## 前缀判定，不枚举
 *
 * 只认「以 `selection_` 开头」这一条，然后把所有前导 `selection_` 剥掉再查表。
 * 枚举具体取值会在后端加一种操作时静默漏掉（那时又变回显示裸 id）。
 * 剥完查不到就给通用说法，不猜是哪种操作。
 */
const IN_EDITOR_PREFIX = 'selection_';

function inEditorOrigin(findingId: string): string | null {
  if (!findingId.startsWith(IN_EDITOR_PREFIX)) return null;
  let rest = findingId;
  while (rest.startsWith(IN_EDITOR_PREFIX)) rest = rest.slice(IN_EDITOR_PREFIX.length);
  if (rest === 'polish') return '重点打磨';
  const label = JOB_TYPE_LABELS[rest] ?? JOB_TYPE_LABELS[`${IN_EDITOR_PREFIX}${rest}`];
  return label ?? '正文里的改写';
}

/**
 * 补丁状态的中文名与语义。四个取值与 `PatchStatus` 逐项对应。
 *
 * 措辞与 Canon 的四种刻意不同：这里改的是草稿，说「已应用到草稿」而不是
 * 「已确认」——后者会让人以为设定也跟着变了。
 */
const PATCH_STATUS: Record<string, { label: string; dot: string }> = {
  /* 待决定用 wait（黄）：它是待办，要显眼但不是错误。 */
  pending: { label: 'AI 建议 · 待你决定', dot: 'wait' },
  applied: { label: '已应用到草稿', dot: '' },
  rejected: { label: '已拒绝', dot: 'off' },
  /* 正文在补丁生成之后变过，偏移已经对不上了，所以不能再应用。 */
  stale: { label: '已失效（正文变过）', dot: 'off' },
};

interface Props {
  initialFindingId?: string | null;
  patches: RevisionPatch[];
  /** null 表示还没读过；空数组表示读过但这一章没有补丁。两者不能混。 */
  loaded: boolean;
  loading: boolean;
  error: string | null;
  onLoad: () => void;
  onConfirm: (patch: RevisionPatch) => void;
  onReject: (patch: RevisionPatch) => void;
  disabled: boolean;
  /** 打开 Canon 确认。右栏那一组的出口。 */
  onOpenCanon?: (() => void) | undefined;
  /**
   * 本章的审校意见，用来把补丁的 `target_finding_id` 换成人能读的内容。
   *
   * 空数组与「没取到」在这里**不必分开**：两种情况下都退回显示 id，
   * 而 id 本身永远是真的。所以不给这一路单独的错误态——补丁清单已经读到了，
   * 为一份辅助信息把整屏变成错误页是把主要内容也一起挡掉。
   */
  findings?: Finding[];
  /** 本章的草稿版本，后端按版本号倒序返回。左栏时间线用。 */
  versions?: ChapterVersion[];
  /** 回到手稿区。版本对比与回退在那里才安全（见文件头）。 */
  onOpenManuscript?: (() => void) | undefined;
}

export function RevisionPatchPanel({
  patches, loaded, loading, error, onLoad, onConfirm, onReject, disabled, onOpenCanon,
  findings = [], versions = [], onOpenManuscript, initialFindingId = null,
}: Props) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  useEffect(() => { setSelectedId(null); }, [initialFindingId]);

  /** finding_id → 那条意见。补丁只带 id，展示要的字段都在意见上。 */
  const findingIndex = useMemo(
    () => new Map(findings.map(item => [item.finding_id, item])),
    [findings],
  );

  /** 待你决定的排最前：它们是待办，其余是记录。 */
  const ordered = useMemo(() => [...patches].sort((a, b) => {
    const rank = (patch: RevisionPatch) => (patch.status === 'pending' ? 0 : 1);
    const byRank = rank(a) - rank(b);
    return byRank !== 0 ? byRank : b.created_at.localeCompare(a.created_at);
  }), [patches]);

  const targeted = initialFindingId ? ordered.find(item => item.target_finding_id === initialFindingId) : null;
  const selected = ordered.find(item => item.patch_id === selectedId)
    ?? (initialFindingId ? targeted : ordered[0]) ?? null;
  const pendingCount = patches.filter(item => item.status === 'pending').length;

  if (loading && !loaded) {
    return <StateBlock type="loading" title="正在读取本章的修订记录……" />;
  }
  if (error !== null) {
    return <StateBlock
      type="error"
      title="读不到修订记录"
      description={`${error} 已应用的修订没有丢——它们已经写进草稿了。读取失败只影响这份清单。`}
      nextStep="重试通常就能恢复。"
      action={<button type="button" className="btn primary small" onClick={onLoad}>重试</button>}
    />;
  }
  if (!loaded) {
    return <StateBlock
      type="empty"
      title="还没有读取修订记录"
      description="修订记录是按章节读取的。"
      nextStep="点「读取补丁」，这里会列出本章的修订建议与已应用的修订。"
      action={<button type="button" className="btn primary small" onClick={onLoad} disabled={disabled}>读取补丁</button>}
    />;
  }
  if (patches.length === 0) {
    return <StateBlock
      type="empty"
      title={initialFindingId ? '这条意见还没有对应修订' : '这一章还没有修订'}
      /* 「审校跑过但没检出问题」与「审校没跑过」是两件事，不能混成一句。 */
      description="审校发现需要修改的内容，或你在正文里发起写作操作后，修订建议会出现在这里。"
      nextStep="可返回正文继续写作，或在生成任务的人审阶段提出修改意见。"
      action={<button type="button" className="btn primary small" onClick={onLoad} disabled={disabled}>重新读取</button>}
    />;
  }

  return <MkScope><div className="rv-wrap">
    {/* 左：草稿版本时间线 + 按 Finding 挂载的修订时间线（设计稿 `.rv-tl` 两组） */}
    <div className="rv-left">
      <VersionTimeline versions={versions} />

      {/*
        标题原来是「本章修订（挂在 Finding 上）」（照稿抄的）。
        稿上只画了审校来的那种补丁，而真实数据里正文发起的那种也在这个列表里，
        于是标题会正好挂在一个反例头上。两种来路由下面那句提示说清，
        标题只说它是什么。
      */}
      <div className="rv-group">
        本章修订
        {pendingCount > 0 && <span className="tag amber">{pendingCount} 条待决定</span>}
      </div>
      <div className="rv-tl" style={{ paddingTop: 0 }}>
        {ordered.map(patch => {
          /* 未知状态原样显示并按「未定」画点：悄悄归到某一档会掩盖新增的状态值。 */
          const meta = PATCH_STATUS[patch.status]
            ?? { label: patch.status, dot: 'off' };
          const statusLabel = patch.status === 'stale' && patch.stale_reason ? '已失效' : meta.label;
          const active = selected?.patch_id === patch.patch_id;
          const finding = findingIndex.get(patch.target_finding_id) ?? null;
          return <button
            key={patch.patch_id}
            type="button"
            className={`rv-item${active ? ' on' : ''}`}
            aria-current={active ? 'true' : undefined}
            onClick={() => setSelectedId(patch.patch_id)}
          >
            {/* 竖线由 `.rail` 的伪元素画，圆点表示状态。 */}
            <span className="rail" aria-hidden="true">
              <i className={`dot ${meta.dot}`} />
            </span>
            <span className="tx">
              <b>{statusLabel}</b>
              {/*
                这一行说「为什么改」，三种来路：
                取到意见 → 「类别 · 说明」（稿 3105-3106 的形状）；
                正文里发起的 → 说是哪种操作（那类补丁的 id 是合成的，见
                `inEditorOrigin`）；两者都不是 → 退回显示 id，不编说明。
              */}
              <span>{finding
                ? `${findingCategoryLabel(finding.category)} · ${finding.description}`
                : inEditorOrigin(patch.target_finding_id) !== null
                  ? `${inEditorOrigin(patch.target_finding_id)} · 你在正文里发起`
                  : '来源意见暂未读到'}</span>
              <time>{displayTime(patch.created_at)}</time>
            </span>
          </button>;
        })}
      </div>
      {/*
        原来这里写的是「一条修订必定对应一条审校意见」。
        结构上没错（`target_finding_id` 必填），但**用户会看到反例**：正文里
        发起的润色/改写/扩写/续写也落成补丁，而它们的 id 是合成的
        （`adapters.py:466`），并不指向任何一条审校意见。对着反例读那句断言，
        用户只会认为界面在骗他。所以照实说两种来路。

        第二句不动，它是这一屏真正要守的那条（最高原则 17）。
      */}
      <p className="hint" style={{ padding: '4px 12px 14px' }}>
        修订只有两种来路：审校检出的意见，或者你在正文里发起的润色、改写、续写。
        助手里的对话不产生修订，也不产生版本。
      </p>
    </div>

    {/* 中：选中修订的 diff */}
    <div className="rv-mid">
      {selected === null
        ? <StateBlock size="mini" type="empty"
            title={initialFindingId ? '这条意见还没有对应修订' : '在左栏选一条修订'}
            description={initialFindingId ? '可在生成任务的人审阶段提出修改意见，或回到正文手动修订后重新审阅。' : undefined}
          />
        : <PatchDetail
            patch={selected}
            finding={findingIndex.get(selected.target_finding_id) ?? null}
            siblings={ordered}
            findingIndex={findingIndex}
            onSelect={setSelectedId}
            onConfirm={onConfirm}
            onReject={onReject}
            disabled={disabled}
          />}
    </div>

    {/* 右：状态汇总（设计稿 `.rv-right`） */}
    <div className="rv-right" aria-label="修订汇总">
      <PatchSummary
        patches={patches}
        findings={findings}
        versions={versions}
        selected={selected}
        onLoad={onLoad}
        disabled={disabled}
        onOpenCanon={onOpenCanon}
        onOpenManuscript={onOpenManuscript}
      />
    </div>
  </div></MkScope>;
}

/**
 * 草稿版本时间线（设计稿 `.rv-left` 的第一组 `.rv-tl`）。
 *
 * ## 只读，而且刻意不可点
 *
 * 稿上这几条是按钮。这里画成 `<li>`：点一条版本唯一有意义的动作是
 * 「看它」或「回到它」，而两者都要先把编辑器缓冲区落盘（见文件头）。
 * 做成按钮而点了没反应，比不做成按钮更糟——用户会以为坏了。
 *
 * 显示它的理由是它回答一个这一屏本来答不了的问题：**我现在看的草稿是第几版、
 * 前面那些版是怎么来的**。补丁带 `base_draft_hash`，草稿在别处被改过时旧补丁
 * 会失效（`stale`），而「正文变过」这句话没有版本列表就是一句没有出处的断言。
 */
function VersionTimeline({ versions }: { versions: ChapterVersion[] }) {
  /* 一条都没有时整组不画。空着一个「草稿版本」标题下面什么都没有，
     读起来像是取数失败——而更常见的真相是这一章还没存过第二版。 */
  if (versions.length === 0) return null;

  return <>
    <div className="rv-group">草稿版本</div>
    {/*
      用 `<ol>` 而不是一串 `<div>`：这是一个有序序列，读屏会报「列表，N 项」。
      `.rv-tl` 的 `.rail` 竖线靠 `:first-child` / `:last-child` 收头尾，
      所以 `<li>` 必须是直接子元素，中间不能再包一层。
    */}
    <ol className="rv-tl" style={{ paddingTop: 0, listStyle: 'none', margin: 0 }}>
      {versions.map((version, index) => <li
        key={version.version_id}
        className={`rv-item${index === 0 ? ' on' : ''}`}
        /* 倒序返回，所以第 0 条就是最新的那一版。 */
        aria-current={index === 0 ? 'true' : undefined}
      >
        <span className="rail" aria-hidden="true">
          <i className={`dot ${index === 0 ? 'run' : ''}`} />
        </span>
        <span className="tx">
          <b>v{version.version_number}{index === 0 ? ' · 当前草稿' : ''}</b>
          {/*
            来源四种说成四句不同的话（`VERSION_SOURCE_LABELS`）。
            `source_detail` 有值时接在后面——它是「哪个 Agent / 哪次任务存的」，
            没有它时「AI 生成」这一句答不了「哪一次生成」。
          */}
          <span>
            {VERSION_SOURCE_LABELS[version.source]}
            {version.source_detail !== null && ` · ${version.source_detail}`}
            {' · '}{version.word_count.toLocaleString('zh-CN')} 字
          </span>
          <time>{displayTime(version.created_at)}</time>
        </span>
      </li>)}
    </ol>
  </>;
}

/**
 * 右栏汇总（设计稿 `.rv-right` 的四组 `.ctx-grp`）。
 *
 * ## 只用这个组件真有的数据
 *
 * 设计稿右栏四组：Canon 状态、本轮 Findings、草稿版本、操作。
 * 现在前三组各有各的处置，理由不同：
 *
 * 1. **本轮 Findings**：接上了。`findings` 由外层从
 *    `GET /api/chapters/{id}/findings` 取，严重度三档与已解决数都是真的。
 * 2. **草稿版本**：接上了一部分。当前版本号来自 `versions`；基线哈希来自
 *    **选中那条补丁**的 `base_draft_hash`（它是补丁的字段，不是章节的——
 *    所以标签必须说清是谁的哈希，否则读起来像「当前草稿的哈希」）。
 * 3. **Canon 状态**：仍然不给计数。不是取不到，是这一屏的答案恒为
 *    「无变更」——补丁只改 `draft_content`，从不写 Canon
 *    （`revision_patch_service.py:3`）。给一个数字反而会让人以为修订会带出
 *    Canon 提案。
 *
 * 「4 项 / 待确认 3」那种 Canon 提案计数在 commit 接口里，不在这个组件的
 * 入参里，也不属于这一屏要回答的问题。
 */
function PatchSummary({
  patches, findings, versions, selected, onLoad, disabled, onOpenCanon, onOpenManuscript,
}: {
  patches: RevisionPatch[];
  findings: Finding[];
  versions: ChapterVersion[];
  /** 当前选中的补丁。基线哈希是它的字段，不是章节的。 */
  selected: RevisionPatch | null;
  onLoad: () => void;
  disabled: boolean;
  onOpenCanon?: (() => void) | undefined;
  onOpenManuscript?: (() => void) | undefined;
}) {
  const count = (status: string) => patches.filter(item => item.status === status).length;
  const pending = count('pending');
  const applied = count('applied');
  const rejected = count('rejected');
  const stale = count('stale');

  /**
   * 补丁**涉及**的审校意见条数。一条 Finding 可能有多个补丁，所以要去重。
   *
   * 与入参 `findings.length` 不是一回事，两个数都要显示：这个是「有补丁的意见
   * 有几条」，那个是「本章一共有几条意见」。多数意见没有补丁（审校检出问题
   * 不等于修订 Agent 给了改法），把两者混成一个数会让人以为剩下的意见丢了。
   *
   * 正文里发起的那些补丁**不计入**：它们的 `target_finding_id` 是合成的
   * （见 `inEditorOrigin`），算进去会让「有补丁的意见 1」出现在一章
   * 一条意见都没有的时候——那个 1 指向的东西不存在。
   */
  const patchedFindings = new Set(
    patches
      .filter(item => inEditorOrigin(item.target_finding_id) === null)
      .map(item => item.target_finding_id),
  ).size;
  /** 正文里发起的补丁条数。它们与审校无关，单独说。 */
  const inEditorCount = patches
    .filter(item => inEditorOrigin(item.target_finding_id) !== null).length;
  /** 应用后仍未解决的意见（去重）。补丁里带这个字段。 */
  const unresolved = new Set(
    patches.flatMap(item => item.unresolved_finding_ids),
  ).size;

  const decided = applied + rejected;
  const ratio = patches.length > 0 ? Math.round((decided / patches.length) * 100) : 0;

  /*
   * 意见的严重度分布与已解决数。
   *
   * 三档计数覆盖的是**全部**意见（含已解决），因为外层取数时传了
   * `includeResolved: true`。所以标题下面那句话必须写「全部」——否则用户会把
   * 「阻塞 1」读成「还有 1 条阻塞项挡着提交」，而它可能已经解决了。
   */
  const severityCount = FINDING_SEVERITY_ORDER.map(level => ({
    level,
    count: findings.filter(item => item.severity === level).length,
  })).filter(entry => entry.count > 0);
  const resolved = findings.filter(item => item.resolved && !item.superseded_at).length;
  const superseded = findings.filter(item => item.superseded_at).length;
  const resolvedRatio = findings.length > 0
    ? Math.round((resolved / findings.length) * 100)
    : 0;
  /*
   * 审校轮次取意见里的最大值。
   *
   * 不取补丁数、也不取版本数：轮次是审校任务的计数，`revision_round` 就在
   * 意见上（`schemas/writing.Finding`）。一轮审校可能产生多条意见、也可能
   * 一条都不产生，用条数反推会得到一个和后端不一样的数。
   */
  const round = findings.reduce((max, item) => Math.max(max, item.revision_round), 0);

  const current = versions[0] ?? null;

  return <>
    <div className="ctx-grp">
      <h4>修订状态</h4>
      <div className="kv">
        <span>待你决定</span>
        <strong>{pending > 0 ? <span className="cn cn-pending">{pending}</span> : '0'}</strong>
      </div>
      <div className="kv">
        <span>已应用到草稿</span>
        <strong>{applied > 0 ? <span className="cn cn-confirmed">{applied}</span> : '0'}</strong>
      </div>
      <div className="kv">
        <span>已拒绝</span>
        <strong>{rejected > 0 ? <span className="cn cn-rejected">{rejected}</span> : '0'}</strong>
      </div>
      {/* 失效的补丁单独列：它不是「没决定」，是已经不能应用了。 */}
      {stale > 0 && <div className="kv">
        <span>已失效</span>
        <strong><span className="cn cn-none">{stale}</span></strong>
      </div>}
      <div className="mini-bar" style={{ marginTop: 9 }}>
        <span style={{ width: `${ratio}%`, background: 'var(--green)' }} />
      </div>
      <p className="hint" style={{ marginTop: 6 }}>
        {patches.length} 条里处理了 {decided} 条。
      </p>
    </div>

    <div className="ctx-grp">
      <h4>关联的审校意见</h4>
      <div className="kv">
        <span>有补丁的意见</span><strong className="mono">{patchedFindings}</strong>
      </div>
      {/* 正文里发起的那些单独一行：它们不挂在任何审校意见上。 */}
      {inEditorCount > 0 && <div className="kv">
        <span>正文里发起的修订</span><strong className="mono">{inEditorCount}</strong>
      </div>}
      {/*
        「本章共几条」只在取到意见清单时给。
        两个数并列才说得清「剩下那些意见没有补丁」——审校检出问题不等于
        修订 Agent 给了改法，少了这个对比用户会以为剩下的意见丢了。
      */}
      {findings.length > 0 && <div className="kv">
        <span>本章共有意见</span><strong className="mono">{findings.length}</strong>
      </div>}
      {unresolved > 0 && <div className="kv">
        <span>应用后仍未解决</span>
        <strong className="mono" style={{ color: 'var(--amber)' }}>{unresolved}</strong>
      </div>}
      <p className="hint" style={{ marginTop: 7 }}>
        审校检出意见不等于有改法——没有补丁的意见要自己改。
        意见的完整清单在审阅坞里。
        {inEditorCount > 0
          && ' 你在正文里发起的修订不挂在意见上，所以不算进上面那个数。'}
      </p>
    </div>

    {/*
      本轮 Findings（稿 3200-3208）。
      一条意见都取不到时整组不画：一排 0 与「这一章还没审校过」是两件事，
      而这个组件分不出来——`has_any_run` 在外层那个响应上，没传进来。
      不画比画一排 0 诚实。
    */}
    {findings.length > 0 && <div className="ctx-grp">
      <h4>审校意见</h4>
      {severityCount.map(entry => <div className="kv" key={entry.level}>
        <span>{findingSeverityLabel(entry.level)}</span>
        <strong style={{ color: FINDING_SEVERITY_COLOR[entry.level] }}>{entry.count}</strong>
      </div>)}
      <div className="kv">
        <span>已解决</span><strong>{resolved}</strong>
      </div>
      {superseded > 0 && <div className="kv">
        <span>因换稿或重审失效</span><strong>{superseded}</strong>
      </div>}
      <div className="mini-bar" style={{ marginTop: 9 }}>
        <span style={{ width: `${resolvedRatio}%`, background: 'var(--green)' }} />
      </div>
      {/*
        「全部」这个词不能省：三档计数含已解决的那些（取数时传了
        includeResolved），不说清就会被读成「还剩这么多没处理」。
      */}
      <p className="hint" style={{ marginTop: 6 }}>
        本章全部 {findings.length} 条意见里已解决 {resolved} 条。
        {superseded > 0 && ` 另有 ${superseded} 条已失效，仅保留历史。`}
        上面三档是全部意见的分布，不是「还剩多少」。
        {round > 0 && ` 审校到第 ${round} 轮。`}
      </p>
    </div>}

    {/*
      草稿版本（稿 3209-3215）。
      版本列表与选中补丁的基线哈希各来自不同接口，所以两者可能一个有一个没有，
      整组在两者都没有时才不画。
    */}
    {(current !== null || selected !== null) && <div className="ctx-grp">
      {/*
        标题跟着内容走。版本列表取不到时这一组里只剩「补丁基线」一行，
        还叫「草稿版本」就是个名不符实的标题——用户会以为版本信息加载失败，
        而更常见的真相是这一章只有一版、后端本来就没有别的可给。
      */}
      <h4>{current !== null ? '草稿版本' : '补丁基线'}</h4>
      {current !== null && <div className="kv">
        <span>当前</span><strong>v{current.version_number}</strong>
      </div>}
      {current !== null && <div className="kv">
        <span>共</span><strong className="mono">{versions.length} 版</strong>
      </div>}
      {/*
        标签写「这条补丁的基线」而不是稿上的「基线哈希」。
        `base_draft_hash` 是**补丁**的字段：它记的是生成这条补丁时草稿长什么样。
        写成「基线哈希」会被读作当前草稿的哈希，而那两个值不一致恰恰是
        这条补丁失效的原因——把它们混成一个，`stale` 就永远解释不清。
      */}
      {selected !== null && <div className="kv">
        <span>这条补丁的基线</span>
        <strong className="mono" style={{ fontSize: 9.5 }}>
          {selected.base_draft_hash.slice(0, 8)}…{selected.base_draft_hash.slice(-4)}
        </strong>
      </div>}
      <p className="hint" style={{ marginTop: 7 }}>
        补丁带基线哈希：草稿被别处改过时，旧补丁不会被误应用，而是标成「已失效」。
      </p>
    </div>}

    <div className="ctx-grp">
      <h4>正式正文与设定</h4>
      {/*
        这一组不给计数。补丁只改 `draft_content`，从不写 Canon
        （`revision_patch_service.py:3`），所以对这一屏来说 Canon 状态
        恒为「无变更」。给一个数字反而会让人以为修订会带出 Canon 提案。
      */}
      <div className="kv">
        <span>本屏修订</span><strong><span className="cn cn-none">未改正式正文与设定</span></strong>
      </div>
      <p className="hint" style={{ marginTop: 7 }}>
        修订只改草稿正文。正式正文与人物、设定、伏笔状态的变更，
        需要通过提交流程单独确认，冲突项默认不勾选。
      </p>
      {onOpenCanon !== undefined && <button
        type="button"
        className="btn small primary"
        style={{ width: '100%', marginTop: 9 }}
        onClick={onOpenCanon}
      >打开正文与设定确认</button>}
    </div>

    <div className="ctx-grp" style={{ borderBottom: 0 }}>
      <h4>操作</h4>
      <button
        type="button"
        className="btn small"
        style={{ width: '100%' }}
        onClick={onLoad}
        disabled={disabled}
      >重新读取</button>
      {/*
        设计稿这一组是「与 v2 对比 / 回退到 v2 / 重新审校」三个钮。

        前两个给成去手稿区的入口，不在这里就地做：那两个操作必须先把编辑器
        缓冲区落盘，否则回退会真的丢掉用户刚打的字（`ManuscriptPane.tsx:554-558`）、
        对比会拿旧草稿去比（`:523-525`）。这一屏没有那个缓冲区。

        原先这里写的是「在归档那一屏」——那是**错的**，归档屏只有项目级的
        导出/导入/还原点，一处都没有章节版本。照它去找的人找不到。
      */}
      {onOpenManuscript !== undefined && <button
        type="button"
        className="btn small"
        style={{ width: '100%', marginTop: 6 }}
        onClick={onOpenManuscript}
      >去手稿区对比 / 回退版本</button>}
      <p className="hint" style={{ marginTop: 7 }}>
        版本对比与回退在手稿区的版本菜单里——那里能先把没存住的字落盘，
        在这一屏做会丢掉它们。重新审校要发起任务，入口在生成向导。
      </p>
    </div>
  </>;
}

function PatchDetail({
  patch, finding, siblings, findingIndex, onSelect, onConfirm, onReject, disabled,
}: {
  patch: RevisionPatch;
  /** 这条补丁针对的意见。null = 没取到，界面退回只显示 id。 */
  finding: Finding | null;
  /** 本章其它补丁，用于「同轮次的其它修订」那张表。含当前这一条，渲染时排除。 */
  siblings: RevisionPatch[];
  findingIndex: Map<string, Finding>;
  onSelect: (patchId: string) => void;
  onConfirm: (patch: RevisionPatch) => void;
  onReject: (patch: RevisionPatch) => void;
  disabled: boolean;
}) {
  const meta = PATCH_STATUS[patch.status]
    ?? { label: patch.status, dot: 'off' };
  const statusLabel = patch.status === 'stale' && patch.stale_reason ? '已失效' : meta.label;
  const isPending = patch.status === 'pending';
  /** 非 null 表示这条是正文里发起的，`target_finding_id` 是合成的。 */
  const origin = inEditorOrigin(patch.target_finding_id);

  return <div>
    <div className="sec-h" style={{ marginBottom: 4 }}>当前修订</div>
    {/*
      这一句说「谁提的、针对哪一轮的什么问题」（稿 3124）。
      取不到意见时退回原来那句通则——它仍然是真的，只是不具体。
    */}
    <p className="sec-desc">{finding
      ? `来自「${findingCategoryLabel(finding.category)}」审校，${
        finding.revision_round > 0 ? `第 ${finding.revision_round} 轮` : '首轮'
      }检出的一条${findingSeverityLabel(finding.severity)}问题。${statusLabel}。`
      : origin !== null
        ? `${origin}，由你在正文里发起。${statusLabel}。`
        : `${statusLabel}。这条修订的来源意见暂未读到。`}</p>
    {patch.stale_reason && <p className="hint">{patch.stale_reason}</p>}

    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 14 }}>
      {/*
        严重度与类别两个标签来自意见本身（稿 3127-3129）。
        补丁上没有这两个字段，取不到意见时这两个标签就不画——
        它们的作用是排优先级，画错比不画更坏。
      */}
      {finding !== null && <>
        <span className={`tag ${FINDING_SEVERITY_TAG[finding.severity]}`}>
          {findingSeverityLabel(finding.severity)}
        </span>
        <span className="tag">{findingCategoryLabel(finding.category)}</span>
      </>}
      <span className={`tag ${meta.dot === 'wait' ? 'amber' : ''}`}>{statusLabel}</span>
      {/*
        「无 Canon 变更」是四种 Canon 措辞之一。补丁只改草稿，
        所以这里永远是这一种——写出来是为了让用户知道设定没跟着变。
      */}
      <span className="cn cn-none">未改正式正文与设定</span>
    </div>

    <div className="ctx-grp" style={{
      border: '1px solid var(--ac-line)',
      borderRadius: 8,
      background: 'var(--ac-card)',
      marginBottom: 14,
    }}>
      <h4>{origin !== null ? '修改要求' : '针对的审校意见'}</h4>
      {/*
        意见本文与补丁的理由是两句不同的话，取到就两句都给。

        `finding.description` 是审校说「这里有什么问题」，`patch.reason` 是修订
        Agent 说「我为什么这样改」。只显示后者的话，用户在判断该不该应用时
        缺了一半依据——他看不到问题本身，只看到一个人的辩解。
      */}
      {finding !== null && <p style={{
        margin: '0 0 9px', color: 'var(--text)', fontSize: 11.5, lineHeight: 1.7,
      }}>{finding.description}</p>}
      <p style={{
        margin: 0,
        color: 'var(--muted)',
        fontSize: 11.5,
        lineHeight: 1.7,
      }}>
        {finding !== null && <span style={{ color: 'var(--faint)' }}>修订理由：</span>}
        {patch.reason}
      </p>
      {/*
        意见的证据默认也给出来——它是原文摘录，判断「这条改得对不对」时
        最直接的依据。没有证据字段的意见不画这一行，不占位。
      */}
      {finding?.evidence != null && finding.evidence !== '' && <p className="hint" style={{
        marginTop: 7, borderLeft: '2px solid var(--ac-line)', paddingLeft: 8,
      }}>依据：{finding.evidence}</p>}
      {/*
        标签跟着 id 的性质走。

        正文里发起的那类，这一串是后端合成的占位（`selection_selection_polish`
        这种双前缀），不是任何一条意见的主键。仍然照原样显示——排查时要能拿它
        去数据库里搜——但不能管它叫 `finding_id`，那会让人以为 findings 表里
        有这一行、然后去找一个不存在的东西。
      */}
      <details style={{ marginTop: 9 }}>
      <summary className="hint">技术详情</summary>
      <div className="kv">
        <span>{origin !== null ? '原始来源标记' : '意见编号'}</span>
        <strong className="mono" style={{ fontSize: 10 }}>{patch.target_finding_id}</strong>
      </div>
      <div className="kv">
        <span>修订编号</span>
        <strong className="mono" style={{ fontSize: 10 }}>{patch.patch_id}</strong>
      </div>
      {/* 检出 Agent（稿 3139）。它是意见的字段，不是补丁的。 */}
      {finding !== null && <div className="kv">
        <span>检出来源</span>
        <strong className="mono" style={{ fontSize: 10 }}>{finding.source_agent}</strong>
      </div>}
      </details>
      {/*
        意见自己的解决状态要显示：它与补丁状态**不是同一件事**。
        一条意见可能被别的补丁解决了，也可能应用了这条补丁仍未解决
        （所以才有 `unresolved_finding_ids`）。混成一个会让用户以为
        「应用了就等于解决了」。
      */}
      {finding !== null && <div className="kv">
        <span>这条意见</span>
        <strong>{finding.superseded_at
          ? <span className="cn cn-none" title={finding.superseded_reason ?? undefined}>已失效，仅供追溯</span>
          : finding.resolved
          ? <span className="cn cn-confirmed">已解决</span>
          : <span className="cn cn-pending">未解决</span>}</strong>
      </div>}
      {patch.unresolved_finding_ids.length > 0 && <div className="kv">
        <span>应用后仍未解决</span>
        <strong>{patch.unresolved_finding_ids.length} 条意见</strong>
      </div>}
    </div>

    {/* diff：三重编码——颜色 + 符号 + 文字标签 */}
    <div className="dv">
      <div className="dv-h">
        <Icon name="diff" small style={{ color: 'var(--amber)' }} />
        <b>修订建议</b>
        <span className="tag">{isPending ? '未应用' : meta.label}</span>
        <span className="loc">
          偏移 {patch.start_offset.toLocaleString('zh-CN')} – {patch.end_offset.toLocaleString('zh-CN')}
        </span>
      </div>
      <div className="dv-l del">
        <span className="sign" aria-hidden="true">−</span>
        <span className="kind">删除</span>
        {/*
          `<del>` / `<ins>` 是刻意保留的语义标签（设计稿用的是普通 span）。
          读屏软件靠它们说出「删除」「插入」——三重编码的第三重对
          看不见颜色的用户来说就是它。
        */}
        <del className="tx">{patch.original_text}</del>
      </div>
      <div className="dv-l add">
        <span className="sign" aria-hidden="true">+</span>
        <span className="kind">新增</span>
        <ins className="tx">{patch.replacement_text}</ins>
      </div>
      <div className="dv-f">
        <span className="grow">
          {isPending
            ? '应用后只改草稿，不写正式正文与设定。草稿随时可以再改回来。'
            : patch.status === 'rejected'
              ? '这条已拒绝，草稿没有被改动。'
              : patch.status === 'applied'
                ? '这条已应用到草稿，设定变化仍需单独确认。'
                : '这条修订已不能应用，保留在这里供你追溯。'}
        </span>
        <button
          type="button"
          className="btn small primary"
          onClick={() => onConfirm(patch)}
          disabled={disabled || !isPending}
        >应用到草稿</button>
        <button
          type="button"
          className="btn small"
          onClick={() => onReject(patch)}
          disabled={disabled || !isPending}
        >拒绝</button>
      </div>
    </div>

    {patch.reject_reason !== null && <p className="hint">拒绝原因：{patch.reject_reason}</p>}

    {/*
      两件事要分开看。这段说明不能省：用户点完「应用」之后若以为设定也变了，
      会在后面几十章里按错误的设定继续写，而那时已经很难查了。
    */}
    <p className="note" style={{ marginTop: 14 }}>
      <b>两件事要分开看。</b>
      「应用到草稿」改的是草稿正文，随时可以再改回来；正式正文与人物、设定、伏笔状态的变更，
      必须单独走正文与设定确认，且冲突项默认不勾选。
      这条修订不会修改正式正文与设定。
    </p>

    <SiblingPatches
      current={patch}
      siblings={siblings}
      findingIndex={findingIndex}
      onSelect={onSelect}
    />
  </div>;
}

/**
 * 同轮次的其它修订（设计稿 3167-3186 的 `.cx-tbl`）。
 *
 * ## 为什么这张表值得存在
 *
 * 左栏时间线一条只有两行字，读不出「这几条哪个更重要」。这张表把同一轮的
 * 其它修订按严重度、位置、状态并排列出来——用户要决定先处理哪一条时看的是
 * 这个，而不是时间顺序。
 *
 * ## 「同轮次」按什么算
 *
 * 按 `finding.revision_round` 相等。不按创建时间分桶：一轮审校产出的补丁
 * 时间戳可能跨几十秒，而两轮之间也可能只隔几秒（重试），用时间切会切错。
 *
 * 当前这条补丁的意见取不到 `revision_round` 时整张表不画：那时「同轮次」
 * 这个前提本身就不成立，退回按别的口径凑一张表就是换了个定义还沿用原标题。
 */
function SiblingPatches({ current, siblings, findingIndex, onSelect }: {
  current: RevisionPatch;
  siblings: RevisionPatch[];
  findingIndex: Map<string, Finding>;
  onSelect: (patchId: string) => void;
}) {
  const currentFinding = findingIndex.get(current.target_finding_id) ?? null;

  const rows = useMemo(() => {
    if (currentFinding === null) return [];
    return siblings
      .filter(item => item.patch_id !== current.patch_id)
      .map(item => ({ patch: item, finding: findingIndex.get(item.target_finding_id) ?? null }))
      .filter(entry => entry.finding?.revision_round === currentFinding.revision_round);
  }, [current.patch_id, currentFinding, findingIndex, siblings]);

  if (currentFinding === null || rows.length === 0) return null;

  return <>
    <div className="sec-h" style={{ margin: '22px 0 10px' }}>
      同轮次的其它修订
      {currentFinding.revision_round > 0 && <span className="tag" style={{ marginLeft: 8 }}>
        第 {currentFinding.revision_round} 轮
      </span>}
    </div>
    <div className="cx-tbl">
      {/*
        `.cx-r` 是 grid 不是表格，列宽必须逐行写同一个 `gridTemplateColumns`——
        写在容器上不起作用。头行与数据行共用同一个常量，改宽度只改一处。
      */}
      <div className="cx-r head" style={{ gridTemplateColumns: SIBLING_COLUMNS }}>
        <span>严重度</span><span>审校意见</span><span>位置</span><span>状态</span><span />
      </div>
      {rows.map(({ patch, finding }) => {
        const meta = PATCH_STATUS[patch.status]
          ?? { label: patch.status, dot: 'off' };
        return <button
          key={patch.patch_id}
          type="button"
          className="cx-r"
          style={{ gridTemplateColumns: SIBLING_COLUMNS }}
          onClick={() => onSelect(patch.patch_id)}
        >
          <span>{finding !== null
            ? <span className={`tag ${FINDING_SEVERITY_TAG[finding.severity]}`}>
                {findingSeverityLabel(finding.severity)}
              </span>
            : <span className="tag">未知</span>}</span>
          <span className="nm">
            {finding?.description ?? patch.reason}
            {finding !== null && <small>
              {findingCategoryLabel(finding.category)} · {finding.source_agent}
            </small>}
          </span>
          {/*
            位置用补丁的偏移，不用意见的 span：应用与否看的是补丁改哪一段，
            而意见的 span 可能是 null（「整章节奏偏慢」这类定位不到原文的意见）。
          */}
          <span className="mono">{patch.start_offset.toLocaleString('zh-CN')}</span>
          <span>{patch.status === 'applied'
            ? <span className="cn cn-none">已应用到草稿</span>
            : patch.status === 'rejected'
              ? <span className="cn cn-rejected">已拒绝</span>
              : patch.status === 'pending'
                ? <span className="cn cn-pending">待你决定</span>
                : <span className="cn cn-none">{meta.label}</span>}</span>
          <span className="chev" aria-hidden="true">›</span>
        </button>;
      })}
    </div>
  </>;
}

/** 同轮次表的列宽。头行与数据行共用（`.cx-r` 是 grid，列宽必须逐行给）。 */
const SIBLING_COLUMNS = '58px minmax(0,1.4fr) 74px 104px 18px';
