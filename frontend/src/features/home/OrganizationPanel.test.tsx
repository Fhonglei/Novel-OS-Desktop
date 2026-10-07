import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { OrganizationPanel } from './OrganizationPanel';
import { loadVolumeTree } from '@/services/novelClient';
import { listManagedProjects, setProjectHidden, moveChapter } from '@/services/organizationClient';

vi.mock('@/services/novelClient', () => ({ loadVolumeTree: vi.fn() }));
vi.mock('@/services/organizationClient', () => ({ listManagedProjects: vi.fn(), setProjectHidden: vi.fn(), renameVolume: vi.fn(), moveChapter: vi.fn() }));

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(listManagedProjects).mockResolvedValue([{ project_id: 'p', title: '作品', volume_count: 2, chapter_count: 1, is_hidden: true }]);
  vi.mocked(loadVolumeTree).mockResolvedValue([
    { volume: { volume_id: 'v1', project_id: 'p', volume_number: 1, title: '原卷', chapter_count: 1 }, chapters: [{ chapter_id: 'c', volume_id: 'v1', chapter_number: 1, title: '草稿', status: 'drafting', word_count: 0, has_draft: true }] },
    { volume: { volume_id: 'v2', project_id: 'p', volume_number: 2, title: '新卷', chapter_count: 0 }, chapters: [] },
  ]);
});

async function openProject() {
  fireEvent.click(screen.getByText('作品与目录整理'));
  await screen.findByText('作品（已隐藏） · p');
  fireEvent.change(screen.getByLabelText('整理作品'), { target: { value: 'p' } });
  await screen.findByText('第 1 卷 原卷');
}

describe('作品与目录整理', () => {
  it('按需读取，并允许恢复隐藏作品', async () => {
    const onChanged = vi.fn();
    render(<OrganizationPanel onChanged={onChanged} />);
    expect(listManagedProjects).not.toHaveBeenCalled();
    await openProject();
    fireEvent.click(screen.getByText('恢复作品显示'));
    await waitFor(() => expect(setProjectHidden).toHaveBeenCalledWith('p', false));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });

  it('移动携带原卷，失败不显示成功也不刷新外层', async () => {
    const onChanged = vi.fn();
    vi.mocked(moveChapter).mockRejectedValue(new Error('章节还有未结束的任务。'));
    render(<OrganizationPanel onChanged={onChanged} />);
    await openProject();
    fireEvent.change(screen.getByLabelText('整理卷'), { target: { value: 'v1' } });
    fireEvent.change(screen.getByLabelText('移动章节'), { target: { value: 'c' } });
    fireEvent.change(screen.getByLabelText('目标卷'), { target: { value: 'v2' } });
    fireEvent.click(screen.getByText('移动到目标卷'));
    await screen.findByRole('alert');
    expect(moveChapter).toHaveBeenCalledWith('c', 'v1', 'v2');
    expect(onChanged).not.toHaveBeenCalled();
    expect(screen.queryByText(/章节已移动/)).toBeNull();
  });
});
