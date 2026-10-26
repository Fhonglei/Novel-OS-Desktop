/**
 * 模型配置：从上游真实列表里选 模型 ID，然后配参数。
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

import { Icon } from '@/components/IconSprite';
import { ModelPicker } from '@/components/ModelPicker';
import { StateBlock } from '@/components/StateBlock';
import { ModelConnectionResult } from '@/features/settings/ModelConnectionResult';
import { ModelEditorDrawer } from './ModelEditorDrawer';
import { OPERATION_LABELS, groupReadinessIssues } from './modelReadiness';
import { SLOT_LABELS } from './slots';
import { modelTestKey } from '@/features/settings/modelConnectionTests';
import type { ModelConnectionTest } from '@/features/settings/modelConnectionTests';
import type {
  AgentModelStatus, CapabilityBinding, ConnectionTestResult, DiscoveredModel, ModelConfig,
  ProviderView, ReadinessReport,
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
  structuredOutputMode: 'json_schema' | 'json_object';
  completionTransport: 'default' | 'stream';
  supportsEmbedding: boolean;
  embeddingDimensions: string;
  priceInput: string;
  priceOutput: string;
  /** 额外请求参数的 JSON 文本。空串 = 不填。提交前由 `parseExtraBody` 校验。 */
  extraBody: string;
}

/**
 * 把表单里的 JSON 文本转成请求体字段。空白视同未填（返回 null）。
 *
 * @throws Error 文本不是 JSON 对象。文案直接给用户看。
 */
export function parseExtraBody(text: string): Record<string, unknown> | null {
  const trimmed = text.trim();
  if (trimmed === '') return null;
  let value: unknown;
  try {
    value = JSON.parse(trimmed);
  } catch {
    throw new Error('额外请求参数不是合法的 JSON。请检查引号与括号，例如 {"thinking": {"type": "disabled"}}。');
  }
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('额外请求参数必须是 JSON 对象（用花括号包起来）。');
  }
  return Object.keys(value).length === 0 ? null : value as Record<string, unknown>;
}

export const EMPTY_MODEL_FORM: ModelFormState = {
  wireModelId: '', manualWireModelId: '', displayName: '', contextWindow: '',
  maxOutputTokens: '', supportsStructured: false, supportsStreaming: false,
  structuredOutputMode: 'json_schema', completionTransport: 'default',
  supportsEmbedding: false, embeddingDimensions: '', priceInput: '', priceOutput: '',
  extraBody: '',
};

interface ModelSectionProps {
  showForm: boolean;
  formError: string | null;
  onOpenForm: () => void;
  onCloseForm: () => void;
  readiness: ReadinessReport | null;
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
  verifyError?: string | null;
  connectionTests?: Record<string, ModelConnectionTest>;
  /**
   * 要显示的模型配置。
   *
   * 稿上这一页的卡跨 Provider（三张卡分别写「我的 Provider A」「我的 Provider B」
   * 「本机」，稿 2229/2239/2249），所以传进来的是**全部**模型，不是当前选中
   * Provider 那一份。
   */
  models: ModelConfig[];
  /**
   * 正在读模型配置。稿给这一档画了两张骨架卡（2202-2215）。
   *
   * 骨架而不是一行「正在读取…」：这一区加载完会是一排卡片，骨架先把那个形状
   * 占住，读完不跳版。一行文字换成三张卡是一次整页重排，用户正要点的东西
   * 会在手指落下前移位。
   */
  loading?: boolean;
  /**
   * 读取失败的原因。稿给这一档画了一个 `state-box`（2216-2224）。
   *
   * 必须在卡片区里说，而不是只在页顶挂一行红字：用户此刻最想知道的是
   * **我的 Key 是不是丢了**，而页顶那行「读取模型设置失败」答不了这个问题。
   */
  error?: string | null;
  /** 重试读取。错误态里必须有这个入口，否则那一屏是个死胡同。 */
  onRetry?: () => void;
  /** 去「API 管理」加 Provider。首次启动态的第二个按钮（稿 2198）。 */
  onGotoProviders?: () => void;
  /**
   * Provider 清单，用来把卡上的 `provider_id` 换成人能读的名字。
   *
   * 卡跨 Provider 之后这一行是必需的：三张卡都叫「claude-opus-5」而分属两个
   * Provider 时，不写提供商就没法分辨哪张是哪张——而这一页的主要用途正是
   * 「我在哪儿配了什么」。取不到名字时退回显示 id，不猜。
   */
  providers?: ProviderView[];
  /**
   * 当前正在往哪个 Provider 里加模型。
   *
   * 在这之前这一页只拿得到 `hasProvider: boolean`——知道「有没有选」，
   * 不知道「选的是哪个」。于是「获取模型列表」拉的是谁的模型、搜索框里那
   * 「7 个可用模型」属于谁、加完的配置会挂到哪儿，这一页上一个字都没有，
   * 用户得跳到「API 管理」去看，再跳回来。
   *
   * `null` 表示一个 Provider 都没选（也可能一个都还没配）。
   */
  selectedProvider?: ProviderView | null;
  /**
   * 就地换一个 Provider。
   *
   * 没有它的话，换 Provider 的唯一路径是跳到「API 管理」点「选中并操作」
   * 再跳回来——而这件事在「加模型」这个流程里是高频动作。
   */
  onSelectProvider?: (providerId: string) => void;
  onToggleEnabled: (model: ModelConfig, enabled: boolean) => void;
  onDelete: (model: ModelConfig) => void;
  /** 测这一条已保存的配置能不能通，结果按模型保留。 */
  onTest: (model: ModelConfig) => void;
  /** 把这一条读回表单改。 */
  onEdit: (model: ModelConfig) => void;
  /**
   * 正在编辑的模型配置 id，`null` 表示表单处于「新建」态。
   *
   * 表单只有一份，新建与编辑共用：两份表单意味着两套校验，
   * 迟早只有一边被改（本项目的 Provider 那一段也是这么共用的）。
   */
  editingId: string | null;
  onCancelEdit: () => void;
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
  showForm, formError, onOpenForm, onCloseForm, readiness,
  hasProvider, discovered, discoverLoading, discoverError, discoverFetched, onDiscover,
  form, onFormChange, onSubmit, disabled, testing, onVerifyBeforeSave, verifyResult,
  verifyError = null,
  models, providers = [], onToggleEnabled, onDelete, onTest, onEdit, editingId, onCancelEdit,
  bindings = [], agents = [], connectionTests = {},
  loading = false, error = null, onRetry, onGotoProviders,
  selectedProvider = null, onSelectProvider,
}: ModelSectionProps) {
  const editing = editingId !== null;
  /*
   * 聊天模型与嵌入模型分成两组（稿 2186 与 2261 是两个 `.sec`）。
   *
   * 分组依据是 `supports_embedding`，而不是「绑没绑 embedding 槽位」：
   * 一个刚加好、还没绑到任何槽位的向量模型仍然是向量模型，按绑定分会让它
   * 出现在聊天模型那一组里——而它在聊天槽位上根本不能用。
   *
   * 两组都用同一张卡（`ModelCard`），只是 `.minfo` 那几行不同：判断一个聊天
   * 模型看上下文窗口与结构化输出，判断一个向量模型看维度与最大输入长度，
   * 混在一张卡上等于两组字段各有一半是空的。
   */
  const chatModels = models.filter(model => !model.supports_embedding);
  const embeddingModels = models.filter(model => model.supports_embedding);
  /** provider_id → 显示名。卡上「提供商」那一行用。 */
  const providerNames = new Map(providers.map(item => [item.provider_id, item.display_name]));
  const effectiveWireId = form.wireModelId || form.manualWireModelId.trim();
  // 只有验的就是当前选中的这一个，结论才算数。
  const verifiedThis = verifyResult !== null
    && effectiveWireId !== ''
    && verifyResult.model_config_id === null;

  /*
   * 「添加嵌入模型」：清空表单、**预勾 embedding**，再滚到添加区。
   *
   * 预勾那一下是这个入口存在的理由。`supports_embedding` 决定一条配置能不能
   * 绑到向量检索槽位，而它在表单里只是「模型能力」下的第三个复选框。从嵌入
   * 模型那一组点过来的用户意图已经明确，却要在一堆聊天模型字段里找到并勾上
   * 它——漏勾的结果是建出一条绑不上向量检索槽位的配置，回到这一组还看不见
   * 它（这一组按 `supports_embedding` 过滤），而错在哪儿没有任何提示。
   *
   * 先 `onCancelEdit()` 再改表单：编辑态下 `editingId` 不清掉的话，提交会去
   * 覆盖正在编辑的那条聊天模型配置，把它改成向量模型。
   */
  const handleAddEmbedding = () => {
    if (editing) onCancelEdit();
    onFormChange({ ...EMPTY_MODEL_FORM, supportsEmbedding: true });
    onOpenForm();
    // jsdom 不实现 scrollIntoView，可选调用让测试环境不至于因为一个滚动动作报错。
    document.getElementById('model-add')?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
  };

  /*
   * 编辑态下这一段属于**正在编辑的那条配置**的 Provider，不是当前选中的那个。
   *
   * 两者经常不同：这一页的模型卡是跨 Provider 的总览，点 B 名下某张卡的 ⚙ 时
   * `beginEditModel` 只设表单、不动 `selectedProviderId`（那样会把用户正要往 A
   * 里加模型的上下文换掉）。所以编辑态必须从被编辑的那条配置反查归属，
   * 直接显示 `selectedProvider` 会张冠李戴——而这一格恰恰是用来确认
   * 「我正在改的是哪个 Provider 下的模型」的。
   */
  const editingModel = editing
    ? models.find(model => model.model_config_id === editingId) ?? null
    : null;
  const editingProvider = editingModel === null
    ? null
    : providers.find(item => item.provider_id === editingModel.provider_id) ?? null;
  /** 这一格该显示谁：编辑态看被编辑那条的归属，新建态看当前选中的 Provider。 */
  const contextProvider = editing ? editingProvider : selectedProvider;
  /*
   * 名字取不到就退回显示 id，不猜也不留空——与模型卡上「提供商」那一行同一条
   * 规矩。会走到这里的是孤儿配置：Provider 已被删，而模型配置还挂着它的 id。
   */
  const contextName = editing
    ? (editingProvider?.display_name ?? editingModel?.provider_id ?? '未知')
    : (selectedProvider?.display_name ?? '未选择');

  return <>
    {/*
      「已经有哪些模型」排在「怎么加模型」**前面**（设计稿的顺序）。
      此前是反的：一进这一页先看到一大片添加表单，已配好的模型埋在下面
      要滚很久。而用户来这一页十次里有九次是来看/改已有配置的，
      添加是偶发动作。
    */}
    <section className="sec" aria-labelledby="models-heading">
      <h3 className="sec-h" id="models-heading">聊天模型</h3>
      <p className="sec-desc">同一份凭据可以配多个模型，每个独立启停。停用的模型不参与绑定与解析。</p>
      <div className="section-body">
        {/*
          四档，顺序即优先级：读取失败 > 正在读 > 一个模型都没有 > 有卡片。
          失败排在加载前面：两者同时为真时（重试正在飞）要先说上一次失败了，
          否则骨架屏会让人以为一切正常，只是慢。
        */}
        {error !== null
          ? <StateBlock
              type="error"
              title="读不到模型配置"
              /*
                第一句必须是「没有丢」。
                用户看到「读不到模型配置」的第一反应是自己的 Key 和配置没了——
                而真相几乎总是这次请求没成功，本地那份还在。不先答这个问题，
                他会去重新添加，于是建出重复项。
              */
              description={<>配置与加密后的 Key 都在本地，<b>没有丢</b>。这次只是没读出来。</>}
              nextStep="在读到之前不要重新添加模型，否则可能建出重复项。"
              detail={error}
              action={onRetry !== undefined && <button
                type="button"
                className="btn primary small"
                onClick={onRetry}
              >重试</button>}
            />
          : loading
            ? <SkeletonCards />
            : chatModels.length === 0
              ? <StateBlock
                  type="first"
                  title="还没有添加模型"
                  description={<>
                    模型信息全部由你填写：Provider 的 Base URL、API Key，以及要用的
                    模型 ID。系统不预置任何模型，也不内置默认。
                  </>}
                  /*
                    Key 的存放方式写在这一档里（稿 2195）。
                    这是用户第一次被要求交出 API Key 的时刻，也是他唯一会认真读
                    这句话的时刻——放在别处等于没说。
                  */
                  nextStep="Key 经 DPAPI 加密存本地，不入库、不进日志、不回传前端。"
                  action={<>
                    {/*
                      有 Provider 才给「添加第一个模型」：没有 Provider 时这个钮
                      滚下去也是一片禁用的表单，点了等于什么都没发生。
                      那种情况下只给「先加 Provider」，把顺序说清。
                    */}
                    {hasProvider && <button
                      type="button"
                      className="btn primary small"
                      onClick={onOpenForm}
                    >添加第一个模型</button>}
                    {onGotoProviders !== undefined && <button
                      type="button"
                      className="btn small"
                      onClick={onGotoProviders}
                    >{hasProvider ? '管理 Provider' : '先加 Provider'}</button>}
                  </>}
                />
            /*
              卡片横排（设计稿 `.mcards` / `.mcard`）。类名与结构直接用设计稿的，
              样式由 mockup.css 提供——不再手写一套近似的 `.model-row`。
              卡上只列有真实数据源的字段：设计稿的「能力评分 / 价格 / 训练截止」
              后端没有，编出来会被当成事实。
            */
            /*
              这里不再自带 MkScope：整屏已经由 ModelSettingsPanel 包在
              一个 MkScope 里，`mk` 由那个祖先提供。再套一层不会出错
              （`display:contents` 不影响布局），但会让「谁提供作用域」
              这件事有两个答案。
            */
              : <div className="mcards">
              {chatModels.map((model, index) => <article
                className={`mcard ${model.enabled ? 'on' : 'is-off'}`}
                key={model.model_config_id}
              >
                <div className="mcard-top">
                  <span className="mcard-logo">M{index + 1}</span>
                  <h3 title={model.display_name ?? model.wire_model_id}>
                    {model.display_name ?? model.wire_model_id}
                  </h3>
                  <span className={`st st-txt ${model.enabled ? 'done' : ''}`}>
                    <i className="dot" aria-hidden="true" />
                    {model.enabled ? '已启用' : '已停用'}
                  </span>
                </div>

                {/* 模型 ID 单独一行等宽显示：它是发给上游的那一串。 */}
                <div className="wire">{model.wire_model_id}</div>

                {/*
                  提供商排在第一行（稿 2229 也是第一行）。
                  这一页的卡跨 Provider，而同一个 wire ID 完全可能在两个
                  Provider 下各配一份（一个直连、一个走中转）——那时这一行是
                  两张卡唯一的区别。取不到名字就显示 id，不留空。
                */}
                <div className="minfo"><span>提供商</span>
                  <b>{providerNames.get(model.provider_id) ?? model.provider_id}</b>
                </div>
                <ModelPurpose model={model} readiness={readiness} />
                <details className="model-card-details"><summary>参数与能力声明</summary>
                <div className="minfo"><span>来源</span>
                  <b>{model.discovered_from === 'manual' ? '手填 ID' : '列表选取'}</b>
                </div>
                <div className="minfo"><span>上下文</span>
                  <b className="mono">{model.context_window.toLocaleString('zh-CN')}</b>
                </div>
                <div className="minfo"><span>结构化输出</span>
                  {/* 未勾选只能说明未声明，不能冒充能力验证结论。 */}
                  <b className={model.supports_structured ? '' : 'st-txt wait'}>
                    {model.supports_structured ? '已声明支持' : '未声明支持'}
                  </b>
                </div>
                <div className="minfo"><span>流式输出</span>
                  <b className={model.supports_streaming ? '' : 'st-txt wait'}>
                    {model.supports_streaming ? '已声明支持' : '未声明支持'}
                  </b>
                </div>
                {/*
                  这里原先有一行「embedding N 维」。删掉不是因为它没用，而是
                  这一组现在按 `supports_embedding === false` 过滤——那一行的
                  条件永远为假。向量模型的维度改到下面「嵌入模型」那一组去显示，
                  和「最大输入长度」放在一起（判断一个向量模型要这两个数）。
                */}

                {/*
                  「谁在用它」。删模型前必须能看到这个数：删掉一个还绑着
                  三个槽位的模型，那三个槽位立刻变未绑定、相关功能阻断，
                  而用户在点删除的那一刻完全看不到这个后果。
                */}
                </details>
                <UsageLine model={model} bindings={bindings} agents={agents} />

                {/*
                  稿这一行是三个纯图标钮：测试连接 ↗ / 编辑 ⚙ / 删除 🗑（稿 2234）。
                  此前是「开关 + 一个「删除」文字钮」，比稿宽、也没有测试入口——
                  测一个模型得翻到「API 管理」那一页去下拉里找它。

                  开关留着，作为第四个控件：稿没有它，但停用是本项目真实存在的一档
                  （停用的模型不参与绑定与解析），删掉开关就没有别处能改这个状态。
                  它排在图标钮前面，因为它是这张卡上唯一会改数据且没有确认步骤的控件，
                  放在最右边紧挨着「删除」容易点错。
                */}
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
                  {/*
                    每个纯图标钮都要 `aria-label`：稿用 `title` 给了鼠标提示
                    （而且后两张卡连 `title` 都没写），但 `title` 不是可访问名的
                    可靠来源，读屏会把这一排读成三个「按钮」。
                    `title` 也保留——鼠标用户靠它认这三个图标。
                  */}
                  <button
                    type="button"
                    className="icon-btn"
                    title="测试连接"
                    aria-label={`测试模型 ${model.wire_model_id} 的连接`}
                    /*
                      测试要真发一次上游请求，所以停用的模型也允许测：
                      「停用」说的是不参与绑定解析，不是「这条凭据不能验」——
                      而排查「为什么这个模型不能用」时，第一步往往就是先停用再测。
                    */
                    disabled={disabled || testing}
                    onClick={() => onTest(model)}
                  >
                    <Icon name="arrow" small />
                  </button>
                  <button
                    type="button"
                    className="icon-btn"
                    title="编辑"
                    aria-label={`编辑模型 ${model.wire_model_id}`}
                    disabled={disabled}
                    onClick={() => onEdit(model)}
                  >
                    <Icon name="settings" small />
                  </button>
                  <button
                    type="button"
                    className="icon-btn"
                    title="删除"
                    aria-label={`删除模型 ${model.wire_model_id}`}
                    disabled={disabled}
                    onClick={() => onDelete(model)}
                  >
                    <Icon name="trash" small />
                  </button>
                </div>

                {/* 切换测试对象后仍保留这张卡自己的结果，避免把别的模型结论带过来。 */}
                <ModelConnectionResult test={connectionTests[modelTestKey(model.provider_id, model.model_config_id, model.wire_model_id)]} />
              </article>)}

              {/* 添加入口与编辑入口共用侧栏中的同一份表单。 */}
              {/*
                不跟着 `disabled` 禁用：这张卡只是滚到下面那一段，不改任何数据。
                保存正在飞的时候把「翻下去看看」也一起锁掉没有道理，
                而且稿没给 add 卡画禁用态——禁用了它长得跟能点一样，
                比两种做法都糟。
              */}
              <button
                type="button"
                className="mcard add"
                /*
                  可访问名与页头那个「添加模型」区分开。稿里两个按钮都只写
                  「添加模型」四个字（页头 2171、这张卡 2256），照抄会让读屏
                  在一屏里读到两个同名按钮，分不出差别；按名字取控件的测试
                  也会一次撞上两个。可见文字仍按稿保持四个字。
                */
                aria-label="添加模型：打开配置侧栏"
                onClick={onOpenForm}
              >
                {/*
                  `text-align` 照稿写在行内（稿 2256 行就是这么写的）：
                  `.mcard` 是 `flex-direction:column`，`align-items:center` 只居中
                  这个 span 这个盒子，管不到盒子里图标与文字两行之间的对齐。
                */}
                <span style={{ textAlign: 'center' }}>
                  <Icon name="plus" />
                  <br />添加模型
                </span>
              </button>
            </div>}
      </div>
    </section>

    <EmbeddingGroup
      models={embeddingModels}
      providerNames={providerNames}
      bindings={bindings}
      agents={agents}
      disabled={disabled}
      testing={testing}
      connectionTests={connectionTests}
      onToggleEnabled={onToggleEnabled}
      onTest={onTest}
      onEdit={onEdit}
      onDelete={onDelete}
      onAdd={handleAddEmbedding}
    />

    {showForm && <ModelEditorDrawer onClose={onCloseForm} disabled={disabled}>
    {formError && <p className="error-note" role="alert">{formError}</p>}
    <section className="sec" id="model-add" aria-labelledby="discover-heading">
      {/*
        标题跟着状态变：这一段既是「添加」也是「编辑」。不变的话，点了卡上的 ⚙
        之后页面往下滚到一段写着「添加模型」的表单里，而它其实会改掉那一条——
        用户会以为自己在新建，于是又建出一条重复的。
      */}
      <h3 className="sec-h" id="discover-heading">
        {editing ? '编辑模型配置' : '添加模型：从上游列表里选'}
      </h3>
      <p className="sec-desc">
        {editing
          ? '改的是下面这条已保存的配置。模型 ID 不能在这里改（见下面那一行的说明）。'
          : '选项来自该 Provider 上游真实返回的模型 ID。优先从列表选择；手填时须与服务商接口中的名称完全一致。'}
      </p>

      <div className="section-body">
        {/*
          Provider 上下文条（这一页此前完全没有）。

          它回答三个在这一页问不出来、必须跳去「API 管理」才知道的问题：
          「获取模型列表」拉的是谁的模型、下面那些 ID 属于谁、加完会挂到哪儿。
          此前这一页只拿得到 `hasProvider: boolean`，连是哪个都不知道。

          Base URL 跟着一起显示，是因为本项目最高频的误诊来源就是它
          （两边都带 /v1 拼出 /v1/v1/messages，上游 404 被读成「模型不存在」，
          规格 25.1.1）。在「即将往这个地址发请求」的位置把它摆出来，
          比等 503 之后再回头查省一轮。

          编辑态收起下拉：那时这一格说的是「正在改的这条属于谁」，是既成事实，
          给个下拉会让人以为能改归属——而这条配置连 wire ID 都不让改。
        */}
        <div className="provider-context">
          <span className="lbl">{editing ? '这条配置属于' : '正在配置'}</span>
          {!editing && onSelectProvider !== undefined && providers.length > 0
            ? <select
              className="provider-context-pick"
              aria-label="选择要往哪个 Provider 里加模型"
              value={contextProvider?.provider_id ?? ''}
              disabled={disabled}
              onChange={event => onSelectProvider(event.target.value)}
            >
              {/* 没选中时留一个空项，否则下拉会默认显示第一个而实际并没有选它。 */}
              {contextProvider === null && <option value="">请选择一个 Provider</option>}
              {providers.map(item => <option key={item.provider_id} value={item.provider_id}>
                {item.display_name}
              </option>)}
            </select>
            : <b className="provider-context-name">{contextName}</b>}
          {contextProvider !== null && <span
            className="wire mono provider-context-url"
          >{contextProvider.base_url}</span>}
          {onGotoProviders !== undefined && <button
            type="button"
            className="btn small provider-context-manage"
            onClick={onGotoProviders}
          >管理 Provider</button>}
        </div>

        {/*
          编辑态不给改 wire ID，改成只读显示。

          它不是「一个字段」：换掉 wire ID 等于让所有绑着这条配置的槽位与 Agent
          在下一次调用时静默指向另一个模型，而这一屏上没有任何地方会提示这件事
          发生了。要换模型就新建一条再改绑定——那条路上有「谁在用它」这一行看着。
        */}
        {editing
          ? <div className="manual-lane">
            <div className="lbl">模型 ID（不可改）</div>
            <div className="wire mono">{form.manualWireModelId || form.wireModelId}</div>
            <p className="hint">
              要换成另一个模型 ID，请新建一条配置，再把槽位绑定改过去。
              直接改这一串会让已绑定它的槽位悄悄指向另一个模型。
            </p>
          </div>
          : <>
            <ModelPicker
              models={discovered}
              value={form.wireModelId}
              loading={discoverLoading}
              error={discoverError}
              fetched={discoverFetched}
              disabled={!hasProvider || disabled}
              onDiscover={onDiscover}
              onChange={wireModelId => onFormChange({
                ...form, wireModelId, manualWireModelId: '',
              })}
            />

            {/* 手动通道。拉不到列表时不能等于「这个 Provider 用不了」。 */}
            <div className="manual-lane">
              <label>手动填写模型 ID（拉不到列表时用）
                <input
                  value={form.manualWireModelId}
                  aria-label="手动填写模型 ID"
                  placeholder="例如 provider 文档里给出的精确 ID"
                  disabled={!hasProvider || disabled}
                  onChange={event => onFormChange({
                    ...form, manualWireModelId: event.target.value, wireModelId: '',
                  })}
                />
              </label>
              <p className="hint">
                这里填写模型 ID（服务商接口中的名称），须与服务提供的值完全一致。显示名称仅用于界面展示。
              </p>
            </div>
          </>}

        {/*
          分界。这一段此前从模型列表直接接到输入框，中间没有任何断点，
          读下来是一长条控件——而它其实是两件事：先定死 模型 ID
          （上面那半，选错了后面全白填），再填这条配置的参数。
        */}
        <div className="form-section-label">填写参数</div>
        <form className="form-grid form-grid-fixed3" onSubmit={onSubmit}>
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

          {/*
            三个能力开关。以前**一个输入都没有**，而 `supports_*` 三个字段一直在
            往接口里发——于是每条新建的配置都是三个 false。后果不只是卡上那两行
            永远显示「不支持」（稿上是「支持」）：解析器在 `requires_structured`
            的槽位上会对每一个模型都挂一条兼容性警告
            （resolver.py:344），而用户在界面上根本没有办法把它标成支持。

            不自动探测：能不能返回 JSON 要真发一次结构化请求才知道，上游模型列表
            不给这个信息。猜错的代价是两头的——猜成支持会让 Schema 校验在正式
            生成时才崩，猜成不支持会白挂警告。所以照实问用户，默认不勾。
          */}
          <fieldset className="model-price-fields" id="model-prices">
            <legend>调用价格（美元 / 百万 token）</legend>
            <p className="hint">按服务商的实际报价填写。留空表示未计价，填 0 表示已确认免费；不会追溯改写已有调用记录。</p>
            <div className="model-price-inputs">
              <label>输入价格
                <input id="model-price-input" type="number" min="0" step="any" value={form.priceInput}
                  placeholder="未填写" disabled={disabled}
                  onChange={event => onFormChange({ ...form, priceInput: event.target.value })} />
              </label>
              <label>输出价格
                <input type="number" min="0" step="any" value={form.priceOutput} placeholder="未填写" disabled={disabled}
                  onChange={event => onFormChange({ ...form, priceOutput: event.target.value })} />
              </label>
            </div>
          </fieldset>
          <fieldset className="cap-set" style={{ gridColumn: '1 / -1' }}>
            <legend>模型能力（照服务商文档勾，勾错会在生成时才报错）</legend>
            <label className="cap-line">
              <input
                type="checkbox"
                checked={form.supportsStructured}
                id="model-structured-capability"
                onChange={event => onFormChange({
                  ...form, supportsStructured: event.target.checked,
                })}
              />
              <span>结构化输出（JSON）
                <span className="hint">
                  不勾的话，需要返回 JSON 的槽位绑它会一直挂兼容性警告。
                </span>
              </span>
            </label>
            <label className="cap-line">
              <input
                type="checkbox"
                checked={form.supportsStreaming}
                onChange={event => onFormChange({
                  ...form, supportsStreaming: event.target.checked,
                })}
              />
              <span>流式输出</span>
            </label>
            <label className="cap-line">
              <input
                type="checkbox"
                checked={form.supportsEmbedding}
                onChange={event => onFormChange({
                  ...form,
                  supportsEmbedding: event.target.checked,
                  // 取消勾选就把维度清掉：留着一个 1536 会跟着请求发出去。
                  embeddingDimensions: event.target.checked ? form.embeddingDimensions : '',
                })}
              />
              <span>embedding（向量化）
                <span className="hint">勾了才能绑「向量化」槽位，语义检索靠它。</span>
              </span>
            </label>
            {/*
              维度只在勾了 embedding 时出现：没勾的时候它无处可去
              （后端只在 embedding 模型上读它），常显会让人以为每个模型都要填。
            */}
            {form.supportsEmbedding && <label className="cap-line">
              <span>向量维度
                <span className="hint">留空表示不确定。填错会让已存的向量对不上。</span>
              </span>
              <input
                type="number" min="1"
                className="cap-num"
                value={form.embeddingDimensions}
                aria-label="向量维度"
                onChange={event => onFormChange({
                  ...form, embeddingDimensions: event.target.value,
                })}
              />
            </label>}
          </fieldset>

          <fieldset className="cap-set" style={{ gridColumn: '1 / -1' }}>
            <legend>回复格式与接收方式</legend>
            <label>结构化输出格式
              <select aria-label="结构化输出格式" value={form.structuredOutputMode} disabled={disabled}
                onChange={event => onFormChange({ ...form, structuredOutputMode: event.target.value as 'json_schema' | 'json_object' })}>
                <option value="json_schema">JSON Schema</option>
                <option value="json_object">JSON Object（本地仍校验完整结构）</option>
              </select>
            </label>
            <label>完整回复接收方式
              <select aria-label="完整回复接收方式" value={form.completionTransport} disabled={disabled}
                onChange={event => onFormChange({ ...form, completionTransport: event.target.value as 'default' | 'stream' })}>
                <option value="default">协议默认</option>
                <option value="stream">流式接收，完整核验后交付</option>
              </select>
            </label>
            <p className="hint">按服务商实际能力选择。JSON Object 适用于 OpenAI 兼容接口；流式接收需先声明支持流式输出。</p>
          </fieldset>

          {/*
            服务商私有的请求体字段。最常见的用途是关掉默认思考：实测有的模型默认开
            思考，思考 token 计入输出上限，额度用完时正文一个字都没有，整章生成在
            第 8 个 Agent 就失败了。字段名因服务商而异，所以只能照文档填，不做下拉。
          */}
          <fieldset className="model-price-fields">
            <legend>额外请求参数（可选，JSON）</legend>
            <p className="hint">
              原样合并进发给这个模型的每次请求。只在服务商文档要求时填，例如关闭思考：
              {' '}<code>{'{"thinking": {"type": "disabled"}}'}</code>。
              模型 ID、输出上限、消息等字段不能在这里改；不要填密钥。
            </p>
            <textarea
              className="model-extra-body"
              aria-label="额外请求参数"
              rows={3}
              spellCheck={false}
              value={form.extraBody}
              placeholder="留空表示不附加任何字段"
              disabled={disabled}
              onChange={event => onFormChange({ ...form, extraBody: event.target.value })}
            />
          </fieldset>

          <div className="actions" style={{ gridColumn: '1 / -1' }}>
            {/*
              先验证、后保存。这个顺序是有来由的：原先必须先把配置写进库
              才能测它，等于要求用户先留下一条还没验证过的配置。
              成熟客户端的顺序是「选一个 → 立刻发一次最小请求 → 确认能用再留」。
            */}
            {/*
              编辑态不给「先验证」：这一条已经在库里了，验它的入口是卡上那个 ↗，
              而且那个钮测的是已保存配置（带 model_config_id），结论会回到卡上。
              这里再放一个按 wire ID 测的，两个钮测同一件事、结果显示在两个地方。
            */}
            {/*
              这三个钮此前一个没有类、一个只有 `btn-primary`、一个也没有类。
              没有类的那两个会吃到 mockup.css 的全局 `button{border:0;background:none}`，
              渲染成两行纯文字——和上面的说明文字同一个视觉层级，看不出能点。
              `btn-primary` 单用也不成：它只给颜色，高度、内边距、圆角都在 `.btn` 里，
              少了基础类就是一块贴着字边的色块。

              统一用设计稿那套（`.btn` / `.btn.primary`）：这一屏其余按钮
              （Provider 行的三个钮、上面那条上下文里的「管理 Provider」）都是它。
            */}
            {!editing && <button
              type="button"
              className="btn"
              disabled={disabled || testing || !hasProvider || effectiveWireId === ''}
              title={effectiveWireId === '' ? '请先从列表选择或手动填写模型 ID' : undefined}
              onClick={() => onVerifyBeforeSave(effectiveWireId)}
            >
              {testing ? '正在验证…' : '先验证这个模型'}
            </button>}
            <button
              type="submit"
              className="btn primary"
              disabled={disabled || !hasProvider || effectiveWireId === ''}
              title={effectiveWireId === '' ? '请先从列表选择或手动填写模型 ID' : undefined}
            >
              {editing ? '保存修改' : '添加模型配置'}
            </button>
            {editing && <button
              type="button"
              className="btn"
              disabled={disabled}
              onClick={onCancelEdit}
            >取消编辑</button>}
            {effectiveWireId === '' && <span className="hint">还没有确定 模型 ID，按钮暂不可用。</span>}
          </div>

          {!editing && verifyError && <p className="error-note" role="alert" style={{ gridColumn: '1 / -1' }}>{verifyError}</p>}
          {verifiedThis && <div
            className={`test-result ${verifyResult.success ? 'is-ok' : 'is-bad'}`}
            style={{ gridColumn: '1 / -1' }}
            role={verifyResult.success ? 'status' : 'alert'}
          >
            <p className="test-verdict">
              <span aria-hidden="true">{verifyResult.success ? '✓' : '✕'}</span>
              {verifyResult.success ? '连接通过' : '连接失败'}
              {/*
                红色走设计稿的 .red（`.mk .tag.red` 压得住），等宽仍留给 .tag-mono——
                `.mk .tag` 没有声明 font-family，所以这一半不会被抢走。
              */}
              {verifyResult.error_type
                && <span className="tag red tag-mono">{verifyResult.error_type}</span>}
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
              接口已响应，可添加模型配置；用途就绪仍取决于能力声明与绑定。
            </p>}
          </div>}
        </form>
      </div>
    </section>
    </ModelEditorDrawer>}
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
/**
 * 加载态的骨架卡（设计稿 2202-2215）。
 *
 * ## 为什么不是一行「正在读取…」
 *
 * 这一区读完是一排卡片。用一行文字占位，读完的瞬间是一次整页重排——用户正要点
 * 的东西会在手指落下前移位。骨架先把最终的形状占住，读完只是内容替换。
 *
 * ## 两张，宽度不等
 *
 * 稿画了两张，且两张的骨架行长度不同（60%/88%/100%/74% 与 52%/80%/94%/68%）。
 * 等长的两张看起来像一张卡重复了两次，反而更像渲染出错。
 *
 * 整块对读屏隐藏：骨架没有任何可读内容，念出来是一串空节点。
 * 「正在读」这件事由 `aria-busy` 和外层那句 role=status 的提示负责。
 */
function SkeletonCards() {
  const rows: [string, string, string, string][] = [
    ['60%', '88%', '100%', '74%'],
    ['52%', '80%', '94%', '68%'],
  ];
  return <div className="mcards" aria-hidden="true">
    {rows.map(([head, a, b, c], index) => <div className="mcard" key={index}>
      <div className="skel-line" style={{ margin: 0 }}>
        <div className="skel" style={{ width: 22, height: 22, borderRadius: 6 }} />
        <div style={{ flex: 1 }}>
          <div className="skel skel-row" style={{ width: head, height: 11 }} />
        </div>
      </div>
      <div className="skel skel-row" style={{ width: a, height: 9, marginTop: 8 }} />
      <div className="skel skel-row" style={{ width: b, height: 9 }} />
      <div className="skel skel-row" style={{ width: c, height: 9 }} />
    </div>)}
  </div>;
}

/**
 * 嵌入模型组（设计稿 2261-2320 的第二个 `.sec`）。
 *
 * ## 为什么它和聊天模型分开，而不是同一排卡
 *
 * 判断依据完全不同。聊天模型看上下文窗口、结构化输出、流式；向量模型看维度和
 * 最大输入长度，而且**换掉它整个向量库都得重建**。同一排卡里显示，两类字段
 * 各有一半是空的，而「维度不同要重建索引」这件最重要的事没有地方说。
 *
 * ## 那张流程图不是装饰
 *
 * 稿在这一组开头画了一条「知识库资料 → Embedding → 向量索引 → 语义检索 →
 * 相关资料 → Agent 上下文」。它回答的是这一页最容易被误解的一件事：
 * **Embedding 服务的是知识库检索，不是小说设定本身**。
 *
 * 没有这句话，用户会以为不配 embedding 设定就存不住——而设定是 Canon，
 * 直接进上下文，与向量库无关。这个误解会让他把「语义检索不可用」当成
 * 「我的设定丢了」。所以照稿画。
 *
 * ## 未配置时给的是降级说明，不是空状态
 *
 * embedding 是可选槽位。一张写着「还没有向量模型」的空卡会让人以为知识库坏了；
 * 稿给的是一张「未配置」卡，写明标签检索仍可用、只有语义检索不可用（稿 2306-2315）。
 * 差别是用户会不会为了一个可选功能停下手里的事去配它。
 */
function EmbeddingGroup({
  models, providerNames, bindings, agents, disabled, testing, connectionTests,
  onToggleEnabled, onTest, onEdit, onDelete, onAdd,
}: {
  models: ModelConfig[];
  providerNames: Map<string, string>;
  bindings: CapabilityBinding[];
  agents: AgentModelStatus[];
  disabled: boolean;
  testing: boolean;
  connectionTests: Record<string, ModelConnectionTest>;
  onToggleEnabled: (model: ModelConfig, enabled: boolean) => void;
  onTest: (model: ModelConfig) => void;
  onEdit: (model: ModelConfig) => void;
  onDelete: (model: ModelConfig) => void;
  /** 清空表单、预勾 embedding、滚到添加区。两种状态下的「添加嵌入模型」都走它。 */
  onAdd: () => void;
}) {
  return <section className="sec" aria-labelledby="embedding-heading">
    <h3 className="sec-h" id="embedding-heading">嵌入模型</h3>
    <p className="sec-desc" style={{ marginTop: 0 }}>
      <b style={{ color: 'var(--text)' }}>
        Embedding 用于知识库的语义检索，不是小说设定本身。
      </b>
    </p>

    {/*
      流程图照稿的 `.xp` / `.xflow-s` / `.xmap-a`（稿 2266-2284）。
      箭头用 `aria-hidden`：读屏把六个「→」念出来只是噪音，
      顺序由下面那句说明讲清。
    */}
    <div className="xp" style={{ marginBottom: 12 }}>
      <div className="xp-b" style={{ padding: '11px 12px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span
            className="xflow-s head"
            style={{ background: 'rgba(82,199,217,.12)', color: 'var(--cyan)' }}
          >知识库资料</span>
          <span className="xmap-a" aria-hidden="true">→</span>
          <span
            className="xflow-s"
            style={{ background: 'rgba(234,179,107,.12)', color: 'var(--amber)' }}
          >Embedding</span>
          <span className="xmap-a" aria-hidden="true">→</span>
          <span className="xflow-s">向量索引</span>
          <span className="xmap-a" aria-hidden="true">→</span>
          <span className="xflow-s">语义检索</span>
          <span className="xmap-a" aria-hidden="true">→</span>
          <span className="xflow-s">相关资料</span>
          <span className="xmap-a" aria-hidden="true">→</span>
          <span className="xflow-s tail">Agent 上下文</span>
        </div>
        <p className="hint" style={{ margin: '9px 0 0' }}>
          设定数据本身不需要通过 Embedding 才能存在——它是 Canon，直接注入上下文。
          Embedding 只决定「能不能按语义从知识库里找到相关资料」。
        </p>
      </div>
    </div>

    {models.length === 0
      ? <>
        <p className="note warn" style={{ margin: 0 }}>
          embedding 是<b>可选槽位</b>。不绑也能用：知识库仍可导入并按标签检索，
          只是没有语义检索。绑了之后语义检索才可用。
        </p>
        {/*
          稿这一档是两张卡：一张「未配置」卡 + 一张虚线「添加嵌入模型」卡（2306-2317）。

          这里只画未配置卡，虚线卡留给有模型的那一档。稿上两张卡的按钮动作不同
          （「绑定 embedding 槽位」与「添加嵌入模型」），所以并排不重复；而本项目
          槽位绑定在「模型路由」页、且必须先有一个向量模型才能绑——一个都没有时
          那个按钮无处可去。两张卡于是只剩同一个动作，并排就成了两个同名按钮，
          读屏会连念两遍，鼠标用户还得猜它们有什么区别。

          按钮因此是「添加嵌入模型」而不是稿上的「绑定 embedding 槽位」：
          这一档唯一走得通的下一步就是先有模型。
        */}
        <div className="mcards" style={{ marginTop: 12 }}>
          <article className="mcard" style={{ maxWidth: 230 }}>
            <div className="mcard-top">
              <span className="mcard-logo">E?</span>
              <h3 style={{ color: 'var(--faint)' }}>未配置</h3>
              <span className="st st-txt none">
                <i className="dot none" aria-hidden="true" />未绑定
              </span>
            </div>
            {/*
              这张卡的正文说的是**降级到什么**，不是「这里是空的」。
              一张写着「还没有向量模型」的空卡会让人以为知识库整个坏了，
              于是为一个可选功能停下手里正在写的东西去配模型。
            */}
            <p style={{
              margin: '6px 0 0', color: 'var(--muted)', fontSize: 10.5, lineHeight: 1.7,
            }}>
              知识库仍可使用<b style={{ color: 'var(--text)' }}>标签检索</b>。<br />
              <span style={{ color: 'var(--amber)' }}>语义检索不可用。</span>
            </p>
            <div className="mbound" style={{ color: 'var(--cyan)', marginTop: 9 }}>
              <Icon name="search" small />
              服务：知识库语义检索
            </div>
            <div className="mcard-acts">
              <button
                type="button"
                className="btn small primary"
                style={{ width: '100%' }}
                disabled={disabled}
                onClick={onAdd}
              >添加嵌入模型</button>
            </div>
          </article>
        </div>
        <p className="hint" style={{ marginTop: 8 }}>
          加好之后再到「模型路由」把它指给向量检索槽位，语义检索才会启用。
        </p>
      </>
      : <div className="mcards">
        {models.map((model, index) => <article
          className={`mcard ${model.enabled ? 'on' : 'is-off'}`}
          style={{ maxWidth: 230 }}
          key={model.model_config_id}
        >
          <div className="mcard-top">
            <span className="mcard-logo">E{index + 1}</span>
            <h3 title={model.display_name ?? model.wire_model_id}>
              {model.display_name ?? model.wire_model_id}
            </h3>
            <span className={`st st-txt ${model.enabled ? 'done' : ''}`}>
              <i className="dot" aria-hidden="true" />
              {model.enabled ? '已启用' : '已停用'}
            </span>
          </div>
          <div className="wire">{model.wire_model_id}</div>
          <div className="minfo"><span>提供商</span>
            <b>{providerNames.get(model.provider_id) ?? model.provider_id}</b>
          </div>
          {/*
            维度可能是 null（用户没填）。
            这时**不显示成 0，也不留空**：0 维是个不存在的取值，而空着会让人
            以为读取失败。写「未填」并说清后果——一致性校验要拿它和实测值比，
            没填就永远比不出结果。
          */}
          <div className="minfo"><span>维度</span>
            <b className="mono">
              {model.embedding_dimensions === null
                ? '未填' : model.embedding_dimensions.toLocaleString('zh-CN')}
            </b>
          </div>
          {/*
            稿这一行叫「最大长度 8,192」，对应的是这个模型一次能吃进多少 token，
            也就是 `context_window`。向量模型没有「输出」，所以不显示
            max_output_tokens——那一格对它恒为空。
          */}
          <div className="minfo"><span>最大输入长度</span>
            <b className="mono">{model.context_window.toLocaleString('zh-CN')}</b>
          </div>
          <UsageLine model={model} bindings={bindings} agents={agents} />
          {/*
            服务对象。稿刻意写「服务：知识库语义检索」而不是「负责长期记忆」
            （稿 2297 的注释就是这么交代的）——后者会把 Embedding 说成知识库本身。
          */}
          <div className="mbound" style={{ color: 'var(--cyan)' }}>
            <Icon name="search" small />
            服务：知识库语义检索
          </div>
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
              className="icon-btn"
              title="测试连接"
              aria-label={`测试模型 ${model.wire_model_id} 的连接`}
              disabled={disabled || testing}
              onClick={() => onTest(model)}
            >
              <Icon name="arrow" small />
            </button>
            <button
              type="button"
              className="icon-btn"
              title="编辑"
              aria-label={`编辑模型 ${model.wire_model_id}`}
              disabled={disabled}
              onClick={() => onEdit(model)}
            >
              <Icon name="settings" small />
            </button>
            <button
              type="button"
              className="icon-btn"
              title="删除"
              aria-label={`删除模型 ${model.wire_model_id}`}
              disabled={disabled}
              onClick={() => onDelete(model)}
            >
              <Icon name="trash" small />
            </button>
          </div>
          <ModelConnectionResult test={connectionTests[modelTestKey(model.provider_id, model.model_config_id, model.wire_model_id)]} />
        </article>)}
        {/*
          虚线「添加嵌入模型」卡（稿 2316-2317）。

          只在这一档出现。空状态那边已经有一个同样动作的按钮，两处都画会变成
          两个同名按钮；而这一档没有别的添加入口——不画的话，想再加一个向量模型
          得滚到下面那片以聊天模型为默认的表单里，自己记得勾上 embedding。
        */}
        <button
          type="button"
          className="mcard add"
          style={{ maxWidth: 230, minHeight: 170 }}
          disabled={disabled}
          onClick={onAdd}
        >
          <span style={{ textAlign: 'center' }}>
            <Icon name="plus" />
            <br />添加嵌入模型
          </span>
        </button>
      </div>}

    {/*
      换绑维度不同的模型要重建索引（稿 2319）。
      只在真有向量模型时说：一个都没有时「当前索引按 N 维建立」无从谈起。
      具体维度不写死成 1024——那是稿里的示例值，这里用实际配置的那个数。
    */}
    {models.length > 0 && <p className="note warn" style={{ marginTop: 12 }}>
      换绑维度不同的模型需要重建向量索引。重建入口在「记忆系统」页。
    </p>}
  </section>;
}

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

  /*
   * 类名用设计稿的 `.mbound`，不用本项目自己的 `.model-usage`。
   *
   * 不是「类名要一致」这么简单：稿里 `.mbound` 是**紫色带 layers 图标**的一行
   * （mockup.css:430），而 `.model-usage` 是琥珀色无图标。琥珀在这一屏别处是
   * 「有问题」的意思（`.st-txt.wait`、就绪自检那条 note），可这一行讲的是
   * 「它被用在哪」——一个正常状态被染成警示色，扫一眼会以为这张卡有毛病。
   *
   * 未绑定那一档稿里是 `color:var(--faint)` 的灰字（「未绑定任何槽位」），
   * 所以这里也不给图标：没绑定就没有「绑到哪里去」这件事可指。
   */
  if (slotCount === 0 && agentCount === 0) {
    return <div className="mbound is-idle">尚未分配用途</div>;
  }
  return <div className="mbound">
    <Icon name="layers" small />
    {[...new Set([
      ...bindings.filter(binding => binding.model_config_id === model.model_config_id).map(binding => SLOT_LABELS[binding.capability_slot]),
      ...agents.filter(agent => agent.resolution?.resolved_model.model_config_id === model.model_config_id
        && agent.resolution.resolved_by === 'agent_binding').map(agent => agent.agent_name),
    ])].join('、')}
  </div>;
}

function ModelPurpose({ model, readiness }: { model: ModelConfig; readiness: ReadinessReport | null }) {
  const blocked = groupReadinessIssues(readiness).find(group => group.modelId === model.model_config_id);
  const ready = Object.entries(readiness?.operations ?? {}).filter(([, state]) => state.ready
    && state.consumers.some(consumer => consumer.model_config_id === model.model_config_id));
  return <div className="model-purpose">
    {!model.enabled ? '用途配置：模型已停用' : blocked ? `用途配置：${blocked.operations.length} 项待处理`
      : ready.length ? `配置可用于：${ready.map(([id]) => OPERATION_LABELS[id] ?? id).join('、')}`
        : readiness?.operations ? '用途配置：尚无就绪用途' : '用途配置：待检查'}
  </div>;
}
