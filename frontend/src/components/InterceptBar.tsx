/**
 * 拦截提示条：说清被什么挡住了，并给一个能点的去处。
 *
 * ## 为什么要有这个组件
 *
 * 「未同意云端传输」这一条拦截曾经在四个地方各写一遍，三处写坏了：
 *
 *   - `ChapterWizard` 只有一行干说原因的红字，没有任何可点的东西。
 *     向导是覆盖层、设置也是覆盖层，用户得先关掉向导再去顶栏找齿轮。
 *   - 右坞里同一句渲染两次（起始区一份、输入区一份），同时出现在屏幕上。
 *   - `StyleProfilePanel` 有按钮，但落点是设置面板的默认页，
 *     而同意区段在整屏最底部（实测 y=2551），点了仍然看不见那枚同意钮。
 *
 * 四份各自演化的后果不是「代码重复」，是**每份坏得不一样**：加第五处时
 * 没人知道该照哪一份抄。所以拦截条只有这一个渲染点，
 * 「原因 + 去处」这个结构由它保证。
 *
 * ## 去处必须带目标
 *
 * `onOpenSettings` 收 `SettingsFocus`，不是一个裸的 `() => void`：
 * 「把设置打开」与「把用户送到那个控件跟前」是两件事，只做前一件就是
 * 上面第三条那个缺陷。目标由调用方给——只有它知道是缺授权还是缺绑定。
 *
 * ## 外观归调用方
 *
 * `className` 默认 `helper is-error`（右坞那档红字，紧跟在发送钮下面），
 * 覆盖层里的面板传 `warning`（琥珀色块，`.warning` 那套内边距与左边框）。
 * 不在这里按场景分叉：拦截条管的是结构，配色是它所在那一屏的事。
 */

import type { SettingsFocus } from '@/types/ui';

interface Props {
  /** 被什么挡住了。中文，说清「发生了什么、可以怎么做」（规格 23.1）。 */
  reason: string;
  /**
   * 去处。带上落点，不是只把设置打开。
   *
   * 缺授权传 `'consent'`，缺绑定传 `'assignment'`——见 `SettingsFocus`。
   */
  onOpenSettings: (focus: SettingsFocus) => void;
  /** 点了去哪。 */
  focus: SettingsFocus;
  /** 按钮文案。默认「去设置」；覆盖层里用「打开模型设置」这种更完整的说法。 */
  label?: string;
  /** 提示条自己的类名。默认右坞那档红字。 */
  className?: string;
  /**
   * 按钮的类名。
   *
   * 默认 `btn-quiet`：`.btn` 是 34px 的块级片，塞进一行文字里会把行高顶开
   * （同 AiDock.tsx:599 的理由）。覆盖层的动作行里可以用 `btn small`。
   */
  buttonClassName?: string;
}

export function InterceptBar({
  reason, onOpenSettings, focus,
  label = '去设置',
  className = 'helper is-error',
  buttonClassName = 'btn-quiet',
}: Props) {
  return <p className={className}>
    {reason}
    <button
      type="button"
      className={buttonClassName}
      onClick={() => onOpenSettings(focus)}
    >{label}</button>
  </p>;
}

/**
 * 两道闸门算出一条拦截。
 *
 * 顺序是「先绑定、后授权」：没绑模型时同意云端传输也发不出去，
 * 先说那件用户必须先做的事。
 *
 * 文案由调用方给（`slotPrefix`），因为各屏的说法不同——向导说「生成前需
 * 绑定必需槽位」、右坞说「需要先绑定必需槽位」。这两句被各自的测试锁着，
 * 而且它们描述的动作确实不同，不统一成一句。
 *
 * `readiness` 为 `null` 是「还没读到」，不是「就绪」：这里按未就绪处理，
 * 否则在读 readiness 的那一小段窗口里门禁是敞开的，用户手快就绕过去了。
 */
export function gateIntercept(options: {
  readiness: { ready: boolean; unbound_required_slots: string[] } | null;
  /** 这条通路要不要云端授权。本地模型不出网，要求它同意是无意义的阻拦。 */
  needsConsent: boolean;
  consented: boolean;
  /** 槽位未绑定那句的前缀，后面接槽位名。 */
  slotPrefix: string;
  /** 未授权那一句。默认是右坞与向导共用的那一句。 */
  consentReason?: string;
  /** 由服务端按实际 Agent 预检的入口，不用全局槽位清单阻断。 */
  checkModelReadiness?: boolean;
}): { reason: string; focus: SettingsFocus } | null {
  const { readiness, needsConsent, consented, slotPrefix } = options;
  if (options.checkModelReadiness !== false && (readiness === null || !readiness.ready)) {
    const slots = readiness?.unbound_required_slots.join('、') ?? '未读取';
    return { reason: `${slotPrefix}${slots}`, focus: 'assignment' };
  }
  if (needsConsent && !consented) {
    return {
      reason: options.consentReason ?? '请先在设置中同意云端传输告知。',
      focus: 'consent',
    };
  }
  return null;
}
