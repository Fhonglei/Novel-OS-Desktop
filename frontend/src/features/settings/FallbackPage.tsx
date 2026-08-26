/**
 * 备用策略页（图 2 左栏第五项）。
 *
 * ## 这一页不产生自动切换
 *
 * 设计稿的任务分配表上写着「Sonnet 4→DeepSeek V4 Pro」，读起来像失败即自动
 * 换下一个。**不这么做。** 这一页只登记候选与优先级；主模型调用失败时，
 * 界面弹一次确认「主模型失败，是否改用某个候选重试本节点」，用户点了才换，
 * 并在运行记录里记下实际用的模型。
 *
 * 理由：静默换模型会让不同章节被不同模型写而用户不知情。几十章之后表现为
 * 「文风忽然变了」，届时要从头比对每一章才可能定位到某次静默降级。
 * `models/resolver.py` 一行不改，它那条「解析失败时不返回任何值」的断言仍在。
 *
 * 这句话必须常驻在页面上，不能只写在文档里——用户看到「备用策略」这个词，
 * 默认理解就是自动的。
 */

import { useCallback, useEffect, useState } from 'react';

import { SLOT_LABELS, SLOT_ORDER, isOptionalSlot } from '@/features/settings/slots';
import {
  addFallback, fetchSlotFallbacks, moveFallback, removeFallback,
} from '@/services/fallbackClient';
import type { SlotFallbacks } from '@/types/fallback';
import type { CapabilitySlot, ModelConfig } from '@/types/models';

interface Props {
  /** 全部模型配置，用来给「添加候选」的下拉列出可选项。 */
  models: ModelConfig[];
  disabled?: boolean;
}

export function FallbackPage({ models, disabled = false }: Props) {
  const [slot, setSlot] = useState<CapabilitySlot>('creative_longform');
  const [data, setData] = useState<SlotFallbacks | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [picked, setPicked] = useState('');

  const load = useCallback(async (target: CapabilitySlot) => {
    try {
      setData(await fetchSlotFallbacks(target));
      setError(null);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '读取备用候选失败。');
    }
  }, []);

  useEffect(() => { void load(slot); }, [load, slot]);

  async function mutate(action: () => Promise<SlotFallbacks>) {
    if (busy || disabled) return;
    setBusy(true);
    setError(null);
    try {
      setData(await action());
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '操作失败。');
    } finally {
      setBusy(false);
    }
  }

  /*
   * 已经是主模型或已登记的，不出现在下拉里。
   * 出现了也只会被后端拒绝，而让用户点了才被拒绝是最差的顺序。
   */
  const taken = new Set<string>(
    (data?.candidates ?? []).map(item => item.model_config_id),
  );
  if (data?.primary_model_config_id) taken.add(data.primary_model_config_id);
  const selectable = models.filter(
    model => model.enabled && !taken.has(model.model_config_id),
  );

  return <section className="section-card" aria-labelledby="fallback-heading">
    <div className="section-head">
      <h3 id="fallback-heading">备用策略</h3>
      <p className="section-desc">
        主模型调用失败时可以换哪些模型重试。
      </p>
    </div>

    <div className="section-body">
      {/*
        这条说明常驻，不折叠。用户看到「备用策略」这个词，默认理解就是自动的；
        不说清楚，他会以为配好之后失败会自己兜住。
      */}
      <p className="warning fb-notice">
        这里只登记候选，不会自动切换。主模型失败时会先问你要不要改用某个候选
        重试本节点，你点了才换，并在创作日志里记下实际用的模型。
        自动降级会让不同章节被不同模型写而你不知情，几十章后表现为文风漂移，
        且极难追查。
      </p>

      <label className="fb-slot-picker">
        <span>能力槽位</span>
        <select
          aria-label="选择能力槽位"
          value={slot}
          disabled={busy}
          onChange={event => { setPicked(''); setSlot(event.target.value as CapabilitySlot); }}
        >
          {SLOT_ORDER.map(item => <option key={item} value={item}>
            {SLOT_LABELS[item]}（{item}）{isOptionalSlot(item) ? ' · 可留空' : ''}
          </option>)}
        </select>
      </label>

      {error !== null && <p className="op-error" role="alert">{error}</p>}

      {data !== null && <>
        <p className="fb-primary">
          主模型：
          {data.primary_wire_model_id !== null
            ? <span className="model-wire">{data.primary_wire_model_id}</span>
            : <span className="fb-unbound">未绑定</span>}
        </p>

        <p className="hint" role="status">{data.message}</p>

        {data.candidates.length > 0 && <ol className="fb-list">
          {data.candidates.map((item, index) => <li
            key={item.fallback_id}
            className={`fb-item ${item.enabled ? '' : 'is-disabled-model'}`}
          >
            <span className="fb-rank">{index + 1}</span>
            <span className="fb-main">
              <span className="model-wire">{item.wire_model_id}</span>
              <span className="fb-meta">
                {item.provider_display_name}
                {item.display_name !== null && ` · ${item.display_name}`}
                {/*
                  停用的候选仍然列出来但标明：悄悄少一个选项，
                  用户会以为自己没登记过。
                */}
                {!item.enabled && <span className="fb-off-tag">模型已停用，闸门上不可选</span>}
              </span>
              {item.note !== null && <span className="fb-note">{item.note}</span>}
            </span>
            <span className="fb-actions">
              <button
                type="button"
                className="btn-icon"
                aria-label={`上移：${item.wire_model_id}`}
                disabled={busy || index === 0}
                onClick={() => void mutate(() => moveFallback(item.fallback_id, item.priority - 1))}
              >↑</button>
              <button
                type="button"
                className="btn-icon"
                aria-label={`下移：${item.wire_model_id}`}
                disabled={busy || index === data.candidates.length - 1}
                onClick={() => void mutate(() => moveFallback(item.fallback_id, item.priority + 1))}
              >↓</button>
              <button
                type="button"
                className="btn-icon"
                aria-label={`移除：${item.wire_model_id}`}
                disabled={busy}
                onClick={() => void mutate(() => removeFallback(item.fallback_id))}
              >×</button>
            </span>
          </li>)}
        </ol>}

        {selectable.length > 0
          ? <div className="fb-add">
              <label>
                <span>添加候选</span>
                <select
                  aria-label="选择要登记为备用的模型"
                  value={picked}
                  disabled={busy}
                  onChange={event => setPicked(event.target.value)}
                >
                  <option value="">选择一个模型…</option>
                  {selectable.map(model => <option
                    key={model.model_config_id}
                    value={model.model_config_id}
                  >{model.wire_model_id}</option>)}
                </select>
              </label>
              <button
                type="button"
                disabled={busy || picked === ''}
                onClick={() => {
                  const target = picked;
                  setPicked('');
                  void mutate(() => addFallback(slot, target));
                }}
              >登记为备用</button>
            </div>
          : <p className="hint">
              {/*
                没有可选项分两种：一个模型都没配，与全都已经登记过。
                两者的下一步不同。
              */}
              {models.filter(model => model.enabled).length === 0
                ? '还没有启用的模型配置。先到「模型管理」添加一个。'
                : '已启用的模型都登记过了，或正是这个槽位的主模型。'}
            </p>}
      </>}
    </div>
  </section>;
}
