/**
 * 模型配置：从上游真实列表里选 wire model ID，然后配参数。
 *
 * ## 为什么 wire ID 与显示名必须分开
 *
 * 规格里这两个字段职责完全不同，混用会让上游报「模型不存在」或渠道路由失败：
 *   - wire_model_id —— 原样进请求体的 `model` 字段，必须是服务商 API
 *     要求的精确 ID。
 *   - display_name —— 仅供 UI 展示，永不参与请求。
 *
 * 所以这里不做「显示名自动映射成模型 ID」：显示名不保证唯一，
 * 不同 Provider 可以用相同显示名对应不同 wire ID，
 * 自动替换会掩盖配置错误，还可能让用户调到意外的模型。
 */

import { MkScope } from '@/components/MkScope';
import { ModelPicker } from '@/components/ModelPicker';
import type {
  AgentModelStatus, CapabilityBinding, ConnectionTestResult, DiscoveredModel, ModelConfig,
} from '@/types/models';

export interface ModelFormState {
  wireModelId: string;
  /** 手动通道填进来的 ID。与选择器分开存，避免互相覆盖。 */
  manualWireModelId: string;
  displayName: string;
  contextWindow: string;
  maxOutputTokens: string;
  supportsStructured: boolean;
  supportsStreaming: boolean;
  supportsEmbedding: boolean;
  embeddingDimensions: string;
}

export const EMPTY_MODEL_FORM: ModelFormState = {
  wireModelId: '', manualWireModelId: '', displayName: '', contextWindow: '',
  maxOutputTokens: '', supportsStructured: false, supportsStreaming: false,
  supportsEmbedding: false, embeddingDimensions: '',
};

interface ModelSectionProps {
  hasProvider: boolean;
  discovered: DiscoveredModel[];
  discoverLoading: boolean;
  discoverError: string | null;
  discoverFetched: boolean;
  onDiscover: () => void;
  form: ModelFormState;
  onFormChange: (form: ModelFormState) => void;
  onSubmit: (event: React.FormEvent) => void;
  disabled: boolean;
  /** 正在跑连接测试。 */
  testing: boolean;
  /** 保存前先验一次这个 wire ID 能不能用。 */
  onVerifyBeforeSave: (wireModelId: string) => void;
  /** 上一次验证结果，用来就地给出结论。 */
  verifyResult: ConnectionTestResult | null;
  /** 当前 Provider 下已配置的模型。 */
  models: ModelConfig[];
  onToggleEnabled: (model: ModelConfig, enabled: boolean) => void;
  onDelete: (model: ModelConfig) => void;
  /**
   * 槽位绑定与 Agent 解析状态，用来算「这个模型被谁在用」。
   *
   * 删模型前必须知道有谁在用它（交接文档阶段 5）：删掉一个还绑着三个槽位的
   * 模型，那三个槽位会变成未绑定，相关功能立刻阻断——而用户在点删除的那一刻
   * 完全看不到这个后果。
   */
  bindings?: CapabilityBinding[];
  agents?: AgentModelStatus[];
}

export function ModelSection({
  hasProvider, discovered, discoverLoading, discoverError, discoverFetched, onDiscover,
  form, onFormChange, onSubmit, disabled, testing, onVerifyBeforeSave, verifyResult,
  models, onToggleEnabled, onDelete, bindings = [], agents = [],
}: ModelSectionProps) {
  const effectiveWireId = form.wireModelId || form.manualWireModelId.trim();
  // 只有验的就是当前选中的这一个，结论才算数。
  const verifiedThis = verifyResult !== null
    && effectiveWireId !== ''
    && (verifyResult.request_url ?? '').length >= 0
    && verifyResult.model_config_id === null;

  return <>
    {/*
      「已经有哪些模型」排在「怎么加模型」**前面**（设计稿的顺序）。
      此前是反的：一进这一页先看到一大片添加表单，已配好的模型埋在下面
      要滚很久。而用户来这一页十次里有九次是来看/改已有配置的，
      添加是偶发动作。
    */}
    <section className="section-card" aria-labelledby="models-heading">
      <div className="section-head">
        <span className="section-badge">2</span>
        <h3 id="models-heading">该 Provider 下的模型</h3>
        <p className="section-desc">同一份凭据可以配多个模型，每个独立启停。停用的模型不参与绑定与解析。</p>
      </div>
      <div className="section-body">
        {!hasProvider
          ? <p className="empty">请先在左栏供应商列表里选中一个 Provider。</p>
          : models.length === 0
            ? <p className="empty">这个 Provider 还没有模型配置。用下面的「添加模型」加一个。</p>
            /*
              卡片横排（设计稿 `.mcards` / `.mcard`）。类名与结构直接用设计稿的，
              样式由 mockup.css 提供——不再手写一套近似的 `.model-row`。
              卡上只列有真实数据源的字段：设计稿的「能力评分 / 价格 / 训练截止」
              后端没有，编出来会被当成事实。
            */
            /*
              `mk` 是设计稿样式的作用域标记（见 styles/mockup.css 文件头）。
              带上它，这一块就套用设计稿原样的 CSS；不带的地方仍用项目现有样式。
              迁移一屏加一处，两套样式在迁移期间互不干扰。
            */
            : <MkScope><div className="mcards">
              {models.map((model, index) => <article
                className={`mcard ${model.enabled ? 'on' : 'is-off'}`}
                key={model.model_config_id}
              >
                <div className="mcard-top">
                  <span className="mcard-logo">M{index + 1}</span>
                  <h3>{model.display_name ?? model.wire_model_id}</h3>
                  <span className={`st st-txt ${model.enabled ? 'done' : ''}`}>
                    <i className="dot" aria-hidden="true" />
                    {model.enabled ? '已启用' : '已停用'}
                  </span>
                </div>

                {/* wire model ID 单独一行等宽显示：它是发给上游的那一串。 */}
                <div className="wire">{model.wire_model_id}</div>

                <div className="minfo"><span>来源</span>
                  <b>{model.discovered_from === 'manual' ? '手填 ID' : '列表选取'}</b>
                </div>
                <div className="minfo"><span>上下文</span>
                  <b className="mono">{model.context_window.toLocaleString('zh-CN')}</b>
                </div>
                <div className="minfo"><span>结构化输出</span>
                  {/* 不支持用琥珀色（设计稿这一格就是 --amber）：它不是错误，
                      是「这个模型做不了需要结构化输出的那些 Agent」。 */}
                  <b className={model.supports_structured ? '' : 'st-txt wait'}>
                    {model.supports_structured ? '支持' : '不支持'}
                  </b>
                </div>
                <div className="minfo"><span>流式输出</span>
                  <b className={model.supports_streaming ? '' : 'st-txt wait'}>
                    {model.supports_streaming ? '支持' : '不支持'}
                  </b>
                </div>
                {model.supports_embedding && <div className="minfo"><span>embedding</span>
                  <b className="mono">
                    {model.embedding_dimensions === null
                      ? '支持' : `${model.embedding_dimensions} 维`}
                  </b>
                </div>}

                {/*
                  「谁在用它」。删模型前必须能看到这个数：删掉一个还绑着
                  三个槽位的模型，那三个槽位立刻变未绑定、相关功能阻断，
                  而用户在点删除的那一刻完全看不到这个后果。
                */}
                <UsageLine model={model} bindings={bindings} agents={agents} />

                <div className="mcard-acts">
                  <label className="switch">
                    <input
                      type="checkbox"
                      checked={model.enabled}
                      disabled={disabled}
                      aria-label={`启用模型 ${model.wire_model_id}`}
                      onChange={event => onToggleEnabled(model, event.target.checked)}
                    />
                    <span className="switch-track" aria-hidden="true" />
                  </label>
                  <button
                    type="button"
                    className="btn-danger btn-sm"
                    disabled={disabled}
                    onClick={() => onDelete(model)}
                  >
                    删除
                  </button>
                </div>
              </article>)}
            </div></MkScope>}
      </div>
    </section>

    <section className="section-card" aria-labelledby="discover-heading">
      <div className="section-head">
        <span className="section-badge">3</span>
        <h3 id="discover-heading">添加模型：从上游列表里选</h3>
        <p className="section-desc">
          选项来自该 Provider 上游真实返回的模型 ID。手打这一串是本轮 503 故障的根因，
          所以优先从列表里选。
        </p>
      </div>

      <div className="section-body">
        <ModelPicker
          models={discovered}
          value={form.wireModelId}
          loading={discoverLoading}
          error={discoverError}
          fetched={discoverFetched}
          disabled={!hasProvider || disabled}
          onDiscover={onDiscover}
          onChange={wireModelId => onFormChange({ ...form, wireModelId, manualWireModelId: '' })}
        />

        {/* 手动通道。拉不到列表时不能等于「这个 Provider 用不了」。 */}
        <div className="manual-lane">
          <label>手动填写 wire model ID（拉不到列表时用）
            <input
              value={form.manualWireModelId}
              aria-label="手动填写 wire model ID"
              placeholder="例如 provider 文档里给出的精确 ID"
              disabled={!hasProvider || disabled}
              onChange={event => onFormChange({
                ...form, manualWireModelId: event.target.value, wireModelId: '',
              })}
            />
          </label>
          <p className="hint">
            这里填的是发给上游的 ID，不是给人看的名字。填成显示名（例如带空格和大写的产品名）
            会让上游找不到渠道并返回 503。
          </p>
        </div>

        <form className="form-grid" onSubmit={onSubmit}>
          <label>显示名称（仅界面显示，不参与请求）
            <input
              value={form.displayName}
              onChange={event => onFormChange({ ...form, displayName: event.target.value })}
            />
          </label>
          <label>上下文窗口
            <input
              type="number" min="1" required
              value={form.contextWindow}
              onChange={event => onFormChange({ ...form, contextWindow: event.target.value })}
            />
          </label>
          <label>最大输出 token
            <input
              type="number" min="1"
              value={form.maxOutputTokens}
              onChange={event => onFormChange({ ...form, maxOutputTokens: event.target.value })}
            />
          </label>
          <div className="actions" style={{ gridColumn: '1 / -1' }}>
            {/*
              先验证、后保存。这个顺序是有来由的：原先必须先把配置写进库
              才能测它，等于要求用户先留下一条还没验证过的配置。
              成熟客户端的顺序是「选一个 → 立刻发一次最小请求 → 确认能用再留」。
            */}
            <button
              type="button"
              disabled={disabled || testing || !hasProvider || effectiveWireId === ''}
              title={effectiveWireId === '' ? '请先从列表选择或手动填写 wire model ID' : undefined}
              onClick={() => onVerifyBeforeSave(effectiveWireId)}
            >
              {testing ? '正在验证…' : '先验证这个模型'}
            </button>
            <button
              type="submit"
              className="btn-primary"
              disabled={disabled || !hasProvider || effectiveWireId === ''}
              title={effectiveWireId === '' ? '请先从列表选择或手动填写 wire model ID' : undefined}
            >
              添加模型配置
            </button>
            {effectiveWireId === '' && <span className="hint">还没有确定 wire model ID，按钮暂不可用。</span>}
          </div>

          {verifiedThis && <div
            className={`test-result ${verifyResult.success ? 'is-ok' : 'is-bad'}`}
            style={{ gridColumn: '1 / -1' }}
            role={verifyResult.success ? 'status' : 'alert'}
          >
            <p className="test-verdict">
              <span aria-hidden="true">{verifyResult.success ? '✓' : '✕'}</span>
              {verifyResult.success ? '这个模型可用' : '这个模型不可用'}
              {verifyResult.error_type && <span className="tag tag-bad">{verifyResult.error_type}</span>}
              {verifyResult.latency_ms !== null && <span className="tag num">{verifyResult.latency_ms}ms</span>}
            </p>
            <p className="test-reason">{verifyResult.message}</p>
            <dl className="test-facts">
              <dt>HTTP 状态码</dt>
              <dd>{verifyResult.http_status ?? '没有拿到响应状态'}</dd>
              <dt>实际请求 URL</dt>
              <dd>{verifyResult.request_url ?? '未记录'}</dd>
            </dl>
            {verifyResult.success && <p className="hint">
              确认可用了，点「添加模型配置」把它留下来。
            </p>}
          </div>}
        </form>
      </div>
    </section>
  </>;
}

/**
 * 「已绑 N 个槽位 · M 个 Agent」。
 *
 * ## 为什么必须有这一行
 *
 * 删模型前得知道有谁在用它。删掉一个还绑着三个槽位的模型，那三个槽位会变成
 * 未绑定、相关功能立刻阻断（规格 3.2 不回退任何内置模型），而用户在点删除的
 * 那一刻完全看不到这个后果——他只看到一个「删除」按钮。
 *
 * Agent 数只算 `agent_binding`（单独绑定到这个模型的），不算继承槽位的：
 * 继承的那些已经被槽位数表达了，重复计入会让数字虚高一大截，然后这个数字
 * 就不再有人相信。
 */
function UsageLine({ model, bindings, agents }: {
  model: ModelConfig;
  bindings: CapabilityBinding[];
  agents: AgentModelStatus[];
}) {
  const slotCount = bindings.filter(
    binding => binding.model_config_id === model.model_config_id).length;
  const agentCount = agents.filter(
    agent => agent.resolution?.resolved_by === 'agent_binding'
      && agent.resolution.resolved_model.model_config_id === model.model_config_id).length;

  if (slotCount === 0 && agentCount === 0) {
    return <span className="model-usage is-idle">还没有槽位或 Agent 绑定它，删掉不影响任何功能</span>;
  }
  return <span className="model-usage">
    已绑 {slotCount} 个槽位
    {agentCount > 0 && ` · ${agentCount} 个 Agent 单独绑定`}
    {slotCount > 0 && '，删掉会让这些槽位变成未绑定'}
  </span>;
}
