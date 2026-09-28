/**
 * 「上次停在哪」的解析、校验与持久化。
 *
 * 这一组测试锁的都是**降级方向**：存值不可信时必须落回首页，而不是把用户
 * 扔进一个空工作区。空工作区在用户眼里等于「我的书稿没了」，而首页只是
 * 多点两下——两种失败的代价差得很远。
 */

import { renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  chapterStillThere,
  LAST_PLACE_STORAGE_KEY,
  parseLastPlace,
  useLastPlace,
} from '@/hooks/useLastPlace';

const NOWHERE = { place: 'home', projectId: '', chapterId: '' };

describe('parseLastPlace', () => {
  it('没存过、存了坏值、存了数组，一律当作没停过', () => {
    expect(parseLastPlace(null)).toEqual(NOWHERE);
    expect(parseLastPlace('')).toEqual(NOWHERE);
    expect(parseLastPlace('{ 不是 json')).toEqual(NOWHERE);
    expect(parseLastPlace('[]')).toEqual(NOWHERE);
    expect(parseLastPlace('null')).toEqual(NOWHERE);
  });

  it('读回存下来的位置', () => {
    const raw = JSON.stringify({ place: 'workspace', projectId: 'p1', chapterId: 'c1' });
    expect(parseLastPlace(raw)).toEqual({
      place: 'workspace', projectId: 'p1', chapterId: 'c1',
    });
  });

  it('place 不是白名单里的值就整体作废', () => {
    /*
      白名单而不是「不是 home 就是 workspace」：存值可能是任何东西——
      用户手改过 localStorage，或者是以后某个版本写的。
    */
    const raw = JSON.stringify({ place: 'settings', projectId: 'p1', chapterId: 'c1' });
    expect(parseLastPlace(raw)).toEqual(NOWHERE);
  });

  it('projectId 不是字符串时不做部分恢复', () => {
    /*
      只认出 place 却认不出 projectId 的话，用户会落到一个「工作区但没有项目」
      的状态。那比什么都不恢复更糟：界面是空的，而原因看不出来。
      这里把 projectId 收成空串，恢复那一步会因为空串而放弃。
    */
    const raw = JSON.stringify({ place: 'workspace', projectId: 42, chapterId: 'c1' });
    expect(parseLastPlace(raw).projectId).toBe('');
  });
});

describe('chapterStillThere', () => {
  it('空章节 id 不算存在', () => {
    expect(chapterStillThere('', ['c1'])).toBe(false);
  });

  it('章节被删掉之后认得出来', () => {
    expect(chapterStillThere('c1', ['c2', 'c3'])).toBe(false);
    expect(chapterStillThere('c1', ['c1', 'c2'])).toBe(true);
  });
});

describe('useLastPlace', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  function mount(options: {
    stored?: unknown;
    knownProjectIds?: string[];
    projectsLoading?: boolean;
    projectsError?: string | null;
    disabled?: boolean;
    place?: 'home' | 'workspace';
    projectId?: string;
    chapterId?: string;
    onRestore?: (projectId: string, chapterId: string) => void;
  } = {}) {
    if (options.stored !== undefined) {
      window.localStorage.setItem(LAST_PLACE_STORAGE_KEY, JSON.stringify(options.stored));
    }
    const onRestore = options.onRestore ?? vi.fn();
    const result = renderHook(() => useLastPlace({
      place: options.place ?? 'home',
      projectId: options.projectId ?? '',
      chapterId: options.chapterId ?? '',
      knownProjectIds: options.knownProjectIds ?? [],
      projectsLoading: options.projectsLoading ?? false,
      projectsError: options.projectsError ?? null,
      onRestore,
      disabled: options.disabled ?? false,
    }));
    return { onRestore, ...result };
  }

  it('存的项目还在，就恢复到那一章', () => {
    const onRestore = vi.fn();
    mount({
      stored: { place: 'workspace', projectId: 'p1', chapterId: 'c9' },
      knownProjectIds: ['p1', 'p2'],
      onRestore,
    });
    expect(onRestore).toHaveBeenCalledWith('p1', 'c9');
  });

  it('存的项目已经不在了，不恢复——留在首页', () => {
    /*
      项目被删过、归档还原过、或者换了数据目录，存的 id 就是悬空的。
      不校验就把用户扔进一个空工作区，那看起来像数据丢了。
    */
    const onRestore = vi.fn();
    mount({
      stored: { place: 'workspace', projectId: 'p-gone', chapterId: 'c9' },
      knownProjectIds: ['p1'],
      onRestore,
    });
    expect(onRestore).not.toHaveBeenCalled();
  });

  it('项目列表还在加载时不判断', () => {
    /*
      加载中列表是空的，那时判断会把每一个存值都当成悬空 id 丢掉——
      于是「上次停在哪」在慢一点的机器上永远不生效。
    */
    const onRestore = vi.fn();
    mount({
      stored: { place: 'workspace', projectId: 'p1', chapterId: 'c9' },
      knownProjectIds: [],
      projectsLoading: true,
      onRestore,
    });
    expect(onRestore).not.toHaveBeenCalled();
  });

  it('列表加载完之后才恢复', () => {
    const onRestore = vi.fn();
    window.localStorage.setItem(
      LAST_PLACE_STORAGE_KEY,
      JSON.stringify({ place: 'workspace', projectId: 'p1', chapterId: 'c9' }),
    );
    const initialProps: { ids: string[]; loading: boolean } = { ids: [], loading: true };
    const { rerender } = renderHook(
      (props: { ids: string[]; loading: boolean }) => useLastPlace({
        place: 'home', projectId: '', chapterId: '',
        knownProjectIds: props.ids,
        projectsLoading: props.loading,
        onRestore,
      }),
      { initialProps },
    );
    expect(onRestore).not.toHaveBeenCalled();
    rerender({ ids: ['p1'], loading: false });
    expect(onRestore).toHaveBeenCalledWith('p1', 'c9');
  });

  it('项目列表读取失败后恢复成功，仍能恢复上次位置', () => {
    const onRestore = vi.fn();
    window.localStorage.setItem(
      LAST_PLACE_STORAGE_KEY,
      JSON.stringify({ place: 'workspace', projectId: 'p1', chapterId: 'c9' }),
    );
    const initialProps: { ids: string[]; loading: boolean; error: string | null } = {
      ids: [] as string[], loading: false, error: '项目列表读取失败',
    };
    const { rerender } = renderHook(
      (props: { ids: string[]; loading: boolean; error: string | null }) => useLastPlace({
        place: 'home', projectId: '', chapterId: '',
        knownProjectIds: props.ids,
        projectsLoading: props.loading,
        projectsError: props.error,
        onRestore,
      }),
      { initialProps },
    );
    expect(onRestore).not.toHaveBeenCalled();

    rerender({ ids: ['p1'], loading: false, error: null });
    expect(onRestore).toHaveBeenCalledWith('p1', 'c9');
  });

  it('恢复只做一次：之后用户自己回首页不会被拽回去', () => {
    /*
      这个 effect 若会再触发，用户点「回首页」之后会被拉回工作区——
      那时软件看起来像在跟他抢方向盘。
    */
    const onRestore = vi.fn();
    window.localStorage.setItem(
      LAST_PLACE_STORAGE_KEY,
      JSON.stringify({ place: 'workspace', projectId: 'p1', chapterId: 'c9' }),
    );
    const initialProps: { place: 'home' | 'workspace' } = { place: 'workspace' };
    const { rerender } = renderHook(
      (props: { place: 'home' | 'workspace' }) => useLastPlace({
        place: props.place, projectId: 'p1', chapterId: 'c9',
        knownProjectIds: ['p1'],
        projectsLoading: false,
        onRestore,
      }),
      { initialProps },
    );
    expect(onRestore).toHaveBeenCalledTimes(1);
    rerender({ place: 'home' });
    rerender({ place: 'home' });
    expect(onRestore).toHaveBeenCalledTimes(1);
  });

  it('disabled 时既不读也不写——注入的位置优先级更高', () => {
    /*
      测试挂载 App 时会显式传 initialPlace。不给这条出口，任何一个写过存储的
      用例都会污染后面所有用例的落地位置，而那种失败看起来像被测组件在乱跳。
    */
    const onRestore = vi.fn();
    mount({
      stored: { place: 'workspace', projectId: 'p1', chapterId: 'c9' },
      knownProjectIds: ['p1'],
      disabled: true,
      place: 'workspace',
      projectId: 'p1',
      onRestore,
    });
    expect(onRestore).not.toHaveBeenCalled();
    // 存值原样留着，没有被这次挂载改写。
    expect(parseLastPlace(window.localStorage.getItem(LAST_PLACE_STORAGE_KEY)).projectId)
      .toBe('p1');
  });

  it('判定跑完之后，位置变化会被存下来', () => {
    const initialProps: { place: 'home' | 'workspace'; projectId: string } = {
      place: 'home', projectId: '',
    };
    const { rerender } = renderHook(
      (props: { place: 'home' | 'workspace'; projectId: string }) => useLastPlace({
        place: props.place, projectId: props.projectId, chapterId: 'c3',
        knownProjectIds: ['p1'],
        projectsLoading: false,
        onRestore: vi.fn(),
      }),
      { initialProps },
    );
    rerender({ place: 'workspace', projectId: 'p1' });
    expect(parseLastPlace(window.localStorage.getItem(LAST_PLACE_STORAGE_KEY))).toEqual({
      place: 'workspace', projectId: 'p1', chapterId: 'c3',
    });
  });

  it('全新安装（没有任何存值）也要能写入', () => {
    /*
      这条锁的是一个静默失效：写入 effect 拿「恢复判定跑完」当闸门，而判定
      在「没存值」这条路上曾经提前 return，闸门永远不开。于是全新安装的机器
      一次都不写入，第二次启动照样没有存值，功能永远修不好自己。
    */
    const initialProps: { place: 'home' | 'workspace' } = { place: 'home' };
    const { rerender } = renderHook(
      (props: { place: 'home' | 'workspace' }) => useLastPlace({
        place: props.place, projectId: 'p1', chapterId: 'c1',
        knownProjectIds: ['p1'],
        projectsLoading: false,
        onRestore: vi.fn(),
      }),
      { initialProps },
    );
    expect(window.localStorage.getItem(LAST_PLACE_STORAGE_KEY)).not.toBeNull();
    rerender({ place: 'workspace' });
    expect(parseLastPlace(window.localStorage.getItem(LAST_PLACE_STORAGE_KEY)).place)
      .toBe('workspace');
  });

  it('存储读写抛异常时不影响功能', () => {
    /*
      隐私模式或站点数据被禁时 getItem / setItem 会**抛**，不是返回 null。
      不接住的话应用在启动阶段就崩，症状是白屏——而白屏跟「上次停在哪」
      看不出任何关系，排查会从别处开始。
    */
    const getItem = vi.spyOn(window.localStorage, 'getItem')
      .mockImplementation(() => { throw new Error('存储被禁用'); });
    const setItem = vi.spyOn(window.localStorage, 'setItem')
      .mockImplementation(() => { throw new Error('存储被禁用'); });
    try {
      const onRestore = vi.fn();
      expect(() => mount({ knownProjectIds: ['p1'], onRestore })).not.toThrow();
      expect(onRestore).not.toHaveBeenCalled();
    } finally {
      getItem.mockRestore();
      setItem.mockRestore();
    }
  });
});
