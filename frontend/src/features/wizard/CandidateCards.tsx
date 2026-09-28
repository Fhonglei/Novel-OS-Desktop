/**
 * 草稿候选三卡并排（规格 18.1「候选切换（抽卡）」）。
 *
 * ## 为什么不能是一串 radio
 *
 * 改版前这里是 `候选 1 · write_prose · 未选中` 三行单选框——用户要选一稿，
 * 而屏幕上没有任何一个字来自那些稿子。他只能靠序号盲选，或者选一个、
 * 回编辑器看、不满意再回来换一个。而「选一个」这个动作会丢掉审校结论
 * （见下），所以来回试的代价并不低。
 *
 * 现在每张卡把正文摊开，三稿并排读。这是「抽卡」这个功能存在的全部意义：
 * 比较。
 *
 * ## 选用候选会让旧稿意见失效，必须先说
 *
 * 后端 `select_candidate` 会把 findings 置换、`revision_patch` 清空、
 * 审校节点从 completed_nodes 摘掉（`services/jobs_service.py`）。这是对的——
 * 审校结论绑定在某一稿的内容哈希上，换了稿还留着旧结论就是错的。
 * 但用户必须在点之前知道这件事，否则他会以为「换一稿看看」是无代价的，
 * 结果把刚跑完的一轮审校白扔掉。
 *
 * ## 正文在卡里滚，不做「展开全文」
 *
 * 三稿各几千字，靠折叠按钮逐个展开就没法并排比。所以每张卡给固定高度的
 * 滚动区，三张卡各自滚——这样任何时刻三稿都在视野里。
 */

import { useState } from 'react';

import { countWords } from '@/features/manuscript/wordCount';
import type { Candidate } from '@/types/candidate';

interface Props {
  candidates: Candidate[];
  /** 当前已有的审校问题条数。换稿后旧意见仅保留为历史，需先说明。 */
  findingCount: number;
  /** 切换进行中，拦住重复点击。 */
  selecting: boolean;
  canSelect?: boolean;
  disabledReason?: string;
  onSelect: (candidateId: string) => void;
}

export function CandidateCards({ candidates, findingCount, selecting, canSelect = true, disabledReason, onSelect }: Props) {
  /** 正在等确认的候选 id。 */
  const [pending, setPending] = useState<string | null>(null);

  if (candidates.length === 0) return null;

  return <div className="candidate-deck" role="group" aria-label="草稿候选">
    {candidates.map(candidate => {
      const stale = candidate.status === 'stale';
      const words = countWords(candidate.content);
      return <article
        key={candidate.candidate_id}
        className={`candidate-card ${candidate.selected ? 'is-selected' : ''} ${stale ? 'is-stale' : ''}`}
        aria-label={`候选 ${candidate.ordinal}`}
      >
        <header className="candidate-head">
          <span className="candidate-ordinal">候选 {candidate.ordinal}</span>
          {candidate.selected && <span className="candidate-badge is-selected">已选用</span>}
          {/*
            失效要显示出来并说清后果。后端对 stale 候选直接返回 409，
            让用户点了才被拒绝是最差的做法。
          */}
          {stale && <span className="candidate-badge is-stale" title="正文已变化，这一稿不能再选用">
            已失效
          </span>}
          <span className="candidate-words">{words.toLocaleString('zh-CN')} 字</span>
        </header>

        {/*
          正文用纸面字体，与编辑器一致——用户是在挑「哪一稿读起来更好」，
          换一套字体会改变这个判断。
        */}
        <div className="candidate-body" tabIndex={0} aria-label={`候选 ${candidate.ordinal} 正文`}>
          {candidate.content === ''
            ? <p className="candidate-empty">这一稿是空的。</p>
            : candidate.content.split('\n').map((line, index) => (
                <p key={index}>{line === '' ? ' ' : line}</p>
              ))}
        </div>

        <footer className="candidate-foot">
          <span className="candidate-meta">
            候选初稿
            {candidate.revision_round > 0 && ` · 第 ${candidate.revision_round} 轮修订`}
          </span>

          {candidate.selected
            ? <span className="candidate-meta">当前审阅稿基于此候选，修订后的正文见上方</span>
            : <button
                type="button"
                className="btn primary small"
                disabled={stale || selecting || !canSelect}
                title={stale ? '这一稿已失效，不能选用' : !canSelect ? disabledReason : undefined}
                onClick={() => {
                  // 没有审校结论可丢时不必多问一步。
                  if (findingCount === 0) { onSelect(candidate.candidate_id); return; }
                  setPending(candidate.candidate_id);
                }}
              >{selecting ? '切换中……' : '选用这一稿'}</button>}
        </footer>

        {pending === candidate.candidate_id && <div
          className="candidate-confirm"
          role="group"
          aria-label={`确认选用候选 ${candidate.ordinal}`}
        >
          <p>
            当前这 {findingCount} 条审校问题与修订补丁不再适用于新稿，历史记录仍会保留。
            换稿后将重新审校，再由你决定是否接受。
          </p>
          <div className="candidate-confirm-actions">
            <button
              type="button"
              className="btn primary small"
              disabled={selecting}
              onClick={() => { setPending(null); onSelect(candidate.candidate_id); }}
            >确认换稿</button>
            <button type="button" className="btn small" disabled={selecting} onClick={() => setPending(null)}>
              取消
            </button>
          </div>
        </div>}
      </article>;
    })}
  </div>;
}
