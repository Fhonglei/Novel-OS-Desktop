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
 * 检查是**告警而非阻断**：模式匹配必然有误判（一段例文里合理地提到某个
 * 服务商名字），阻断会让用户无法保存一个正确的 Prompt。
 *
 * ## 版本永不覆盖
 *
 * 新建版本而不是原地改：`agents.prompt_version` 记录当前用哪一版，
 * 旧版本留着。已提交的章节是用旧版跑出来的，覆盖掉旧版之后
 * 「这一章当时用的什么 Prompt」就永远查不到了。
 */

import { useEffect, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import { listAgents } from '@/services/modelsClient';
import {
  createVersion, getPrompt, getVersion, listPrompts, setCurrentVersion,
} from '@/services/promptsClient';
import type { PromptMeta } from '@/services/promptsClient';

/**
 * 规格 28 的五段。`key` 是段标题在正文里出现的形式。
 *
 * 匹配放宽到「行首出现段名」：模板里既有 `## ROLE` 也有 `ROLE:` 两种写法，
 * 收紧到某一种会把另一种误报成缺段。
 */
const SECTIONS: { key: string; label: string; why: string }[] = [
  { key: 'ROLE', label: 'ROLE', why: '这个 Agent 是谁、负责什么' },
  { key: 'INPUT', label: 'INPUT', why: '会拿到哪些输入，各是什么' },
  { key: 'RULES', label: 'RULES', why: '必须遵守与绝不能做的' },
  { key: 'OUTPUT', label: 'OUTPUT', why: '输出格式。缺这一段结构化解析会随机失败' },
  { key: 'EXAMPLES', label: 'EXAMPLES', why: '一两个示例。可选，但缺了输出稳定性下降' },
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
  return new RegExp(`^[\\s#\\-*【\\[]*${key}\\b`, 'im').test(content);
}

export function PromptsWorkspace() {
  const [items, setItems] = useState<{ agent_id: string; current_version: string }[]>([]);
  const [agent, setAgent] = useState('');
  const [meta, setMeta] = useState<PromptMeta | null>(null);
  const [version, setVersion] = useState('');
  const [newVersion, setNewVersion] = useState('');
  const [content, setContent] = useState('');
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
    if (!agent && next[0]) setAgent(next[0].agent_id);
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
    if (!agent) return;
    let stale = false;
    void getPrompt(agent).then(async value => {
      if (stale) return;
      setMeta(value);
      setVersion(value.current_version);
      setNewVersion(nextVersion(value));
      setNotice('');
      setFailed(null);
      /*
       * 顺手把当前版本的正文读进来，不让用户先点一下版本号。
       *
       * 此前这里是 `setContent('')`：切到一个 Agent，正文框是空的，
       * 五段结构检查（ROLE/INPUT/RULES/OUTPUT）也因为 `content === ''` 全部不显示
       * ——那一屏最重要的两样东西都要再点一次才出现。设计稿 `#scrPrompts`
       * 打开就是有正文、有五段标记的。
       *
       * `stale` 挡住的是快速连点左栏：晚回来的响应会把后选的那个 Agent 的正文
       * 覆盖成先选的那个，而屏幕标题显示的是后选的——正文和标题对不上。
       */
      try {
        const body = await getVersion(agent, value.current_version);
        if (!stale) setContent(body.content);
      } catch {
        /*
         * 正文读不到不清空、也不报错：元数据已经在了，版本号列表能用，
         * 用户点某个版本号仍会重试。这里弹错误只会盖住那条可用的路。
         */
        if (!stale) setContent('');
      }
    }).catch(error => { if (!stale) setFailed(errorDetail(error)); });
    return () => { stale = true; };
  }, [agent]);

  async function load(value: string) {
    setVersion(value);
    try {
      setContent((await getVersion(agent, value)).content);
      setFailed(null);
    } catch (error) {
      setFailed(errorDetail(error));
    }
  }

  async function save() {
    if (!/^v\d+$/.test(newVersion)) return;
    try {
      await createVersion(agent, newVersion, content, '前端新建版本');
      setNotice(`${newVersion} 已创建。旧版本没有被覆盖——已提交章节仍能查到当时用的那一版。`);
      await refresh();
      const updated = await getPrompt(agent);
      setMeta(updated);
      setVersion(newVersion);
      setNewVersion(nextVersion(updated));
      setFailed(null);
    } catch (error) {
      setFailed(errorDetail(error));
    }
  }

  async function switchVersion() {
    try {
      await setCurrentVersion(agent, version);
      setNotice(`当前版本已切到 ${version}。已提交的章节不受影响——它们用的是当时那一版。`);
      await refresh();
      setFailed(null);
    } catch (error) { setFailed(errorDetail(error)); }
  }

  const versionInvalid = !/^v\d+$/.test(newVersion);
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
      action={<button type="button" className="btn primary small" onClick={() => void refresh()}>重试</button>}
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
            {' · 当前 '}{meta?.current_version ?? '—'}
            {version !== '' && version !== meta?.current_version && ` · 正在看 ${version}`}
          </p>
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

    {failed !== null && <p className="error-note" role="alert">{failed}</p>}
    {notice !== '' && <p className="success-note" role="status">{notice}</p>}

    {meta !== null && <>
      <div className="sec">
        <div className="sec-h">版本历史</div>
        <div className="prompts-versions" role="group" aria-label="历史版本">
          {(meta.versions as (string | { version: string })[]).map(item => {
            const value = typeof item === 'string' ? item : item.version;
            const current = value === meta.current_version;
            return <button
              key={value}
              type="button"
              className={`prompts-version${current ? ' is-current' : ''}${value === version ? ' is-open' : ''}`}
              aria-pressed={value === version}
              onClick={() => void load(value)}
            >{value}{current && <span className="tag">当前</span>}</button>;
          })}
        </div>
      </div>

      <div className="sec-h">Prompt 正文</div>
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
          aria-label="Prompt 正文"
          placeholder="点上面的版本号载入内容，或直接在这里写新版本。"
          onChange={event => setContent(event.target.value)}
        />
      </label>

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
          这不阻止保存——但缺 OUTPUT 的 Prompt 会让结构化解析随机失败，
          表现为「这个 Agent 有时候好有时候坏」，极难追查。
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
          这是告警不是阻断——模式匹配会误判（例文里合理地提到某个名字也会命中）。
          确认无误可以照常保存。
        </p>
      </div>}

      <div className="prompts-save">
        <label className="field">
          <span>新版本号</span>
          <input
            value={newVersion}
            aria-label="新版本号"
            onChange={event => setNewVersion(event.target.value)}
          />
        </label>
        {versionInvalid && <span className="warning">版本号必须是 vN 形式，例如 v3。</span>}
        <button
          type="button"
          className="btn small primary"
          disabled={versionInvalid || content.trim() === ''}
          onClick={() => void save()}
        >新建版本</button>
        <button
          type="button"
          disabled={version === meta.current_version}
          title={version === meta.current_version ? '这已经是当前版本' : undefined}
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
