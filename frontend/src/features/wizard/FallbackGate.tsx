/**
 * 备用模型确认闸门（运行时）。
 *
 * ## 这是「问一句」，不是「自动兜住」
 *
 * 主模型调用失败时出现在这里。它给出候选，**换不换、换哪个由用户决定**。
 * 自动降级会让不同章节被不同模型写而用户不知情，几十章后表现为文风漂移
 * 且极难追查（`models/resolver.py` 那条「没有任何 fallback」的注释就是为此）。
 *
 * ## 必须给出上游错误原文
 *
 * 「配置错了」（wire ID 写成了显示名）与「上游临时故障」在界面上表现相同，
 * 但前者该改配置、后者该重试。只说「调用失败，是否换备用模型」会把一个
 * 配置错误引向无穷重试——本轮那次 503 故障就是这么被拖长的。
 * 所以错误原文与失败时用的模型都摊开显示。
 *
 * ## 不可重试时说清为什么
 *
 * 四种情形各说各的话：没有失败记录、失败不是调不通、没登记候选、任务已终态。
 * 后端已经区分好了，这里直接显示那句话，并且**不渲染任何按钮**——
 * 给一个点了没用的按钮比不给更糟。
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import { fetchFallbackOffer, retryWithFallback } from '@/services/fallbackClient';
import type { FallbackOffer } from '@/types/fallback';

interface Props {
  jobId: string;
  failureDetail?: string | null;
  /** 重试提交成功后通知外层刷新任务状态。 */
  onRetried?: (message: string) => void;
}

export function FallbackGate(props: Props) {
  return <FallbackForJob key={props.jobId} {...props} />;
}

function FallbackForJob({ jobId, failureDetail, onRetried }: Props) {
  const [offer, setOffer] = useState<FallbackOffer | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [picked, setPicked] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const active = useRef(true);
  const request = useRef(0);
  const posting = useRef(false);
  useEffect(() => { active.current = true; return () => { active.current = false; request.current += 1; }; }, []);

  const load = useCallback(async () => {
    if (jobId === '') { setOffer(null); return; }
    const ticket = ++request.current;
    setLoading(true);
    try {
      const response = await fetchFallbackOffer(jobId);
      if (!active.current || ticket !== request.current) return;
      if (response.job_id !== jobId) throw new Error('备用方案不属于当前任务，请重新读取。');
      setOffer(response);
      setPicked(current => response.candidates.some(item => item.fallback_id === current) ? current : null);
      setLoadFailed(false);
      setError(null);
    } catch (caught) {
      if (active.current && ticket === request.current) { setLoadFailed(true); setError(caught instanceof Error ? caught.message : '读取备用候选失败。'); }
    } finally {
      if (active.current && ticket === request.current) setLoading(false);
    }
  }, [jobId]);

  useEffect(() => { void load(); }, [load]);

  async function retry(fallbackId: string) {
    if (posting.current || loading || loadFailed || !offer?.can_retry || offer.job_id !== jobId
      || !offer.candidates.some(item => item.fallback_id === fallbackId)) return;
    posting.current = true;
    setBusy(true);
    setError(null);
    try {
      const result = await retryWithFallback(jobId, fallbackId);
      if (!active.current) return;
      if (result.job.job_id !== jobId) throw new Error('重试结果不属于当前任务，请重新读取状态。');
      setDone(result.message);
      onRetried?.(result.message);
    } catch (caught) {
      if (active.current) setError(caught instanceof Error ? caught.message : '重试失败。');
    } finally {
      posting.current = false;
      if (active.current) setBusy(false);
    }
  }

  if (jobId === '') return null;

  const failure = offer?.failure ?? null;

  return <section className="gate-card" aria-labelledby="gate-heading">
    <div className="gate-head">
      <h4 id="gate-heading">模型调用失败</h4>
    </div>

    {error !== null && <p className="op-error" role="alert">{error}</p>}
    {offer !== null && loadFailed && <button type="button" className="btn" disabled={loading} onClick={() => void load()}>重新读取备用方案</button>}
    {offer === null && <>
      {failureDetail && <p className="gate-error">{failureDetail}</p>}
      <p role="status">{loading ? '正在读取可恢复方案…' : '任务已保留，可以重试读取备用方案。'}</p>
      <button type="button" className="btn" disabled={loading} onClick={() => void load()}>重新读取备用方案</button>
    </>}

    {failure !== null && <dl className="gate-facts">
      <div>
        <dt>失败的环节</dt>
        <dd>
          {failure.agent_name ?? failure.agent_id}
          {failure.node_name !== null && <span className="gate-node">{failure.node_name}</span>}
        </dd>
      </div>
      <div>
        <dt>用的模型</dt>
        {/* 「换之前是哪个」用户要能看出来。 */}
        <dd className="model-wire">{failure.model_name}</dd>
      </div>
      {failure.retry_count > 0 && <div>
        <dt>已重试</dt>
        <dd>{failure.retry_count} 次</dd>
      </div>}
    </dl>}

    {/*
      上游错误原文。不折叠——「配置错了」与「上游临时故障」表现相同，
      而这段文字往往是唯一能区分两者的线索。
    */}
    {failure?.error_detail != null && failure.error_detail !== '' && <p className="gate-error">
      {failure.error_type !== null && <span className="gate-error-type">{failure.error_type}</span>}
      {failure.error_detail}
    </p>}

    {offer !== null && <p className="gate-message" role="status">{offer.message}</p>}

    {done !== null && <p className="notice" role="status">{done}</p>}

    {/*
      不可重试时一个按钮都不给。上面那句 message 已经说清为什么，
      再给个点了没用的按钮会让用户以为是自己操作不对。
    */}
    {offer?.can_retry && done === null && <div className="gate-options">
      {offer.candidates.map(item => <label
        key={item.fallback_id}
        className={`gate-option ${picked === item.fallback_id ? 'is-picked' : ''}`}
      >
        <input
          type="radio"
          name="fallback-choice"
          value={item.fallback_id}
          checked={picked === item.fallback_id}
          disabled={busy}
          onChange={() => setPicked(item.fallback_id)}
        />
        <span className="gate-option-main">
          <span className="model-wire">{item.wire_model_id}</span>
          <span className="gate-option-meta">
            {item.provider_display_name}
            {item.display_name !== null && ` · ${item.display_name}`}
          </span>
          {item.note !== null && <span className="gate-option-note">{item.note}</span>}
        </span>
      </label>)}

      <div className="actions">
        <button
          type="button"
          className="btn primary"
          disabled={busy || loading || loadFailed || picked === null}
          onClick={() => { if (picked !== null) void retry(picked); }}
        >{busy ? '正在重试…' : '用选中的模型重试本节点'}</button>
        {/*
          「先不换」不是取消按钮：任务已经停在失败状态，不点这里它也不会动。
          它的作用是让用户明确地离开这个决定，而不是把闸门一直挂在屏幕上。
        */}
        <button type="button" className="btn" disabled={busy} onClick={() => setPicked(null)}>
          先不换
        </button>
      </div>

      <p className="helper">
        只改这一次任务用的模型，不改全局绑定。重跑只跑失败的这个节点，
        已完成的节点不会重跑。实际用了哪个模型会记进创作日志。
      </p>
    </div>}
  </section>;
}
