/**
 * 覆盖层路由的去处接线。
 *
 * ## 为什么这条守卫必须在这一层
 *
 * 「打开模型设置」这个按钮由 `StyleProfilePanel` 渲染、`Phase8Workspace` 转发，
 * 而**决定它通向哪里**的是 OverlayRouter 传下去的 `onOpenSettings`。
 * `Phase8Workspace.test.tsx:94` 只断言按钮存在、且它自己传的是 `vi.fn()`——
 * 于是 OverlayRouter 传一个空函数下来时，那条测试照样绿，按钮照样是死的。
 *
 * 缺的不是断言强度，是断言位置：接线错误只在真正接线的那一层看得见。
 *
 * 判据写在 `navDestinations.ts`：还没做的去处要「可点、点开说明原因」，
 * 而不是留一个点了没反应的死按钮。一个可点不禁用、点了什么都不发生的按钮，
 * 比置灰更糟——用户不知道是自己点错了还是程序坏了。
 */

import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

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
  rejectRevisionPatch: vi.fn(),
  saveCraftReference: vi.fn(),
}));

const fetchChapterContext = vi.fn();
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

function renderRouter(view: OverlayView, onOpenView = vi.fn()) {
  /*
   * `consented: false` 是让拦截提示出现的那一档：未同意云端传输时
   * Phase8Workspace 会算出 blockedReason，StyleProfilePanel 才渲染
   * 「打开模型设置」。已同意的话这个按钮根本不存在，测试会变成空断言。
   */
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
      onOpenBibleSection={vi.fn()}
    />
  </ChapterContextProvider>);

  return { onOpenView };
}

describe('覆盖层里的「去设置」不能是死按钮', () => {
  it('文风档案的「打开模型设置」真的把设置覆盖层打开', async () => {
    const { onOpenView } = renderRouter('style');

    /*
     * 覆盖层全部 React.lazy，所以要等 chunk 到位。
     * findByRole 自带等待，不用手写 waitFor。
     */
    const button = await screen.findByRole('button', { name: '打开模型设置' });
    // 死按钮的第一个特征：可点、不禁用，看起来完全正常。
    expect((button as HTMLButtonElement).disabled).toBe(false);

    button.click();

    /*
     * 断言落在「设置覆盖层被要求打开」这件事上，而不是「回调被调过」。
     * 传 vi.fn() 进 Phase8Workspace 的测试拦不住这个缺陷，因为缺陷正是
     * OverlayRouter 传了一个什么都不做的函数下来。
     */
    await waitFor(() => expect(onOpenView).toHaveBeenCalledWith('settings'));
  });
});
