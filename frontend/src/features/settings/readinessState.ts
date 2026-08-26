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
  /** 状态灯样式类。 */
  chipClass: string;
}

export function resolveReadiness(
  readiness: ReadinessReport | null,
  loading: boolean,
  error: string | null,
): ReadinessState {
  if (loading) {
    return { phase: 'loading', label: '模型状态检查中…', chipClass: 'status-connecting' };
  }
  if (error !== null) {
    return { phase: 'failed', label: '无法获取模型状态', chipClass: 'status-error' };
  }
  if (readiness === null) {
    return { phase: 'unknown', label: '模型状态未知', chipClass: 'status-error' };
  }
  if (readiness.ready) {
    return { phase: 'ready', label: '模型已就绪', chipClass: 'status-ready' };
  }
  return {
    phase: 'unbound',
    label: `模型未就绪 · 未绑定 ${readiness.unbound_required_slots.length} 个必需槽位`,
    chipClass: 'status-connecting',
  };
}
