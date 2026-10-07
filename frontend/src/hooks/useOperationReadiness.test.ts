import { act, renderHook, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { useOperationReadiness } from '@/hooks/useOperationReadiness';
import { getOperationReadiness } from '@/services/modelsClient';
import type { OperationReadiness, ReadinessReport } from '@/types/models';
vi.mock('@/services/modelsClient', () => ({ getOperationReadiness: vi.fn() }));

it('专项改变后旧本机响应不能覆盖新的云端检查结果', async () => {
  const pending: ((value: OperationReadiness) => void)[] = [];
  vi.mocked(getOperationReadiness).mockImplementation(() => new Promise(resolve => { pending.push(resolve); }));
  const report = { ready: false, operations: {}, unbound_required_slots: [], unbound_optional_slots: [], blocked_features: [], degraded_features: [], provider_issues: [] } as ReadinessReport;
  const { result, rerender } = renderHook(({ checks }) => useOperationReadiness(report, 'chapter_generate', checks, 0), { initialProps: { checks: [] as string[] } });
  rerender({ checks: ['redline'] });
  await act(async () => { pending[1]!({ ready: true, requires_cloud_consent: true, issues: [], consumers: [] }); });
  await waitFor(() => expect(result.current.value?.requires_cloud_consent).toBe(true));
  await act(async () => { pending[0]!({ ready: true, requires_cloud_consent: false, issues: [], consumers: [] }); });
  expect(result.current.value?.requires_cloud_consent).toBe(true);
  expect(getOperationReadiness).toHaveBeenLastCalledWith('chapter_generate', ['redline'], 0);
});
