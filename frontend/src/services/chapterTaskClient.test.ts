import { beforeEach, describe, expect, it, vi } from 'vitest';

import { findLatestChapterTask } from '@/services/chapterTaskClient';
import { callSidecar } from '@/services/sidecarClient';
import type { JobView } from '@/services/wizardClient';

vi.mock('@/services/sidecarClient', () => ({ callSidecar: vi.fn() }));

function job(overrides: Partial<JobView> = {}): JobView {
  return { job_id: 'j1', project_id: 'p1', chapter_id: 'c1', job_type: 'chapter_generate',
    status: 'pending', current_node: null, progress_note: null, ...overrides };
}

beforeEach(() => { vi.resetAllMocks(); });

describe('本章最近任务使用完整分页列表', () => {
  it.each(['pending', 'failed', 'completed'])('保留 %s 状态，不限定未完成任务', async status => {
    const item = job({ status });
    vi.mocked(callSidecar).mockResolvedValue({ items: [item], total: 1 });
    expect(await findLatestChapterTask('p1', 'c1')).toEqual(item);
    expect(callSidecar).toHaveBeenCalledWith('/api/jobs?project_id=p1&limit=200&offset=0', {});
  });

  it('第一页只有其他章和选区任务时，继续翻页找到本章整章任务', async () => {
    const item = job({ job_id: 'target', status: 'failed' });
    vi.mocked(callSidecar)
      .mockResolvedValueOnce({ items: [
        job({ chapter_id: 'other' }), job({ project_id: 'other' }), job({ job_type: 'selection_polish' }),
      ], total: 4 })
      .mockResolvedValueOnce({ items: [item], total: 4 });
    expect(await findLatestChapterTask('p1', 'c1')).toEqual(item);
    expect(callSidecar).toHaveBeenLastCalledWith('/api/jobs?project_id=p1&limit=200&offset=3', {});
  });

  it('取服务端最新排序中第一条匹配，不被更早的活跃任务替代', async () => {
    const newest = job({ job_id: 'new', status: 'failed' });
    vi.mocked(callSidecar).mockResolvedValue({ items: [newest, job({ status: 'running' })], total: 2 });
    expect(await findLatestChapterTask('p1', 'c1')).toEqual(newest);
    expect(callSidecar).toHaveBeenCalledTimes(1);
  });

  it('空页停止翻页，项目或章节为空时不请求', async () => {
    vi.mocked(callSidecar).mockResolvedValue({ items: [], total: 5 });
    expect(await findLatestChapterTask('p1', 'c1')).toBeNull();
    expect(await findLatestChapterTask('', 'c1')).toBeNull();
    expect(await findLatestChapterTask('p1', '')).toBeNull();
    expect(callSidecar).toHaveBeenCalledTimes(1);
  });

  it('取消信号传入请求，换章取消后不接受迟到的匹配项', async () => {
    const controller = new AbortController();
    vi.mocked(callSidecar).mockResolvedValue({ items: [job()], total: 1 });
    const result = findLatestChapterTask('p1', 'c1', controller.signal);
    controller.abort();
    expect(await result).toBeNull();
    expect(callSidecar).toHaveBeenCalledWith(expect.any(String), { signal: controller.signal });
  });

  it('已取消的请求不开始翻页，网络失败保持错误以供调用方提示重试', async () => {
    const controller = new AbortController();
    controller.abort();
    expect(await findLatestChapterTask('p1', 'c1', controller.signal)).toBeNull();
    expect(callSidecar).not.toHaveBeenCalled();
    vi.mocked(callSidecar).mockRejectedValue(new Error('连接中断'));
    await expect(findLatestChapterTask('p1', 'c1')).rejects.toThrow('连接中断');
  });
});
