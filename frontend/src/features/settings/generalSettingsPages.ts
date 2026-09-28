/** 应用级偏好与固定规则；作品创作参数通过独立作品设置管理。 */
export type GeneralSettingsPage = 'general' | 'editor' | 'keys' | 'rules';
export interface GeneralSettingsPageMeta { id: GeneralSettingsPage; label: string; hint: string }
export const GENERAL_SETTINGS_PAGES: GeneralSettingsPageMeta[] = [
  { id: 'general', label: '外观与启动', hint: '当前设备的主题、语言与启动位置' },
  { id: 'editor', label: '编辑器', hint: '正文排版与编辑器显示，适用于当前设备的所有作品' },
  { id: 'keys', label: '快捷键', hint: '工作区当前可用的快捷键' },
  { id: 'rules', label: '运行说明', hint: '正文确认、设定确认和任务处理的固定规则' },
];
export const DEFAULT_GENERAL_SETTINGS_PAGE: GeneralSettingsPage = 'general';
export function generalPageMetaOf(id: GeneralSettingsPage): GeneralSettingsPageMeta {
  const found = GENERAL_SETTINGS_PAGES.find(page => page.id === id);
  if (found === undefined) throw new Error(`通用设置没有页面 ${id}。GENERAL_SETTINGS_PAGES 与类型不一致。`);
  return found;
}