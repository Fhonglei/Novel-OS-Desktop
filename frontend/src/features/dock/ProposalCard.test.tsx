import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { ProposalCard, proposalFromCard } from './ProposalCard';
import type { ActionCard } from '@/types/chat';

const card: ActionCard = {
  card_type: 'save_as_candidate', title: '候选提案', request_id: 'request-1', payload_hash: 'exact-preview',
  items: [{ name: '林舟', content: '领航员' }, { name: '北港', content: '港口' }],
};

describe('批量提案批准', () => {
  it('只发送当前选中条目与预览指纹，空选择不能批准', async () => {
    const accept = vi.fn().mockResolvedValue(undefined);
    render(<ProposalCard proposal={proposalFromCard(card, 'm')} onAccept={accept} onReject={vi.fn()} onEdit={vi.fn()} />);
    fireEvent.click(screen.getByText('林舟', { selector: 'summary' }));
    fireEvent.click(screen.getByText('北港', { selector: 'summary' }));
    fireEvent.click(screen.getByLabelText('批准北港'));
    fireEvent.click(screen.getByRole('button', { name: '批准所选（1 项）' }));
    await waitFor(() => expect(accept).toHaveBeenCalledWith({ selected_item_indices: [0], expected_payload_hash: 'exact-preview' }));
    fireEvent.click(screen.getByLabelText('批准林舟'));
    expect(screen.getByRole('button', { name: '批准所选（0 项）' })).toHaveProperty('disabled', true);
  });

  it('刷新后的部分失败保留原卡和仅重试失败项入口', async () => {
    const accept = vi.fn().mockResolvedValue(undefined);
    render(<ProposalCard proposal={proposalFromCard({ ...card, request_status: 'confirmed', batch_results: [
      { item_index: 0, name: '林舟', state: 'succeeded', result_ref: 'asset-1', error: null },
      { item_index: 1, name: '北港', state: 'failed', result_ref: null, error: '写入中断' },
    ] }, 'm')} onAccept={accept} onReject={vi.fn()} onEdit={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: '重试失败项' }));
    await waitFor(() => expect(accept).toHaveBeenCalledWith(undefined));
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.getByText('已保存')).toBeTruthy();
    expect(screen.getByText('失败：写入中断')).toBeTruthy();
  });
});
