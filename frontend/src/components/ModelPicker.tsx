/**
 * 可搜索的模型选择器。
 *
 * ## 为什么必须有这个组件
 *
 * 本轮故障的根因不是后端：用户在「模型名称」里手输了人类可读的显示名
 * 「Claude Opus 5」，中转站按字面值找不到渠道，返回 503。
 * 缺陷本质是 **UI 没有提供模型发现**——只给了一个自由文本框，
 * 就等于要求用户凭记忆写出上游 API 要求的精确 wire model ID。
 *
 * 所以这里的选项一律来自 `POST /api/providers/{id}/models/discover`
 * 拉回的真实 `wire_model_id`，用户从列表里挑，不再手打。
 *
 * ## 手动通道不能删
 *
 * 有些中转站不实现 `/v1/models`，拉取会失败。那种情况下必须仍能配置模型，
 * 否则「发现失败」就等于「这个 Provider 用不了」。
 * 失败时保留手输入口，同时把失败原因原样显示出来（规格 23.1）。
 */

import { useMemo, useState } from 'react';

import type { DiscoveredModel } from '@/types/models';

interface ModelPickerProps {
  /** 上游拉回来的模型列表。空数组表示还没拉过或拉回来是空的。 */
  models: DiscoveredModel[];
  /** 当前选中的 wire model ID。 */
  value: string;
  onChange: (wireModelId: string) => void;
  /** 正在拉取。 */
  loading: boolean;
  /** 拉取失败的中文原因。null 表示没失败过。 */
  error: string | null;
  /** 是否已经拉取过一次（用来区分「还没拉」和「拉了但是空的」）。 */
  fetched: boolean;
  onDiscover: () => void;
  /** 没选 Provider 时禁用整块。 */
  disabled: boolean;
}

export function ModelPicker({
  models, value, onChange, loading, error, fetched, onDiscover, disabled,
}: ModelPickerProps) {
  const [query, setQuery] = useState('');

  const filtered = useMemo(() => {
    const keyword = query.trim().toLowerCase();
    const sorted = [...models].sort((left, right) => left.raw_index - right.raw_index);
    if (!keyword) return sorted;
    return sorted.filter(model =>
      model.wire_model_id.toLowerCase().includes(keyword)
      || (model.owned_by ?? '').toLowerCase().includes(keyword));
  }, [models, query]);

  return <div className="model-picker">
    <div className="picker-input-row">
      <label>
        搜索模型 ID
        <input
          value={query}
          aria-label="搜索模型 ID"
          placeholder={models.length > 0 ? `在 ${models.length} 个可用模型里搜索` : '先获取模型列表'}
          disabled={disabled || models.length === 0}
          onChange={event => setQuery(event.target.value)}
        />
      </label>
      {/*
        `.btn primary` 而不是 `.btn-primary`：这两套是并存的按钮体系，
        前者 34px 高、后者走裸 `button` 的 26px。这个钮和「先验证这个模型」
        「添加模型配置」「管理 Provider」同处一段，用另一套就会矮一截。
      */}
      <button
        type="button"
        className="btn primary"
        style={{ alignSelf: 'end' }}
        disabled={disabled || loading}
        onClick={onDiscover}
      >
        {loading ? '正在获取…' : '获取模型列表'}
      </button>
    </div>

    {/* 失败原因必须可见并保留手动通道，而不是把整块变成不可用。 */}
    {error !== null && <p className="error-note" role="alert">
      获取模型列表失败：{error}　可改用下方手动填写 wire model ID。
    </p>}

    {loading && <p className="hint" role="status">正在向该 Provider 请求可用模型列表……</p>}

    {!loading && <PickerList
      filtered={filtered}
      total={models.length}
      fetched={fetched}
      hasError={error !== null}
      value={value}
      onChange={onChange}
      disabled={disabled}
    />}

    {/*
      选定结果单独成块，不再是一行 `.hint` 灰字。

      这一串是整段表单里唯一「填错了后面全白填」的字段——它原样进请求体的
      `model`，错一个字符上游就找不到渠道并返回 503（本项目最高频的故障）。
      而下面那些参数（显示名、上下文窗口）填错了随时能改。
      两者此前是同一个视觉层级，选中结果甚至比旁边的说明文字还轻。
    */}
    {/*
      `aria-label` 不只是为了测试能定位：这一页同时存在另一个 `role="status"`
      （「已取回 N 个模型」那条），两个 live region 不给名字的话，读屏在它们
      先后更新时报出的是两段没有出处的话。
    */}
    {value !== '' && <p
      className="picker-chosen"
      role="status"
      aria-label="已选 wire model ID"
    >
      <span className="picker-chosen-label">已选 wire model ID</span>
      <code className="picker-chosen-id">{value}</code>
      <span className="picker-chosen-note">原样进请求体的 model 字段</span>
    </p>}
  </div>;
}

function PickerList({
  filtered, total, fetched, hasError, value, onChange, disabled,
}: {
  filtered: DiscoveredModel[];
  total: number;
  fetched: boolean;
  hasError: boolean;
  value: string;
  onChange: (wireModelId: string) => void;
  disabled: boolean;
}) {
  // 四种空态各自说清是哪一种，不能都糊成「暂无数据」。
  if (disabled) {
    return <p className="picker-empty">请先在上一步选择一个 Provider。</p>;
  }
  if (total === 0) {
    if (hasError) {
      return <p className="picker-empty">这个 Provider 没能返回模型列表，请用下方手动通道填写。</p>;
    }
    if (fetched) {
      return <p className="picker-empty">
        该 Provider 返回了空列表：上游没有报错，但一个可用模型都没给。
        请确认 Key 是否有权限，或用下方手动通道填写。
      </p>;
    }
    return <p className="picker-empty">还没有获取过模型列表。点「获取模型列表」向该 Provider 请求一次。</p>;
  }
  if (filtered.length === 0) {
    return <p className="picker-empty">没有匹配的模型 ID，换个关键词试试。</p>;
  }

  return <ul className="picker-list" aria-label="可用模型列表">
    {filtered.map(model => {
      const selected = model.wire_model_id === value;
      return <li key={model.wire_model_id}>
        <button
          type="button"
          className={`picker-option ${selected ? 'is-selected' : ''}`}
          aria-pressed={selected}
          onClick={() => onChange(model.wire_model_id)}
        >
          <span className="picker-wire">{model.wire_model_id}</span>
          <span className="picker-meta">
            {model.owned_by ? `归属 ${model.owned_by}` : '上游未提供归属'}
            {model.already_configured ? ' · 已配置过' : ''}
          </span>
        </button>
      </li>;
    })}
  </ul>;
}
