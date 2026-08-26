/**
 * 备用策略页测试。
 *
 * ## 最要紧的一条
 *
 * **界面必须说清「不会自动切换」。** 用户看到「备用策略」这个词，默认理解
 * 就是自动的；不说清楚，他会以为配好之后失败会自己兜住，于是把一次真实的
 * 失败当成已经处理了。所以那句说明是常驻文案，有独立断言。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { FallbackPage } from '@/features/settings/FallbackPage';
import type { FallbackCandidate, SlotFallbacks } from '@/types/fallback';
import type { ModelConfig } from '@/types/models';

const fetchSlotFallbacks = vi.fn();
const addFallback = vi.fn();
const moveFallback = vi.fn();
const removeFallback = vi.fn();
vi.mock('@/services/fallbackClient', () => ({
  fetchSlotFallbacks: (...args: unknown[]) => fetchSlotFallbacks(...args),
  addFallback: (...args: unknown[]) => addFallback(...args),
  moveFallback: (...args: unknown[]) => moveFallback(...args),
  removeFallback: (...args: unknown[]) => removeFallback(...args),
}));

function model(overrides: Partial<ModelConfig> = {}): ModelConfig {
  return {
    model_config_id: 'm1',
    provider_id: 'p1',
    wire_model_id: 'wire-model-a',
    display_name: 'A',
    context_window: 128_000,
    max_output_tokens: null,
    supports_structured: true,
    supports_streaming: true,
    supports_embedding: false,
    embedding_dimensions: null,
    price_input_per_1m: null,
    price_output_per_1m: null,
    enabled: true,
    discovered_from: 'manual',
    created_at: '2026-08-21T10:00:00',
    updated_at: '2026-08-21T10:00:00',
    ...overrides,
  } as ModelConfig;
}

function candidate(overrides: Partial<FallbackCandidate> = {}): FallbackCandidate {
  return {
    fallback_id: 'f1',
    capability_slot: 'creative_longform',
    model_config_id: 'm2',
    wire_model_id: 'wire-model-b',
    display_name: 'B',
    provider_id: 'p1',
    provider_display_name: '供应商甲',
    priority: 1,
    enabled: true,
    note: null,
    ...overrides,
  };
}

function slotData(overrides: Partial<SlotFallbacks> = {}): SlotFallbacks {
  const candidates = overrides.candidates ?? [candidate()];
  return {
    capability_slot: 'creative_longform',
    primary_model_config_id: 'm1',
    primary_wire_model_id: 'wire-model-a',
    candidates,
    usable_count: candidates.filter(item => item.enabled).length,
    message: `${candidates.length} 个候选可用。`,
    ...overrides,
  };
}

const MODELS = [
  model({ model_config_id: 'm1', wire_model_id: 'wire-model-a' }),
  model({ model_config_id: 'm2', wire_model_id: 'wire-model-b' }),
  model({ model_config_id: 'm3', wire_model_id: 'wire-model-c' }),
];

beforeEach(() => {
  fetchSlotFallbacks.mockReset();
  fetchSlotFallbacks.mockResolvedValue(slotData());
  addFallback.mockReset();
  moveFallback.mockReset();
  removeFallback.mockReset();
});

describe('不会自动切换这件事必须写在脸上', () => {
  it('常驻说明写清「只登记候选、失败时会问你、不自动切换」', async () => {
    render(<FallbackPage models={MODELS} />);
    const notice = await screen.findByText(/只登记候选/);
    expect(notice.textContent).toContain('不会自动切换');
    expect(notice.textContent).toContain('你点了才换');
  });

  it('说明里给出为什么不自动降级', async () => {
    // 只说「不自动」用户会觉得是功能缺失。要说清代价。
    render(<FallbackPage models={MODELS} />);
    const notice = await screen.findByText(/只登记候选/);
    expect(notice.textContent).toContain('文风漂移');
  });

  it('界面上不出现降级链箭头这类暗示自动的写法', async () => {
    const { container } = render(<FallbackPage models={MODELS} />);
    await screen.findByText(/只登记候选/);
    const text = container.textContent ?? '';
    // 设计稿写的是「Sonnet 4→DeepSeek V4 Pro」。那个箭头就是「自动接管」的暗示。
    expect(text).not.toMatch(/自动降级链/);
    expect(text).not.toMatch(/wire-model-b\s*→/);
  });
});

describe('候选列表', () => {
  it('按优先级编号列出，显示 wire ID 与供应商', async () => {
    fetchSlotFallbacks.mockResolvedValue(slotData({
      candidates: [
        candidate({ fallback_id: 'f1', wire_model_id: 'wire-model-b', priority: 1 }),
        candidate({
          fallback_id: 'f2', model_config_id: 'm3',
          wire_model_id: 'wire-model-c', priority: 2,
        }),
      ],
    }));
    const { container } = render(<FallbackPage models={MODELS} />);

    await waitFor(() => expect(screen.getByText('wire-model-b')).toBeTruthy());
    expect([...container.querySelectorAll('.fb-rank')].map(n => n.textContent))
      .toEqual(['1', '2']);
  });

  it('停用的候选仍列出，但标明闸门上不可选', async () => {
    // 悄悄少一个选项，用户会以为自己没登记过。
    fetchSlotFallbacks.mockResolvedValue(slotData({
      candidates: [candidate({ enabled: false })],
      usable_count: 0,
      message: '登记了 1 个候选，但全都被停用了。',
    }));
    render(<FallbackPage models={MODELS} />);

    expect(await screen.findByText('wire-model-b')).toBeTruthy();
    expect(screen.getByText(/闸门上不可选/)).toBeTruthy();
  });

  it('备注显示出来', async () => {
    // 半年后回看时，「为什么这里备的是它」通常已经想不起来。
    fetchSlotFallbacks.mockResolvedValue(slotData({
      candidates: [candidate({ note: '便宜且够用' })],
    }));
    render(<FallbackPage models={MODELS} />);
    expect(await screen.findByText('便宜且够用')).toBeTruthy();
  });

  it('主模型未绑定时标出来', async () => {
    fetchSlotFallbacks.mockResolvedValue(slotData({
      primary_model_config_id: null, primary_wire_model_id: null, candidates: [],
      usable_count: 0, message: '槽位还没有绑定主模型。',
    }));
    render(<FallbackPage models={MODELS} />);
    expect(await screen.findByText('未绑定')).toBeTruthy();
  });

  it('显示后端给的说明，不自己拼一句', async () => {
    // 后端已经区分了三种空（没绑主模型 / 没登记 / 全停用），各有不同的下一步。
    fetchSlotFallbacks.mockResolvedValue(slotData({
      candidates: [], usable_count: 0,
      message: '还没有登记备用候选。登记之后，主模型调用失败时会问你要不要改用其中一个重试本节点——不会自动切换。',
    }));
    render(<FallbackPage models={MODELS} />);
    expect(await screen.findByText(/还没有登记备用候选/)).toBeTruthy();
  });
});

describe('增删与排序', () => {
  it('登记一个候选', async () => {
    addFallback.mockResolvedValue(slotData());
    render(<FallbackPage models={MODELS} />);

    const select = await screen.findByLabelText('选择要登记为备用的模型');
    await userEvent.selectOptions(select, 'm3');
    await userEvent.click(screen.getByRole('button', { name: '登记为备用' }));

    expect(addFallback).toHaveBeenCalledWith('creative_longform', 'm3');
  });

  it('已登记的与主模型不出现在下拉里', async () => {
    /*
     * 出现了也只会被后端拒绝（400），而让用户点了才被拒绝是最差的顺序。
     * m1 是主模型，m2 已登记，所以只剩 m3。
     */
    render(<FallbackPage models={MODELS} />);
    const select = await screen.findByLabelText('选择要登记为备用的模型');
    const values = [...select.querySelectorAll('option')].map(o => o.getAttribute('value'));
    expect(values).toEqual(['', 'm3']);
  });

  it('没有可选模型时区分「一个都没配」与「都登记过了」', async () => {
    const { unmount } = render(<FallbackPage models={[]} />);
    expect(await screen.findByText(/先到「模型管理」添加一个/)).toBeTruthy();
    unmount();

    fetchSlotFallbacks.mockResolvedValue(slotData({
      candidates: [
        candidate({ fallback_id: 'f1', model_config_id: 'm2' }),
        candidate({ fallback_id: 'f2', model_config_id: 'm3' }),
      ],
    }));
    render(<FallbackPage models={MODELS} />);
    expect(await screen.findByText(/都登记过了/)).toBeTruthy();
  });

  it('上下移动按优先级发请求，首尾两端各禁一个方向', async () => {
    fetchSlotFallbacks.mockResolvedValue(slotData({
      candidates: [
        candidate({ fallback_id: 'f1', wire_model_id: 'wire-model-b', priority: 1 }),
        candidate({
          fallback_id: 'f2', model_config_id: 'm3',
          wire_model_id: 'wire-model-c', priority: 2,
        }),
      ],
    }));
    moveFallback.mockResolvedValue(slotData());
    render(<FallbackPage models={MODELS} />);

    await waitFor(() => expect(screen.getByLabelText('上移：wire-model-c')).toBeTruthy());
    // 给一个能点但没效果的按钮比禁用更糟。
    expect((screen.getByLabelText('上移：wire-model-b') as HTMLButtonElement).disabled)
      .toBe(true);
    expect((screen.getByLabelText('下移：wire-model-c') as HTMLButtonElement).disabled)
      .toBe(true);

    await userEvent.click(screen.getByLabelText('上移：wire-model-c'));
    expect(moveFallback).toHaveBeenCalledWith('f2', 1);
  });

  it('移除一个候选', async () => {
    removeFallback.mockResolvedValue(slotData({ candidates: [] }));
    render(<FallbackPage models={MODELS} />);
    await userEvent.click(await screen.findByLabelText('移除：wire-model-b'));
    expect(removeFallback).toHaveBeenCalledWith('f1');
  });
});

describe('切槽位', () => {
  it('换槽位后按新槽位取数', async () => {
    render(<FallbackPage models={MODELS} />);
    await waitFor(() => expect(fetchSlotFallbacks)
      .toHaveBeenCalledWith('creative_longform'));

    await userEvent.selectOptions(
      screen.getByLabelText('选择能力槽位'), 'review_reasoning',
    );
    await waitFor(() => expect(fetchSlotFallbacks)
      .toHaveBeenLastCalledWith('review_reasoning'));
  });

  it('九个槽位都能选，可选槽位标注可留空', async () => {
    render(<FallbackPage models={MODELS} />);
    const select = await screen.findByLabelText('选择能力槽位');
    const options = [...select.querySelectorAll('option')];
    expect(options).toHaveLength(9);
    expect(options.filter(o => (o.textContent ?? '').includes('可留空'))).toHaveLength(2);
  });
});

describe('失败路径', () => {
  it('读取失败时说出原因', async () => {
    fetchSlotFallbacks.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<FallbackPage models={MODELS} />);
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByText(/HTTP 500/)).toBeTruthy();
  });

  it('写操作失败时说出原因，且不清空已有列表', async () => {
    removeFallback.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<FallbackPage models={MODELS} />);
    await userEvent.click(await screen.findByLabelText('移除：wire-model-b'));

    expect(await screen.findByText(/HTTP 500/)).toBeTruthy();
    // 一次失败不该把整份配置清空——那会让用户以为候选丢了。
    expect(screen.getByText('wire-model-b')).toBeTruthy();
  });
});
