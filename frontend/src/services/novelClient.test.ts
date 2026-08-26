/**
 * `novelClient` 测试：路径拼接、请求体、以及卷章树的排序契约。
 *
 * 这里 mock 的是 `callSidecar`，所以断言的是「发出了什么请求」，
 * 而不是「后端会怎么回」——后端行为由 backend/tests 覆盖。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  createChapter,
  createProject,
  createVolume,
  listChapters,
  listProjects,
  listVolumes,
  loadVolumeTree,
} from '@/services/novelClient';
import { callSidecar } from '@/services/sidecarClient';
import { chapterStub, projectStub, volumeStub } from '@/test/novelTreeFixture';

vi.mock('@/services/sidecarClient', () => ({ callSidecar: vi.fn() }));

const mockedCall = vi.mocked(callSidecar);

beforeEach(() => { vi.clearAllMocks(); });

describe('novelClient 请求形状', () => {
  it('项目列表走 GET /api/projects', async () => {
    mockedCall.mockResolvedValue([]);
    await listProjects();
    expect(mockedCall).toHaveBeenCalledWith('/api/projects');
  });

  it('新建项目只发 title，不覆盖后端的创作参数默认值', async () => {
    mockedCall.mockResolvedValue(projectStub());
    await createProject('长夜将至');
    expect(mockedCall).toHaveBeenCalledWith('/api/projects', {
      method: 'POST',
      body: JSON.stringify({ title: '长夜将至' }),
    });
  });

  it('卷列表按项目查，路径参数被转义', async () => {
    mockedCall.mockResolvedValue([]);
    await listVolumes('a/b?c');
    expect(mockedCall).toHaveBeenCalledWith('/api/projects/a%2Fb%3Fc/volumes');
  });

  it('章节列表按卷查', async () => {
    mockedCall.mockResolvedValue([]);
    await listChapters('vol-9');
    expect(mockedCall).toHaveBeenCalledWith('/api/volumes/vol-9/chapters');
  });

  it('新建卷不传 volume_number，让后端取下一个可用卷号', async () => {
    mockedCall.mockResolvedValue(volumeStub().volume);
    await createVolume('proj-1', '第一卷');
    expect(mockedCall).toHaveBeenCalledWith('/api/projects/proj-1/volumes', {
      method: 'POST',
      body: JSON.stringify({ title: '第一卷' }),
    });
  });

  it('新建章节不传 chapter_number，也不传正文', async () => {
    mockedCall.mockResolvedValue(chapterStub());
    await createChapter('vol-1', '起风了');
    const [, init] = mockedCall.mock.calls[0] ?? [];
    const body = JSON.parse((init as RequestInit).body as string);
    // 规格最高原则 13：正文只能经草稿保存 / 正文写入 / 提交进入。
    expect(Object.keys(body)).toEqual(['title']);
  });
});

describe('loadVolumeTree 排序契约', () => {
  it('卷按 volume_number 升序、章按 chapter_number 升序，不依赖后端返回顺序', async () => {
    mockedCall.mockImplementation(async (path: string) => {
      if (path === '/api/projects/p1/volumes') {
        return [
          volumeStub({ volume_id: 'v2', volume_number: 2, title: '风暴' }).volume,
          volumeStub({ volume_id: 'v1', volume_number: 1, title: '开篇' }).volume,
        ] as never;
      }
      if (path === '/api/volumes/v1/chapters') {
        return [
          chapterStub({ chapter_id: 'c2', chapter_number: 2, title: '入城' }),
          chapterStub({ chapter_id: 'c1', chapter_number: 1, title: '起风了' }),
        ] as never;
      }
      if (path === '/api/volumes/v2/chapters') {
        return [chapterStub({ chapter_id: 'c3', chapter_number: 3, title: '暗流' })] as never;
      }
      throw new Error(`未预期的请求路径：${path}`);
    });

    const tree = await loadVolumeTree('p1');

    expect(tree.map(entry => entry.volume.volume_number)).toEqual([1, 2]);
    expect(tree[0]?.chapters.map(chapter => chapter.chapter_number)).toEqual([1, 2]);
    expect(tree[0]?.chapters[0]?.title).toBe('起风了');
    expect(tree[1]?.chapters.map(chapter => chapter.title)).toEqual(['暗流']);
  });

  it('没有卷时返回空数组，不额外请求章节', async () => {
    mockedCall.mockResolvedValue([]);
    const tree = await loadVolumeTree('p1');
    expect(tree).toEqual([]);
    expect(mockedCall).toHaveBeenCalledTimes(1);
  });

  it('任一卷的章节请求失败就整体抛出，不返回半棵树', async () => {
    mockedCall.mockImplementation(async (path: string) => {
      if (path === '/api/projects/p1/volumes') {
        return [
          volumeStub({ volume_id: 'v1', volume_number: 1 }).volume,
          volumeStub({ volume_id: 'v2', volume_number: 2 }).volume,
        ] as never;
      }
      if (path === '/api/volumes/v1/chapters') return [] as never;
      throw new Error('调用后端接口 /api/volumes/v2/chapters 失败：HTTP 500');
    });

    // 半棵树比明确的错误更糟：用户会以为第二卷真的没有章节。
    await expect(loadVolumeTree('p1')).rejects.toThrow('HTTP 500');
  });
});
