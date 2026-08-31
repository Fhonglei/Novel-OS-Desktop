/**
 * 章节版本下拉（图 1 工具栏的「章节版本：v3 ▾」）。
 *
 * ## 点一个版本等于「拿它和现在比」
 *
 * 不做「先选左侧再选右侧」的双选矩阵：用户打开这个下拉的真实意图几乎总是
 * 「这一版和我现在这份差在哪」。左侧固定为被点的历史版本，右侧默认草稿，
 * 右侧可在对比视图里换成正式正文——把选择推迟到已经看见内容之后。
 *
 * ## 回滚必须先确认，且要说清代价
 *
 * 回滚会覆盖编辑器里的内容，属规格 30.5 要求先确认的一类。确认框不能只问
 * 「确定吗」——要说出**回滚前的内容会被留成一条版本**，否则用户以为自己刚写的
 * 几千字要没了，会不敢点。后端保证不动正式正文（已提交章节的正文是 Canon，
 * 最高原则 11、12）。
 */

import { useEffect, useRef, useState } from 'react';

import { VERSION_SOURCE_LABELS } from '@/services/chapterVersionClient';
import type { ChapterVersion } from '@/types/chapterVersion';

interface Props {
  versions: ChapterVersion[];
  loading: boolean;
  error: string | null;
  onCompare: (versionId: string) => void;
  onRestore: (versionId: string) => void;
  /** 回滚进行中，按钮要拦住重复点击。 */
  restoring: boolean;
  onClose: () => void;
  onRetry: () => void;
}

/** 把 ISO 时间显示成「08-21 13:45」。年份省掉：同一章的版本基本同期产生。 */
function shortTime(iso: string): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return '时间未知';
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${pad(at.getMonth() + 1)}-${pad(at.getDate())} ${pad(at.getHours())}:${pad(at.getMinutes())}`;
}

export function VersionMenu({
  versions, loading, error, onCompare, onRestore, restoring, onClose, onRetry,
}: Props) {
  const ref = useRef<HTMLDivElement | null>(null);
  /** 正在等确认的那一版。用内联确认而不是 window.confirm，见下面渲染处。 */
  const [pendingRestore, setPendingRestore] = useState<ChapterVersion | null>(null);

  useEffect(() => {
    function handlePointerDown(event: PointerEvent) {
      if (!ref.current?.contains(event.target as Node)) onClose();
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') onClose();
    }
    window.addEventListener('pointerdown', handlePointerDown);
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('pointerdown', handlePointerDown);
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [onClose]);

  return <div className="version-menu" ref={ref} role="group" aria-label="章节版本">
    {loading && <p className="helper">正在读取版本……</p>}

    {error !== null && <div className="version-menu-error">
      <p className="op-error" role="alert">{error}</p>
      <button type="button" onClick={onRetry}>重试</button>
    </div>}

    {!loading && error === null && versions.length === 0 && <p className="helper">
      {/*
        空态说清「为什么没有」而不是只说「没有」：版本只在正文写入时产生，
        草稿保存不产生（原则 13）。不说明的话，用户会以为自己一直在存的
        草稿本该出现在这里。
      */}
      这一章还没有历史版本。版本在正文写入时产生，保存草稿不产生版本。
    </p>}

    {versions.length > 0 && <ul className="version-list">
      {versions.map(version => (
        <li key={version.version_id}>
          <div className="version-row">
            <button
              type="button"
              /*
                三个 span 拼出来的可访问名是「v3 AI 生成 2,842 字 · 08-21 13:45」
                —— 读屏软件念完，用户仍不知道点它会发生什么。所以显式给动作名。
              */
              aria-label={`比对 v${version.version_number} 与当前内容`}
              onClick={() => onCompare(version.version_id)}
            >
              <span className="version-tag">v{version.version_number}</span>
              <span className="version-source">{VERSION_SOURCE_LABELS[version.source]}</span>
              <span className="version-meta">
                {version.word_count.toLocaleString('zh-CN')} 字 · {shortTime(version.created_at)}
              </span>
            </button>
            <button
              type="button"
              className="version-restore"
              aria-label={`回滚到 v${version.version_number}`}
              disabled={restoring}
              onClick={() => setPendingRestore(version)}
            >回滚</button>
          </div>

          {/*
            source_detail 是「谁写的、经哪条路径」，例如「用户在编辑器中手动
            保存」。有就显示：同一天里几条 v 号相邻的版本，靠它才分得清。
          */}
          {version.source_detail !== null && version.source_detail !== ''
            && <p className="version-detail">{version.source_detail}</p>}

          {/*
            内联确认，不用 window.confirm。
            原生对话框在 Tauri 里会阻塞整个 webview，而且没法把「回滚前的内容
            会被留成一条版本」这句话排版清楚——而正是这句话决定用户敢不敢点。
          */}
          {pendingRestore?.version_id === version.version_id && <div
            className="version-confirm"
            role="group"
            aria-label={`确认回滚到 v${version.version_number}`}
          >
            <p>
              编辑器里的内容会被 v{version.version_number} 覆盖。
              回滚前的内容会先存成一条新版本，随时能再回滚回去；
              正式正文不会被改动。
            </p>
            <div className="version-confirm-actions">
              <button
                type="button"
                className="btn primary small"
                disabled={restoring}
                onClick={() => {
                  setPendingRestore(null);
                  onRestore(version.version_id);
                }}
              >{restoring ? '回滚中……' : '确认回滚'}</button>
              <button
                type="button"
                className="btn small"
                disabled={restoring}
                onClick={() => setPendingRestore(null)}
              >取消</button>
            </div>
          </div>}
        </li>
      ))}
    </ul>}
  </div>;
}
