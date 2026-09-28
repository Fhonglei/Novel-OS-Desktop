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
  bindEmbeddingModel, fetchMemoryStatus, rebuildProjectIndex, testEmbeddingModel,
} from '@/services/memoryClient';
import type { EmbeddingTestResult, MemorySystemStatus } from '@/types/memory';

/*
 * 曾有一个 `badge?: string` 用来显示「第 N 步」的圆标。
 *
 * 已经删掉：模型配置这一屏是八页菜单，可以任意顺序来回改，编号暗示的
 * 「必须按序做完」是假的；设计稿也没有这个件。唯一的调用方（本屏的记忆系统页）
 * 也不再传它，留一个没人用的 prop 只会让下一个人以为编号还是一种惯例。
 */
interface MemorySectionProps {
  disabled?: boolean;
  /**
   * 重建索引要指定项目：索引按项目分区，重建是项目级动作。
   *
   * 可选是因为这一屏其余内容（绑定、测试、状态）都不需要项目 —— 没有项目时
   * 只是不显示重建按钮，而不是整屏不可用。
   */
  projectId?: string;
}

function messageOf(caught: unknown, fallback: string): string {
  return caught instanceof Error ? caught.message : fallback;
}

function formatCount(value: number): string {
  return value.toLocaleString('zh-CN');
}

/**
 * 设计稿的一行设置：左边标题（＋可选说明），右边值或控件。
 *
 * 抽成组件而不是每处写六行 div：这一页有十来行，手写会让「哪一行是什么」
 * 埋在结构噪音里，而且迟早有一处漏掉 `.set-ctl`——那一行的值会跳到左边，
 * 看起来像样式坏了。
 */
function Fact(
  { label, desc, children }:
  { label: string; desc?: string; children: React.ReactNode },
) {
  return <div className="set-row">
    <div>
      <div className="lbl">{label}</div>
      {desc !== undefined && <div className="desc">{desc}</div>}
    </div>
    <div className="set-ctl">{children}</div>
  </div>;
}

export function MemorySection({ disabled = false, projectId }: MemorySectionProps) {
  const { data, loading, error, reload } = usePanelData(
    () => fetchMemoryStatus(projectId), [projectId], '读取记忆系统状态失败。',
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

  /*
    标题去掉：「记忆系统」是这一页的名字，外层 `.ov-hd h1` 已经写着了。
    下面那段说明留着——它讲的是 embedding 与聊天模型为什么分开配、
    向量库是索引不是事实源，都不是标题的重复。
    段前的数字圆标（`.section-badge`）一并去掉：设计稿没有，而且它暗示
    「必须按序做完」，实际上这八页可以任意顺序来回改。
  */
  return <section className="sec" aria-label="记忆系统">
    <p className="sec-desc">
      先查看当前作品的记忆与待处理内容。嵌入模型是所有作品共用的全局配置。
    </p>

    <div className="section-body">
      {loading && data === null && <p className="notice" role="status">正在读取记忆系统状态…</p>}

      {error !== null && <div className="error-note" role="alert">
        <p>{error}</p>
        {/* `.btn small`：全局「错误+重试」统一到这一档，见 UsageTab / LogDock。 */}
        <button type="button" className="btn small" onClick={() => void reload()}>重试</button>
      </div>}

      {notice !== null && <p
        className={failed ? 'error-note' : 'success-note'}
        role={failed ? 'alert' : 'status'}
      >{notice}</p>}

      {data !== null && <>
        {data.project && data.project.project_id === projectId && <div className="memory-block" aria-label="当前作品记忆">
          <p className="memory-block-title">《{data.project.project_title}》的记忆</p>
          <p className="hint">已确认设定和章节摘要是可供检索的来源，实际是否被 AI 采用以本次上下文报告为准。</p>
          <Fact label="已索引条目"><span className="set-val">{data.project.indexed_count === null ? '尚无法读取' : formatCount(data.project.indexed_count)}</span></Fact>
          <Fact label="待处理索引"><span className="set-val">{formatCount(data.project.pending_count)}</span></Fact>
          <Fact label="失败索引"><span className="set-val">{formatCount(data.project.failed_count)}</span></Fact>
          {data.project.knowledge.filter(item => item.count > 0).map(item => <Fact key={item.key} label={item.label}>
            <span className="set-val">{formatCount(item.count)}</span>
          </Fact>)}
          {!data.project.knowledge.some(item => item.count > 0) && <p className="hint">本作品还没有已确认设定或章节摘要。确认正文和设定后，记忆来源会出现在这里。</p>}
          <button type="button" className="btn small" disabled={disabled || busy !== '' || !data.slot_bound}
            onClick={() => void run('rebuild', async () => {
              const result = await rebuildProjectIndex(data.project!.project_id);
              await reload(); report(result.message, result.failed > 0);
            })}>{busy === 'rebuild' ? '重建中…' : '重建本作品索引'}</button>
          <p className="hint">重建会调用全局嵌入模型处理本作品的已确认内容，正文与设定保留。</p>
        </div>}
        <details open={!data.project}><summary>全工作台配置与索引诊断</summary>
        <StatusLine status={data} />

        {/* ---------------- Embedding 模型 ---------------- */}
        <div className="memory-block">
          <p className="memory-block-title">Embedding 模型</p>

          {data.available_models.length === 0
            ? <p className="hint">
                还没有可用的 embedding 模型。先到「模型管理」添加一个模型配置，
                勾上「支持 embedding」，再回到这里绑定。
              </p>
            : <Fact
                label="向量模型"
                desc="未绑定时语义检索不可用，标签检索仍工作"
              >
                {/*
                  照稿这一行是 `.pick`（稿 2479）。这里是真下拉，
                  `.pick` 的边框／圆角／底色在 select 上同样生效，
                  稿里那个字面的 ▾ 由原生下拉箭头代替。
                */}
                <select
                  className="pick"
                  aria-label="选择 embedding 模型"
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
              </Fact>}

          {data.embedding_model !== null && <>
            {/*
              事实行走设计稿的 `.set-row`（稿 2478-2482），不再是 `<dl>`。
              稿这一页整页就是这一套：左边标题（`.lbl`）＋说明（`.desc`），
              右边值或控件（`.set-ctl`）。原来那份是 `<dl>` 套一个自造的
              memory-facts 两列表，同一屏别处（备用策略、API 管理）都不是那个
              画法，翻过来会觉得是另一个界面。

              上面那个类名故意写成裸词：styleCoverage 的守卫按源码里的类名写法
              扫描，在注释里按完整写法提一个已删的类，会被当成「用了一个没有
              样式的类名」而让那条守卫失败。

              语义上仍是「名—值」对：`.set-row` 的 `.lbl` 是名，`.set-ctl` 是值。
              丢掉 `<dl>` 的代价是读屏不再报「定义列表」，换来的是这一屏的行
              高、分隔线、左右对齐与其余页面一致——后者是用户实际在看的东西。
            */}
            <Fact label="模型 ID">
              {/* wire ID 用等宽字体：它是要和服务商文档逐字符比对的东西。 */}
              <span className="memory-wire">{data.embedding_model.wire_model_id}</span>
            </Fact>
            <Fact label="供应商">{data.embedding_model.provider_display_name}</Fact>
            <Fact label="向量维度">
              {data.embedding_model.embedding_dimensions === null
                ? <span className="hint">未填</span>
                : <span className="set-val">{data.embedding_model.embedding_dimensions} 维</span>}
            </Fact>
            <Fact label="最大输入">
              {data.embedding_model.max_input_tokens === null
                ? <span className="hint">未填</span>
                : <span className="set-val">
                    {formatCount(data.embedding_model.max_input_tokens)} tokens
                  </span>}
            </Fact>
            {data.embedding_model.price_input_per_1m !== null && <Fact label="价格">
              <span className="set-val">
                ${data.embedding_model.price_input_per_1m} / 1M tokens
              </span>
            </Fact>}

            <div className="actions">
              <button
                type="button"
                className="btn small"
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
          <Fact label="状态">
            {/*
              状态点用稿在这一页用的 `.route-st`（稿 2481 就是
              `<span class="route-st st-txt done"><i class="dot"></i>Chroma 已连接</span>`），
              不用本项目的 `.status-chip`：同一屏的路由表、红线表、API 表
              都已经是这一套，四处画法要一致。
            */}
            {data.vector_index.available
              ? <span className="route-st st-txt done">
                  <i className="dot" aria-hidden="true" />已就绪
                </span>
              : <span className="route-st st-txt none">
                  <i className="dot none" aria-hidden="true" />尚未建立
                </span>}
          </Fact>
          <Fact label="后端"><span className="set-val">{data.vector_index.backend}</span></Fact>
          <Fact label="已索引条目">
            {/* null 与 0 分开：读不到索引 ≠ 索引里没东西。 */}
            {data.vector_index.entry_count === null
              ? <span className="hint">读不到</span>
              : <span className="set-val">{formatCount(data.vector_index.entry_count)}</span>}
          </Fact>
          {data.vector_index.pending_outbox_count > 0 && <Fact label="待索引">
            <span className="set-val">{formatCount(data.vector_index.pending_outbox_count)}</span>
          </Fact>}
          {data.vector_index.failed_outbox_count > 0 && <Fact label="索引失败">
            <span className="set-val memory-failed">
              {formatCount(data.vector_index.failed_outbox_count)}
            </span>
          </Fact>}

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

          {/*
            ---------------- 重建 ----------------

            `rebuild_required` 后端一直在算，但这一屏原先**从不显示它**，
            而且当时没有任何 HTTP 路由能真的重建。于是用户既不知道要重建、
            也没法重建 —— 换了 embedding 模型之后维度不匹配，检索静默失效。

            提示与按钮放在一起：分开会变成「告诉你有问题，自己找地方解决」。
          */}
          {data.rebuild_required && <p className="error-note" role="alert">
            索引需要重建。换了 embedding 模型或维度变化后，旧向量与新模型算出来的
            不在同一个空间里，检索结果会是错的。
          </p>}

          {projectId && !data.project && <div className="actions">
            <button
              type="button"
              className="btn small"
              disabled={disabled || busy !== '' || !data.slot_bound}
              onClick={() => void run('rebuild', async () => {
                const result = await rebuildProjectIndex(projectId);
                await reload();
                report(result.message, result.failed > 0);
              })}
            >{busy === 'rebuild' ? '重建中…' : '重建索引'}</button>
            <span className="hint">
              {data.slot_bound
                ? '会为每条内容重算向量，条目多时需要等一会。事实源不受影响。'
                : '需要先绑定 embedding 模型。'}
            </span>
          </div>}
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
          {/*
            也换成 `.set-row`：稿里「已索引切片 12,842」就是这一行的写法
            （2482 行，`.set-val`）。这一段与上面两段是同类信息（名—值），
            原先一个用 `<dl>`、一个用 `<ul>`、行高各不相同。
          */}
          {data.knowledge.map(item => <Fact key={item.key} label={item.label}>
            <span className="set-val">{formatCount(item.count)}</span>
          </Fact>)}
        </div>
        </details>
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
  /*
    走设计稿的 `.route-st st-txt` + 圆点，与这一页下面那行向量索引状态一致，
    不再用本项目的 `.status-chip` 胶囊——同一页上两种状态画法会读成两种东西。

    未启用用 `.none`（灰＋空心点）而不是 `.err`（红）：embedding 是**可选槽位**
    （稿 2287 那句提醒写着「不绑也能用」），未启用是降级不是故障——
    知识库仍可导入并按标签检索。染成红色会让用户以为记忆系统坏了。
  */
  if (status.semantic_search_enabled) {
    return <p className="memory-verdict is-ready" role="status">
      <span className="route-st st-txt done">
        <i className="dot" aria-hidden="true" />语义检索已启用
      </span>
      <span>{status.message}</span>
    </p>;
  }

  return <p className="memory-verdict" role="status">
    <span className="route-st st-txt none">
      <i className="dot none" aria-hidden="true" />语义检索未启用
    </span>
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
