/**
 * 修订记录（交接文档阶段 4a，mockup `#scrPatches`）。
 *
 * ## 修订不是「AI 说过的话」
 *
 * `RevisionPatch.target_finding_id` 是必填的（`schemas/revision_patch.py:12`）：
 * **一条修订必定挂在一条 Finding 上**。助手里的对话、头脑风暴、圆桌讨论都
 * 不产生修订，也不产生版本（最高原则 17）。
 *
 * 所以这一屏的左栏按 Finding 分组，而不是把每条 AI 回复列成一个版本。
 * 把 AI 回复当版本会有两个后果：版本号飞涨到没有意义，以及用户以为
 * 「AI 提过就已经改了」。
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
 */

import { useMemo, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import type { RevisionPatch } from '@/types/phase8';

/**
 * 补丁状态的中文名与语义。四个取值与 `PatchStatus` 逐项对应。
 *
 * 措辞与 Canon 的四种刻意不同：这里改的是草稿，说「已应用到草稿」而不是
 * 「已确认」——后者会让人以为设定也跟着变了。
 */
const PATCH_STATUS: Record<string, { label: string; tone: string; dot: string }> = {
  /* 待决定用 wait（黄）：它是待办，要显眼但不是错误。 */
  pending: { label: 'AI 建议 · 待你决定', tone: 'is-pending', dot: 'wait' },
  applied: { label: '已应用到草稿', tone: 'is-applied', dot: '' },
  rejected: { label: '已拒绝', tone: 'is-rejected', dot: 'off' },
  /* 正文在补丁生成之后变过，偏移已经对不上了，所以不能再应用。 */
  stale: { label: '已失效（正文变过）', tone: 'is-stale', dot: 'off' },
};

interface Props {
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
}

export function RevisionPatchPanel({
  patches, loaded, loading, error, onLoad, onConfirm, onReject, disabled, onOpenCanon,
}: Props) {
  const [selectedId, setSelectedId] = useState<string | null>(null);

  /** 待你决定的排最前：它们是待办，其余是记录。 */
  const ordered = useMemo(() => [...patches].sort((a, b) => {
    const rank = (patch: RevisionPatch) => (patch.status === 'pending' ? 0 : 1);
    const byRank = rank(a) - rank(b);
    return byRank !== 0 ? byRank : b.created_at.localeCompare(a.created_at);
  }), [patches]);

  const selected = ordered.find(item => item.patch_id === selectedId) ?? ordered[0] ?? null;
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
      action={<button type="button" onClick={onLoad}>重试</button>}
    />;
  }
  if (!loaded) {
    return <StateBlock
      type="empty"
      title="还没有读取修订记录"
      description="修订记录是按章节读取的。"
      nextStep="点「读取补丁」，这里会列出本章的修订建议与已应用的修订。"
      action={<button type="button" onClick={onLoad} disabled={disabled}>读取补丁</button>}
    />;
  }
  if (patches.length === 0) {
    return <StateBlock
      type="empty"
      title="这一章还没有修订"
      /* 「审校跑过但没检出问题」与「审校没跑过」是两件事，不能混成一句。 */
      description="审校可能跑过了但没检出需要修订的问题——所以没有补丁生成。这与「审校没跑过」是两件事。"
      nextStep="修订记录只收 RevisionPatch。AI 在助手里说过的话不算修订，也不产生版本。"
      action={<button type="button" onClick={onLoad} disabled={disabled}>重新读取</button>}
    />;
  }

  return <MkScope><div className="rv-wrap">
    {/* 左：按 Finding 挂载的修订时间线（设计稿 `.rv-tl`） */}
    <div className="rv-left">
      <div className="rv-group">
        本章修订（挂在 Finding 上）
        {pendingCount > 0 && <span className="tag amber">{pendingCount} 条待决定</span>}
      </div>
      <div className="rv-tl" style={{ paddingTop: 0 }}>
        {ordered.map(patch => {
          /* 未知状态原样显示并按「未定」画点：悄悄归到某一档会掩盖新增的状态值。 */
          const meta = PATCH_STATUS[patch.status]
            ?? { label: patch.status, tone: '', dot: 'off' };
          const active = selected?.patch_id === patch.patch_id;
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
              <b>{meta.label}</b>
              {/* Finding id 常驻：一条修订必定对应一条审校意见。 */}
              <span>意见 {patch.target_finding_id}</span>
              <time>{patch.created_at.slice(0, 19).replace('T', ' ')}</time>
            </span>
          </button>;
        })}
      </div>
      <p className="hint" style={{ padding: '4px 12px 14px' }}>
        一条修订必定对应一条审校意见。助手里的对话不产生修订，也不产生版本。
      </p>
    </div>

    {/* 中：选中修订的 diff */}
    <div className="rv-mid">
      {selected === null
        ? <StateBlock size="mini" type="empty" title="在左栏选一条修订" />
        : <PatchDetail
            patch={selected}
            onConfirm={onConfirm}
            onReject={onReject}
            disabled={disabled}
          />}
    </div>

    {/* 右：状态汇总（设计稿 `.rv-right`） */}
    <div className="rv-right" aria-label="修订汇总">
      <PatchSummary
        patches={patches}
        onLoad={onLoad}
        disabled={disabled}
        onOpenCanon={onOpenCanon}
      />
    </div>
  </div></MkScope>;
}

/**
 * 右栏汇总（设计稿 `.rv-right` 的四组 `.ctx-grp`）。
 *
 * ## 只用这个组件真有的数据
 *
 * 设计稿右栏画了「Canon 状态 4 项 / 待确认 3」「本轮 Findings 严重 1 中等 2」
 * 「草稿版本 v3 / 基线哈希 a3f9…7c21」。这三组数据**都不在这个组件的入参里**：
 * Canon 提案在 commit 接口，Findings 在 `jobs/{id}/findings`，
 * 草稿版本在章节接口。照抄会得到三组假数字。
 *
 * 能从 `patches` 真实算出来的是：状态分布、涉及多少条审校意见、
 * 应用后仍未解决多少条。这三项就是这里显示的内容。
 *
 * Canon 那一组保留，但内容换成它真正要说的一件事：**补丁不碰 Canon**。
 * 这比一组假计数有用——它回答用户此刻真正的疑问「我点了应用，设定变了吗」。
 */
function PatchSummary({ patches, onLoad, disabled, onOpenCanon }: {
  patches: RevisionPatch[];
  onLoad: () => void;
  disabled: boolean;
  onOpenCanon?: (() => void) | undefined;
}) {
  const count = (status: string) => patches.filter(item => item.status === status).length;
  const pending = count('pending');
  const applied = count('applied');
  const rejected = count('rejected');
  const stale = count('stale');

  /** 涉及的审校意见条数。一条 Finding 可能有多个补丁，所以要去重。 */
  const findings = new Set(patches.map(item => item.target_finding_id)).size;
  /** 应用后仍未解决的意见（去重）。补丁里带这个字段。 */
  const unresolved = new Set(
    patches.flatMap(item => item.unresolved_finding_ids),
  ).size;

  const decided = applied + rejected;
  const ratio = patches.length > 0 ? Math.round((decided / patches.length) * 100) : 0;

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
        <span>涉及意见</span><strong className="mono">{findings}</strong>
      </div>
      {unresolved > 0 && <div className="kv">
        <span>应用后仍未解决</span>
        <strong className="mono" style={{ color: 'var(--amber)' }}>{unresolved}</strong>
      </div>}
      <p className="hint" style={{ marginTop: 7 }}>
        一条修订必定挂在一条审校意见上（`target_finding_id` 必填）。
        意见的完整清单在审阅坞里，不在这一屏。
      </p>
    </div>

    <div className="ctx-grp">
      <h4>Canon 状态</h4>
      {/*
        这一组不给计数。补丁只改 `draft_content`，从不写 Canon
        （`revision_patch_service.py:3`），所以对这一屏来说 Canon 状态
        恒为「无变更」。给一个数字反而会让人以为修订会带出 Canon 提案。
      */}
      <div className="kv">
        <span>本屏修订</span><strong><span className="cn cn-none">无 Canon 变更</span></strong>
      </div>
      <p className="hint" style={{ marginTop: 7 }}>
        修订只改草稿正文。人物、设定、伏笔状态的变更是 Canon，
        由审校与提交流程单独产出，在 Canon 确认里逐条过——冲突项默认不勾选。
      </p>
      {onOpenCanon !== undefined && <button
        type="button"
        className="btn small primary"
        style={{ width: '100%', marginTop: 9 }}
        onClick={onOpenCanon}
      >打开 Canon 确认</button>}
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
        设计稿还有「与 v2 对比」「回退到 v2」「重新审校」。前两个需要章节版本
        接口（这个组件拿不到版本号），第三个是发起审校任务——那要过 AI 门禁，
        入口在向导里。都不在这里放假按钮。
      */}
      <p className="hint" style={{ marginTop: 7 }}>
        版本对比与回退在归档那一屏；重新审校要发起任务，入口在生成向导。
      </p>
    </div>
  </>;
}

function PatchDetail({
  patch, onConfirm, onReject, disabled,
}: {
  patch: RevisionPatch;
  onConfirm: (patch: RevisionPatch) => void;
  onReject: (patch: RevisionPatch) => void;
  disabled: boolean;
}) {
  const meta = PATCH_STATUS[patch.status]
    ?? { label: patch.status, tone: '', dot: 'off' };
  const isPending = patch.status === 'pending';

  return <div>
    <div className="sec-h" style={{ marginBottom: 4 }}>当前修订</div>
    <p className="sec-desc">{meta.label}。一条修订对应一条审校意见。</p>

    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 14 }}>
      <span className={`tag ${meta.dot === 'wait' ? 'amber' : ''}`}>{meta.label}</span>
      {/*
        「无 Canon 变更」是四种 Canon 措辞之一。补丁只改草稿，
        所以这里永远是这一种——写出来是为了让用户知道设定没跟着变。
      */}
      <span className="cn cn-none">无 Canon 变更</span>
    </div>

    <div className="ctx-grp" style={{
      border: '1px solid var(--ac-line)',
      borderRadius: 8,
      background: 'var(--ac-card)',
      marginBottom: 14,
    }}>
      <h4>针对的审校意见</h4>
      <p style={{ margin: 0, color: 'var(--muted)', fontSize: 11.5, lineHeight: 1.7 }}>
        {patch.reason}
      </p>
      <div className="kv" style={{ marginTop: 9 }}>
        <span>finding_id</span>
        <strong className="mono" style={{ fontSize: 10 }}>{patch.target_finding_id}</strong>
      </div>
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
            ? '应用后只改草稿，不写 Canon。草稿随时可以再改回来。'
            : patch.status === 'rejected'
              ? '这条已拒绝，草稿没有被改动。'
              : '这条已应用到草稿。设定没有跟着变——Canon 变更要单独确认。'}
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
      「应用到草稿」改的是正文，随时可以再改回来；而人物、设定、伏笔状态的变更是
      Canon，必须单独走 Canon 确认，且冲突项默认不勾选。
      这条修订不涉及任何 Canon 变更。
    </p>
  </div>;
}
