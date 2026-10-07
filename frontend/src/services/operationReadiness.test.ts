import { describe, expect, it, vi } from 'vitest';
import { ensureOperationReady, getOperationReadiness } from '@/services/modelsClient';
import { callSidecar } from '@/services/sidecarClient';
vi.mock('@/services/sidecarClient', () => ({ callSidecar: vi.fn() }));

describe('操作模型检查契约', () => {
  it('专项与修订轮次原样交给后端核对', async () => {
    vi.mocked(callSidecar).mockResolvedValue({ ready: true, requires_cloud_consent: false, issues: [], consumers: [] });
    await getOperationReadiness('chapter_generate', ['continuity', 'redline'], 0);
    expect(callSidecar).toHaveBeenCalledWith('/api/readiness/operations/chapter_generate?specialist_checks=continuity%2Credline&revision_max_rounds=0');
  });
  it('本机配置无需云端告知，混合配置仍需告知', async () => {
    vi.mocked(callSidecar).mockResolvedValue({ ready: true, requires_cloud_consent: false, issues: [], consumers: [] });
    await expect(ensureOperationReady('summary', false)).resolves.toBeUndefined();
    vi.mocked(callSidecar).mockResolvedValue({ ready: true, requires_cloud_consent: true, issues: [], consumers: [] });
    await expect(ensureOperationReady('chapter_generate', false)).rejects.toThrow('云端传输告知');
  });
  it('任务能力不支持时不因连接成功放行', async () => {
    vi.mocked(callSidecar).mockResolvedValue({ ready: false, requires_cloud_consent: false, issues: ['模型未声明支持结构化输出'], consumers: [] });
    await expect(ensureOperationReady('memory_extract', true)).rejects.toThrow('模型未声明支持结构化输出');
  });
});
