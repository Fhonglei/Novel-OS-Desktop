/**
 * 检索测试（交接文档阶段 6，mockup `#ovKbTest`）。
 *
 * ## 为什么这个功能必须存在
 *
 * 「已导入」不等于「能检索到」：中间隔着切块、embedding、向量索引三步，
 * 每一步都可能静默失败。状态灯只能说明「配置看起来对」，证明不了链路通了。
 *
 * 这与规格 25.1.1 第 4 条（连接测试必须真发一次最小请求并断言响应有内容）
 * 是同一条精神：**真发一次检索**，而不是只看状态。
 *
 * ## 三种结果不能合成一句「没有结果」
 *
 * | 结果 | 含义 | 下一步 |
 * |---|---|---|
 * | 没开 | embedding 槽位未绑定 | 去绑模型 |
 * | 跑通但零命中 | 索引里没有相关内容 | 换查询词，或先导资料建索引 |
 * | 命中 N 条 | 链路通了 | 看片段判断结果是否合理 |
 *
 * 合成一句会让用户在错误的方向上排查很久。
 */

import { useEffect, useRef, useState } from 'react';

import { StateBlock } from '@/components/StateBlock';
import { KnowledgeReferenceActions } from '@/features/knowledge/KnowledgeOriginal';
import { searchKnowledge } from '@/services/knowledgeClient';
import type { KnowledgeLibrary, KnowledgeReference, KnowledgeReferenceTarget, KnowledgeSearchHit, KnowledgeSearchResult } from '@/types/knowledge';

/**
 * 派生条目类型的中文名。未知值原样显示。
 *
 * 这些键必须与后端实际发来的 `source_type` 逐字一致，也就是
 * `vector_outbox` 的 CHECK 那四个（`chapter` / `bible_asset` / `lorebook` /
 * `summary`）加上知识库自己的 `knowledge_chunk` —— 五个值，没有别的。
 *
 * 原先这里写的是 `chapter_summary` / `volume_summary` / `chapter_content`，
 * 三个键后端一个都不发；反过来后端真会发的四个又都没有条目。表现是检索结果
 * 里类型标签显示成英文标识符，而「未知值原样显示」这条兜底让它看起来像是
 * 故意的，所以一直没人发现。
 */
const SOURCE_TYPE_LABEL: Record<string, string> = {
  knowledge_chunk: '知识库切块',
  chapter: '章节正文',
  // 摘要与正文分开列：命中摘要说明「这一章讲了什么」对得上，命中正文说明
  // 原话对得上。排查检索质量时这两者要分得开。
  summary: '章节摘要',
  bible_asset: '设定',
  lorebook: 'Lorebook',
};

interface Props {
  projectId: string;
  /** 语义检索是否可用。不可用时输入框仍保留在位，只是禁用（阶段 10 的口径）。 */
  semanticEnabled: boolean;
  /** 不可用的原因，由 overview 给出。 */
  degradedReason: string | null;
  /**
   * 可选的检索范围。
   *
   * 传空数组或不传 = 用各库自己的检索开关（后端的默认范围）。
   */
  libraries?: KnowledgeLibrary[] | undefined;
  /** 去绑 embedding 模型。不传就不渲染那个按钮。 */
  onOpenModelSettings?: (() => void) | undefined;
  onOpenDocument?: ((hit: KnowledgeSearchHit) => void) | undefined;
  onReference?: ((reference: KnowledgeReference, target: KnowledgeReferenceTarget) => void) | undefined;
  canReferenceChapter?: boolean | undefined;
  activeLibraryId?: string | null | undefined;
}

export function RetrievalTest({
  projectId, semanticEnabled, degradedReason, libraries, onOpenModelSettings,
  onOpenDocument, onReference, canReferenceChapter = false, activeLibraryId = null,
}: Props) {
  const [query, setQuery] = useState('');
  const [result, setResult] = useState<KnowledgeSearchResult | null>(null);
  const [running, setRunning] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  /**
   * 限定在哪一个库里搜。null = 按各库的开关（默认范围）。
   *
   * 只让选一个而不是多选：这是个**测试**，用途是「验证这个库的资料能不能
   * 被检索到」。多选的结果里各库混在一起，恰恰答不出那个问题。
   */
  const [scope, setScope] = useState<string | null>(null);
  const requestVersion = useRef(0);

  useEffect(() => {
    requestVersion.current += 1;
    setResult(null); setFailed(null); setRunning(false); setScope(activeLibraryId);
    return () => { requestVersion.current += 1; };
  }, [projectId, activeLibraryId]);

  async function run() {
    if (query.trim() === '' || running || !semanticEnabled) return;
    const version = ++requestVersion.current;
    setRunning(true);
    setFailed(null);
    try {
      const next = await searchKnowledge(
        projectId, query.trim(), 5, scope === null ? undefined : [scope],
      );
      if (requestVersion.current === version) setResult(next);
    } catch (caught) {
      if (requestVersion.current !== version) return;
      setResult(null);
      setFailed(caught instanceof Error ? caught.message : '检索测试请求失败。');
    } finally {
      if (requestVersion.current === version) setRunning(false);
    }
  }

  const options = libraries ?? [];
  /** 选中的那个库现在关着检索开关吗。要提示：显式指定时后端不看开关。 */
  const scopedLibrary = options.find(item => item.library_id === scope) ?? null;

  return <section className="kb-test">
    <h4>查找资料</h4>
    <p className="hint">
      用一句话查找相关片段，打开原文核对后，可引用到对话。
    </p>

    <div className="kb-test-bar">
      <label className="field">
        <span className="sr-only">检索查询词</span>
        <input
          value={query}
          placeholder="例如：主角的师父是谁"
          /*
            未绑定时禁用但保留在位（不隐藏）：隐藏会让布局跳动，
            而且用户会以为这个功能不存在（规格 18.5）。
          */
          disabled={!semanticEnabled || running}
          aria-label="检索查询词"
          onChange={event => setQuery(event.target.value)}
          onKeyDown={event => { if (event.key === 'Enter') void run(); }}
        />
      </label>
      {/* 范围选择只在真有多个库时出现：一个库时那个下拉只有一个选项，是噪音。 */}
      {options.length > 1 && <label className="field">
        <span className="sr-only">检索范围</span>
        <select
          value={scope ?? ''}
          aria-label="检索范围"
          disabled={!semanticEnabled || running}
          onChange={event => { setScope(event.target.value === '' ? null : event.target.value); setResult(null); }}
        >
          <option value="">全部启用库</option>
          {options.map(item => (
            <option key={item.library_id} value={item.library_id}>
              只搜「{item.name}」
            </option>
          ))}
        </select>
      </label>}
      <button
        type="button"
        className="btn primary small"
        disabled={!semanticEnabled || running || query.trim() === ''}
        title={semanticEnabled ? undefined : '需要先绑定 embedding 槽位'}
        onClick={() => void run()}
      >{running ? '检索中…' : '开始检索'}</button>
    </div>

    {/*
      显式指定一个关着开关的库时要说明它照样会搜。
      不说的话用户会以为「开关是关的所以这次也搜不到」，于是把这次结果
      解读成「资料没进索引」——而实际上这次真的搜了那个库。
    */}
    {scopedLibrary !== null && !scopedLibrary.retrieval_enabled && <p className="hint">
      「{scopedLibrary.name}」的检索开关是关着的，但你在这里指定了它，
      所以这次<b>会</b>搜它。开关管的是不指定范围时的默认行为。
    </p>}

    {/*
      未绑定时说明为什么不能测、去哪配，并明确「不影响什么」——
      整个知识库不该因此显示成坏了（阶段 6 的验收项）。
    */}
    {!semanticEnabled && <StateBlock
      size="mini"
      type="first"
      title="语义检索还没启用，所以测不了"
      description={degradedReason ?? '向量检索能力还没绑定 embedding 模型。'}
      nextStep="仍可导入、按分类浏览和打开原文；按语义查找需要先配置检索模型。"
      action={onOpenModelSettings !== undefined
        ? <button type="button" className="btn primary small" onClick={onOpenModelSettings}>
            去绑定 embedding 模型
          </button>
        : undefined}
    />}

    {failed !== null && <StateBlock
      size="mini"
      type="error"
      title="检索测试请求失败"
      description={`${failed} 资料与索引都没有被改动。`}
      nextStep="可以直接重试。"
      action={<button type="button" className="btn primary small" onClick={() => void run()}>重试</button>}
    />}

    {result !== null && <div className="kb-test-result">
      <p className={`kb-test-verdict ${result.available ? 'is-ok' : 'is-off'}`} role="status">
        {result.message}
      </p>

      {result.available && result.hits.length > 0 && <ul className="kb-hits">
        {result.hits.map(hit => <li className="kb-hit" key={`${hit.source_type}-${hit.source_id}`}>
          <span className="kb-hit-head">
            <strong>{hit.title ?? '相关片段'}</strong>
            <span className="kb-hit-type">
              {SOURCE_TYPE_LABEL[hit.source_type] ?? hit.source_type}
            </span>
          </span>
          {(hit.library_name || hit.chunk_seq !== null && hit.chunk_seq !== undefined) && <p className="hint">
            {hit.library_name}{hit.chunk_seq !== null && hit.chunk_seq !== undefined ? ` · 片段 ${hit.chunk_seq}` : ''}
          </p>}
          <p className="kb-hit-snippet">{hit.snippet}</p>
          {hit.source_url && <p className="kb-source-line">出处：{hit.source_url}</p>}
          <div className="kb-hit-actions">
            {hit.document_id && onOpenDocument && <button
              type="button" className="btn small" onClick={() => onOpenDocument(hit)}
            >打开原文</button>}
            <KnowledgeReferenceActions
              reference={{ title: hit.title ?? SOURCE_TYPE_LABEL[hit.source_type] ?? '检索片段',
                text: hit.snippet, source_type: hit.source_type, source_id: hit.source_id,
                document_id: hit.document_id ?? undefined, source_url: hit.source_url }}
              canReferenceChapter={canReferenceChapter}
              onReference={onReference}
            />
          </div>
          <details className="kb-search-details">
            <summary>检索细节</summary>
            <p className="hint" title={`原始距离 ${hit.distance}`}>排序参考值 {hit.relevance.toFixed(3)} · 距离 {hit.distance}，仅用于排序，不代表准确率。</p>
            <code className="kb-hit-id">{hit.source_id}</code>
          </details>
        </li>)}
      </ul>}

      {/*
        这一句是最高原则 17 在这一屏的落点：检索命中不等于这些内容成了设定。
        检索测试恰恰是用户最容易产生这个误解的地方——他刚看到 AI「找到」了内容。
      */}
      {/*
        这次覆盖了哪几个库要写出来。零命中时这一行是最有用的信息：
        用户第一个要排除的猜测是「是不是范围里根本没有我要找的那个库」。
      */}
      {/*
        冒号只看有没有库名要列，不看 options 有没有传：没传 libraries 时
        名字降级成 library_id，那也是要列出来的内容。按 options 判断会拼出
        「5 个库novel、character」——少一个冒号，看起来像文案写坏了。
      */}
      {result.available && <p className="hint">
        这次检索覆盖了 {result.searched_library_ids.length} 个库
        {result.searched_library_ids.length > 0 && '：'}
        {result.searched_library_ids
          .map(id => options.find(item => item.library_id === id)?.name ?? id)
          .join('、')}
        。
      </p>}

      {result.available && result.hits.length > 0 && <p className="hint">
        这些是<b>知识库资料</b>，被检索到<b>不会</b>成为本作的设定，也不会改动 Canon。
      </p>}
    </div>}
  </section>;
}
