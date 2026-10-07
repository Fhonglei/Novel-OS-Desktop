import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { callSidecar } from '@/services/sidecarClient';
import { StyleDiagnosisPanel } from './StyleDiagnosisPanel';
vi.mock('@/services/sidecarClient', () => ({ callSidecar: vi.fn() }));
const ready = { ready: true, message: '已就绪', requires_cloud_consent: false };
const result = { draft_hash: '1234567890123456', stale: false, observations: [{ quote: '原文', problem: '重复', suggestion: '减少重复' }], model_name: '测试模型', tokens_in: 12, tokens_out: 13 };
const props = { chapterId: 'c', projectId: 'p', text: '原文', flush: vi.fn(async () => true), disabled: false, consented: false };
beforeEach(() => { vi.clearAllMocks(); vi.mocked(callSidecar).mockResolvedValue(ready); });
describe('手动文风诊断', () => {
  it('初始只读配置，点击才调用模型；改文后报告标记过期', async () => {
    const view = render(<StyleDiagnosisPanel {...props} />);
    fireEvent.click(screen.getByText('可选文风诊断'));
    await screen.findByText('已就绪');
    expect(callSidecar).toHaveBeenCalledTimes(1);
    vi.mocked(callSidecar).mockResolvedValueOnce(result);
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '诊断当前稿件' })));
    expect(props.flush).toHaveBeenCalledOnce();
    expect(callSidecar).toHaveBeenLastCalledWith('/api/chapters/c/style-diagnosis', expect.objectContaining({ method: 'POST' }));
    expect(screen.getByText('减少重复', { exact: false })).toBeTruthy();
    view.rerender(<StyleDiagnosisPanel {...props} text="改过的稿件" />);
    expect(screen.getByText(/稿件已变化/)).toBeTruthy();
  });
  it('云端未告知不可调用，刷新后可读取新的本机配置', async () => {
    vi.mocked(callSidecar).mockResolvedValueOnce({ ...ready, requires_cloud_consent: true });
    render(<StyleDiagnosisPanel {...props} />);
    fireEvent.click(screen.getByText('可选文风诊断'));
    await screen.findByText(/本次诊断使用云端模型/);
    expect((screen.getByRole('button', { name: '诊断当前稿件' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: '刷新文风模型配置' }));
    await waitFor(() => expect((screen.getByRole('button', { name: '诊断当前稿件' }) as HTMLButtonElement).disabled).toBe(false));
  });
});
