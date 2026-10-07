import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { TaskInputs } from './TaskInputs';
import { callSidecar } from '@/services/sidecarClient';

vi.mock('@/services/sidecarClient', () => ({ callSidecar: vi.fn() }));
it('读取指定任务的冻结资料，不查询章节最新资料', async () => {
  vi.mocked(callSidecar).mockResolvedValue({ packet: { total_tokens: 20, sections: [
    { source_type: 'external_reference', source_id: 'ref-old', content: '旧任务的原文快照', token_count: 20 },
  ], source_manifest: [] } });
  const user = userEvent.setup();
  render(<TaskInputs jobId="old-job" />);
  await user.click(screen.getByRole('button', { name: '读取本任务输入资料' }));
  expect(callSidecar).toHaveBeenCalledWith('/api/jobs/old-job/context-packet');
  expect(await screen.findByText('旧任务的原文快照')).toBeTruthy();
  expect(screen.getByText(/本章外部参考（非正式事实）/)).toBeTruthy();
});
