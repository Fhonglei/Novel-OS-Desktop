/** 本地文风统计不受云端门禁影响；正文生成的授权跳转仍需接到真实设置落点。 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import { ChapterContextProvider } from '@/features/chapter/ChapterContextProvider';
import { OverlayRouter } from '@/layouts/OverlayRouter';
import { chapterContextStub } from '@/test/chapterContextFixture';
import type { CloudTransmissionConsentController } from '@/hooks/useCloudTransmissionConsent';
import type { OperationController } from '@/hooks/useOperation';
import type { ReadinessController } from '@/hooks/useReadiness';
import type { ThemeController } from '@/hooks/useTheme';
import type { OverlayView } from '@/types/ui';

/*
 * 三个 fetch 都给默认返回值，不用裸 `vi.fn()`：文风屏进屏即读，
 * resolve 出 undefined 会让组件在读 `result.profile` 时抛，
 * 表现为一堆 unhandled rejection——测试仍然通过，取数路径其实在报错。
 * （同一条理由见 Phase8Workspace.test.tsx 的 mock 说明。）
 */
vi.mock('@/services/phase8Client', () => ({
  confirmRevisionPatch: vi.fn(),
  distillStyleProfile: vi.fn(),
  fetchCraftReference: vi.fn(async () => null),
  fetchRevisionPatches: vi.fn(async () => ({ items: [], message: null })),
  fetchStyleProfile: vi.fn(async () => ({ profile: null })),
  fetchStyleProfileVersions: vi.fn(async () => ({ items: [], current_asset_id: null })),
  previewStyleProfile: vi.fn(async () => ({ profile: null, message: null })),
  rejectRevisionPatch: vi.fn(),
  saveCraftReference: vi.fn(),
}));

const fetchChapterContext = vi.fn();
// 这里验证真实组件的门禁接线，不把 Vitest 首次编译懒加载模块的时间当作按钮响应时间。
beforeAll(async () => { await import('@/features/wizard/ChapterWizard'); });
vi.mock('@/services/chapterContextClient', () => ({
  fetchChapterContext: (...args: unknown[]) => fetchChapterContext(...args),
}));

const operation = {
  busy: false,
  run: vi.fn(async (
    _label: string, action: (signal: AbortSignal) => Promise<void>,
  ) => action(new AbortController().signal)),
  reportError: vi.fn(),
  reportNotice: vi.fn(),
  operation: { status: 'idle', label: null, error: null, notice: null, cancellable: false },
  entries: [],
  cancel: vi.fn(),
  beginBusy: vi.fn(),
  endBusy: vi.fn(),
  clearConsole: vi.fn(),
} as unknown as OperationController;

const readiness = {
  readiness: {
    ready: true, unbound_required_slots: [], unbound_optional_slots: [],
    blocked_features: [], degraded_features: [], provider_issues: [],
  },
  loading: false,
  error: null,
  refresh: vi.fn(async () => {}),
} as unknown as ReadinessController;

beforeEach(() => {
  vi.clearAllMocks();
  fetchChapterContext.mockResolvedValue(chapterContextStub());
});

function renderRouter(view: OverlayView, onOpenView = vi.fn(), onOpenSettings = vi.fn()) {
  // 两个页面共享未授权状态，以确认门禁仅作用于需要调用模型的操作。
  const cloudTransmission = {
    consented: false,
    grant: vi.fn(),
    revoke: vi.fn(),
    loading: false,
    error: null,
  } as unknown as CloudTransmissionConsentController;

  render(<ChapterContextProvider chapterId="chapter-1" onChapterIdChange={vi.fn()}>
    <OverlayRouter
      view={view}
      onClose={vi.fn()}
      projectId="project-1"
      bibleSection="characters"
      bibleAssetId={null}
      operation={operation}
      readiness={readiness}
      cloudTransmission={cloudTransmission}
      onRefreshStudioProvider={vi.fn(async () => {})}
      onProjectsChanged={vi.fn()}
      onProjectCreated={vi.fn()}
      onPatchesChanged={vi.fn()}
      theme={{ theme: 'dark', toggleTheme: vi.fn() } as unknown as ThemeController}
      prose={{
        font: 'serif', fontSize: 16, lineHeight: 1.8, pageWidth: 720,
      } as never}
      onProseChange={vi.fn()}
      onResetProse={vi.fn()}
      display={{ lineNumbers: true } as never}
      onDisplayChange={vi.fn()}
      project={null}
      onOpenView={onOpenView}
      onOpenWizard={vi.fn()}
      onOpenSettings={onOpenSettings}
      settingsFocus={null}
      onOpenBibleSection={vi.fn()}
      onChaptersImported={vi.fn()}
    />
  </ChapterContextProvider>);

  return { onOpenView, onOpenSettings };
}

describe('覆盖层按实际能力决定门禁与去处', () => {
  it('文风档案在未同意云端时仍可准备本地统计，不要求跳转模型设置', async () => {
    const { onOpenView, onOpenSettings } = renderRouter('style');
    fireEvent.change(await screen.findByLabelText('本人样章'), {
      target: { value: '雪落在青石台阶上，沈砚推开旧门，看见故人留下的铜印。他收起铜印，走向院外。' },
    });
    fireEvent.click(screen.getByLabelText('我确认这段样本由本人创作'));
    expect(screen.getByRole<HTMLButtonElement>('button', { name: '预览本地统计' }).disabled).toBe(false);
    expect(screen.queryByRole('button', { name: '打开模型设置' })).toBeNull();
    expect(onOpenSettings).not.toHaveBeenCalled();
    expect(onOpenView).not.toHaveBeenCalled();
  });

  it('章节向导被拦下时，「去设置」同样带着目标打开设置', async () => {
    const { onOpenSettings } = renderRouter('wizard');

    const button = await screen.findByRole('button', { name: '去设置' });
    expect((button as HTMLButtonElement).disabled).toBe(false);

    button.click();

    /*
     * 向导原先连按钮都没有（缺陷 B1）。接线必须经过 OverlayRouter 这一层，
     * 不能只在 ChapterWizard 自己的测试里传 vi.fn()——那拦不住「路由没传」。
     */
    await waitFor(() => expect(onOpenSettings).toHaveBeenCalledWith('consent'));
  });
});
