/**
 * 记忆系统：embedding 模型 + 向量库 + 知识库。
 *
 * ## 为什么 embedding 不和聊天模型混在一起
 *
 * 两类东西的判断依据完全不同：聊天模型看上下文窗口、结构化输出、流式；
 * embedding 只看维度与最大输入长度，且**换了它整个向量库都得重建**。
 * 放在同一张模型列表里，用户会把 embedding 绑到「正文生成」槽位上去。
 *
 * ## 这一屏最重要的一件事：区分「已绑定」与「在工作」
 *
 * 改版前 embedding 槽位是空转的——绑定成功，界面显示已绑定，但后端
 * 一个向量都不会产生。所以这里显示的是 `semantic_search_enabled`
 * （实际能力），而不是 `slot_bound`（绑定状态）。两者不一致时，
 * `degraded_reason` 说明卡在哪一步。
 *
 * ## 维度以实测为准
 *
 * 用户填的维度可能是错的（从文档抄的、或者记混了型号）。「测试」按钮
 * 返回**实测维度**，与配置不一致时明确要求改配置——否则一致性校验会
 * 永远报「需要重建索引」，而重建完还是不一致。
 */

import { useState } from 'react';

import { usePanelData } from '@/hooks/usePanelData';
import {
  bindEmbeddingModel, fetchMemoryStatus, testEmbeddingModel,
} from '@/services/memoryClient';
import type { EmbeddingTestResult, MemorySystemStatus } from '@/types/memory';

interface MemorySectionProps {
  /**
   * 编号。
   *
   * 模型设置改成七页菜单后不再有「第 N 步」，所以这个是可选的——
   * 留着是因为章节向导那类分步流程仍可能复用本组件并给出编号。
   */
  badge?: string;
  disabled?: boolean;
}

function messageOf(caught: unknown, fallback: string): string {
  return caught instanceof Error ? caught.message : fallback;
}

function formatCount(value: number): string {
  return value.toLocaleString('zh-CN');
}

export function MemorySection({ badge, disabled = false }: MemorySectionProps) {
  const { data, loading, error, reload } = usePanelData(
    () => fetchMemoryStatus(), [], '读取记忆系统状态失败。',
  );

  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [testResult, setTestResult] = useState<EmbeddingTestResult | null>(null);

  function report(message: string, isError = false) {
    setNotice(message);
    setFailed(isError);
  }

  async function run(key: string, action: () => Promise<void>) {
    setBusy(key);
    setNotice(null);
    try {
      await action();
    } catch (caught) {
      report(messageOf(caught, '操作失败。'), true);
    } finally {
      setBusy('');
    }
  }

  return <section className="section-card" aria-labelledby="memory-heading">
    <div className="section-head">
      {badge !== undefined && <span className="section-badge">{badge}</span>}
      <h3 id="memory-heading">记忆系统</h3>
      <p className="section-desc">
        Embedding 模型单独配置，不和聊天模型混在一起。
        它决定语义检索能不能用；向量库是可删除、可重建的索引，不是事实源。
      </p>
    </div>

    <div className="section-body">
      {loading && data === null && <p className="notice" role="status">正在读取记忆系统状态…</p>}

      {error !== null && <div className="error-note" role="alert">
        <p>{error}</p>
        <button type="button" className="btn-sm" onClick={() => void reload()}>重试</button>
      </div>}

      {notice !== null && <p
        className={failed ? 'error-note' : 'success-note'}
        role={failed ? 'alert' : 'status'}
      >{notice}</p>}

      {data !== null && <>
        <StatusLine status={data} />

        {/* ---------------- Embedding 模型 ---------------- */}
        <div className="memory-block">
          <p className="memory-block-title">Embedding 模型</p>

          {data.available_models.length === 0
            ? <p className="hint">
                还没有可用的 embedding 模型。先到「模型管理」添加一个模型配置，
                勾上「支持 embedding」，再回到这里绑定。
              </p>
            : <label className="inline-field">
                选择模型
                <select
                  value={data.embedding_model?.model_config_id ?? ''}
                  disabled={disabled || busy !== ''}
                  onChange={event => {
                    const next = event.target.value || null;
                    void run('bind', async () => {
                      await bindEmbeddingModel(next);
                      setTestResult(null);
                      await reload();
                      report(next === null
                        ? '已解绑。语义检索不可用，标签检索仍然工作。'
                        : '已绑定。建议点「测试」实测一次维度。');
                    });
                  }}
                >
                  <option value="">不使用语义检索</option>
                  {data.available_models.map(model => <option
                    key={model.model_config_id}
                    value={model.model_config_id}
                  >
                    {model.wire_model_id}
                    {model.embedding_dimensions === null
                      ? '（未填维度）'
                      : ` · ${model.embedding_dimensions} 维`}
                    {' · '}{model.provider_display_name}
                  </option>)}
                </select>
              </label>}

          {data.embedding_model !== null && <>
            <dl className="memory-facts">
              <div>
                <dt>模型 ID</dt>
                {/* wire ID 用等宽字体：它是要和服务商文档逐字符比对的东西。 */}
                <dd className="memory-wire">{data.embedding_model.wire_model_id}</dd>
              </div>
              <div>
                <dt>供应商</dt>
                <dd>{data.embedding_model.provider_display_name}</dd>
              </div>
              <div>
                <dt>向量维度</dt>
                <dd>{data.embedding_model.embedding_dimensions === null
                  ? <span className="hint">未填</span>
                  : `${data.embedding_model.embedding_dimensions} 维`}</dd>
              </div>
              <div>
                <dt>最大输入</dt>
                <dd>{data.embedding_model.max_input_tokens === null
                  ? <span className="hint">未填</span>
                  : `${formatCount(data.embedding_model.max_input_tokens)} tokens`}</dd>
              </div>
              {data.embedding_model.price_input_per_1m !== null && <div>
                <dt>价格</dt>
                <dd>${data.embedding_model.price_input_per_1m} / 1M tokens</dd>
              </div>}
            </dl>

            <div className="actions">
              <button
                type="button"
                className="btn-sm"
                disabled={disabled || busy === 'test'}
                onClick={() => void run('test', async () => {
                  const result = await testEmbeddingModel();
                  setTestResult(result);
                  await reload();
                })}
              >{busy === 'test' ? '测试中…' : '测试'}</button>
              <span className="hint">会真发一次请求，并给出实测到的向量维度。</span>
            </div>

            {testResult !== null && <TestResultBlock result={testResult} />}
          </>}

          {data.dimension_note !== null && <p className="hint">{data.dimension_note}</p>}
        </div>

        {/* ---------------- 向量库 ---------------- */}
        <div className="memory-block">
          <p className="memory-block-title">向量库</p>
          <dl className="memory-facts">
            <div>
              <dt>状态</dt>
              <dd>{data.vector_index.available
                ? <span className="status-chip status-ready">已就绪</span>
                : <span className="status-chip status-idle">尚未建立</span>}</dd>
            </div>
            <div>
              <dt>后端</dt>
              <dd>{data.vector_index.backend}</dd>
            </div>
            <div>
              <dt>已索引条目</dt>
              {/* null 与 0 分开：读不到索引 ≠ 索引里没东西。 */}
              <dd>{data.vector_index.entry_count === null
                ? <span className="hint">读不到</span>
                : formatCount(data.vector_index.entry_count)}</dd>
            </div>
            {data.vector_index.pending_outbox_count > 0 && <div>
              <dt>待索引</dt>
              <dd>{formatCount(data.vector_index.pending_outbox_count)}</dd>
            </div>}
            {data.vector_index.failed_outbox_count > 0 && <div>
              <dt>索引失败</dt>
              <dd className="memory-failed">
                {formatCount(data.vector_index.failed_outbox_count)}
              </dd>
            </div>}
          </dl>

          <p className="hint">{data.vector_index.message}</p>

          {data.vector_index.directory !== null && <p className="hint">
            索引目录：<span className="memory-wire">{data.vector_index.directory}</span>
            。数据不出本机。
          </p>}

          {/*
            这句必须常驻，不能只在文档里写：用户看到「向量库」会以为它和
            数据库一样重要，删了就丢数据。它是可重建的（最高原则 14）。
          */}
          <p className="hint">
            向量库只是检索索引，删掉它不会丢任何设定或正文。所有事实都在 SQLite 里，
            索引可以随时从头重建。
          </p>
        </div>

        {/*
          ---------------- 可检索的设定 ----------------

          这一块原先的标题是「知识库」，而它数的是 Canon `bible_assets`——
          也就是**设定**。顶栏的「知识库」是另一件事：用户导进来的外部资料
          （参考小说、别人的设定集、文风样本），走独立的表与独立的确认闸门
          （迁移 016 的文件头写了为什么必须分开）。

          同一个词在同一个应用里指两件事，正是那条信息架构决定要消除的混淆：
          用户会以为导进去的参考小说已经成了自己的设定。所以这里改叫
          「可检索的设定」，与下面那句说明一致。
        */}
        <div className="memory-block">
          <p className="memory-block-title">可检索的设定</p>
          <p className="hint">
            这些数来自 SQLite，只统计已确认的设定（Canon）。待确认的提案不算记忆。
            顶栏「知识库」里导入的外部资料不在这里，它们各自独立。
          </p>
          <ul className="memory-knowledge">
            {data.knowledge.map(item => <li key={item.key}>
              <span className="memory-knowledge-label">{item.label}</span>
              <span className="memory-knowledge-count">{formatCount(item.count)}</span>
            </li>)}
          </ul>
        </div>
      </>}
    </div>
  </section>;
}

/**
 * 一句话结论：语义检索现在到底能不能用。
 *
 * 这是整个 section 里最该先被读到的一行，所以放在最前面且给足对比度。
 */
function StatusLine({ status }: { status: MemorySystemStatus }) {
  if (status.semantic_search_enabled) {
    return <p className="memory-verdict is-ready" role="status">
      <span className="status-chip status-ready">语义检索已启用</span>
      <span>{status.message}</span>
    </p>;
  }

  return <p className="memory-verdict" role="status">
    <span className="status-chip status-idle">语义检索未启用</span>
    <span>{status.degraded_reason ?? status.message}</span>
  </p>;
}

function TestResultBlock({ result }: { result: EmbeddingTestResult }) {
  if (!result.success) {
    return <div className="error-note" role="alert">
      <p>{result.message}</p>
      {result.request_url !== null && <p className="hint">
        实际请求地址：<span className="memory-wire">{result.request_url}</span>
      </p>}
    </div>;
  }

  // 维度不一致是要用户动手改配置的，所以用告警样式而不是成功样式。
  const mismatched = result.dimensions_match === false;
  return <div className={mismatched ? 'error-note' : 'success-note'} role="status">
    <p>{result.message}</p>
    <p className="hint">
      实测 {result.actual_dimensions} 维
      {result.latency_ms !== null && ` · 耗时 ${result.latency_ms} ms`}
    </p>
  </div>;
}
