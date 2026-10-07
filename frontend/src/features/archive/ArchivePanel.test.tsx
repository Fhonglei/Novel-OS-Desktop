/**
 * 导出 / 导入 / 还原点测试。
 *
 * ## 最重要的两条
 *
 * 1. **恢复还原点必须二次确认。** 它会用备份替换当前数据库，此后的改动
 *    全部丢失。少一道确认，用户误点一次就没了几万字。
 * 2. **导入必须先校验。** 直接导入也能跑，但用户点下去之前看不到包里
 *    是什么；导入后要撤销就只能删项目。
 *
 * 这两条都是「点错一次就来不及」的操作，所以用测试钉住闸门本身，
 * 而不只是钉住成功路径。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ArchivePanel } from '@/features/archive/ArchivePanel';
import {
  createRestorePoint,
  createWorkspaceRestorePoint,
  downloadExport,
  exportProject,
  importArchive,
  importUploadedArchive,
  inspectArchive,
  listRestorePoints,
  restoreBackup,
  uploadArchive,
  verifyRestorePoint,
} from '@/services/inspectorClient';
import type { UploadArchiveResult } from '@/types/inspector';

vi.mock('@/services/inspectorClient', () => ({
  exportProject: vi.fn(),
  downloadExport: vi.fn(),
  inspectArchive: vi.fn(),
  importArchive: vi.fn(),
  importUploadedArchive: vi.fn(),
  uploadArchive: vi.fn(),
  createRestorePoint: vi.fn(),
  createWorkspaceRestorePoint: vi.fn(),
  listRestorePoints: vi.fn(),
  verifyRestorePoint: vi.fn(),
  restoreBackup: vi.fn(),
}));

const mocked = {
  exportProject: vi.mocked(exportProject),
  downloadExport: vi.mocked(downloadExport),
  inspectArchive: vi.mocked(inspectArchive),
  importArchive: vi.mocked(importArchive),
  importUploadedArchive: vi.mocked(importUploadedArchive),
  uploadArchive: vi.mocked(uploadArchive),
  createRestorePoint: vi.mocked(createRestorePoint),
  createWorkspaceRestorePoint: vi.mocked(createWorkspaceRestorePoint),
  listRestorePoints: vi.mocked(listRestorePoints),
  verifyRestorePoint: vi.mocked(verifyRestorePoint),
  restoreBackup: vi.mocked(restoreBackup),
};

beforeEach(() => {
  for (const mock of Object.values(mocked)) mock.mockReset();
  mocked.listRestorePoints.mockResolvedValue([]);
});

function restorePoint(overrides = {}) {
  return {
    backup_id: 'b1', created_at: '2026-08-19T10:00:00+00:00',
    label: '改大纲之前', filename: 'novel-os-2026-08-19-b1.db',
    bytes: 2_400_000, sha256: 'abc', integrity_check: 'ok',
    ...overrides,
  };
}

function renderPanel(projectId = 'p1') {
  const onProjectsChanged = vi.fn();
  const onOpenProject = vi.fn();
  const rendered = render(
    <ArchivePanel projectId={projectId} onProjectsChanged={onProjectsChanged} onOpenProject={onOpenProject} />,
  );
  return { onProjectsChanged, onOpenProject, ...rendered };
}

function pathInput() {
  if (screen.queryByPlaceholderText('导出目录内的归档文件路径') === null) {
    fireEvent.click(screen.getByRole('button', { name: '使用本机导出路径' }));
  }
  return screen.getByPlaceholderText('导出目录内的归档文件路径');
}

function uploadedArchive(): UploadArchiveResult {
  return {
    upload_id: '1234567890abcdef1234567890abcdef', bytes: 24,
    expires_at: '2026-09-11T09:00:00+00:00', message: '归档校验通过，请核对预览。',
    manifest: {
      format: 'novel-os-project-archive', format_version: 2,
      created_at: '2026-09-10T09:00:00+00:00', app_version: '0.1.0',
      project_id: 'original', project_title: '浏览器归档', archive_id: 'a1',
      table_counts: { chapters: 3, bible_assets: 2 }, content_digest: 'a'.repeat(64),
      optional_entities: [], excluded_entities: {},
    },
  };
}

function chooseFile(name = '我的作品.zip') {
  const file = new File(['归档文件内容'], name, { type: 'application/zip' });
  fireEvent.change(screen.getByLabelText('选择归档文件'), { target: { files: [file] } });
  return file;
}

describe('导出', () => {
  it('未选项目时导出按钮置灰并说明原因', async () => {
    renderPanel('');
    const button = screen.getByRole('button', { name: '导出' }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.getAttribute('title')).toBe('请先在顶栏选择项目');
  });

  it('导出成功后显示路径与条目数，并可填入导入框', async () => {
    mocked.exportProject.mockResolvedValue({
      path: 'D:/Novel-OS-Desktop-Data/exports/novel-os-p1.zip',
      archive_id: 'a1', bytes: 1_500_000,
      table_counts: { chapters: 12, bible_assets: 48 }, content_digest: 'abc',
    });
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: '导出' }));

    /*
     * 路径同时出现在状态提示与结果块里。结果块现在是设计稿的 `.kv` 行
     * （标签与值分在两个元素里），所以按值本身断言而不是「文件：路径」
     * 这种拼在一起的文案——后者依赖标签与值在同一个文本节点，
     * 换成键值行就找不到了。
     */
    await waitFor(() => expect(
      screen.getAllByText('D:/Novel-OS-Desktop-Data/exports/novel-os-p1.zip').length,
    ).toBeGreaterThanOrEqual(1));
    expect(screen.getByText(/章节 12 条/)).toBeTruthy();
    // 大小要能看到：导出包多大决定用户是否愿意传给别人。
    expect(screen.getByText('1.4 MB')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '填入导入框' }));
    const input = screen.getByPlaceholderText('导出目录内的归档文件路径') as HTMLInputElement;
    expect(input.value).toBe('D:/Novel-OS-Desktop-Data/exports/novel-os-p1.zip');
  });

  it('下载按 archive_id 请求，不传路径', async () => {
    /*
     * 这一条守的是安全边界，不是功能：后端刻意只接受 archive_id，
     * 因为拼客户端给的路径去读盘就是路径穿越入口，而这台机器上导出目录
     * 旁边放着全部书稿与加密密钥。前端要是图省事传 path，后端就得重新
     * 接收路径参数，那道边界就白设了。
     */
    mocked.exportProject.mockResolvedValue({
      path: 'D:/Novel-OS-Desktop-Data/exports/我的小说-a1b2c3d4.novel-os-export.zip',
      archive_id: 'a1b2c3d4e5f60718293a4b5c6d7e8f90', bytes: 1_500_000,
      table_counts: { chapters: 12, bible_assets: 48 }, content_digest: 'abc',
    });
    mocked.downloadExport.mockResolvedValue('我的小说-a1b2c3d4.novel-os-export.zip');

    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: '导出' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '下载' })).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: '下载' }));
    await waitFor(() => expect(mocked.downloadExport).toHaveBeenCalledWith(
      'a1b2c3d4e5f60718293a4b5c6d7e8f90',
    ));
    // 只传了 id，没有第二个参数——传路径会让后端不得不重新接收路径。
    expect(mocked.downloadExport.mock.calls[0]).toHaveLength(1);
  });

  it('下载成功后回显浏览器实际保存的文件名', async () => {
    /*
     * 回显真实文件名而不是「下载完成」：用户接着要去下载目录里找它。
     * 名字来自响应头，可能与导出目录里的不完全一致（浏览器去重会加后缀），
     * 所以显示后端/浏览器给的那个，不要前端自己拼一个。
     */
    mocked.exportProject.mockResolvedValue({
      path: 'D:/exports/长夜-9f8e7d6c.novel-os-export.zip',
      archive_id: '9f8e7d6c5b4a39281706f5e4d3c2b1a0', bytes: 900,
      table_counts: {}, content_digest: 'd',
    });
    mocked.downloadExport.mockResolvedValue('长夜-9f8e7d6c.novel-os-export.zip');

    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: '导出' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '下载' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '下载' }));

    await waitFor(() => expect(
      screen.getByText(/长夜-9f8e7d6c\.novel-os-export\.zip/),
    ).toBeTruthy());
  });

  it('下载失败时透出后端原话，不吞错', async () => {
    /*
     * 导出件被手动删掉是正常情况（导出目录用户可以随手整理），
     * 后端为此专门写了「重新导出一次即可」。吞掉这句话，用户就只看到
     * 一个失败状态，不知道下一步该干什么。
     */
    mocked.exportProject.mockResolvedValue({
      path: 'D:/exports/x-11112222.novel-os-export.zip',
      archive_id: '11112222333344445555666677778888', bytes: 900,
      table_counts: {}, content_digest: 'd',
    });
    mocked.downloadExport.mockRejectedValue(
      new Error('下载失败：找不到这个导出件。它可能已经被手动删除或移走了。重新导出一次即可。'),
    );

    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: '导出' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '下载' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '下载' }));

    await waitFor(() => expect(screen.getByText(/重新导出一次即可/)).toBeTruthy());
  });
});

describe('导入', () => {
  it('未校验时导入按钮置灰，并说明要先校验', () => {
    renderPanel();
    const button = screen.getByRole('button', { name: '导入' }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.getAttribute('title')).toBe('请先校验导入包');
  });

  it('校验后显示包内清单，再允许导入', async () => {
    mocked.inspectArchive.mockResolvedValue({
      manifest: {
        format: 'novel-os-project', format_version: 1,
        created_at: '2026-08-18T09:00:00+00:00', app_version: '0.1.0',
        project_id: 'old', project_title: '黑焰纪', archive_id: 'a1',
        table_counts: { chapters: 30, bible_assets: 120 },
        content_digest: 'abc', optional_entities: [], excluded_entities: {},
      },
      message: '导入包校验通过；导入时将创建新项目，不会覆盖既有项目。',
    });
    renderPanel();

    fireEvent.change(pathInput(), {
      target: { value: 'D:/exports/x.zip' },
    });
    fireEvent.click(screen.getByRole('button', { name: '先校验' }));

    await waitFor(() => expect(screen.getByText('《黑焰纪》')).toBeTruthy());
    expect(screen.getByText(/章节 30 条/)).toBeTruthy();
    expect(screen.getByText(/不会覆盖既有项目/)).toBeTruthy();
    expect((screen.getByRole('button', { name: '导入' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('导入成功后刷新项目列表', async () => {
    mocked.inspectArchive.mockResolvedValue({
      manifest: {
        format: 'novel-os-project', format_version: 1,
        created_at: '2026-08-18T09:00:00+00:00', app_version: '0.1.0',
        project_id: 'old', project_title: '黑焰纪', archive_id: 'a1',
        table_counts: {}, content_digest: 'abc',
        optional_entities: [], excluded_entities: {},
      },
      message: '导入包校验通过。',
    });
    mocked.importArchive.mockResolvedValue({
      project_id: 'new', title: '黑焰纪（副本）', imported_counts: { chapters: 30 },
    });
    const { onProjectsChanged } = renderPanel();

    fireEvent.change(pathInput(), {
      target: { value: 'D:/exports/x.zip' },
    });
    fireEvent.click(screen.getByRole('button', { name: '先校验' }));
    await waitFor(() => expect((screen.getByRole('button', { name: '导入' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: '导入' }));

    await waitFor(() => expect(onProjectsChanged).toHaveBeenCalled());
    expect(screen.getByText('已导入《黑焰纪（副本）》。')).toBeTruthy();
  });

  it('改了路径要重新校验，不能沿用上一次的校验结果', async () => {
    mocked.inspectArchive.mockResolvedValue({
      manifest: {
        format: 'novel-os-project', format_version: 1,
        created_at: '2026-08-18T09:00:00+00:00', app_version: '0.1.0',
        project_id: 'old', project_title: '黑焰纪', archive_id: 'a1',
        table_counts: {}, content_digest: 'abc',
        optional_entities: [], excluded_entities: {},
      },
      message: '导入包校验通过。',
    });
    renderPanel();
    const input = pathInput();

    fireEvent.change(input, { target: { value: 'D:/exports/x.zip' } });
    fireEvent.click(screen.getByRole('button', { name: '先校验' }));
    await waitFor(() =>
      expect((screen.getByRole('button', { name: '导入' }) as HTMLButtonElement).disabled).toBe(false));

    // 换成另一个文件后，上一次的校验结论对它不成立。
    fireEvent.change(input, { target: { value: 'D:/exports/y.zip' } });
    expect((screen.getByRole('button', { name: '导入' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('校验失败时显示后端的中文原因', async () => {
    mocked.inspectArchive.mockRejectedValue(
      new Error('调用后端接口失败：导入文件必须位于本地导出目录。'),
    );
    renderPanel();
    fireEvent.change(pathInput(), {
      target: { value: 'C:/somewhere/x.zip' },
    });
    fireEvent.click(screen.getByRole('button', { name: '先校验' }));

    /*
     * 用 getAllByRole：回收站现在也在这一屏（设计稿第三节），它读不到数据时
     * 自己也渲染一个 alert。收窄成 getByRole 会撞在「找到多个」上，
     * 而那时失败信息指向查询写法，不是「这条中文原因在不在」。
     */
    await waitFor(() => expect(
      screen.getAllByRole('alert').map(node => node.textContent).join(' '),
    ).toContain('必须位于本地导出目录'));
  });
});

describe('浏览器文件导入', () => {
  it('先上传校验并显示预览，确认后使用暂存编号导入并打开新作品', async () => {
    const uploaded = uploadedArchive();
    mocked.uploadArchive.mockResolvedValue(uploaded);
    mocked.importUploadedArchive.mockResolvedValue({ project_id: 'new-book', title: '新作品', imported_counts: { chapters: 3 } });
    const { onProjectsChanged, onOpenProject } = renderPanel();
    const file = chooseFile();
    fireEvent.change(screen.getByPlaceholderText('留空则用包里的原标题'), { target: { value: '新作品' } });

    expect(mocked.importUploadedArchive).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '先校验' }));
    await screen.findByText('《浏览器归档》');
    expect(mocked.uploadArchive).toHaveBeenCalledWith(file);
    expect(mocked.inspectArchive).not.toHaveBeenCalled();
    expect(mocked.importUploadedArchive).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '导入' }));
    await screen.findByText('已导入《新作品》。');
    expect(mocked.importUploadedArchive).toHaveBeenCalledWith(uploaded.upload_id, '新作品', uploaded.manifest.content_digest);
    expect(onProjectsChanged).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: '打开《新作品》' }));
    expect(onOpenProject).toHaveBeenCalledWith('new-book');
  });

  it('更换文件后旧预览失效，失败保留所选文件和新作品标题以便重试', async () => {
    mocked.uploadArchive.mockResolvedValueOnce(uploadedArchive()).mockRejectedValueOnce(new Error('归档数据校验失败，请重新选择导出包。'));
    renderPanel();
    chooseFile('第一份.zip');
    fireEvent.click(screen.getByRole('button', { name: '先校验' }));
    await screen.findByText('《浏览器归档》');
    chooseFile('第二份.zip');
    fireEvent.change(screen.getByPlaceholderText('留空则用包里的原标题'), { target: { value: '保留我的标题' } });
    expect((screen.getByRole('button', { name: '导入' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByText('《浏览器归档》')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '先校验' }));
    await screen.findByText('归档数据校验失败，请重新选择导出包。');
    expect(screen.getByText(/第二份.zip/)).toBeTruthy();
    expect((screen.getByPlaceholderText('留空则用包里的原标题') as HTMLInputElement).value).toBe('保留我的标题');
    expect((screen.getByRole('button', { name: '先校验' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('导入失败保留预览和输入，不重复上传即可重试', async () => {
    mocked.uploadArchive.mockResolvedValue(uploadedArchive());
    mocked.importUploadedArchive.mockRejectedValueOnce(new Error('工作台暂时繁忙，请稍后重试。'))
      .mockResolvedValueOnce({ project_id: 'retry-book', title: '重试副本', imported_counts: {} });
    renderPanel();
    chooseFile();
    fireEvent.change(screen.getByPlaceholderText('留空则用包里的原标题'), { target: { value: '重试副本' } });
    fireEvent.click(screen.getByRole('button', { name: '先校验' }));
    await screen.findByText('《浏览器归档》');
    fireEvent.click(screen.getByRole('button', { name: '导入' }));
    await screen.findByText('工作台暂时繁忙，请稍后重试。');
    expect(screen.getByText('《浏览器归档》')).toBeTruthy();
    expect((screen.getByPlaceholderText('留空则用包里的原标题') as HTMLInputElement).value).toBe('重试副本');
    fireEvent.click(screen.getByRole('button', { name: '导入' }));
    await screen.findByText('已导入《重试副本》。');
    expect(mocked.uploadArchive).toHaveBeenCalledTimes(1);
  });

  it('空文件不能触发上传', () => {
    renderPanel();
    fireEvent.change(screen.getByLabelText('选择归档文件'), {
      target: { files: [new File([], '空归档.zip', { type: 'application/zip' })] },
    });
    expect(screen.getByText('所选文件为空，请选择有效归档。')).toBeTruthy();
    expect((screen.getByRole('button', { name: '先校验' }) as HTMLButtonElement).disabled).toBe(true);
    expect(mocked.uploadArchive).not.toHaveBeenCalled();
  });
});

describe('还原点', () => {
  it('创建还原点后刷新列表', async () => {
    mocked.createRestorePoint.mockResolvedValue(restorePoint());
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: '新建还原点' }));

    await waitFor(() => expect(mocked.createRestorePoint).toHaveBeenCalledWith('p1', '手动还原点'));
    expect(mocked.listRestorePoints).toHaveBeenCalledTimes(2);
  });

  it('列表显示标签、大小与校验状态', async () => {
    mocked.listRestorePoints.mockResolvedValue([restorePoint()]);
    renderPanel();

    await waitFor(() => expect(screen.getByText('改大纲之前')).toBeTruthy());
    expect(screen.getByText(/2\.3 MB/)).toBeTruthy();
    expect(screen.getByText('已校验')).toBeTruthy();
  });

  /**
   * 走设计稿的 `.cx-tbl` 栅格表，不是堆叠列表。
   *
   * 只断结构与列头：列宽是行内样式，钉住数值等于把 CSS 抄进测试，
   * 设计稿调一次列宽这里就红一次。而「有没有列头」「列头是不是这五个」
   * 是回退成堆叠列表时一定会变的那一层。
   */
  it('还原点走栅格表，列头与设计稿一致', async () => {
    mocked.listRestorePoints.mockResolvedValue([restorePoint()]);
    const { container } = renderPanel();

    await waitFor(() => expect(screen.getByText('改大纲之前')).toBeTruthy());
    expect(container.querySelector('.cx-tbl')).toBeTruthy();
    const head = container.querySelector('.cx-r.head');
    expect(head).toBeTruthy();
    expect([...head!.querySelectorAll('span')].map(n => n.textContent))
      .toEqual(['还原点', '建立时间', '大小', '校验', '操作']);
    // 列头与数据行必须同宽，否则表格错开一列。
    const row = container.querySelector('.cx-r:not(.head)') as HTMLElement;
    expect(row.style.gridTemplateColumns)
      .toBe((head as HTMLElement).style.gridTemplateColumns);
  });

  it('恢复的二次确认跨整行，不塞进操作格里', async () => {
    /*
     * 后果有三句话。塞进最后那一格（一百多 px 宽）会被压成一条竖线，
     * 而这是这一屏唯一不可逆的操作——这几句必须能读完。
     */
    mocked.listRestorePoints.mockResolvedValue([restorePoint()]);
    const { container } = renderPanel();

    await waitFor(() => expect(screen.getByRole('button', { name: '恢复' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '恢复' }));

    const confirm = container.querySelector('.restore-confirm');
    expect(confirm).toBeTruthy();
    // 不在栅格行内部：在行里就是在某一格里。
    expect(confirm!.closest('.cx-r')).toBeNull();
  });

  /**
   * 这条是本文件最重要的断言。
   *
   * 点一次「恢复」只应该展开确认区，不能真的恢复。
   */
  it('点「恢复」不立即执行，只展开确认区', async () => {
    mocked.listRestorePoints.mockResolvedValue([restorePoint()]);
    renderPanel();

    await waitFor(() => expect(screen.getByRole('button', { name: '恢复' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '恢复' }));

    expect(mocked.restoreBackup).not.toHaveBeenCalled();
    // 确认区必须写清后果，而不只是问「确定吗」。
    expect(screen.getByText(/所有作品的正文、已确认设定/)).toBeTruthy();
    expect(document.querySelector('.restore-confirm')?.textContent).toContain('数据库内的模型与路由');
    expect(screen.getByRole('button', { name: '确认恢复' })).toBeTruthy();
  });

  it('二次确认后才真的恢复，并刷新项目列表', async () => {
    mocked.listRestorePoints.mockResolvedValue([restorePoint()]);
    mocked.restoreBackup.mockResolvedValue({ message: '还原点已恢复，应用服务已重新连接。' });
    // 恢复前会先自动建一个当前状态的还原点（阶段 7）。
    mocked.createRestorePoint.mockResolvedValue({
      ...restorePoint(), backup_id: 'safety', label: '恢复前自动备份',
    });
    const { onProjectsChanged } = renderPanel();

    await waitFor(() => expect(screen.getByRole('button', { name: '恢复' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '恢复' }));
    fireEvent.click(screen.getByRole('button', { name: '确认恢复' }));

    await waitFor(() => expect(mocked.restoreBackup).toHaveBeenCalledWith('b1'));
    expect(onProjectsChanged).toHaveBeenCalled();
    await waitFor(() => expect(screen.getByText(/应用服务已重新连接/)).toBeTruthy());
  });

  it('恢复前先建一个当前状态的还原点，顺序不能反', async () => {
    /*
     * 「恢复错了想回来」是很常见的第二个动作，而恢复本身不可逆——
     * 没有这一步就回不来。顺序也钉住：反过来的话恢复已经发生，
     * 当前状态已经没了，再建的还原点是恢复后的状态。
     */
    const calls: string[] = [];
    mocked.listRestorePoints.mockResolvedValue([restorePoint()]);
    mocked.createRestorePoint.mockImplementation(async () => {
      calls.push('createRestorePoint');
      return { ...restorePoint(), backup_id: 'safety', label: '恢复前自动备份' };
    });
    mocked.restoreBackup.mockImplementation(async () => {
      calls.push('restoreBackup');
      return { message: '还原点已恢复。' };
    });
    renderPanel();

    await waitFor(() => expect(screen.getByRole('button', { name: '恢复' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '恢复' }));
    /*
     * 「包括 Canon」在两处各出现一次：列表下方的常驻说明，与点开恢复后的
     * 确认区。两处都该有——前者让用户在决定「要不要建还原点」时就知道后果，
     * 后者是不可逆操作前的最后一次告知。所以这里断言确认区那一处，
     * 不用全局 getByText。
     */
    const confirm = document.querySelector('.restore-confirm');
    expect(confirm).not.toBeNull();
    expect(confirm?.textContent).toContain('已确认设定（Canon）');
    fireEvent.click(screen.getByRole('button', { name: '确认恢复' }));

    await waitFor(() => expect(calls).toEqual(['createRestorePoint', 'restoreBackup']));
    // 并且要告诉用户那个自动备份叫什么，否则他不知道从哪回来。
    await waitFor(() => expect(screen.getByText(/恢复前自动备份/)).toBeTruthy());
  });

  it('确认区可以取消，取消后不执行', async () => {
    mocked.listRestorePoints.mockResolvedValue([restorePoint()]);
    renderPanel();

    await waitFor(() => expect(screen.getByRole('button', { name: '恢复' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '恢复' }));
    fireEvent.click(screen.getByRole('button', { name: '取消' }));

    expect(mocked.restoreBackup).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '确认恢复' })).toBeNull();
  });

  it('校验按钮单独可用，不需要确认', async () => {
    mocked.listRestorePoints.mockResolvedValue([restorePoint()]);
    mocked.verifyRestorePoint.mockResolvedValue({ backup_id: 'b1', integrity_check: 'ok' });
    renderPanel();

    await waitFor(() => expect(screen.getByRole('button', { name: '校验' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '校验' }));

    await waitFor(() => expect(mocked.verifyRestorePoint).toHaveBeenCalledWith('b1'));
  });

  it('读取还原点列表失败时给出重试', async () => {
    mocked.listRestorePoints.mockRejectedValue(new Error('调用后端接口失败：HTTP 503'));
    renderPanel();
    // 同上：回收站也可能渲染 alert，所以取全部再拼起来找。
    await waitFor(() => expect(
      screen.getAllByRole('alert').map(node => node.textContent).join(' '),
    ).toContain('HTTP 503'));
    // 读不到列表时必须劝阻在这个状态下还原——无法确认要还原到哪一个。
    expect(screen.getByText(/恢复操作已停用/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
  });

  it('恢复前备份失败时停止，不调用整库恢复', async () => {
    mocked.listRestorePoints.mockResolvedValue([restorePoint()]);
    mocked.createRestorePoint.mockRejectedValue(new Error('空间不足，未能创建恢复前备份。'));
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: '恢复' }));
    fireEvent.click(screen.getByRole('button', { name: '确认恢复' }));
    await screen.findByText('空间不足，未能创建恢复前备份。');
    expect(mocked.restoreBackup).not.toHaveBeenCalled();
  });

  it('校验失败后不再显示已校验，恢复按钮停用', async () => {
    mocked.listRestorePoints.mockResolvedValue([restorePoint()]);
    mocked.verifyRestorePoint.mockRejectedValue(new Error('还原点校验失败。'));
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: '校验' }));
    await screen.findByText('还原点校验失败。');
    expect(screen.queryByText('已校验')).toBeNull();
    expect(screen.getByText('需重新校验')).toBeTruthy();
    expect((screen.getByRole('button', { name: '恢复' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('没有当前作品仍可创建整个工作台的还原点', async () => {
    mocked.createWorkspaceRestorePoint.mockResolvedValue(restorePoint());
    renderPanel('');
    fireEvent.click(screen.getByRole('button', { name: '新建还原点' }));
    await waitFor(() => expect(mocked.createWorkspaceRestorePoint).toHaveBeenCalledWith('手动还原点'));
    expect(mocked.createRestorePoint).not.toHaveBeenCalled();
  });
});


it('慢保存结束前不得备份或还原，保存失败保留当前工作台', async () => {
  mocked.listRestorePoints.mockResolvedValue([restorePoint()]);
  let finish!: (saved: boolean) => void;
  const before = vi.fn(() => new Promise<boolean>(resolve => { finish = resolve; }));
  const restored = vi.fn(async () => {});
  render(<ArchivePanel projectId="p1" onProjectsChanged={vi.fn()} onBeforeRestore={before} onRestored={restored} />);
  fireEvent.click(await screen.findByRole('button', { name: '恢复' }));
  fireEvent.click(screen.getByRole('button', { name: '确认恢复' }));
  await waitFor(() => expect(before).toHaveBeenCalledTimes(1));
  expect(mocked.createRestorePoint).not.toHaveBeenCalled();
  expect(mocked.restoreBackup).not.toHaveBeenCalled();
  finish(false);
  expect(await screen.findByText('当前草稿尚未保存，未执行还原。')).toBeTruthy();
  expect(restored).not.toHaveBeenCalled();
  expect(mocked.restoreBackup).not.toHaveBeenCalled();
});

it('还原成功发送独立工作台失效事件，不复用仅刷新作品列表的回调', async () => {
  const events: string[] = [];
  mocked.listRestorePoints.mockResolvedValue([restorePoint()]);
  mocked.createRestorePoint.mockImplementation(async () => { events.push('backup'); return restorePoint(); });
  mocked.restoreBackup.mockImplementation(async () => { events.push('restore'); return { message: '成功' }; });
  const onProjectsChanged = vi.fn();
  render(<ArchivePanel projectId="p1" onProjectsChanged={onProjectsChanged}
    onBeforeRestore={async () => { events.push('saved'); return true; }}
    onRestored={async () => { events.push('invalidate-workspace'); }}
    onRestoreFinished={() => { events.push('unlock'); }} />);
  fireEvent.click(await screen.findByRole('button', { name: '恢复' }));
  fireEvent.click(screen.getByRole('button', { name: '确认恢复' }));
  await waitFor(() => expect(events).toEqual(['saved', 'backup', 'restore', 'invalidate-workspace', 'unlock']));
  expect(onProjectsChanged).not.toHaveBeenCalled();
});
