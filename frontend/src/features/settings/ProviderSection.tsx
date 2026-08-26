/**
 * Provider 管理：一个 Provider 一份凭据（Base URL + Key）。
 *
 * ## Base URL 只填到协议加主机
 *
 * 规格 25.1.1：存库前由后端 `normalize_base_url()` 剥掉尾斜杠、`/v1`、
 * `/chat/completions`、`/messages`，请求时由适配器补全路径。
 * 用户如果把完整路径填进来，两边都带 `/v1` 会拼出 `/v1/v1/messages`，
 * 上游返回 404，然后被误诊成「模型不存在」。这是高频误诊来源，
 * 所以输入框旁边必须写清楚只填到哪里。
 *
 * ## Key 永久掩码
 *
 * 规格 19.1：明文 Key 只作为一次性提交值发给本机 sidecar，
 * 之后一律用 api_key_ref 引用。UI 只能看到 has_api_key 与 api_key_last4。
 * 提交后立刻清空输入框，不回显、不写 localStorage、不进日志。
 */

import type { ProviderType, ProviderView } from '@/types/models';

/** 已实现适配器的类型。其余类型不能保存，也不能静默失败。 */
export const IMPLEMENTED_PROVIDER_TYPES: ProviderType[] = [
  'anthropic', 'deepseek', 'openai', 'openai_compatible',
];

const ALL_PROVIDER_TYPES: ProviderType[] = [
  'anthropic', 'deepseek', 'openai', 'openai_compatible', 'local', 'custom',
];

export interface ProviderFormState {
  displayName: string;
  providerType: ProviderType;
  baseUrl: string;
  apiKey: string;
  enabled: boolean;
}

export const EMPTY_PROVIDER_FORM: ProviderFormState = {
  displayName: '', providerType: 'openai_compatible', baseUrl: '', apiKey: '', enabled: true,
};

/**
 * 预测这串 Base URL 最终会请求哪个地址。
 *
 * 与后端 `providers/base.py` 的 `base_url_mode()` 保持同一套规则：
 * 末尾 `#` 表示原样使用，末尾 `/`（且不是标准布局）表示不插版本号，
 * 其余走默认模式剥掉 `/v1` 再由适配器补回。
 *
 * 前端复算一遍是为了在**保存前**就让用户看到结果。等保存后再从回显里
 * 反推，用户已经不知道自己填的哪一部分被改掉了。
 */
export function describeBaseUrl(raw: string, providerType: ProviderType): string {
  const value = raw.trim();
  if (value === '') {
    return '只填协议加主机即可，例如 https://example.com；请求路径由程序补全。';
  }
  if (!/^https?:\/\/[^/]/.test(value)) {
    return '需要以 http:// 或 https:// 开头，并包含主机名。';
  }

  const endpoint = providerType === 'anthropic' ? '/messages' : '/chat/completions';

  if (value.endsWith('#')) {
    const exact = value.slice(0, -1).replace(/\/+$/, '');
    return `原样使用：将直接请求 ${exact}，不再补任何路径。此模式下无法获取模型列表，需手动填写模型 ID。`;
  }

  const withoutSlash = value.replace(/\/+$/, '');
  const path = withoutSlash.replace(/^https?:\/\/[^/]+/, '');
  const looksStandard = path === ''
    || path.endsWith('/v1')
    || path.endsWith('/chat/completions')
    || path.endsWith('/messages');

  if (value.endsWith('/') && path !== '' && !looksStandard) {
    return `不插版本号：将请求 ${withoutSlash}${endpoint}。适用于 API 根不在 /v1 下的中转站。`;
  }

  // 默认模式：模拟后端的剥离逻辑。
  let stripped = withoutSlash;
  let changed = true;
  while (changed) {
    changed = false;
    for (const suffix of ['/chat/completions', '/messages', '/v1']) {
      if (stripped.endsWith(suffix)) {
        stripped = stripped.slice(0, -suffix.length).replace(/\/+$/, '');
        changed = true;
        break;
      }
    }
  }
  const finalUrl = providerType === 'anthropic'
    ? `${stripped}/v1/messages`
    : `${stripped}/v1/chat/completions`;
  const note = stripped !== withoutSlash
    ? `将保存为 ${stripped}（尾部的 /v1 等路径由程序补全，不需要自己填）`
    : `将保存为 ${stripped}`;
  return `${note}，实际请求 ${finalUrl}。`;
}

interface ProviderSectionProps {
  providers: ProviderView[];
  selectedProviderId: string;
  form: ProviderFormState;
  editingId: string | null;
  disabled: boolean;
  onFormChange: (form: ProviderFormState) => void;
  onSelect: (providerId: string) => void;
  onSubmit: (event: React.FormEvent) => void;
  onEdit: (provider: ProviderView) => void;
  onCancelEdit: () => void;
  onDelete: (provider: ProviderView) => void;
  /** 该 Provider 下已启用的模型数，用于卡片上的事实行。 */
  enabledModelCount: (providerId: string) => number;
}

export function ProviderSection({
  providers, selectedProviderId, form, editingId, disabled,
  onFormChange, onSelect, onSubmit, onEdit, onCancelEdit, onDelete, enabledModelCount,
}: ProviderSectionProps) {
  const supported = IMPLEMENTED_PROVIDER_TYPES.includes(form.providerType);

  return <section className="section-card" aria-labelledby="provider-heading">
    <div className="section-head">
      <span className="section-badge">1</span>
      <h3 id="provider-heading">Provider 与凭据</h3>
      <p className="section-desc">
        Base URL 有三种写法，按你的中转站选一种：
        <code>https://host</code> 是标准布局，程序自动补 <code>/v1/…</code>；
        末尾加 <code>/</code>（如 <code>https://host/api/</code>）表示 API 根就在那里，不补版本号；
        末尾加 <code>#</code> 表示原样使用这个地址，什么都不补。
        输入框下方会实时显示最终请求的地址。
      </p>
    </div>

    <div className="section-body">
      {providers.length === 0
        ? <p className="empty">还没有 Provider。先在下面添加一个，它是后面所有步骤的前提。</p>
        : <div className="provider-list">
          {providers.map(provider => <article
            className={`provider-card ${provider.provider_id === selectedProviderId ? 'is-selected' : ''}`}
            key={provider.provider_id}
          >
            <div className="provider-top">
              <div className="provider-ident">
                <span className="provider-name">
                  {provider.display_name}
                  <span className="tag tag-mono">{provider.provider_type}</span>
                  {!provider.enabled && <span className="tag tag-warn">已停用</span>}
                </span>
                <p className="provider-url">{provider.base_url}</p>
              </div>
              <div className="provider-actions">
                <button
                  type="button"
                  className={provider.provider_id === selectedProviderId ? 'btn-primary' : ''}
                  disabled={disabled}
                  onClick={() => onSelect(provider.provider_id)}
                >
                  {provider.provider_id === selectedProviderId ? '当前操作对象' : '选中并操作'}
                </button>
                <button type="button" disabled={disabled} onClick={() => onEdit(provider)}>编辑</button>
                <button type="button" className="btn-danger" disabled={disabled} onClick={() => onDelete(provider)}>删除</button>
              </div>
            </div>

            <p className="provider-facts">
              <span>
                API Key：{provider.has_api_key
                  ? <b>已配置（尾四位 {provider.api_key_last4 ?? '不可用'}）</b>
                  : <b>未配置</b>}
              </span>
              <span>模型配置：<b>{enabledModelCount(provider.provider_id)}</b> 个启用 / 共 {provider.model_count} 个</span>
              <span>
                最近连接测试：{provider.last_test_success === null
                  ? <b>从未测试</b>
                  : provider.last_test_success
                    ? <b style={{ color: 'var(--up)' }}>成功</b>
                    : <b style={{ color: 'var(--down)' }}>失败</b>}
                {provider.last_tested_at ? ` · ${provider.last_tested_at}` : ''}
              </span>
            </p>
          </article>)}
        </div>}

      <form className="form-grid" onSubmit={onSubmit}>
        <label>Provider 名称
          <input
            value={form.displayName}
            required
            onChange={event => onFormChange({ ...form, displayName: event.target.value })}
          />
        </label>
        <label>类型
          <select
            value={form.providerType}
            disabled={editingId !== null}
            onChange={event => onFormChange({ ...form, providerType: event.target.value as ProviderType })}
          >
            {ALL_PROVIDER_TYPES.map(type => <option key={type} value={type}>{type}</option>)}
          </select>
        </label>
        <label>Base URL
          <input
            value={form.baseUrl}
            required
            placeholder="https://example.com"
            onChange={event => onFormChange({ ...form, baseUrl: event.target.value })}
          />
        </label>
        {/*
          实时告诉用户这串地址最终会打到哪里。
          这一行是必需的：后端会按规格 25.1.1 规范化 Base URL，
          保存后回显的是规范化结果。之前没有这行说明，用户看到自己填的
          `/v1` 不见了，以为丢了，就再补一次——来回改好几遍还是不对。
          现在把「你填的」和「实际会请求的」同时摆出来，输入框就不再是黑箱。
        */}
        <p
          className="hint"
          style={{ gridColumn: '1 / -1', margin: 0 }}
          role="status"
          aria-live="polite"
        >
          {describeBaseUrl(form.baseUrl, form.providerType)}
        </p>
        <label>API Key（仅本次提交）
          <input
            type="password"
            value={form.apiKey}
            autoComplete="off"
            placeholder={editingId !== null ? '留空表示不修改已保存的 Key' : ''}
            onChange={event => onFormChange({ ...form, apiKey: event.target.value })}
          />
        </label>

        {!supported && <p className="warning" style={{ gridColumn: '1 / -1' }}>
          该类型尚未实现适配器，不能保存。
        </p>}

        <div className="actions" style={{ gridColumn: '1 / -1' }}>
          <button type="submit" className="btn-primary" disabled={disabled || !supported}>
            {editingId !== null ? '保存 Provider' : '添加 Provider'}
          </button>
          {editingId !== null && <button type="button" onClick={onCancelEdit}>取消编辑</button>}
          <span className="hint">API Key 提交后不再回显，也不会写入浏览器存储。</span>
        </div>
      </form>
    </div>
  </section>;
}
