/**
 * Phase 8 的三个人工验证面板（CraftReference / StyleProfile / RevisionPatch）。
 *
 * 来源：原 app/App.tsx 的单文件调试工作台。功能一比一迁过来，
 * 只把 busy / notice / error 换成 useOperation 的公共承载，
 * 并把 AbortSignal 透传给 client，让控制台上的取消按钮真的能中止请求。
 */

import { useEffect, useRef, useState } from 'react';

import { CraftPanel } from '@/features/phase8/CraftPanel';
import { RevisionPatchPanel } from '@/features/phase8/RevisionPatchPanel';
import { StyleProfilePanel } from '@/features/phase8/StyleProfilePanel';
import { fetchChapterVersions } from '@/services/chapterVersionClient';
import { fetchChapterFindings } from '@/services/inspectorClient';
import {
  confirmRevisionPatch,
  distillStyleProfile,
  fetchCraftReference,
  fetchRevisionPatches,
  fetchStyleProfile,
  rejectRevisionPatch,
  saveCraftReference,
} from '@/services/phase8Client';
import type { ChapterVersion } from '@/types/chapterVersion';
import type { Finding } from '@/types/inspector';
import type { CraftReference, RevisionPatch, StyleProfile } from '@/types/phase8';
import type { ReadinessReport } from '@/types/models';
import type { SettingsFocus } from '@/types/ui';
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
  /** 打开设置并落在指定控件上。落点由拦截成因决定，见 `SettingsFocus`。 */
  onOpenSettings: (focus: SettingsFocus) => void;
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
  /**
   * 回到手稿区。修订记录右栏「对比 / 回退版本」的出口。
   *
   * 那两个操作只能在手稿区做：它们必须先把编辑器缓冲区落盘，
   * 否则回退会真的丢字（`ManuscriptPane.tsx:554-558`）。
   */
  onOpenManuscript?: (() => void) | undefined;
}

export function Phase8Workspace({ view, projectId, chapterId, operation, readiness, consentedToCloudTransmission, onOpenSettings, onPatchesChanged, onOpenCanon, onOpenKnowledge, onOpenManuscript }: Phase8WorkspaceProps) {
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
  /*
   * 修订记录屏的两份辅助数据：本章的审校意见、本章的草稿版本。
   *
   * 它们**不参与**这一屏的 loaded / error 判定，各自独立失败：
   * 补丁清单是主内容，意见与版本只是把补丁说清楚。任一份取不到就把整屏
   * 变成错误页，等于因为副菜没上而把主菜也端走。面板对两者都有退路
   * （意见取不到退回显示 id，版本取不到不画那一组）。
   */
  const [findings, setFindings] = useState<Finding[]>([]);
  const [versions, setVersions] = useState<ChapterVersion[]>([]);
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
    // 主内容读完再补两份辅助数据，它们自己吞掉失败（见 findings/versions 的声明）。
    await loadPatchContext();
  }

  /**
   * 补丁的上下文：本章审校意见与草稿版本。
   *
   * ## 不走 `run`
   *
   * `run` 会把错误报到控制台并置 busy。这两份数据取不到时界面有完整退路，
   * 报一条红色错误只会让用户去找一个不存在的问题；而占用 busy 会让「应用到
   * 草稿」这类真正的操作按钮跟着灰掉。
   *
   * ## `include_resolved` 必须为真
   *
   * 不传这个参数后端只返回未解决的意见（`inspector_router.py:335`），
   * 而已应用的补丁对应的意见通常已经解决——那样恰恰是「已改完的那些」
   * 联不上表，右栏也数不出「已解决几条」。
   *
   * ## 两个请求互不阻塞
   *
   * 用 `allSettled`：版本接口挂了不该连带意见也不显示，反之同理。
   */
  async function loadPatchContext() {
    const id = chapterId.trim();
    if (!id) return;
    const [findingsResult, versionsResult] = await Promise.allSettled([
      fetchChapterFindings(id, { includeResolved: true }),
      fetchChapterVersions(id),
    ]);
    setFindings(findingsResult.status === 'fulfilled' ? findingsResult.value.items : []);
    setVersions(versionsResult.status === 'fulfilled' ? versionsResult.value : []);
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
    /*
     * 不重取意见与版本。
     *
     * `confirm` 只写 `chapters.draft_content` 与 `revision_patches.user_decision`
     * （`revision_patch_service.py:96-106`）——它**不**改 `findings.resolved`，
     * 也**不**产生新版本快照。所以那两份数据在这一步之后没有变，
     * 再取一遍是两个白发的请求。
     *
     * 会变的是别的待决定补丁：草稿变了，它们的 `base_draft_hash` 就对不上，
     * 下次确认时会被标成失效。补丁清单上面已经重取了。
     */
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

  /*
   * 进屏即读，不用先点一下按钮。
   *
   * 此前三屏都是「打开 → 一个空态 + 一个『读取 X』按钮 → 点了才有内容」。
   * 三个请求都是 GET，没有副作用，让用户先点一次纯属白等一步；而且那个空态
   * 长得和「这个项目确实没有档案」几乎一样，看到的人分不清是没数据还是没读。
   * 设计稿三屏都是打开就有内容。
   *
   * 三条约束：
   *
   * 1. **按键去重**。用 ref 记住「这个 (view, id) 已经自动读过」，重渲染不会
   *    重复发请求；切项目/切章节时键变了，会重新读。
   * 2. **走原来的 loader**，不另写一条取数路径。于是取消按钮、busy 置灰、
   *    错误态与手动点按钮时完全一致——两条路径会漂移，一条不会。
   *    代价是运行日志里会多一条「开始：读取 X」；那是真的发生了的事，
   *    而且手动点按钮本来也会记一条。
   * 3. **缺 id 时不读**，交给面板自己的空态说「先选一章」——在这里 reportError
   *    会在用户什么都还没做的时候先弹一条错误。
   */
  const autoLoaded = useRef<Record<Phase8View, string | null>>({
    craft: null, style: null, patches: null,
  });
  useEffect(() => {
    const key = view === 'patches' ? chapterId.trim() : projectId;
    if (key === '') return;
    if (autoLoaded.current[view] === key) return;
    autoLoaded.current[view] = key;
    if (view === 'craft') void loadCraft();
    else if (view === 'style') void loadStyle();
    else void loadPatches();
    // loadX 每次渲染都是新函数，列进依赖会每渲染都重跑；去重靠上面那个 ref。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view, projectId, chapterId]);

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
    /*
      落点跟着成因走：缺授权去同意区段，缺绑定去模型路由页。
      两者都在设置面板里，但不在同一处——只把设置打开会把用户丢在
      模型管理页，而同意钮在整屏最底部（缺陷 B2）。
    */
    const intercept: { reason: string; focus: SettingsFocus } | null =
      !consentedToCloudTransmission
        ? {
          reason: '蒸馏要把样章发给模型，需要先在设置里同意云端传输告知。',
          focus: 'consent',
        }
        : readiness?.unbound_required_slots.includes('setting_structuring') === true
          ? {
            reason: '「结构化提取」槽位还没绑定模型，蒸馏用的就是它。',
            focus: 'assignment',
          }
          : null;
    return <StyleProfilePanel
      profile={style}
      loaded={styleLoaded}
      sample={sample}
      onSampleChange={setSample}
      onLoad={() => void loadStyle()}
      onDistill={() => void distill()}
      disabled={busy}
      intercept={intercept}
      onOpenSettings={onOpenSettings}
    />;
  }
  if (view === 'patches') {
    return <RevisionPatchPanel
      patches={patches}
      findings={findings}
      versions={versions}
      loaded={patchesLoaded}
      loading={busy && !patchesLoaded}
      error={patchesError}
      onLoad={() => void loadPatches()}
      onConfirm={patch => void confirm(patch)}
      onReject={patch => void reject(patch)}
      disabled={busy}
      onOpenCanon={onOpenCanon}
      onOpenManuscript={onOpenManuscript}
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


