/**
 * 推荐配置模板：按用户已配模型的**客观字段**给九个槽位各挑一个。
 *
 * ## 为什么不能硬编码「Claude 主创 / DeepSeek 审核 / Qwen 向量」
 *
 * 设计稿给的是那种固定分工，但它违反最高原则 15、16：不允许硬编码供应商或
 * 具体模型，所有模型信息由用户在 UI 填写，代码里不应出现任何真实模型名。
 * 所以这里挑的**值全部来自用户自己配的 Provider**，规则只看两个字段：
 * `context_window` 与两个价格字段。
 *
 * ## 只按能算的东西排，不编代理指标
 *
 * 「哪个模型更聪明」没有本地可得的客观依据。上下文窗口不是质量的代理，
 * 但它是「这一步要不要装得下很多文本」的**直接**答案；单价也是「这一步会不会
 * 被反复调用」的直接答案。所以只分两档：
 *
 *   - **重容量**：一次要把正文、前情、设定一起塞进去的槽位 → 取上下文最大者。
 *   - **重单价**：每段、每章都要跑一遍的槽位 → 取单价最低者。
 *
 * 这两句话能对用户讲清楚，也能逐条显示在预览里。凡是显示不出依据的分配，
 * 就不该由模板做——那样用户只会得到一个不敢改也不敢信的结果。
 *
 * ## embedding 槽位是硬性的，不是偏好
 *
 * 它只能绑勾了「支持 embedding」的模型：后端两个写入口都会拒绝
 * （`ModelConfigStore.bind_capability_slot` 与
 * `memory_service.bind_embedding_model`）。所以模板宁可留空也不提议一个
 * 必然被拒的模型——它是可选槽位，留空是降级而不是错误（规格 3.1、3.2）。
 *
 * ## 这个模块不写库
 *
 * 它只算出建议。写入走既有的 `PUT /api/capability-bindings/{slot}`，
 * 由用户在预览页确认后逐个发出。没有新的后端写入口，没有迁移，
 * 也不在库里记「这是模板填的」——那个标记在用户手改后立刻变成谎话，
 * 还得在每一处手改的地方记得清掉它。
 */

import type { CapabilitySlot, ModelConfig } from '@/types/models';
import { SLOT_ORDER, isOptionalSlot } from '@/features/settings/slots';

/** 这个槽位按什么挑。 */
export type PickBasis = 'context' | 'price' | 'embedding';

/**
 * 九个槽位各按什么挑，以及为什么。
 *
 * `why` 是给用户看的一句话，解释这个槽位**为什么**归到这一档——
 * 不是解释规则本身（那句话由挑出来的值给），而是解释这一步的工作性质。
 */
const SLOT_BASIS: Record<CapabilitySlot, { basis: PickBasis; why: string }> = {
  // 一次要装下正文、前情摘要、相关设定，是全流程里最吃上下文的一步。
  creative_longform: { basis: 'context', why: '要一次装下正文、前情与相关设定' },
  // 规划要看整卷大纲与已写章节，同样吃上下文。
  planning_reasoning: { basis: 'context', why: '要通读大纲与已写章节' },
  // 审校要把整章连同它依赖的设定一起读进去。
  review_reasoning: { basis: 'context', why: '要把整章连同依赖的设定一起读' },
  // 连续性检查要跨多章比对，最吃上下文的一类。
  continuity_check: { basis: 'context', why: '要跨多章比对前后是否一致' },

  // 对话是交互式的，一轮讨论几十条来回。
  conversation_reasoning: { basis: 'price', why: '一轮讨论几十条来回，调用量大' },
  // 设定整理按条跑，条目多。
  setting_structuring: { basis: 'price', why: '按条整理，条目多' },
  // 提取每段都要跑一遍。
  extraction_structured: { basis: 'price', why: '正文每段都要跑一遍' },
  // AI 味检测同样按段跑，且是可选槽位。
  ai_style_detection: { basis: 'price', why: '按段检测，调用量大' },

  // 硬性要求，不是偏好。
  embedding: { basis: 'embedding', why: '只能用 embedding 模型，这是硬性要求' },
};

export interface SlotRecommendation {
  slot: CapabilitySlot;
  /** 建议绑的模型。null 表示这个槽位模板挑不出来。 */
  modelConfigId: string | null;
  /** 挑中模型的展示名，供预览显示。null 时无意义。 */
  label: string | null;
  basis: PickBasis;
  /** 为什么归到这一档。 */
  why: string;
  /** 挑中它的依据，带实测值（「上下文 200000」「输入单价 0.15」）。 */
  evidence: string | null;
  /**
   * 需要用户知道的保留意见。null 表示没有。
   *
   * 不是错误——模板仍然给出建议，但把「这一条我没有依据」说清楚。
   */
  caveat: string | null;
}

/** 模型的展示名。display_name 只用于显示，永不参与请求。 */
function labelOf(model: ModelConfig): string {
  return model.display_name ?? model.wire_model_id;
}

/**
 * 一个模型的「单价」取输入与输出里**较大**的那个。
 *
 * 不取平均也不只看输入：这一档的用途是「挑便宜的」，而两个价里贵的那个才是
 * 成本上限。只看输入价会让一个输入极便宜、输出极贵的模型被挑去做
 * 「正文每段都要跑一遍」的活。
 *
 * 返回 null 表示这个模型没填价格——不能参与单价排序。
 */
function priceOf(model: ModelConfig): number | null {
  const prices = [model.price_input_per_1m, model.price_output_per_1m]
    .filter((value): value is number => typeof value === 'number');
  return prices.length === 0 ? null : Math.max(...prices);
}

/**
 * 在候选里挑一个，平局时按 wire ID 字典序兜底。
 *
 * 兜底不是为了「挑得更好」，是为了**确定性**：同一组模型每次点「生成推荐」
 * 必须给同一个结果。少了它，两个上下文相同的模型谁被选中取决于列表顺序，
 * 而列表顺序取决于后端返回顺序——用户会看到同一个按钮给出两种答案。
 */
function pickBy(
  candidates: ModelConfig[],
  score: (model: ModelConfig) => number | null,
  prefer: 'max' | 'min',
): ModelConfig | null {
  const scored = candidates
    .map(model => ({ model, value: score(model) }))
    .filter((item): item is { model: ModelConfig; value: number } => item.value !== null);
  if (scored.length === 0) return null;

  scored.sort((left, right) => {
    if (left.value !== right.value) {
      return prefer === 'max' ? right.value - left.value : left.value - right.value;
    }
    return left.model.wire_model_id.localeCompare(right.model.wire_model_id);
  });
  return scored[0]!.model;
}

/**
 * 算出九个槽位的建议。纯函数，不发请求、不写库。
 *
 * 只考虑启用的模型：停用的模型不参与绑定与解析，提议它等于提议一个
 * 立刻会报「绑定坏了」的配置（`ModelResolver` 对停用模型抛
 * `ModelBindingBrokenError`）。
 */
export function buildRecommendation(models: ModelConfig[]): SlotRecommendation[] {
  const enabled = models.filter(model => model.enabled);
  const embedders = enabled.filter(model => model.supports_embedding);
  /*
   * 聊天档里排除 embedding 模型。
   *
   * embedding 模型不是聊天模型，把它提议给「正文生成」会让用户在第一次
   * 生成时收到上游的「不支持该端点」。反过来 embedding 槽位只从 embedders 里挑。
   */
  const chat = enabled.filter(model => !model.supports_embedding);

  const byContext = pickBy(chat, model => model.context_window, 'max');
  const byPrice = pickBy(chat, priceOf, 'min');
  const anyChat = pickBy(chat, () => 0, 'max');
  const embedder = pickBy(embedders, model => model.context_window, 'max');

  return SLOT_ORDER.map(slot => {
    const { basis, why } = SLOT_BASIS[slot];
    if (basis === 'embedding') {
      return embeddingSlot(slot, embedder, embedders.length, why);
    }
    return basis === 'context'
      ? contextSlot(slot, byContext, why)
      : priceSlot(slot, byPrice, anyChat, why);
  });
}

function contextSlot(
  slot: CapabilitySlot, picked: ModelConfig | null, why: string,
): SlotRecommendation {
  if (picked === null) {
    return {
      slot, modelConfigId: null, label: null, basis: 'context', why, evidence: null,
      caveat: '没有可用的聊天模型。先在「模型管理」里加一个并启用。',
    };
  }
  return {
    slot,
    modelConfigId: picked.model_config_id,
    label: labelOf(picked),
    basis: 'context',
    why,
    evidence: `上下文最大：${picked.context_window.toLocaleString('zh-CN')}`,
    caveat: null,
  };
}

function priceSlot(
  slot: CapabilitySlot,
  byPrice: ModelConfig | null,
  fallback: ModelConfig | null,
  why: string,
): SlotRecommendation {
  if (byPrice !== null) {
    return {
      slot,
      modelConfigId: byPrice.model_config_id,
      label: labelOf(byPrice),
      basis: 'price',
      why,
      evidence: `单价最低：${priceOf(byPrice)} / 1M token`,
      caveat: null,
    };
  }
  if (fallback === null) {
    return {
      slot, modelConfigId: null, label: null, basis: 'price', why, evidence: null,
      caveat: '没有可用的聊天模型。先在「模型管理」里加一个并启用。',
    };
  }
  /*
   * 没有任何模型填了价格。
   *
   * 这时不编一个代理指标（比如「上下文小的大概便宜」——不成立），
   * 而是照实说挑不出来，并退回到唯一确定的选择：有什么用什么。
   * 用户看到这条 caveat 就知道去补价格能让推荐变准。
   */
  return {
    slot,
    modelConfigId: fallback.model_config_id,
    label: labelOf(fallback),
    basis: 'price',
    why,
    evidence: null,
    caveat: '没有模型填了价格，挑不出最便宜的。补上价格后重新生成会更准。',
  };
}

function embeddingSlot(
  slot: CapabilitySlot, picked: ModelConfig | null, embedderCount: number, why: string,
): SlotRecommendation {
  if (picked === null) {
    return {
      slot, modelConfigId: null, label: null, basis: 'embedding', why, evidence: null,
      // 可选槽位，留空是降级而不是错误（规格 3.1、3.2）。
      caveat: isOptionalSlot(slot)
        ? '没有勾了「支持 embedding」的模型，这一项留空。语义检索不可用，标签检索仍可用。'
        : '没有勾了「支持 embedding」的模型。',
    };
  }
  return {
    slot,
    modelConfigId: picked.model_config_id,
    label: labelOf(picked),
    basis: 'embedding',
    why,
    evidence: embedderCount === 1
      ? '唯一一个 embedding 模型'
      : `${embedderCount} 个 embedding 模型里上下文最大`,
    caveat: null,
  };
}

/** 预览里要显示的汇总。让用户在点「应用」之前就知道会写几条。 */
export function summarize(items: SlotRecommendation[]): {
  fillable: number;
  skipped: number;
  caveats: number;
} {
  return {
    fillable: items.filter(item => item.modelConfigId !== null).length,
    skipped: items.filter(item => item.modelConfigId === null).length,
    caveats: items.filter(item => item.caveat !== null).length,
  };
}
