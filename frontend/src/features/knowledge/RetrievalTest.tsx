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

import { useState } from 'react';

import { StateBlock } from '@/components/StateBlock';
import { searchKnowledge } from '@/services/knowledgeClient';
import type { KnowledgeSearchResult } from '@/types/knowledge';

/** 派生条目类型的中文名。来自后端 `source_type`，未知值原样显示。 */
const SOURCE_TYPE_LABEL: Record<string, string> = {
  knowledge_chunk: '知识库切块',
  chapter_summary: '章节摘要',
  volume_summary: '卷摘要',
  chapter_content: '章节正文',
};

interface Props {
  projectId: string;
  /** 语义检索是否可用。不可用时输入框仍保留在位，只是禁用（阶段 10 的口径）。 */
  semanticEnabled: boolean;
  /** 不可用的原因，由 overview 给出。 */
  degradedReason: string | null;
  /** 去绑 embedding 模型。不传就不渲染那个按钮。 */
  onOpenModelSettings?: (() => void) | undefined;
}

export function RetrievalTest({
  projectId, semanticEnabled, degradedReason, onOpenModelSettings,
}: Props) {
  const [query, setQuery] = useState('');
  const [result, setResult] = useState<KnowledgeSearchResult | null>(null);
  const [running, setRunning] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);

  async function run() {
    if (query.trim() === '') return;
    setRunning(true);
    setFailed(null);
    try {
      setResult(await searchKnowledge(projectId, query.trim()));
    } catch (caught) {
      setResult(null);
      setFailed(caught instanceof Error ? caught.message : '检索测试请求失败。');
    } finally {
      setRunning(false);
    }
  }

  return <section className="kb-test">
    <h4>检索测试</h4>
    <p className="hint">
      拿一句查询词<b>真发一次检索</b>，看看 AI 现在能不能从知识库里找到东西。
      「已导入」不等于「能检索到」——中间还隔着切块、embedding、向量索引三步。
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
      <button
        type="button"
        className="btn primary small"
        disabled={!semanticEnabled || running || query.trim() === ''}
        title={semanticEnabled ? undefined : '需要先绑定 embedding 槽位'}
        onClick={() => void run()}
      >{running ? '检索中…' : '开始检索'}</button>
    </div>

    {/*
      未绑定时说明为什么不能测、去哪配，并明确「不影响什么」——
      整个知识库不该因此显示成坏了（阶段 6 的验收项）。
    */}
    {!semanticEnabled && <StateBlock
      size="mini"
      type="first"
      title="语义检索还没启用，所以测不了"
      description={degradedReason ?? '向量检索能力还没绑定 embedding 模型。'}
      nextStep="导入资料、按标签检索、全文检索都不受影响。只有「按语义找相关资料」这一项需要 embedding。"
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
            <span className="kb-hit-type">
              {SOURCE_TYPE_LABEL[hit.source_type] ?? hit.source_type}
            </span>
            {/*
              相关度与原始距离都给。相关度是加工后的数（1/(1+d)），
              距离是原始事实——排查「为什么这条排在前面」时要看后者。
            */}
            <span className="kb-hit-score" title={`原始距离 ${hit.distance}`}>
              相关度 {Math.round(hit.relevance * 100)}%
            </span>
          </span>
          <p className="kb-hit-snippet">{hit.snippet}</p>
          <code className="kb-hit-id">{hit.source_id}</code>
        </li>)}
      </ul>}

      {/*
        这一句是最高原则 17 在这一屏的落点：检索命中不等于这些内容成了设定。
        检索测试恰恰是用户最容易产生这个误解的地方——他刚看到 AI「找到」了内容。
      */}
      {result.available && result.hits.length > 0 && <p className="hint">
        这些是<b>知识库资料</b>，被检索到<b>不会</b>成为本作的设定，也不会改动 Canon。
      </p>}
    </div>}
  </section>;
}
