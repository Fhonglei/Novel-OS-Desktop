/**
 * 引用会话里已确认的 Plan，把它的正文填进本章目标。
 *
 * ## 为什么需要这个东西
 *
 * 对话里「把这段存成 Plan」走完确认后，落成的是 `asset_type=outline`、
 * `status=plan` 的资产，正文在 `payload.content`。但向导第 1 步原先是个裸
 * textarea——讨论出来的东西进不了生产，用户只能翻回对话里把同一段话重打一遍。
 *
 * 这一步刻意**只填，不引用**：点一下把正文写进 textarea，之后用户可以随意改，
 * 提交时走的仍旧是 `instruction` 那条既有通路。不建立「本章目标 → 某个
 * asset_id」的引用关系，因为那会引出一串这一步答不了的问题——Plan 后来被改了
 * 算谁的、被删了本章目标算不算失效、两个 Plan 能不能同时引用。填充没有这些
 * 歧义：填进去那一刻起，本章目标就是用户自己的文本。
 *
 * ## 只列 plan 层
 *
 * 不列 candidate。规格最高原则 17 说对话产出不能自动污染小说记忆，candidate
 * 正是「还没被承认」的那一层；把它摆在生成入口上等于邀请用户绕过确认。
 * canon 层也不列——那些已经进上下文了（`for_generation` 会带上），
 * 再手填一遍等于让同一段设定在提示词里出现两次。
 */

import { useEffect, useState } from 'react';

import { fetchAssets } from '@/services/inspectorClient';
import type { AssetView } from '@/types/inspector';

/** 从 outline 资产里取出可填进目标框的正文。 */
function planText(asset: AssetView): string {
  const content = asset.payload?.content;
  if (typeof content === 'string' && content.trim() !== '') return content;
  // 老资产可能只有 summary（`_execute_create_plan_proposal` 截 200 字存的那份）。
  // 宁可填一段短的，也比让按钮点下去毫无反应好。
  return asset.summary ?? '';
}

export function PlanPicker({ projectId, onPick }: {
  projectId: string;
  /** 把选中 Plan 的正文交给调用方。调用方决定是覆盖还是追加。 */
  onPick: (text: string, name: string) => void;
}) {
  const [plans, setPlans] = useState<AssetView[]>([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open || !projectId) return;
    let active = true;
    setLoading(true);
    setError('');
    void fetchAssets(projectId, 'outline', { status: 'plan' })
      .then(items => { if (active) setPlans(items); })
      .catch(caught => {
        if (active) setError(caught instanceof Error ? caught.message : '读取 Plan 失败。');
      })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [open, projectId]);

  if (!open) {
    return <div className="actions">
      <button type="button" className="btn" onClick={() => setOpen(true)}>
        引用已有 Plan
      </button>
    </div>;
  }

  return <div className="plan-picker">
    <div className="plan-picker-head">
      <span>会话里已确认的 Plan</span>
      <button type="button" className="btn small" onClick={() => setOpen(false)}>收起</button>
    </div>
    {loading && <p className="hint">正在读取…</p>}
    {error !== '' && <p className="error-note" role="alert">{error}</p>}
    {!loading && error === '' && plans.length === 0 && <p className="empty">
      还没有 plan 层的大纲资产。在对话里讨论出计划后选「存为 Plan」，确认过就会出现在这里。
    </p>}
    {plans.map(plan => {
      const text = planText(plan);
      return <div className="plan-row" key={plan.asset_id}>
        <div className="plan-row-main">
          <b>{plan.name}</b>
          <span className="plan-row-summary">{plan.summary ?? '（无摘要）'}</span>
        </div>
        <button
          type="button"
          className="btn small"
          disabled={text.trim() === ''}
          title={text.trim() === '' ? '这条 Plan 没有可填充的正文' : undefined}
          onClick={() => { onPick(text, plan.name); setOpen(false); }}
        >填入目标</button>
      </div>;
    })}
  </div>;
}
