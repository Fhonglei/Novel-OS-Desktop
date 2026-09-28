/**
 * `useNovelTree` 行为测试。
 *
 * 重点不是「渲染成功」，而是几条容易写错、写错了用户会直接受损的行为：
 * 加载失败不清空已有数据与已有选择、切项目时丢弃过期响应、
 * 创建成功才自动选中、创建失败要报错且返回 false。
 */

import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useNovelTree } from '@/hooks/useNovelTree';
import {
  createChapter,
  createProject,
  createVolume,
  listProjects,
  loadVolumeTree,
} from '@/services/novelClient';
import { chapterStub, projectStub, volumeStub } from '@/test/novelTreeFixture';

vi.mock('@/services/novelClient', () => ({
  listProjects: vi.fn(),
  createProject: vi.fn(),
  listVolumes: vi.fn(),
  createVolume: vi.fn(),
  listChapters: vi.fn(),
  createChapter: vi.fn(),
  loadVolumeTree: vi.fn(),
}));

const mockedListProjects = vi.mocked(listProjects);
const mockedLoadTree = vi.mocked(loadVolumeTree);
const mockedCreateProject = vi.mocked(createProject);
const mockedCreateVolume = vi.mocked(createVolume);
const mockedCreateChapter = vi.mocked(createChapter);

function setup(projectId = '') {
  const onSelectProject = vi.fn();
  const onSelectChapter = vi.fn();
  const rendered = renderHook(
    (props: { projectId: string }) => useNovelTree({
      projectId: props.projectId,
      onSelectProject,
      onSelectChapter,
    }),
    { initialProps: { projectId } },
  );
  return { ...rendered, onSelectProject, onSelectChapter };
}

beforeEach(() => {
  // setup.ts 的 restoreAllMocks 不清 vi.fn() 的调用记录，
  // 不清会让「未选项目时不新建卷」误读到上一个用例的调用。
  vi.clearAllMocks();
  mockedListProjects.mockResolvedValue([]);
  mockedLoadTree.mockResolvedValue([]);
});

describe('useNovelTree 项目列表', () => {
  it('加载成功后给出项目列表且不带错误', async () => {
    mockedListProjects.mockResolvedValue([
      projectStub({ project_id: 'p1', title: '长夜将至' }),
      projectStub({ project_id: 'p2', title: '第二部' }),
    ]);
    const { result } = setup();
    await waitFor(() => expect(result.current.projectsLoading).toBe(false));
    expect(result.current.projects.map(item => item.title)).toEqual(['长夜将至', '第二部']);
    expect(result.current.projectsError).toBeNull();
  });

  it('列表为空时是空数组而不是错误——「还没有项目」与「读不到」是两件事', async () => {
    mockedListProjects.mockResolvedValue([]);
    const { result } = setup();
    await waitFor(() => expect(result.current.projectsLoading).toBe(false));
    expect(result.current.projects).toEqual([]);
    expect(result.current.projectsError).toBeNull();
  });

  it('加载失败时给出中文错误，且不把列表伪装成空', async () => {
    mockedListProjects.mockRejectedValue(
      new Error('调用后端接口 /api/projects 失败：HTTP 401'),
    );
    const { result } = setup();
    await waitFor(() => expect(result.current.projectsLoading).toBe(false));
    expect(result.current.projectsError).toContain('/api/projects 失败');
    expect(result.current.projects).toEqual([]);
  });

  it('刷新失败时保留上一次成功取到的列表，不清空', async () => {
    mockedListProjects.mockResolvedValue([projectStub({ title: '已存在的项目' })]);
    const { result } = setup();
    await waitFor(() => expect(result.current.projects).toHaveLength(1));

    mockedListProjects.mockRejectedValue(new Error('后端不可用'));
    await act(async () => { await result.current.reloadProjects(); });

    expect(result.current.projectsError).toContain('后端不可用');
    // 关键：仍然有那一个项目。清空会让界面谎称「还没有项目」。
    expect(result.current.projects.map(item => item.title)).toEqual(['已存在的项目']);
  });
});

describe('useNovelTree 卷章树', () => {
  it('切换项目加载失败也不再暴露旧项目目录', async () => {
    mockedLoadTree.mockResolvedValueOnce([volumeStub({ volume_id: 'old-volume' })]);
    const { result, rerender } = setup('p1');
    await waitFor(() => expect(result.current.tree).toHaveLength(1));
    mockedLoadTree.mockRejectedValueOnce(new Error('新项目目录加载失败'));
    rerender({ projectId: 'p2' });
    expect(result.current.tree).toEqual([]);
    await waitFor(() => expect(result.current.treeError).toBe('新项目目录加载失败'));
    expect(result.current.tree).toEqual([]);
  });

  it('清空项目后迟到的旧目录响应不能重新出现', async () => {
    let resolveTree!: (value: ReturnType<typeof volumeStub>[]) => void;
    mockedLoadTree.mockImplementationOnce(() => new Promise(resolve => { resolveTree = resolve; }));
    const { result, rerender } = setup('p1');
    await waitFor(() => expect(mockedLoadTree).toHaveBeenCalledWith('p1'));
    rerender({ projectId: '' });
    await act(async () => { resolveTree([volumeStub({ volume_id: 'old-volume' })]); });
    expect(result.current.tree).toEqual([]);
    expect(result.current.treeLoading).toBe(false);
  });

  it('未选项目时不请求卷章树', async () => {
    const { result } = setup('');
    await waitFor(() => expect(result.current.projectsLoading).toBe(false));
    expect(mockedLoadTree).not.toHaveBeenCalled();
    expect(result.current.tree).toEqual([]);
  });

  it('选中项目后按该项目 id 加载卷章树', async () => {
    mockedLoadTree.mockResolvedValue([
      volumeStub({ volume_id: 'v1', title: '开篇' }, [chapterStub({ title: '起风了' })]),
    ]);
    const { result, rerender } = setup('');
    await waitFor(() => expect(result.current.projectsLoading).toBe(false));

    rerender({ projectId: 'p1' });
    await waitFor(() => expect(result.current.tree).toHaveLength(1));

    expect(mockedLoadTree).toHaveBeenCalledWith('p1');
    expect(result.current.tree[0]?.chapters[0]?.title).toBe('起风了');
    expect(result.current.treeError).toBeNull();
  });

  it('切换项目时重新按新项目加载', async () => {
    const { rerender } = setup('p1');
    await waitFor(() => expect(mockedLoadTree).toHaveBeenCalledWith('p1'));
    rerender({ projectId: 'p2' });
    await waitFor(() => expect(mockedLoadTree).toHaveBeenCalledWith('p2'));
  });

  it('卷章加载失败时给出中文错误', async () => {
    mockedLoadTree.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    const { result } = setup('p1');
    await waitFor(() => expect(result.current.treeError).not.toBeNull());
    expect(result.current.treeError).toContain('HTTP 500');
    expect(result.current.treeLoading).toBe(false);
  });

  it('先发的请求后回来时被丢弃，不把旧项目的树画到新项目下', async () => {
    let resolveFirst: (value: never[]) => void = () => {};
    mockedLoadTree.mockImplementationOnce(
      () => new Promise(resolve => { resolveFirst = resolve as (value: never[]) => void; }),
    );
    const secondTree = [volumeStub({ volume_id: 'v-second', title: '第二个项目的卷' })];
    mockedLoadTree.mockResolvedValueOnce(secondTree);

    const { result, rerender } = setup('p1');
    await waitFor(() => expect(mockedLoadTree).toHaveBeenCalledWith('p1'));
    rerender({ projectId: 'p2' });
    await waitFor(() => expect(result.current.tree).toEqual(secondTree));

    // 旧请求现在才落地，必须被忽略。
    await act(async () => { resolveFirst([]); });
    expect(result.current.tree).toEqual(secondTree);
  });
});

describe('useNovelTree 创建', () => {
  it('新建项目成功后自动选中它、清空章节选择并刷新列表', async () => {
    const { result, onSelectProject, onSelectChapter } = setup();
    await waitFor(() => expect(result.current.projectsLoading).toBe(false));
    mockedCreateProject.mockResolvedValue(projectStub({ project_id: 'new-p', title: '新书' }));
    mockedListProjects.mockResolvedValue([projectStub({ project_id: 'new-p', title: '新书' })]);

    let created = false;
    await act(async () => { created = await result.current.addProject('新书'); });

    expect(created).toBe(true);
    expect(mockedCreateProject).toHaveBeenCalledWith('新书');
    expect(onSelectProject).toHaveBeenCalledWith('new-p');
    // 切到新项目必须清空上一个项目的章节，否则中栏会读别的项目的正文。
    expect(onSelectChapter).toHaveBeenCalledWith('');
    expect(result.current.projects.map(item => item.title)).toEqual(['新书']);
  });

  it('新建项目失败时返回 false、给出中文错误、不选中任何项目', async () => {
    const { result, onSelectProject } = setup();
    await waitFor(() => expect(result.current.projectsLoading).toBe(false));
    mockedCreateProject.mockRejectedValue(new Error('调用后端接口 /api/projects 失败：HTTP 400'));

    let created = true;
    await act(async () => { created = await result.current.addProject('坏标题'); });

    expect(created).toBe(false);
    expect(result.current.createError).toContain('HTTP 400');
    expect(onSelectProject).not.toHaveBeenCalled();
  });

  it('新建章节成功后自动选中它——建完就能直接开始写', async () => {
    const { result, onSelectChapter } = setup('p1');
    await waitFor(() => expect(result.current.treeLoading).toBe(false));
    mockedCreateChapter.mockResolvedValue(chapterStub({ chapter_id: 'new-c' }));

    let created = false;
    await act(async () => { created = await result.current.addChapter('v1', '第一章'); });

    expect(created).toBe(true);
    expect(mockedCreateChapter).toHaveBeenCalledWith('v1', '第一章');
    expect(onSelectChapter).toHaveBeenCalledWith('new-c');
  });

  it('新建卷成功后重新加载树', async () => {
    const { result } = setup('p1');
    await waitFor(() => expect(result.current.treeLoading).toBe(false));
    const callsBefore = mockedLoadTree.mock.calls.length;
    mockedCreateVolume.mockResolvedValue(volumeStub().volume);

    await act(async () => { await result.current.addVolume('第一卷'); });

    expect(mockedCreateVolume).toHaveBeenCalledWith('p1', '第一卷');
    expect(mockedLoadTree.mock.calls.length).toBeGreaterThan(callsBefore);
  });

  it('未选项目时不允许新建卷', async () => {
    const { result } = setup('');
    await waitFor(() => expect(result.current.projectsLoading).toBe(false));
    let created = true;
    await act(async () => { created = await result.current.addVolume('无处安放的卷'); });
    expect(created).toBe(false);
    expect(mockedCreateVolume).not.toHaveBeenCalled();
  });
});
