/**
 * readiness 的五个状态，一处定义。
 *
 * ## 为什么要单独拎出来
 *
 * 安装态实测过一个缺陷：顶栏显示「模型未就绪 · 未绑定 0 个必需槽位」。
 * 原因是 `readiness?.unbound_required_slots.length ?? 0` ——
 * readiness 为 null（请求失败）被 `?? 0` 当成了「0 个未绑定」。
 * 文案自相矛盾，还把后端不可达误报成模型配置问题，
 * 把用户引到设置页面白找一遍。
 *
 * 所以「取不到状态」和「取到了状态且未绑定数为 0」必须是两件事。
 * 顶栏和设置面板共用这一份判定，避免两处各写一遍再次分叉。
 *
 * 判定顺序即优先级：加载中 > 请求失败 > 无数据 > 已就绪 > 未绑定 N 个。
 */

import type { ReadinessReport } from '@/types/models';

export type ReadinessPhase = 'loading' | 'failed' | 'unknown' | 'ready' | 'unbound';

export interface ReadinessState {
  phase: ReadinessPhase;
  /** 顶栏状态灯与设置面板共用的短文案。 */
  label: string;
  /** 状态灯样式类（顶栏那颗 `.status-chip` 用）。 */
  chipClass: string;
  /**
   * 同一判定在设计稿体系里的类名（`.st-txt` 那一套的后缀）。
   *
   * 与 `chipClass` 并存而不是替换它：这两个类名服务于两个**不同屏**——顶栏那颗灯
   * 是本项目自己的 `.status-chip`，而模型中心整屏走设计稿的 `.st-txt`。
   * 把 `chipClass` 直接改掉会让顶栏那颗灯失去样式（`.st-txt done` 在 bits.css
   * 里没有对应规则），而那是另一件事、另一处验收。
   *
   * 判定本身仍然只有一份——这里映射的是同一个 `phase`，不重新判断一次。
   */
  stClass: string;
}

export function resolveReadiness(
  readiness: ReadinessReport | null,
  loading: boolean,
  error: string | null,
): ReadinessState {
  if (loading) {
    return {
      phase: 'loading', label: '模型状态检查中…',
      chipClass: 'status-connecting',
      // 稿里「在跑」是紫色（`.st-txt.run`），不是琥珀：琥珀是「有问题」。
      stClass: 'run',
    };
  }
  if (error !== null) {
    return {
      phase: 'failed', label: '无法获取模型状态',
      chipClass: 'status-error', stClass: 'err',
    };
  }
  if (readiness === null) {
    return {
      phase: 'unknown', label: '模型状态未知',
      chipClass: 'status-error',
      /*
        「取不到状态」用 `.none`（灰）而不是 `.err`（红）：它与上面那条
        请求失败不是一回事——那条是后端不可达，这条是还没拿到数据。
        染成红色会让用户去查模型配置，而那里没有问题。
        `chipClass` 那一列历史上把这两档混成同一个 status-error，
        这里不跟着混。
      */
      stClass: 'none',
    };
  }
  if (readiness.ready) {
    return {
      phase: 'ready', label: '模型已就绪',
      chipClass: 'status-ready', stClass: 'done',
    };
  }
  return {
    phase: 'unbound',
    label: `模型未就绪 · 未绑定 ${readiness.unbound_required_slots.length} 个必需槽位`,
    chipClass: 'status-connecting',
    /*
      未绑定必需槽位是**阻断**，不是「等一下就好」：相关功能就地停用
      （规格 3.2 不回退任何内置模型）。所以是红的 `.err`，
      而不是跟着 `chipClass` 那个 connecting 用琥珀。
      稿里就绪自检那一条也是 `.note.red`（稿 2176）。
    */
    stClass: 'err',
  };
}
