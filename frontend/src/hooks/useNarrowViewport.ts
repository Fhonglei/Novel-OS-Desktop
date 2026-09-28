/**
 * 工作台是否处于「窄窗口」。
 *
 * ## 为什么是 JS 媒体查询，而不是一条 CSS
 *
 * 窄窗口要改的是**结构**：右坞离开五列栅格，改成一层可开关的抽屉。
 * 纯 CSS 只能把栅格里那一列藏起来或压成 0，藏起来的输入框焦点还在、
 * 发送钮还在文档里——走查 A4 实测就是这种「看得见左边缘、点不到、
 * 也滚不回来」的形状。结构不改，overflow-x: clip 会把溢出继续裁掉。
 *
 * ## 为什么阈值是 1279px（即 1280 以下）
 *
 * 默认三栏是左 200 + 右 356 + 两条分隔条 + 中栏纸面。1280 是「三栏
 * 同时摊开还能看见纸」的下限；再窄就该让出横向空间给手稿，而不是
 * 继续挤。阈值写在这一处，CSS 不另写一份 @media，避免两处各漂。
 *
 * 读不到 matchMedia 时按宽屏算：那是历史布局，也是 jsdom 测试的默认。
 */

import { useEffect, useState } from 'react';

/** 1280px 以下为窄。1280 本身仍走三栏。 */
export const NARROW_VIEWPORT_QUERY = '(max-width: 1279px)';

function readNarrow(query: string): boolean {
  try {
    return window.matchMedia(query).matches;
  } catch {
    return false;
  }
}

export function useNarrowViewport(query = NARROW_VIEWPORT_QUERY): boolean {
  const [narrow, setNarrow] = useState<boolean>(() => readNarrow(query));

  useEffect(() => {
    let media: MediaQueryList;
    try {
      media = window.matchMedia(query);
    } catch {
      return undefined;
    }
    const onChange = () => setNarrow(media.matches);
    // 订阅前再读一次：first paint 到 effect 之间视口可能已经变了。
    setNarrow(media.matches);
    media.addEventListener('change', onChange);
    return () => media.removeEventListener('change', onChange);
  }, [query]);

  return narrow;
}
