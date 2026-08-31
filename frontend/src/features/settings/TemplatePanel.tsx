/**
 * 推荐配置模板面板：一键把九个槽位填上，但**先预览再应用**。
 *
 * ## 为什么必须有预览这一步
 *
 * 「一键填充」如果直接写库，用户点完只能靠对比九个下拉才知道发生了什么，
 * 而他此刻正是最不熟悉这九个槽位的时候（不然他不会用模板）。预览把
 * 「填哪个槽位、填成什么、凭什么」三件事在写之前摊开——这也正好满足
 * 「填完要能一眼看出这是模板填的、可以改」：最该看清的时刻是**下手之前**。
 *
 * ## 为什么不在库里记「这是模板填的」
 *
 * 那个标记在用户手改任一槽位之后立刻变成谎话，于是每一处手改的地方都得记得
 * 清掉它——多一份状态，多一堆能说谎的路径。改成应用后就地给一条通知，
 * 列出刚填的槽位。它只描述**刚刚这次操作**，不假称是绑定的永久属性。
 *
 * ## 逐条写入，不假装原子
 *
 * 没有批量绑定端点，也不为此新造一个：写入走既有的
 * `PUT /api/capability-bindings/{slot}`，一条一条发。中途失败会留下部分填好的
 * 状态——所以如实报告「成功几条、失败哪几条」，而不是显示一句「应用失败」
 * 让用户以为什么都没变。每次 PUT 都是幂等的，重试安全。
 */

import { useState } from 'react';

import { SLOT_LABELS } from '@/features/settings/slots';
import {
  buildRecommendation, summarize, type SlotRecommendation,
} from '@/features/settings/recommendedTemplate';
import type { CapabilitySlot, ModelConfig } from '@/types/models';

interface Props {
  models: ModelConfig[];
  disabled: boolean;
  /**
   * 逐个槽位写入。返回失败的槽位与原因，空数组表示全部成功。
   *
   * 由外层实现：它持有 `mutate` 与刷新通路。这里只负责算与展示。
   */
  onApply: (items: SlotRecommendation[]) => Promise<{ slot: CapabilitySlot; reason: string }[]>;
}

const BASIS_LABEL = {
  context: '重容量',
  price: '重单价',
  embedding: '硬性要求',
} as const;

export function TemplatePanel({ models, disabled, onApply }: Props) {
  const [preview, setPreview] = useState<SlotRecommendation[] | null>(null);
  const [applying, setApplying] = useState(false);
  const [outcome, setOutcome] = useState<string | null>(null);
  const [failures, setFailures] = useState<{ slot: CapabilitySlot; reason: string }[]>([]);

  const enabledCount = models.filter(model => model.enabled).length;
  const totals = preview === null ? null : summarize(preview);

  return <section className="sec" aria-labelledby="template-heading">
    <h3 className="sec-h" id="template-heading">推荐配置模板</h3>
    <p className="sec-desc">
      按你已配模型的上下文长度与价格给九个槽位各挑一个。挑出来的值全部来自你自己配的
      Provider，不含任何预设的服务商或模型。生成后先看清单，确认了才写入。
    </p>

    <div className="section-body">
      {enabledCount === 0
        ? <p className="empty">
            还没有已启用的模型，模板没有可挑的东西。先到「模型管理」添加并启用至少一个。
          </p>
        : <>
            <div className="actions">
              <button
                type="button"
                disabled={disabled || applying}
                onClick={() => {
                  setPreview(buildRecommendation(models));
                  setOutcome(null);
                  setFailures([]);
                }}
              >
                {preview === null ? '生成推荐' : '重新生成'}
              </button>
              <span className="hint">
                当前有 {enabledCount} 个已启用的模型可供挑选。
              </span>
            </div>

            {preview !== null && totals !== null && <>
              <p className="notice" role="status">
                {totals.fillable === 0
                  ? '这一组模型挑不出任何可填的槽位，逐条原因见下表。'
                  : `会写入 ${totals.fillable} 个槽位`}
                {totals.skipped > 0 && `，留空 ${totals.skipped} 个`}
                {totals.caveats > 0 && `，其中 ${totals.caveats} 条有保留意见`}
                {totals.fillable > 0 && '。点下面的按钮才会真的写入。'}
              </p>

              <TemplateTable items={preview} />

              <div className="actions">
                {/*
                  `.btn primary` 而不是 `.btn-primary`：两套按钮体系配色相同
                  （`--purple-2` 就映射到 `--accent-fill`），差别只有高度——
                  `.btn` 34px，而 `.btn-primary` 不带尺寸、走裸 `button` 的 26px。
                  本组件与 ModelSection 同屏渲染在模型管理页，用另一套会矮一截。
                */}
                <button
                  type="button"
                  className="btn primary"
                  disabled={disabled || applying || totals.fillable === 0}
                  title={totals.fillable === 0 ? '没有可写入的槽位' : undefined}
                  onClick={() => void (async () => {
                    setApplying(true);
                    setOutcome(null);
                    try {
                      const failed = await onApply(preview);
                      setFailures(failed);
                      const ok = totals.fillable - failed.length;
                      setOutcome(failed.length === 0
                        ? `已按模板填好 ${ok} 个槽位：${namesOf(preview)}。这些是按上面的规则挑的，随时可以在下面的矩阵里改。`
                        // 部分成功要说清成功了几条——只说「失败」会让用户以为什么都没变。
                        : `${ok} 个槽位已填好，${failed.length} 个失败。已填好的不会回滚，可以只重试失败的那几个。`);
                    } finally {
                      setApplying(false);
                    }
                  })()}
                >
                  {applying ? '正在写入…' : `应用到 ${totals.fillable} 个槽位`}
                </button>
                <button
                  type="button"
                  disabled={applying}
                  onClick={() => { setPreview(null); setOutcome(null); setFailures([]); }}
                >
                  放弃这份推荐
                </button>
              </div>
            </>}

            {outcome !== null && <p
              className={failures.length === 0 ? 'success-note' : 'warning'}
              role="status"
            >{outcome}</p>}

            {failures.map(item => <p className="error-note" role="alert" key={item.slot}>
              {SLOT_LABELS[item.slot]}：{item.reason}
            </p>)}
          </>}
    </div>
  </section>;
}

/** 刚填好的槽位名，用于成功通知。 */
function namesOf(items: SlotRecommendation[]): string {
  return items
    .filter(item => item.modelConfigId !== null)
    .map(item => SLOT_LABELS[item.slot])
    .join('、');
}

/**
 * 预览表。四列：槽位 · 建议 · 依据 · 分档。
 *
 * 「依据」那一列是这张表存在的理由：一个说不出为什么的推荐，用户既不敢用也
 * 不敢改。留空的行同样列出来并给原因——悄悄少一行会让用户以为那个槽位被填了。
 */
function TemplateTable({ items }: { items: SlotRecommendation[] }) {
  return <table className="data-table">
    <caption className="mc-table-caption">这份推荐会怎么填</caption>
    <thead>
      <tr>
        <th scope="col">能力槽位</th>
        <th scope="col">建议模型</th>
        <th scope="col">依据</th>
        <th scope="col">分档</th>
      </tr>
    </thead>
    <tbody>
      {items.map(item => <tr key={item.slot}>
        <td>{SLOT_LABELS[item.slot]}</td>
        <td>
          {item.label ?? <span className="tpl-skip">留空</span>}
        </td>
        <td>
          {item.evidence !== null && <span className="tpl-evidence">{item.evidence}</span>}
          {/* 保留意见与依据同格：它修饰的正是这一条依据的可信度。 */}
          {item.caveat !== null && <span className="tpl-caveat">{item.caveat}</span>}
        </td>
        <td>
          <span className="tag">{BASIS_LABEL[item.basis]}</span>
          <span className="tpl-why">{item.why}</span>
        </td>
      </tr>)}
    </tbody>
  </table>;
}
