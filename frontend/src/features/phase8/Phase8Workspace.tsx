/**
 * Phase 8 的三个人工验证面板（CraftReference / StyleProfile / RevisionPatch）。
 *
 * 来源：原 app/App.tsx 的单文件调试工作台。功能一比一迁过来，
 * 只把 busy / notice / error 换成 useOperation 的公共承载，
 * 并把 AbortSignal 透传给 client，让控制台上的取消按钮真的能中止请求。
 */

import { useState } from 'react';

import { CraftPanel } from '@/features/phase8/CraftPanel';
import { RevisionPatchPanel } from '@/features/phase8/RevisionPatchPanel';
import { StyleProfilePanel } from '@/features/phase8/StyleProfilePanel';
import {
  confirmRevisionPatch,
  distillStyleProfile,
  fetchCraftReference,
  fetchRevisionPatches,
  fetchStyleProfile,
  rejectRevisionPatch,
  saveCraftReference,
} from '@/services/phase8Client';
import type { CraftReference, RevisionPatch, StyleProfile } from '@/types/phase8';
import type { ReadinessReport } from '@/types/models';
import type { OperationController } from '@/hooks/useOperation';

/**
 * 这个组件负责的三块。
 *
 * 原先用的是中栏 9 标签时代的 `CenterView`（含 editor / studio / wizard…），
 * 那让类型比实际宽得多：传 'editor' 进来能通过编译，却什么也不渲染。
 * 现在收窄到它真正认识的三个值。
 */
export type Phase8View = 'craft' | 'style' | 'patches';

export const EMPTY_CRAFT: CraftReference = {
  genre: null, core_appeal: null,
  golden_finger: { what: null, limits: null, first_failure_chapter: null },
  protagonist_arc: { wants: null, obstacle: null, cost_per_volume: null },
  pacing: { payoff_interval_words: null, conflict_mix: { character: null, environment: null, self_conflict: null }, volume_length: null },
  cast: { female_lead_count: null, debut_chapters: [], role_differentiation: [] },
  foreshadow: { typical_span: null, max_open_count: null },
  hook: { type_distribution: {}, max_same_type_streak: null }, opening: { first_200_words: null },
  hard_constraints: [], version: null, updated_at: null,
};

interface Phase8WorkspaceProps {
  view: Phase8View;
  projectId: string;
  /** 章节 ID 由顶栏统一维护，和 Canon 确认视图共用同一个值。 */
  chapterId: string;
  operation: OperationController;
  readiness: ReadinessReport | null;
  consentedToCloudTransmission: boolean;
  onOpenSettings: () => void;
  /**
   * 确认 / 拒绝补丁成功后通知外层。
   *
   * 必须有这条通路：确认补丁会让服务端把 replacement_text 应用进
   * `chapters.draft_content`（`revision_patch_service.confirm`）。手稿区的
   * 编辑器缓冲区此刻还是旧文本，下一次自动保存会把刚应用的补丁整个覆盖回去，
   * 而且不报任何错——用户只看到「我确认了，可它又变回去了」。
   */
  onPatchesChanged?: () => void;
  /** 打开 Canon 确认。修订记录右栏那一组的出口。 */
  onOpenCanon?: (() => void) | undefined;
  /** 打开知识库。手法参考页「从知识库提取」的出口。 */
  onOpenKnowledge?: (() => void) | undefined;
}

export function Phase8Workspace({ view, projectId, chapterId, operation, readiness, consentedToCloudTransmission, onOpenSettings, onPatchesChanged, onOpenCanon, onOpenKnowledge }: Phase8WorkspaceProps) {
  const [craft, setCraft] = useState<CraftReference>(EMPTY_CRAFT);
  const [style, setStyle] = useState<StyleProfile | null>(null);
  /* 与补丁同一个理由：「读过但没有档案」与「还没读」是两件事。 */
  const [styleLoaded, setStyleLoaded] = useState(false);
  const [sample, setSample] = useState('');
  const [patches, setPatches] = useState<RevisionPatch[]>([]);
  /*
   * 「读过但没有补丁」与「还没读」必须分开（规格 23.1 不静默失败）。
   * 一个空数组答不了这个区别——前者说明审校没检出问题，后者说明还没查过。
   */
  const [patchesLoaded, setPatchesLoaded] = useState(false);
  const [patchesError, setPatchesError] = useState<string | null>(null);
  const { busy, run, reportError, reportNotice } = operation;

  async function loadCraft() {
    if (!projectId) { reportError('请先在顶栏选择一个项目。'); return; }
    await run('读取 CraftReference', async signal => {
      const result = await fetchCraftReference(projectId, signal);
      setCraft(result?.craft_reference ?? EMPTY_CRAFT);
      reportNotice(result ? 'CraftReference 已加载。' : '当前项目尚未配置 CraftReference。');
    });
  }

  async function saveCraft() {
    if (!projectId) { reportError('请先在顶栏选择一个项目。'); return; }
    await run('保存 CraftReference', async signal => {
      await saveCraftReference(projectId, craft, signal);
      reportNotice('CraftReference 保存成功。');
    });
  }

  async function loadStyle() {
    if (!projectId) { reportError('请先在顶栏选择一个项目。'); return; }
    await run('读取 StyleProfile', async signal => {
      const result = await fetchStyleProfile(projectId, signal);
      setStyle(result.profile);
      setStyleLoaded(true);
      reportNotice(result.profile ? '文风档案已加载。' : '当前项目还没有文风档案。');
    });
  }

  async function distill() {
    if (!projectId) { reportError('请先在顶栏选择一个项目。'); return; }
    await run('蒸馏 StyleProfile', async signal => {
      const result = await distillStyleProfile(projectId, sample, signal);
      setStyle(result.profile);
      setStyleLoaded(true);
      reportNotice('文风档案已蒸馏出新版本。旧版本不会被覆盖。');
    });
  }

  async function loadPatches() {
    if (!chapterId.trim()) { reportError('请先在左栏卷章树选择一章，或在顶栏选择章节。'); return; }
    setPatchesError(null);
    try {
      await run('读取修订补丁', async signal => {
        const result = await fetchRevisionPatches(chapterId, signal);
        setPatches(result.items);
        setPatchesLoaded(true);
        reportNotice(result.message ?? '修订补丁已加载。');
      });
    } catch (error) {
      // run 已经把错误报到控制台，这里另存一份给面板自己的错误态用。
      setPatchesError(error instanceof Error ? error.message : '读取修订补丁失败。');
    }
  }

  async function confirm(patch: RevisionPatch) {
    if (patch.status !== 'pending' || busy) return;
    await run('确认修订补丁', async signal => {
      try {
        await confirmRevisionPatch(patch.patch_id, signal);
      } catch (error) {
        // 保留 Phase 8 的原始提示：确认失败后补丁可能已失效，必须重新生成。
        throw new Error(`${error instanceof Error ? error.message : '确认补丁失败。'} 请刷新后重新生成补丁。`);
      }
      const result = await fetchRevisionPatches(chapterId, signal);
      setPatches(result.items);
      // 服务端已经改写了草稿，手稿区必须重载正文。
      onPatchesChanged?.();
    });
  }

  async function reject(patch: RevisionPatch) {
    const reason = window.prompt('请输入拒绝原因：');
    if (!reason?.trim() || busy) return;
    await run('拒绝修订补丁', async signal => {
      await rejectRevisionPatch(patch.patch_id, reason, signal);
      const result = await fetchRevisionPatches(chapterId, signal);
      setPatches(result.items);
      // 拒绝不改草稿，但标红要撤掉——这一条不再是待确认项了。
      onPatchesChanged?.();
    });
  }

  if (view === 'craft') {
    return <CraftPanel
      craft={craft}
      setCraft={setCraft}
      onLoad={() => void loadCraft()}
      onSave={() => void saveCraft()}
      disabled={busy}
      onOpenKnowledge={onOpenKnowledge}
    />;
  }
  if (view === 'style') {
    /*
      两道闸门分开算，各自给出自己的原因（规格 18.5：置灰要说明去哪配）。
      合成一个布尔量的话，用户看到按钮灰着但不知道是缺授权还是缺绑定。
    */
    const blockedReason = !consentedToCloudTransmission
      ? '蒸馏要把样章发给模型，需要先在设置里同意云端传输告知。'
      : readiness?.unbound_required_slots.includes('setting_structuring') === true
        ? '「结构化提取」槽位还没绑定模型，蒸馏用的就是它。'
        : null;
    return <StyleProfilePanel
      profile={style}
      loaded={styleLoaded}
      sample={sample}
      onSampleChange={setSample}
      onLoad={() => void loadStyle()}
      onDistill={() => void distill()}
      disabled={busy}
      blockedReason={blockedReason}
      onOpenSettings={onOpenSettings}
    />;
  }
  if (view === 'patches') {
    return <RevisionPatchPanel
      patches={patches}
      loaded={patchesLoaded}
      loading={busy && !patchesLoaded}
      error={patchesError}
      onLoad={() => void loadPatches()}
      onConfirm={patch => void confirm(patch)}
      onReject={patch => void reject(patch)}
      disabled={busy}
      onOpenCanon={onOpenCanon}
    />;
  }
  /*
    三个 view 之外返回 null。
    原注释说「组件由 CenterWorkspace 始终保持挂载，切 tab 不丢填写状态」——
    那个组件已删（中栏不再有标签页，见 shell.css 原则 1）。现在的入口是
    OverlayRouter，它按 view 条件渲染，关掉覆盖层这个组件就卸载，
    填写状态**不再跨开关保留**。
  */
  return null;
}


