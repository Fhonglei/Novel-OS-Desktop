/**
 * 批量导入的计划与进度。
 *
 * ## 为什么要逐块列出来，而不只给一个进度条
 *
 * 进度条只回答「跑到哪了」。用户真正要判断的是「切得对不对、抽得对不对」，
 * 那需要看到每一块的标题面包屑和产出条数。切错了他应该马上停下调整，
 * 而不是等 35 块全跑完再发现每块都抽歪了。
 *
 * ## 四种块状态各有各的下一步动作
 *
 * `done` 抽出了东西；`skipped` 那一块确实没有设定（索引表、写作说明），
 * 不用管；`failed` 该重跑；`pending` 还没跑。所以四种用四种视觉标记，
 * 不合并——把 skipped 显示成失败，用户会去反复重跑那些永远抽不出东西的块。
 *
 * ## 硬切块要标出来
 *
 * 某一节太长又没有更深的标题时，切块器只能按段落硬切。那种块的抽取结果
 * 更可能残缺（一条设定被切成两半），所以标一下，让用户优先复核它们。
 */

import { useState } from 'react';

import { fetchSettingImportChunkSource } from '@/services/settingImportClient';
import type {
  SettingImportChunkStatus,
  SettingImportChunkView,
  SettingImportSession,
} from '@/types/settingImport';

interface Props {
  session: SettingImportSession;
  /** 此刻正在等哪一块的模型响应。null = 没在跑。 */
  runningSeq: number | null;
  failure: string | null;
  onStart: () => void;
  onStop: () => void;
  onRetryFailed: () => void;
  /** 回到选文件那一步。 */
  onBack: () => void;
  onClose: () => void;
  onOpenProposals?: (() => void) | undefined;
  busy: boolean;
}

/** 状态 → 中文标记。文案要能独立看懂，不靠颜色（颜色不是唯一信息通道）。 */
const STATUS_LABEL: Record<SettingImportChunkStatus, string> = {
  pending: '未跑',
  done: '已抽出',
  skipped: '无设定',
  failed: '失败',
};

const STATUS_CLASS: Record<SettingImportChunkStatus, string> = {
  pending: '',
  done: 'asset-status-canon',
  skipped: '',
  failed: 'asset-status-candidate',
};

export function SettingImportProgress({
  session, runningSeq, failure, onStart, onStop, onRetryFailed, onBack, onClose, busy, onOpenProposals,
}: Props) {
  const total = session.chunks.length;
  const finished = total - session.pending_count;
  const forced = session.chunks.filter(chunk => chunk.was_force_split).length;

  return <div style={{ marginTop: 14 }}>
    <div className="sec-h">{session.title}</div>

    <p
      className={session.failed_count > 0 ? 'warning' : 'notice'}
      aria-live="polite"
    >
      {session.message}
    </p>

    {forced > 0 && <p className="hint">
      有 {forced} 块是因为那一节太长、又没有更深的标题而按段落硬切的
      （下面标了「硬切」）。硬切块可能把一条设定切成两半，抽出来的结果
      建议优先复核。
    </p>}

    {failure !== null && <p className="error-note" role="alert">{failure}</p>}

    <div className="acts" style={{ marginTop: 12 }}>
      {session.pending_count > 0 && !busy && <button
        type="button"
        className="btn primary small"
        onClick={onStart}
      >
        {finished === 0
          ? `开始导入（约 ${total} 次模型调用）`
          : `继续（还剩 ${session.pending_count} 块）`}
      </button>}

      {busy && <button type="button" className="btn small" onClick={onStop}>
        停止
      </button>}

      {session.failed_count > 0 && !busy && <button
        type="button"
        className="btn small"
        onClick={onRetryFailed}
      >
        重跑失败的 {session.failed_count} 块
      </button>}

      {!busy && <button type="button" className="btn small" onClick={onBack}>
        换一份文档
      </button>}

      {!busy && <button type="button" className="btn small" onClick={onClose}>
        {session.pending_count === 0 ? '完成' : '先放着'}
      </button>}
    </div>

    {session.pending_count > 0 && !busy && finished === 0 && <p className="hint" style={{ marginTop: 8 }}>
      一块一次模型调用。开始之后可以随时停，已经抽出来的提案会留在设定库的
      待确认列表里。
    </p>}

    {session.created_total > 0 && <div className="setting-import-review">
      <p className="success-note">本批累计抽出 {session.created_total} 条提案。尚未确认的提案不参与生成。</p>
      {onOpenProposals !== undefined && <button type="button" className="btn primary small"
        disabled={busy} onClick={onOpenProposals}>查看本批候选并确认</button>}
    </div>}
    {session.pending_count > 0 && !busy && <p className="hint">可先离开，之后从「导入历史」恢复这个计划与进度。</p>}

    <div className="sec-h" style={{ marginTop: 14 }}>
      切块明细（{finished} / {total}）
    </div>

    <ul className="asset-items">
      {session.chunks.map(chunk => <ChunkRow
        key={chunk.chunk_id}
        sessionId={session.session_id}
        chunk={chunk}
        active={chunk.seq === runningSeq}
      />)}
    </ul>
  </div>;
}

/** 一块一行。点标题展开这一块的原文。 */
function ChunkRow({
  sessionId, chunk, active,
}: {
  sessionId: string;
  chunk: SettingImportChunkView;
  active: boolean;
}) {
  const [source, setSource] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const where = chunk.heading_path.length > 0
    ? chunk.heading_path.join(' › ')
    : '（文档开头，标题之前）';

  async function toggle() {
    if (source !== null) { setSource(null); return; }
    setLoading(true);
    setError(null);
    try {
      const loaded = await fetchSettingImportChunkSource(sessionId, chunk.chunk_id);
      setSource(loaded.source_text);
    } catch (caught: unknown) {
      setError(caught instanceof Error ? caught.message : '读不到这一块的原文。');
    } finally {
      setLoading(false);
    }
  }

  return <li>
    <div className="asset-item">
      <button
        type="button"
        className="asset-name"
        style={{
          background: 'none', border: 'none', padding: 0,
          textAlign: 'left', cursor: 'pointer', color: 'inherit', font: 'inherit',
        }}
        onClick={() => void toggle()}
        aria-expanded={source !== null}
        title="点开看这一块的原文"
      >
        {chunk.seq + 1}. {where}
      </button>
      {active && <span className="asset-status">正在抽取……</span>}
      {!active && <span className={`asset-status ${STATUS_CLASS[chunk.status]}`}>
        {STATUS_LABEL[chunk.status]}
      </span>}
    </div>

    <p className="hint">
      {chunk.char_count.toLocaleString()} 字符
      {chunk.was_force_split && ' · 硬切'}
      {chunk.created_count > 0 && ` · 抽出 ${chunk.created_count} 条`}
      {chunk.skipped_count > 0 && ` · ${chunk.skipped_count} 条没存下`}
    </p>

    {/*
      skipped 要说清「不算失败」。不说的话用户看到「无设定」还是会去重跑，
      而那一块重跑一百次也还是这个结果。
    */}
    {chunk.status === 'skipped' && <p className="hint">
      这一块里没有可结构化的设定，大概是索引、目录或写作说明。不算失败，不用重跑。
    </p>}

    {chunk.error !== null && chunk.error !== '' && <p className="error-note">
      {chunk.error}
    </p>}

    {chunk.open_questions.length > 0 && <>
      {/* 疑问要摆出来问，不替用户填默认值（规格 4.5）。 */}
      <p className="hint">这一块里没说清的地方：</p>
      <ul className="asset-items">
        {chunk.open_questions.map(question => <li key={question}>
          <p className="hint">{question}</p>
        </li>)}
      </ul>
    </>}

    {loading && <p className="hint">正在读原文……</p>}
    {error !== null && <p className="error-note">{error}</p>}
    {source !== null && <pre
      className="hint"
      style={{ whiteSpace: 'pre-wrap', maxHeight: 240, overflow: 'auto', marginTop: 6 }}
    >{source}</pre>}
  </li>;
}
