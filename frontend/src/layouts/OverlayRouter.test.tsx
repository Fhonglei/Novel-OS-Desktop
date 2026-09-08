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

function renderRouter(view: OverlayView, onOpenView = vi.fn(), onOpenSettings = vi.fn()) {
  /*
   * `consented: false` 是让拦截提示出现的那一档：未同意云端传输时
   * Phase8Workspace 会算出 intercept，StyleProfilePanel 才渲染
   * 「打开模型设置」。已同意的话这个按钮根本不存在，测试会变成空断言。
   *
   * `settingsFocus={null}` 是这里的正确值：本文件断言的是**发出去**的落点
   * （OverlayRouter 把 `onOpenSettings` 接到了哪里），不是收回来的落点
   * ——后者归 ModelSettingsPanel.test.tsx 的焦点用例。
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
      onOpenSettings={onOpenSettings}
      settingsFocus={null}
      onOpenBibleSection={vi.fn()}
    />
  </ChapterContextProvider>);

  return { onOpenView, onOpenSettings };
}

describe('覆盖层里的「去设置」不能是死按钮', () => {
  it('文风档案的「打开模型设置」带着 consent 目标打开设置', async () => {
    const { onOpenView, onOpenSettings } = renderRouter('style');

    /*
     * 覆盖层全部 React.lazy，所以要等 chunk 到位。
     * findByRole 自带等待，不用手写 waitFor。
     */
    const button = await screen.findByRole('button', { name: '打开模型设置' });
    // 死按钮的第一个特征：可点、不禁用，看起来完全正常。
    expect((button as HTMLButtonElement).disabled).toBe(false);

    button.click();

    /*
     * 断言落在「带着目标打开设置」这件事上。
     *
     * 原先只断言 onOpenView('settings')：那会把用户丢在模型管理页，
     * 同意钮在整屏最底部（缺陷 B2）。拦截成因是未同意，所以目标必须是
     * consent——接线错误只在真正接线的这一层看得见。
     */
    await waitFor(() => expect(onOpenSettings).toHaveBeenCalledWith('consent'));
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
