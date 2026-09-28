/**
 * 推荐配置模板的规则测试。
 *
 * ## 这里守的四件事
 *
 * 1. **不出现真实模型名**：代码里挑的值全部来自入参（最高原则 15、16）。
 *    有一条断言扫整个模块源码，确保没有硬编码的服务商或模型名。
 * 2. **确定性**：同一组模型、同一个按钮，每次给同一个结果。平局时按 wire ID
 *    兜底，否则结果取决于后端返回顺序，用户会看到一个按钮给出两种答案。
 * 3. **embedding 是硬性的**：宁可留空也不提议一个必然被后端拒绝的模型。
 * 4. **没有依据时说没有，不编代理指标**：所有模型都没填价格时，
 *    「单价最低」挑不出来——这时给出 caveat 并退回到唯一确定的选择，
 *    而不是拿上下文大小当价格的代理。
 */

import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import { buildRecommendation, summarize } from '@/features/settings/recommendedTemplate';
import { SLOT_ORDER } from '@/features/settings/slots';
import type { CapabilitySlot, ModelConfig } from '@/types/models';

function modelStub(overrides: Partial<ModelConfig> & { model_config_id: string }): ModelConfig {
  return {
    provider_id: 'p1',
    model_name: overrides.wire_model_id ?? `wire-${overrides.model_config_id}`,
    wire_model_id: overrides.wire_model_id ?? `wire-${overrides.model_config_id}`,
    discovered_from: 'provider_listing',
    display_name: null,
    context_window: 100_000,
    max_output_tokens: 4096,
    supports_structured: true,
    supports_streaming: true,
    supports_embedding: false,
    embedding_dimensions: null,
    price_input_per_1m: null,
    price_output_per_1m: null,
    extra_body: null,
    enabled: true,
    created_at: null,
    updated_at: null,
    ...overrides,
  };
}

/** 按槽位取结果，让断言读起来是「这个槽位分到了什么」。 */
function bySlot(models: ModelConfig[]): Record<CapabilitySlot, {
  modelConfigId: string | null; evidence: string | null; caveat: string | null;
}> {
  const result = {} as Record<CapabilitySlot, {
    modelConfigId: string | null; evidence: string | null; caveat: string | null;
  }>;
  for (const item of buildRecommendation(models)) {
    result[item.slot] = {
      modelConfigId: item.modelConfigId,
      evidence: item.evidence,
      caveat: item.caveat,
    };
  }
  return result;
}

const BIG_CHEAP = modelStub({
  model_config_id: 'big-cheap', wire_model_id: 'aaa-big-cheap',
  context_window: 200_000, price_input_per_1m: 15, price_output_per_1m: 60,
});
const SMALL_CHEAP = modelStub({
  model_config_id: 'small-cheap', wire_model_id: 'bbb-small-cheap',
  context_window: 32_000, price_input_per_1m: 0.5, price_output_per_1m: 1.2,
});
const EMBEDDER = modelStub({
  model_config_id: 'embedder', wire_model_id: 'ccc-embedder',
  context_window: 8_192, supports_embedding: true, embedding_dimensions: 1024,
  price_input_per_1m: 0.15,
});

describe('九个槽位分两档', () => {
  it('重容量的四个槽位拿上下文最大的模型', () => {
    const picked = bySlot([BIG_CHEAP, SMALL_CHEAP]);
    for (const slot of [
      'creative_longform', 'planning_reasoning', 'review_reasoning', 'continuity_check',
    ] as CapabilitySlot[]) {
      expect(picked[slot].modelConfigId, slot).toBe('big-cheap');
      expect(picked[slot].evidence, slot).toContain('上下文最大');
    }
  });

  it('重单价的四个槽位拿单价最低的模型', () => {
    const picked = bySlot([BIG_CHEAP, SMALL_CHEAP]);
    for (const slot of [
      'conversation_reasoning', 'setting_structuring',
      'extraction_structured', 'ai_style_detection',
    ] as CapabilitySlot[]) {
      expect(picked[slot].modelConfigId, slot).toBe('small-cheap');
      expect(picked[slot].evidence, slot).toContain('单价最低');
    }
  });

  it('九个槽位一个不漏，顺序与 SLOT_ORDER 一致', () => {
    // 漏一个槽位不会报错，只会让那一项静默保持未绑定。
    expect(buildRecommendation([BIG_CHEAP]).map(item => item.slot)).toEqual(SLOT_ORDER);
  });

  it('单价取输入与输出里较大的那个', () => {
    /*
     * 只看输入价会让「输入极便宜、输出极贵」的模型被挑去做
     * 「正文每段都要跑一遍」的活——而那一档正是按调用量选的。
     */
    const cheapInDearOut = modelStub({
      model_config_id: 'trap', wire_model_id: 'aaa-trap',
      price_input_per_1m: 0.01, price_output_per_1m: 999,
    });
    const evenlyModest = modelStub({
      model_config_id: 'modest', wire_model_id: 'bbb-modest',
      price_input_per_1m: 2, price_output_per_1m: 3,
    });
    const picked = bySlot([cheapInDearOut, evenlyModest]);
    expect(picked.extraction_structured.modelConfigId).toBe('modest');
  });
});

describe('embedding 槽位是硬性的', () => {
  it('只从勾了「支持 embedding」的模型里挑', () => {
    const picked = bySlot([BIG_CHEAP, SMALL_CHEAP, EMBEDDER]);
    expect(picked.embedding.modelConfigId).toBe('embedder');
  });

  it('没有 embedding 模型时留空并说明降级，不提议聊天模型', () => {
    /*
     * 后端两个写入口都会拒绝把聊天模型绑到这个槽位。提议一个必然被拒的
     * 选项，用户点了应用只会收到一句错误——那是把校验当交互用。
     */
    const picked = bySlot([BIG_CHEAP, SMALL_CHEAP]);
    expect(picked.embedding.modelConfigId).toBeNull();
    expect(picked.embedding.caveat).toContain('支持 embedding');
    expect(picked.embedding.caveat).toContain('标签检索仍可用');
  });

  it('embedding 模型不会被提议给聊天槽位', () => {
    // 只有一个 embedding 模型时，聊天槽位应该挑不出来而不是错用它。
    const picked = bySlot([EMBEDDER]);
    expect(picked.creative_longform.modelConfigId).toBeNull();
    expect(picked.creative_longform.caveat).toContain('没有可用的聊天模型');
    expect(picked.embedding.modelConfigId).toBe('embedder');
  });
});

describe('没有依据时说没有', () => {
  it('所有模型都没填价格时给 caveat，并退回唯一确定的选择', () => {
    const noPrice = modelStub({ model_config_id: 'only', wire_model_id: 'aaa-only' });
    const picked = bySlot([noPrice]);
    expect(picked.extraction_structured.modelConfigId).toBe('only');
    expect(picked.extraction_structured.evidence).toBeNull();
    expect(picked.extraction_structured.caveat).toContain('没有模型填了价格');
  });

  it('一个模型都没有时九个槽位全留空，且各自说清缺什么', () => {
    const items = buildRecommendation([]);
    expect(items.every(item => item.modelConfigId === null)).toBe(true);
    expect(items.every(item => item.caveat !== null)).toBe(true);
    expect(summarize(items)).toEqual({ fillable: 0, skipped: 9, caveats: 9 });
  });

  it('停用的模型不参与推荐', () => {
    /*
     * 停用的模型不参与绑定与解析。提议它等于提议一个立刻会报
     * 「绑定坏了」的配置（ModelResolver 对停用模型抛 ModelBindingBrokenError）。
     */
    const disabled = modelStub({
      model_config_id: 'off', wire_model_id: 'aaa-off',
      context_window: 1_000_000, enabled: false,
    });
    const picked = bySlot([disabled, SMALL_CHEAP]);
    expect(picked.creative_longform.modelConfigId).toBe('small-cheap');
  });
});

describe('确定性', () => {
  it('上下文相同时按 wire ID 兜底，与入参顺序无关', () => {
    /*
     * 少了兜底排序，两个上下文相同的模型谁被选中取决于列表顺序，而列表顺序
     * 取决于后端返回顺序——同一个按钮会给出两种答案。
     */
    const first = modelStub({ model_config_id: 'x', wire_model_id: 'aaa-tie' });
    const second = modelStub({ model_config_id: 'y', wire_model_id: 'bbb-tie' });

    expect(bySlot([first, second]).creative_longform.modelConfigId).toBe('x');
    expect(bySlot([second, first]).creative_longform.modelConfigId).toBe('x');
  });

  it('同一组模型连续两次生成结果完全相同', () => {
    const models = [BIG_CHEAP, SMALL_CHEAP, EMBEDDER];
    expect(buildRecommendation(models)).toEqual(buildRecommendation(models));
  });
});

describe('不硬编码任何服务商或模型名（最高原则 15、16）', () => {
  it('模块的可执行代码里不出现真实模型名或服务商名', () => {
    /*
     * 按源码扫，不按行为扫：行为测试用的是 stub，无法证明实现里没有一张
     * 「显示名 → 模型 ID」的隐藏映射表。而那种表正是原则 15、16 要禁的东西。
     *
     * 先剥注释再扫。被禁的是**硬编码进逻辑**的模型名；而那个模块的文件头
     * 恰好要点名设计稿里那套固定分工来说明为什么不照做——把解释「不要做什么」
     * 的句子也算成违规，只会逼下一个人把理由写得含混。
     * （样式覆盖守卫扫 CSS 时也先剥注释，同一个道理。）
     */
    const source = readFileSync(
      join(dirname(fileURLToPath(import.meta.url)), 'recommendedTemplate.ts'),
      'utf8',
    )
      .replace(/\/\*[\s\S]*?\*\//g, ' ')
      .replace(/\/\/.*$/gm, ' ');
    for (const name of [
      'claude', 'gpt-', 'gpt4', 'deepseek', 'qwen', 'gemini', 'anthropic',
      'openai', 'glm', 'kimi', 'sonnet', 'opus', 'haiku',
    ]) {
      expect(source.toLowerCase(), `不应出现 ${name}`).not.toContain(name);
    }
  });
});
