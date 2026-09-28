/**
 * 「上次停在哪」的本地持久化。
 *
 * 写到一半关掉软件，下次打开应该回到那一章，而不是每次都从首页重新点两下。
 *
 * 与 `usePersistentLayout` 同一套口径：只用 localStorage，不进 SQLite。
 * 理由也一样——这是界面偏好而不是项目数据。进了库会被项目导出导入带走，
 * 于是把归档还原到另一台机器时，那台机器的「上次停在哪」被覆盖成别人的位置。
 */

import { useEffect, useRef, useState } from 'react';

import type { Place } from '@/types/ui';

/**
 * 版本化 key。
 *
 * 结构变了就换版本号，让旧值自然失效，而不是写迁移代码去猜旧字段的意思。
 * 这一条与 `LAYOUT_STORAGE_KEY` 的取舍相同（见 usePersistentLayout.ts:12）。
 */
export const LAST_PLACE_STORAGE_KEY = 'novel-os.lastPlace.v1';

export interface LastPlace {
  place: Place;
  projectId: string;
  chapterId: string;
}

const NOWHERE: LastPlace = { place: 'home', projectId: '', chapterId: '' };

/**
 * 解析存储值。任何一步不对就当作没存过。
 *
 * 不做部分恢复：只认出 `projectId` 却认不出 `place` 的话，用户会落到一个
 * 「首页但项目莫名其妙变了」的状态——比什么都不恢复更让人困惑。
 */
export function parseLastPlace(raw: string | null): LastPlace {
  if (!raw) return NOWHERE;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return NOWHERE;
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    return NOWHERE;
  }
  const source = parsed as Record<string, unknown>;
  // 白名单而不是「不是 home 就是 workspace」：存值可能是任何东西
  // （用户手改过 localStorage，或者是以后某个版本写的）。
  if (source.place !== 'workspace') return NOWHERE;
  return {
    place: 'workspace',
    projectId: typeof source.projectId === 'string' ? source.projectId : '',
    chapterId: typeof source.chapterId === 'string' ? source.chapterId : '',
  };
}

function loadLastPlace(): LastPlace {
  try {
    return parseLastPlace(window.localStorage.getItem(LAST_PLACE_STORAGE_KEY));
  } catch {
    // 隐私模式或站点数据被禁时 getItem 会**抛**，不是返回 null。
    // 不接住的话应用在启动阶段就崩，症状是白屏，而白屏跟「上次停在哪」
    // 看不出任何关系——排查会从别处开始。
    return NOWHERE;
  }
}

interface UseLastPlaceOptions {
  place: Place;
  projectId: string;
  chapterId: string;
  /**
   * 已加载的项目 id。用来判断存下来的项目还在不在。
   *
   * 项目被删过、归档还原过、或者换了数据目录，存的 id 就是悬空的。
   * 不校验就把用户扔进一个空工作区，而那看起来像数据丢了。
   */
  knownProjectIds: string[];
  /** 项目列表是否仍在加载。加载中不做判断——那时列表为空不代表项目不存在。 */
  projectsLoading: boolean;
  /** 项目列表读取失败。失败时也不能把空列表当成「项目不存在」。 */
  projectsError?: string | null;
  /** 恢复时调用。参数是校验过的项目与章节 id。 */
  onRestore: (projectId: string, chapterId: string) => void;
  /**
   * 禁用恢复。
   *
   * 测试挂载 `App` 时会显式传 `initialPlace`，那是**注入**，优先级高于存值：
   * 不给这条出口，任何一个写过存储的用例都会污染后面所有用例的落地位置。
   */
  disabled?: boolean;
}

/**
 * 恢复只做一次，用完即弃。
 *
 * 不是为了省事：用户手动点「回首页」之后，如果这个 effect 还会再触发，
 * 他会被拽回工作区——那时软件看起来像在跟他抢方向盘。
 */
export function useLastPlace({
  place, projectId, chapterId,
  knownProjectIds, projectsLoading,
  projectsError = null,
  onRestore,
  disabled = false,
}: UseLastPlaceOptions): void {
  const [pending, setPending] = useState<LastPlace>(
    () => (disabled ? NOWHERE : loadLastPlace()),
  );
  const restoredRef = useRef(false);

  useEffect(() => {
    if (restoredRef.current) return;

    /*
     * 没有待恢复的位置时**也要**把判定标记成跑完。
     *
     * 下面那个写入 effect 拿 `restoredRef` 当闸门。如果这里因为「没存值」
     * 提前 return，闸门就永远不开——全新安装的机器一次都不会写入，
     * 「上次停在哪」整个功能静默失效，而且第二次启动照样没有存值，
     * 于是永远修不好自己。这类缺陷不报错，只是功能一直不生效。
     */
    if (pending.place !== 'workspace') {
      restoredRef.current = true;
      return;
    }
    // 列表还没回来时不能判断：那时 knownProjectIds 是空的，
    // 会把每一个存值都当成悬空 id 丢掉。
    if (projectsLoading) return;
    // 请求失败时同样不能判断：失败态通常也会给出空列表，
    // 这时清掉 pending 会把一次暂时的网络故障变成永久丢失恢复位置。
    if (projectsError !== null) return;

    restoredRef.current = true;
    if (pending.projectId !== '' && knownProjectIds.includes(pending.projectId)) {
      onRestore(pending.projectId, pending.chapterId);
    }
    // 校验不过就什么都不做，留在首页。这是安全的降级方向：
    // 用户看到首页会自己点进项目，而看到空工作区会以为书稿没了。
    setPending(NOWHERE);
  }, [pending, projectsLoading, projectsError, knownProjectIds, onRestore]);

  useEffect(() => {
    if (disabled) return;
    // 恢复判定跑完之前不写：那之前 place 还是默认的 'home'，
    // 会把待恢复的位置直接覆盖掉。
    if (!restoredRef.current) return;
    try {
      window.localStorage.setItem(
        LAST_PLACE_STORAGE_KEY,
        JSON.stringify({ place, projectId, chapterId }),
      );
    } catch {
      // 写不进去就算了，不要因为持久化失败打断用户正在做的事。
    }
  }, [disabled, place, projectId, chapterId]);
}

/**
 * 章节校验。
 *
 * 项目在但那一章被删了：落到项目的第一章，不要整个回首页。项目还在的时候
 * 把人踢回首页，用户会以为项目也一起没了。
 */
export function chapterStillThere(
  chapterId: string, chapterIds: string[],
): boolean {
  return chapterId !== '' && chapterIds.includes(chapterId);
}
