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
import type { ModelConnectionTest } from '@/features/settings/modelConnectionTests';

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
  showForm?: boolean;
  onAdd?: () => void;
  connectionTests?: ModelConnectionTest[];
  testingTarget?: { providerId: string; wireModelId: string } | null;
  onFormChange: (form: ProviderFormState) => void;
  onSelect: (providerId: string) => void;
  onSubmit: (event: React.FormEvent) => void;
  onEdit: (provider: ProviderView) => void;
  onCancelEdit: () => void;
  onDelete: (provider: ProviderView) => void;
  /** 该 Provider 下已启用的模型数，用于卡片上的事实行。 */
  enabledModelCount: (providerId: string) => number;
}

/*
 * 表头与数据行共用的列模板。稿是五列
 * `minmax(0,1fr) minmax(0,1.5fr) 90px 76px 80px`（2434 行），
 * 这里多一列「模型」（见那一格的注释），操作列也更宽——稿里只有一个
 * 「测试」钮，这里是选中/编辑/删除三个。
 */
/**
 * 上次测试时间。
 *
 * 后端给的是**带 Z 的 UTC** ISO 串（`2026-08-19T15:27:47.686954Z`）。
 * 两件事都得处理：
 *
 * 1. 原样渲染是一长串，而状态列只有 108px，`.route-st` 又是 `nowrap`——
 *    多出来的部分会压到右边的操作列上，把「当前操作对象」那个钮盖掉一半。
 * 2. 不能靠截字符串缩短。那样显示的是 UTC，本机是 +0800，读到的时间会比
 *    实际早八小时——一个看起来正常的错时间比一串明显过长的字符串更坏，
 *    因为没有人会怀疑它。
 *
 * 所以走 `Date` 解析（`Z` 后缀会被正确识别成 UTC）再按本地时区格式化。
 * 只保留「月-日 时:分」：这一格回答的是「这条结论有多新」，年份与秒
 * 在这里没有用，而列宽是硬约束。
 */
function formatTestedAt(iso: string): string {
  const at = new Date(iso);
  // 解析不出来就原样返回：宁可显示一串怪东西，也不要显示一个看着正常的错时间。
  if (Number.isNaN(at.getTime())) return iso;
  return at.toLocaleString('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  });
}

export function ProviderSection({
  providers, selectedProviderId, form, editingId, disabled, showForm = true, onAdd,
  onFormChange, onSelect, onSubmit, onEdit, onCancelEdit, onDelete, enabledModelCount,
  connectionTests = [], testingTarget = null,
}: ProviderSectionProps) {
  const supported = IMPLEMENTED_PROVIDER_TYPES.includes(form.providerType);

  return <section className="sec provider-section" aria-labelledby="provider-heading">
    <h3 className="sec-h"><span id="provider-heading">服务商与凭据</span>
      {!showForm && onAdd && <button type="button" className="btn small primary" disabled={disabled} onClick={onAdd}>添加服务商</button>}
    </h3>
    <p className="sec-desc">
      选择服务商后可以测试它的模型连接。凭据与模型配置分开保存，每份凭据可以配多个模型。
    </p>

    <div className="section-body">
      {providers.length === 0
        ? <p className="empty">还没有 Provider。先在下面添加一个，它是后面所有步骤的前提。</p>
        : <div className="rtbl provider-table" role="table" aria-label="Provider 列表">
          <div className="rrow head" role="row">
            <span role="columnheader">名称</span>
            <span role="columnheader">Base URL</span>
            <span role="columnheader">Key</span>
            <span role="columnheader">模型</span>
            <span role="columnheader">状态</span>
            <span role="columnheader"><span className="sr-only">操作</span></span>
          </div>
          {providers.map(provider => {
            const selected = provider.provider_id === selectedProviderId;
            const latestTest = connectionTests
              .filter(item => item.providerId === provider.provider_id)
              .sort((left, right) => right.testedAt.localeCompare(left.testedAt))[0];
            const activeTest = testingTarget?.providerId === provider.provider_id ? testingTarget : null;
            // 服务商级旧字段未记录所测模型，不能把它当作这家服务商全部模型可用。
            const succeeded = latestTest ? latestTest.result?.success === true && latestTest.error === null
              : provider.last_test_success;
            const test = activeTest ? { cls: 'wait', text: '正在测试' } : succeeded === null
              ? { cls: 'none', text: '未测试' }
              : succeeded
                ? { cls: 'done', text: '上次通过' }
                : { cls: 'err', text: '上次失败' };
            const testedAt = latestTest?.testedAt ?? provider.last_tested_at;
            const enabledCount = enabledModelCount(provider.provider_id);

            return <div
              className={`rrow${selected ? ' is-selected' : ''}`}
              role="row"
              key={provider.provider_id}
            >
              <span role="cell">
                <b>{provider.display_name}</b>
                {/*
                  类型与「已停用」挤在名称格里：两者都是这个 Provider 的身份，
                  各自单独占一列会让六列变八列，而它们都很短。
                  用设计稿自己的 .amber，不用项目的 .tag-warn：这一屏在 MkScope 里，
                  `.mk .tag`（0,2,0）会压过 .tag-warn（0,1,0），标签会变成中性灰。
                  颜色是「已停用」唯一的信息，压掉等于把警示删了。
                */}
                <span className="slug">{provider.provider_type}</span>
                {!provider.enabled && <span className="tag amber">已停用</span>}
              </span>

              {/*
                Base URL 用 --muted 照稿（2436 行）：它长，且不是这一行的主角。
                `.provider-url` 留着不是为了颜色，是为了它的 `overflow-wrap`：
                `.rtbl` 是 `overflow:hidden`，一串没有空格的长 URL 在栅格格子里
                不换行就会被切掉——而「两边都带 /v1 拼出 /v1/v1」是本项目最高频的
                误诊来源，切掉这一串等于把唯一的线索藏起来。
              */}
              <span role="cell" className="mono provider-url">{provider.base_url}</span>

              {/*
                Key 只显示掩码与尾四位（规格 19.1）。稿里是 `••••3f2a`。

                稿另一行写的是「无需」——那是本机模型的情况。这一栏原先分不出
                「本机不需要」和「忘了填」，只能一律说「未配置」；后端下发
                requires_api_key 之后分得出了，就该照实分开说：把「无需」显示成
                「未配置」，用户会去找一个根本不存在的问题。
              */}
              <span role="cell" className="mono">
                {provider.has_api_key
                  ? `••••${provider.api_key_last4 ?? '????'}`
                  : (
                    <span style={{ color: 'var(--faint)' }}>
                      {provider.requires_api_key ? '未配置' : '无需'}
                    </span>
                  )}
              </span>

              {/*
                稿没有这一列。加它是因为这个数决定「这个 Provider 现在能不能用」：
                凭据正常但 0 个模型启用，一样跑不了任何东西，
                而那种情况下前面五列全是绿的。
              */}
              <span role="cell" className="provider-facts">
                {/*
                  「启用」两个字要留着：光一个数字配「模型」表头，读不出
                  是「启用了 2 个」还是「一共 2 个」——而这两件事的后果不同。
                */}
                <span><b className="mono">{enabledCount}</b> 启用</span>
                <span className="slug">共 {provider.model_count} 个</span>
              </span>

              {/*
                自己一个类而不是直接改 `.route-st`：那个类是设计稿的，模型路由页
                整张表都在用它（单行 + nowrap 在那边是对的，行高一致才扫得动）。
                这里要的是两行——结论一行、时间一行，和左边「模型」那一格
                （`.provider-facts` 也是两行）对齐，列宽也就不用为时间再撑一截。
              */}
              <span role="cell" className={`route-st provider-test-st st-txt ${test.cls}`}>
                <span className="provider-test-verdict">
                  <i className={`dot ${test.cls}`} aria-hidden="true" />
                  {test.text}
                </span>
                {(activeTest || latestTest) && <code className="provider-test-model" title={activeTest?.wireModelId ?? latestTest?.wireModelId}>
                  {activeTest?.wireModelId ?? latestTest?.wireModelId}
                </code>}
                {!activeTest && testedAt !== null && succeeded !== null
                  && <span className="slug">{formatTestedAt(testedAt)}</span>}
                {!activeTest && !latestTest && succeeded !== null && <span className="slug">测试模型未记录</span>}
              </span>

              <span role="cell" className="provider-actions">
                <button
                  type="button"
                  className={`btn small${selected ? ' primary' : ''}`}
                  disabled={disabled}
                  onClick={() => onSelect(provider.provider_id)}
                >
                  {selected ? '当前操作对象' : '选中并操作'}
                </button>
                <button
                  type="button"
                  className="btn small"
                  disabled={disabled}
                  onClick={() => onEdit(provider)}
                >编辑</button>
                <button
                  type="button"
                  className="btn small danger"
                  disabled={disabled}
                  onClick={() => onDelete(provider)}
                >删除</button>
              </span>
            </div>;
          })}
        </div>}

      {showForm && <form className="form-grid provider-form" onSubmit={onSubmit} aria-label={editingId ? '编辑服务商' : '添加服务商'}>
        <label>Provider 名称
          <input
            value={form.displayName}
            required
            disabled={disabled}
            onChange={event => onFormChange({ ...form, displayName: event.target.value })}
          />
        </label>
        <label>类型
          <select
            value={form.providerType}
            disabled={disabled || editingId !== null}
            onChange={event => onFormChange({ ...form, providerType: event.target.value as ProviderType })}
          >
            {ALL_PROVIDER_TYPES.map(type => <option key={type} value={type}>
              {type === 'openai_compatible' ? 'OpenAI 兼容（含本机模型）' : type === 'local' ? 'local（预留）' : type}
            </option>)}
          </select>
        </label>
        <label>Base URL
          <input
            value={form.baseUrl}
            required
            disabled={disabled}
            placeholder="https://example.com"
            onChange={event => onFormChange({ ...form, baseUrl: event.target.value })}
          />
        </label>
        <details className="provider-address-help">
          <summary>地址格式说明</summary>
          <p>通常只填协议和主机，例如 https://example.com，程序会补齐请求路径。
            若服务商使用特殊路径，末尾加 / 可保留 API 根路径，末尾加 # 可原样使用完整地址。
            下方会显示实际请求位置。</p>
        </details>
        <p className="hint" style={{ gridColumn: '1 / -1', margin: 0 }}>
          本机模型请选择「OpenAI 兼容（含本机模型）」。Ollama 常用地址为 http://127.0.0.1:11434，
          LM Studio 常用地址为 http://127.0.0.1:1234，请以本机服务显示的地址为准。
          本机无鉴权服务可留空 API Key；远程服务仍需填写。添加模型后，可在「记忆系统」中单独分配给设定与记忆整理。
        </p>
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
            disabled={disabled}
            autoComplete="off"
            placeholder={editingId !== null ? '留空表示不修改已保存的 Key' : ''}
            onChange={event => onFormChange({ ...form, apiKey: event.target.value })}
          />
        </label>

        {!supported && <p className="warning" style={{ gridColumn: '1 / -1' }}>
          该类型尚未实现适配器，不能保存。
        </p>}

        <div className="actions" style={{ gridColumn: '1 / -1' }}>
          <button type="submit" className="btn primary" disabled={disabled || !supported}>
            {editingId !== null ? '保存 Provider' : '添加 Provider'}
          </button>
          {(editingId !== null || providers.length > 0) && <button type="button" className="btn" disabled={disabled} onClick={onCancelEdit}>
            {editingId !== null ? '取消编辑' : '取消添加'}
          </button>}
          <span className="hint">API Key 提交后不再回显，也不会写入浏览器存储。</span>
        </div>
      </form>}
    </div>
  </section>;
}
