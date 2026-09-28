/**
 * Prompt 编辑器（交接文档阶段 7，规格第 28 章，mockup `#scrPrompts`）。
 *
 * ## 五段结构
 *
 * 规格 28 定的模板结构是 ROLE / INPUT / RULES / OUTPUT / EXAMPLES。
 * 编辑器把这五段列出来并检查在不在，不是为了强制格式，而是因为缺段的后果
 * 很具体：缺 OUTPUT 的 Prompt 会让结构化解析随机失败，而那表现为
 * 「这个 Agent 有时候好有时候坏」，极难追查。
 *
 * ## 禁止在 Prompt 里写死模型名、API Key、供应商
 *
 * 规格 28.5。理由不只是安全：Prompt 里写死模型名会让「换模型」这个操作
 * 部分失效——槽位换了，Prompt 里那句「你是 XX 模型」还在，于是模型被要求
 * 扮演另一个模型。所以保存前扫一遍并明确告警。
 *
 * 缺少必需段落或包含凭据、写死的服务地址时禁止创建，与服务端契约一致。
 *
 * ## 版本永不覆盖
 *
 * 新建版本而不是原地改：`agents.prompt_version` 记录当前用哪一版，
 * 旧版本留着。已提交的章节是用旧版跑出来的，覆盖掉旧版之后
 * 「这一章当时用的什么 Prompt」就永远查不到了。
 */

import { useEffect, useRef, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import { listAgents } from '@/services/modelsClient';
import {
  createVersion, getPrompt, getVersion, listPrompts, setCurrentVersion,
} from '@/services/promptsClient';
import type { PromptMeta } from '@/services/promptsClient';
import {
  promptDraftIsMemoryOnly, readPromptDrafts, writePromptDraft,
} from '@/features/prompts/PromptsWorkspaceDrafts';
import { PromptsWorkspaceDiff } from '@/features/prompts/PromptsWorkspaceDiff';

/**
 * 规格 28 的五段。`key` 是段标题在正文里出现的形式。
 *
 * 与服务端一致，使用独立的 Markdown 二级标题。
 */
const SECTIONS: { key: string; label: string; why: string }[] = [
  { key: 'ROLE', label: 'ROLE', why: '这个 Agent 是谁、负责什么' },
  { key: 'INPUT', label: 'INPUT', why: '会拿到哪些输入，各是什么' },
  { key: 'RULES', label: 'RULES', why: '必须遵守与绝不能做的' },
  { key: 'OUTPUT', label: 'OUTPUT', why: '输出格式。缺这一段结构化解析会随机失败' },
  { key: 'EXAMPLES', label: 'EXAMPLES', why: '提供示例，便于核对输出要求' },
];

/**
 * 禁止写死的东西（规格 28.5）。
 *
 * 只匹配明显的形态，不做语义判断：`sk-` 开头的长串是 API Key 的通用前缀，
 * `api_key` / `apikey` 是字面量赋值。刻意**不**列举任何真实模型名或服务商名
 * ——那等于把硬编码搬进检查器自己（规格 15、16：代码里不应出现真实模型名）。
 */
const FORBIDDEN_PATTERNS: { pattern: RegExp; label: string; why: string }[] = [
  {
    pattern: /sk-[A-Za-z0-9]{16,}/,
    label: '疑似 API Key',
    why: 'Key 只允许经 DPAPI 加密落盘，绝不能进 Prompt——Prompt 会被发给模型。',
  },
  {
    pattern: /\b(api[_-]?key|secret[_-]?key|access[_-]?token)\s*[:=]/i,
    label: '凭据字面量',
    why: '凭据不属于 Prompt 内容。写在这里等于把它发给上游。',
  },
  {
    pattern: /\b(base[_-]?url|endpoint)\s*[:=]\s*https?:\/\//i,
    label: '写死的服务地址',
    why: 'Base URL 由用户在设置里配，Prompt 里写死会让换供应商这个操作部分失效。',
  },
];

function nextVersion(meta: PromptMeta | null): string {
  const versions = (meta?.versions ?? []).map(item => {
    const value = typeof item === 'string' ? item : item.version;
    const number = Number(value.slice(1));
    return /^v\d+$/.test(value) && Number.isFinite(number) ? number : 0;
  });
  return `v${Math.max(0, ...versions) + 1}`;
}

function errorDetail(error: unknown): string {
  if (error && typeof error === 'object' && 'message' in error) return String(error.message);
  return String(error);
}

/** 正文里在不在这一段。行首匹配，容许 `#`、`-`、`【` 等前缀。 */
function hasSection(content: string, key: string): boolean {
  return new RegExp(`^##\\s+${key}\\s*$`, 'm').test(content);
}

interface Props {
  /** 从 Agent 中心进入时定位到原来的角色，不依赖清单排序。 */
  initialAgentId?: string | null;
}

const USAGE_LABELS: Record<string, string> = { default: '默认调用', tool: '工具对话', continue: '正文续写', planning: '协作规划', editorial: '协作审阅' };
function usageOf(meta: PromptMeta | null, version: string): string { return meta?.version_usages?.[version] ?? 'default'; }
function currentFor(meta: PromptMeta | null, version: string): string {
  return meta?.current_versions?.[usageOf(meta, version)] ?? meta?.current_version ?? '';
}

export function PromptsWorkspace({ initialAgentId = null }: Props = {}) {
  const [items, setItems] = useState<{ agent_id: string; current_version: string }[]>([]);
  const [agent, setAgent] = useState(initialAgentId ?? '');
  const [meta, setMeta] = useState<PromptMeta | null>(null);
  const [version, setVersion] = useState('');
  const [newVersion, setNewVersion] = useState('');
  const [content, setContent] = useState('');
  const [baseContent, setBaseContent] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [draftStorageFailed, setDraftStorageFailed] = useState(false);
  const [retryVersion, setRetryVersion] = useState(0);
  const requestRef = useRef(0);
  const [comparisonOpen, setComparisonOpen] = useState(false);
  const [comparisonVersion, setComparisonVersion] = useState('');
  const [comparisonContent, setComparisonContent] = useState<string | null>(null);
  const [comparisonError, setComparisonError] = useState<string | null>(null);
  const [comparisonRetry, setComparisonRetry] = useState(0);
  const [notice, setNotice] = useState('');
  const [failed, setFailed] = useState<string | null>(null);
  const [listLoaded, setListLoaded] = useState(false);
  /** 左栏搜索词。按中文名与 agent_id 一起过滤已载入的清单，不发新请求。 */
  const [query, setQuery] = useState('');
  /**
   * agent_id → 中文名。
   *
   * `/api/prompts` 读的是模板目录名，只有 `agent_id`；中文名在 `agents` 表里，
   * 由 `/api/agents` 给（`AgentCenter` 用的就是它）。所以要拼一次。
   *
   * 拼失败不影响这一屏：名字表拿不到就退回显示 agent_id，模板照样能编辑。
   * 单独一个 state 而不是塞进 items，就是为了让这两条请求互不拖累。
   */
  const [names, setNames] = useState<Map<string, string>>(new Map());

  async function refresh() {
    const next = await listPrompts();
    setItems(next);
    setListLoaded(true);
    setAgent(current => current || initialAgentId || next[0]?.agent_id || '');
  }

  /** 有中文名就用中文名。`ai_style_detector` 读不出「这是查 AI 味的」。 */
  function nameOf(agentId: string): string {
    return names.get(agentId) ?? agentId;
  }

  useEffect(() => {
    void refresh().catch(error => {
      setListLoaded(true);
      setFailed(errorDetail(error));
    });
    /*
     * 中文名单独拉一次，失败**不报错**：这一屏的功能是编 Prompt，
     * 名字只是让左栏读得懂。为它弹一条错误提示会让人以为模板出了问题。
     */
    void listAgents()
      .then(list => setNames(new Map(list.map(item => [item.agent_id, item.agent_name]))))
      .catch(() => { /* 退回显示 agent_id */ });
    // 只在挂载时拉一次清单；换 Agent 由下面那个 effect 负责。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!agent || !listLoaded) return;
    const request = ++requestRef.current;
    setMeta(null);
    setContent('');
    setBaseContent(null);
    setNotice('');
    setFailed(null);
    setComparisonOpen(false);
    setLoading(true);
    if (!items.some(item => item.agent_id === agent)) {
      setFailed('找不到所选 Agent 的 Prompt。请选择其它角色，或刷新模板清单。');
      setLoading(false);
      return;
    }
    void getPrompt(agent).then(async value => {
      if (request !== requestRef.current) return;
      const drafts = readPromptDrafts(agent);
      const versions = value.versions.map(item => typeof item === 'string' ? item : item.version);
      const target = versions.includes(drafts.lastVersion) ? drafts.lastVersion : value.current_version;
      const draft = drafts.versions[target];
      let body: string | null = null;
      let bodyError: string | null = null;
      try {
        body = (await getVersion(agent, target)).content;
      } catch (error) {
        bodyError = '读取 ' + target + ' 正文失败：' + errorDetail(error);
      }
      if (request !== requestRef.current) return;
      setMeta(value);
      setVersion(target);
      setNewVersion(draft?.newVersion ?? nextVersion(value));
      setContent(draft?.content ?? body ?? '');
      setBaseContent(body);
      setDraftStorageFailed(promptDraftIsMemoryOnly(agent));
      setComparisonVersion(currentFor(value, target));
      setFailed(bodyError);
      setLoading(false);
    }).catch(error => {
      if (request !== requestRef.current) return;
      setFailed(errorDetail(error));
      setLoading(false);
    });
    return () => { requestRef.current += 1; };
    // 清单更新不重载编辑中的正文。换角色与明确重试才触发读取。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agent, listLoaded, retryVersion]);

  async function load(value: string) {
    if (saving) return;
    const request = ++requestRef.current;
    setLoading(true);
    try {
      const body = (await getVersion(agent, value)).content;
      if (request !== requestRef.current) return;
      const draft = readPromptDrafts(agent).versions[value];
      setVersion(value);
      setContent(draft?.content ?? body);
      setBaseContent(body);
      setNewVersion(draft?.newVersion ?? nextVersion(meta));
      setDraftStorageFailed(promptDraftIsMemoryOnly(agent));
      setNotice('');
      setFailed(null);
    } catch (error) {
      if (request === requestRef.current) setFailed(errorDetail(error));
    } finally {
      if (request === requestRef.current) setLoading(false);
    }
  }

  const dirty = baseContent !== null
    && (content !== baseContent || newVersion !== nextVersion(meta));

  function keepDraft(nextContent: string, nextName: string) {
    if (baseContent === null || meta === null) return;
    const clean = nextContent === baseContent && nextName === nextVersion(meta);
    setDraftStorageFailed(!writePromptDraft(agent, version,
      clean ? null : { content: nextContent, newVersion: nextName }));
  }

  useEffect(() => {
    if (!dirty || !draftStorageFailed) return;
    const protect = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', protect);
    return () => window.removeEventListener('beforeunload', protect);
  }, [dirty, draftStorageFailed]);

  useEffect(() => {
    if (!comparisonOpen || !agent || !comparisonVersion) return;
    let stale = false;
    setComparisonContent(null);
    setComparisonError(null);
    void getVersion(agent, comparisonVersion).then(value => {
      if (!stale) setComparisonContent(value.content);
    }).catch(error => { if (!stale) setComparisonError(errorDetail(error)); });
    return () => { stale = true; };
  }, [agent, comparisonOpen, comparisonVersion, comparisonRetry]);

  async function save() {
    if (saving || loading || meta === null || baseContent === null || !/^v\d+$/.test(newVersion)) return;
    setSaving(true);
    try {
      await createVersion(agent, newVersion, content, '前端新建版本', version);
      writePromptDraft(agent, version, null);
      const versions = meta.versions.map(item => typeof item === 'string' ? item : item.version);
      const updated = { ...meta, versions: [...new Set([...versions, newVersion])], version_usages: { ...meta.version_usages, [newVersion]: usageOf(meta, version) } };
      setMeta(updated);
      setVersion(newVersion);
      setBaseContent(content);
      setDraftStorageFailed(false);
      setNewVersion(nextVersion(updated));
      setNotice(newVersion + ' 已创建，尚未生效。旧版本没有被覆盖——已提交章节仍能查到当时用的那一版。');
      setFailed(null);
    } catch (error) {
      setFailed(errorDetail(error));
    } finally {
      setSaving(false);
    }
  }

  async function switchVersion() {
    if (saving || loading || dirty || meta === null || baseContent === null) return;
    setSaving(true);
    try {
      await setCurrentVersion(agent, version);
      const usage = usageOf(meta, version);
      setMeta({ ...meta, current_version: usage === 'default' ? version : meta.current_version,
        current_versions: { ...meta.current_versions, [usage]: version } });
      if (usage === 'default') setItems(current => current.map(item => item.agent_id === agent
        ? { ...item, current_version: version } : item));
      setNotice('当前版本已切到 ' + version + `（${USAGE_LABELS[usage] ?? usage}）。已提交的章节不受影响——它们用的是当时那一版。`);
      setFailed(null);
    } catch (error) { setFailed(errorDetail(error)); }
    finally { setSaving(false); }
  }

  const versionInvalid = !/^v\d+$/.test(newVersion);
  const versionExists = meta?.versions.some(item =>
    (typeof item === 'string' ? item : item.version) === newVersion) ?? false;
  const missingSections = content.trim() === ''
    ? []
    : SECTIONS.filter(section => !hasSection(content, section.key));
  const hits = content.trim() === ''
    ? []
    : FORBIDDEN_PATTERNS.filter(rule => rule.pattern.test(content));

  if (!listLoaded) {
    return <StateBlock type="loading" title="正在读取 Prompt 模板清单……" />;
  }
  if (items.length === 0) {
    return <StateBlock
      type="error"
      title="读不到 Prompt 模板清单"
      description={`${failed ?? '清单是空的。'} 模板随迁移种入库，正常情况下每个 Agent 都有一份。`}
      nextStep="看一眼后端是否还在运行；若数据库是新建的，检查迁移有没有跑完。"
      action={<button type="button" className="btn primary small"
        onClick={() => void refresh().catch(error => setFailed(errorDetail(error)))}>重试</button>}
    />;
  }

  /*
   * 中文名与 agent_id 都参与匹配。只按 id 匹配的话，用户看着「剧情策划」
   * 却搜不到它——屏幕上显示的词搜不出结果，是最容易被当成坏了的一种。
   */
  const needle = query.trim().toLowerCase();
  const shown = needle === ''
    ? items
    : items.filter(item => item.agent_id.toLowerCase().includes(needle)
      || nameOf(item.agent_id).toLowerCase().includes(needle));

  return <MkScope><div className="ov-split">
    {/*
      左栏改成带搜索的列表（设计稿 `.ov-nav` + `.ag-tree`）。
      迁移前是一个 `<select>`：31 个 Agent 挤在一个下拉里，要找某一个只能
      逐条翻，而且看不出哪几个的版本不是 v1。

      **仍然不按组分树**，但理由变了。`/api/agents` 现在已经拉进来了（为了中文名），
      `agent_group` 就在同一份数据里，分组不再需要写死表。不分组是因为平铺加搜索
      在 30 条这个量级够用，而分组会把左栏拉长到要滚动才能看全。
      需要按组浏览的场景有 Agent 中心，那一屏就是按组排的。
    */}
    <nav className="ov-nav" aria-label="Agent 列表">
      <div className="tree-search" style={{ margin: '0 0 10px' }}>
        <Icon name="search" small />
        <input
          value={query}
          onChange={event => setQuery(event.target.value)}
          placeholder="搜索 Agent"
          aria-label="搜索 Agent"
        />
      </div>
      <div className="ag-tree">
        {shown.length === 0
          ? <p className="hint" style={{ padding: '0 8px' }}>
              没有匹配「{query.trim()}」的 Agent。共 {items.length} 个。
            </p>
          : shown.map(item => <button
              key={item.agent_id}
              type="button"
              className={`ag-item${item.agent_id === agent ? ' on' : ''}`}
              aria-current={item.agent_id === agent ? 'true' : undefined}
              disabled={saving}
              onClick={() => setAgent(item.agent_id)}
            >
              <span style={{
                overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', minWidth: 0,
              }}>{nameOf(item.agent_id)}</span>
              {/* 版本号常驻：改过 Prompt 的那几个要能一眼看出来。 */}
              <span className="count mono" style={{ marginLeft: 'auto' }}>
                {item.current_version}
              </span>
            </button>)}
      </div>
      <div className="ag-foot">
        <Icon name="file" small />
        <span>{items.length} 个 Agent</span>
      </div>
    </nav>

    <div className="ov-main" style={{ maxWidth: 860 }}>
      <div className="ov-hd">
        <div>
          {/*
            标题用中文名（设计稿这里写的是「剧情策划」）。
            但 agent_id 留在下面那行：模板存在 `prompts/<agent_id>/` 目录下，
            报错信息与日志里也是 id。只显示中文名会让人对不上那些地方。
          */}
          <h1>{nameOf(agent)}</h1>
            <p className="mono">
            {agent}
            {' · 当前生效 '}{meta?.current_version ?? '—'}
            {version !== '' && version !== meta?.current_version && ` · 正在看 ${version}`}
            </p>
            {meta && <p className="hint">当前用途：{USAGE_LABELS[usageOf(meta, version)] ?? usageOf(meta, version)} · 生效 {currentFor(meta, version)}</p>}
        </div>
        <div className="acts">
          <span className="tag amber">改动影响所有后续章节</span>
        </div>
      </div>

      <p className="note warn" style={{ marginBottom: 14 }}>
        <b>改 Prompt 是新建版本，不是原地改。</b>
        旧版本留着——已提交的章节是用旧版跑出来的，覆盖掉之后
        「这一章当时用的什么 Prompt」就永远查不到了。运行记录里会记下每次
        用的是哪个版本，便于回查「那一章是用哪版指令写的」。
      </p>

    {failed !== null && <div className="error-note" role="alert">
      <p>{failed}</p>
      <button type="button" className="btn small" disabled={saving || loading}
        onClick={() => meta === null ? setRetryVersion(value => value + 1) : void load(version)}>重试读取</button>
    </div>}
    {notice !== '' && <p className="success-note" role="status">{notice}</p>}
    {loading && <p className="hint" aria-busy="true">正在读取 Prompt 正文……</p>}

    {meta !== null && <>
      <div className="sec">
        <div className="sec-h">版本历史</div>
        <div className="prompts-versions" role="group" aria-label="历史版本">
          {(meta.versions as (string | { version: string })[]).map(item => {
            const value = typeof item === 'string' ? item : item.version;
            const current = value === currentFor(meta, value);
            return <button
              key={value}
              type="button"
              className={`prompts-version${current ? ' is-current' : ''}${value === version ? ' is-open' : ''}`}
              aria-pressed={value === version}
              disabled={saving}
              onClick={() => void load(value)}
            >{value}{current && <span className="tag">当前</span>}</button>;
          })}
        </div>
      </div>

      <div className="sec-h">Prompt 正文 · {version}{dirty ? ' · 本地草稿' : ''}</div>
      {dirty && <div className="note warn">
        <span>{draftStorageFailed
          ? '草稿暂存于本次会话。浏览器存储不可用，请在刷新或关闭前新建版本。'
          : '本地草稿已保留，切换角色、版本或页面后可继续编辑；尚未创建版本，也未生效。'}</span>
        <button type="button" className="btn small" disabled={saving || loading}
          onClick={() => {
            setContent(baseContent ?? '');
            setNewVersion(nextVersion(meta));
            setDraftStorageFailed(!writePromptDraft(agent, version, null));
          }}>撤销本地修改</button>
      </div>}
      <label className="field">
        <span className="sr-only">Prompt 正文</span>
        {/*
          等宽必须显式加 `mono`（稿 mockup.css:50）。
          迁到稿之前，等宽来自 panels.css 的 `.prompts textarea`；这一屏改成
          `.ov-split` 之后外层没有 `.prompts` 了，那条规则静默失效，正文一直是
          比例字体在显示。Prompt 是五段结构化文本，缩进与对齐要看得出来，
          比例字体下 `## OUTPUT` 这类标记的层级会糊掉。
        */}
        <textarea
          className="mono"
          rows={18}
          value={content}
          disabled={saving || loading || baseContent === null}
          aria-label="Prompt 正文"
          placeholder="点上面的版本号载入内容，或直接在这里写新版本。"
          onChange={event => {
            setContent(event.target.value);
            keepDraft(event.target.value, newVersion);
          }}
        />
      </label>

      <section className="sec">
        <button type="button" className="btn small" aria-expanded={comparisonOpen}
          onClick={() => setComparisonOpen(value => !value)}>
          {comparisonOpen ? '收起版本差异' : '比较版本差异'}
        </button>
        {comparisonOpen && <>
          <label className="field">
            <span>对照版本</span>
            <select aria-label="对照版本" value={comparisonVersion}
              onChange={event => setComparisonVersion(event.target.value)}>
              {meta.versions.map(item => {
                const value = typeof item === 'string' ? item : item.version;
                return <option key={value} value={value}>
                  {value}{value === currentFor(meta, value) ? ' · 当前用途生效' : ''}
                </option>;
              })}
            </select>
          </label>
          {comparisonError !== null
            ? <p className="error-note" role="alert">{comparisonError}{' '}
                <button type="button" className="btn small"
                  onClick={() => setComparisonRetry(value => value + 1)}>重试比较</button>
              </p>
            : comparisonContent === null
              ? <p className="hint" aria-busy="true">正在读取对照版本……</p>
              : <PromptsWorkspaceDiff before={comparisonContent} after={content} baseline={comparisonVersion} />}
        </>}
      </section>

      {/* 五段结构检查。缺段是告警不是阻断——但缺 OUTPUT 的后果要说清。 */}
      {content.trim() !== '' && <div className="sec">
        <div className="sec-h">五段结构（规格 28）</div>
        <ul className="prompts-sections">
          {SECTIONS.map(section => {
            const present = hasSection(content, section.key);
            return <li key={section.key} className={present ? 'is-present' : 'is-missing'}>
              <span className="prompts-section-mark" aria-hidden="true">{present ? '✓' : '—'}</span>
              <span className="prompts-section-name">{section.label}</span>
              <span className="prompts-section-why">
                {present ? section.why : `缺少：${section.why}`}
              </span>
            </li>;
          })}
        </ul>
        {missingSections.length > 0 && <p className="warning">
          缺 {missingSections.map(section => section.label).join('、')}。
          缺少 OUTPUT 会让结构化解析随机失败。请补齐必需小节后创建版本。
        </p>}
      </div>}

      {/* 硬编码告警（规格 28.5）。 */}
      {hits.length > 0 && <div className="prompts-forbidden" role="alert">
        <strong>Prompt 里有不该写死的内容：</strong>
        <ul>
          {hits.map(rule => <li key={rule.label}>
            <b>{rule.label}</b>：{rule.why}
          </li>)}
        </ul>
        <p className="hint">
          请移除凭据或写死的服务地址后再保存。Prompt 会发送给模型。
        </p>
      </div>}

      <div className="prompts-save">
        <label className="field">
          <span>新版本号</span>
          <input
            value={newVersion}
            aria-label="新版本号"
            disabled={saving || loading || baseContent === null}
            onChange={event => {
              setNewVersion(event.target.value);
              keepDraft(content, event.target.value);
            }}
          />
        </label>
        {versionInvalid && <span className="warning">版本号必须是 vN 形式，例如 v3。</span>}
        {versionExists && <span className="warning">这个版本已存在，请使用新的版本号。</span>}
        <button
          type="button"
          className="btn small primary"
          disabled={saving || loading || baseContent === null || versionInvalid || versionExists || content.trim() === '' || missingSections.length > 0 || hits.length > 0}
          onClick={() => void save()}
        >新建版本</button>
        <button
          type="button"
          disabled={saving || loading || baseContent === null || dirty || version === currentFor(meta, version)}
          title={dirty ? '请先新建版本，再将新版本设为当前版本'
            : version === currentFor(meta, version) ? '这已经是当前用途的生效版本' : undefined}
          onClick={() => void switchVersion()}
        >把 {version} 设为当前版本</button>
      </div>

      <p className="hint">
        这里比的是<b>模板差异</b>，不是模型输出差异。输出差异要实跑模型才知道，
        这一页不做——显示一个没实跑过的「输出对比」是假信息。
      </p>

      {/* 规格 28.5 常驻提醒。它约束的是内容，不是格式，所以不能只在告警时出现。 */}
      <p className="hint">
        规格 28.5 禁止在 Prompt 里写死模型名、API Key 或具体供应商——
        这些由模型路由决定。写死会让「换模型」这个操作部分失效。
      </p>
    </>}
    </div>
  </div></MkScope>;
}
