/** 应用偏好只提供真实可用的控件；作品参数在独立作品设置中管理。 */
import { useState } from 'react';

import { MkScope } from '@/components/MkScope';
import { DEFAULT_GENERAL_SETTINGS_PAGE, GENERAL_SETTINGS_PAGES, generalPageMetaOf, type GeneralSettingsPage } from '@/features/settings/generalSettingsPages';
import type { EditorDisplay } from '@/hooks/useEditorDisplay';
import { PROSE_FONTS, type ProsePreferences } from '@/hooks/useProsePreferences';
import type { ThemeController } from '@/hooks/useTheme';
import type { ThemeMode } from '@/types/ui';
import { usePreferencePersistence } from '@/hooks/preferencePersistence';
import '@/styles/project-settings.css';

interface Props {
  theme: ThemeController;
  prose: ProsePreferences;
  onProseChange: (patch: Partial<ProsePreferences>) => void;
  onResetProse: () => void;
  display: EditorDisplay;
  onDisplayChange: (key: keyof EditorDisplay) => void;
  project: { name: string; chapters: number; totalChapters: number; words: number } | null;
  onOpenArchive: () => void;
  onOpenProjectSettings?: (() => void) | undefined;
  onOpenModels?: (() => void) | undefined;
  onOpenConsole?: (() => void) | undefined;
  onOpenAgents?: (() => void) | undefined;
}

function Row({ label, desc, stack, children }: {
  label: string; desc?: React.ReactNode; stack?: boolean; children: React.ReactNode;
}) {
  return <div className={`set-row${stack ? ' stack' : ''}`}><div>
    <div className="lbl">{label}</div>{desc !== undefined && <div className="desc">{desc}</div>}
  </div><div className="set-ctl">{children}</div></div>;
}
function Checks({ children }: { children: React.ReactNode }) { return <div className="set-checks">{children}</div>; }
function Check({ label, on, onToggle }: { label: string; on: boolean; onToggle: () => void }) {
  return <label className="set-opt"><input type="checkbox" checked={on} onChange={onToggle} /><span>{label}</span></label>;
}
function Sec({ title, desc, children }: { title: string; desc?: string; children: React.ReactNode }) {
  return <section className="sec" aria-label={title}><div className="sec-h">{title}</div>
    {desc !== undefined && <p className="sec-desc">{desc}</p>}{children}</section>;
}
const THEMES: { value: ThemeMode; label: string }[] = [
  { value: 'dark', label: '深色' }, { value: 'light', label: '浅色' }, { value: 'system', label: '跟随系统' },
];
const BOUND_KEYS = [
  { action: '命令面板', keys: 'Ctrl + K' }, { action: '开关 AI 坞', keys: 'Ctrl + J' },
  { action: '专注模式', keys: 'Ctrl + Shift + F' }, { action: '开关左栏', keys: 'Ctrl + \\' },
];

export function GeneralSettingsPanel(props: Props) {
  const persistence = usePreferencePersistence();
  const [page, setPage] = useState<GeneralSettingsPage>(DEFAULT_GENERAL_SETTINGS_PAGE);
  const meta = generalPageMetaOf(page);
  return <MkScope><div className="ov-split general-settings-workspace">
    <nav className="ov-nav" aria-label="设置分类">
      <h4>应用设置</h4>
      {GENERAL_SETTINGS_PAGES.map(item => <button key={item.id} type="button"
        className={`ov-nav-item${item.id === page ? ' on' : ''}`} aria-current={item.id === page}
        onClick={() => setPage(item.id)} title={item.hint}>{item.label}</button>)}
      {props.onOpenModels !== undefined && <button type="button" className="ov-nav-item" onClick={props.onOpenModels}>模型与连接</button>}
      <h4>其他范围</h4>
      {props.project !== null && props.onOpenProjectSettings !== undefined && <button type="button" className="ov-nav-item"
        onClick={props.onOpenProjectSettings}>打开作品设置</button>}
      <button type="button" className="ov-nav-item" onClick={props.onOpenArchive}>数据导出与还原</button>
    </nav>
    <div className="ov-main">
      <div className="ov-hd"><div><h1>{meta.label}</h1><p>应用设置 · 当前设备的所有作品</p><p>{meta.hint}</p></div></div>
      {persistence.error && <div className="note warn" role="alert">
        {persistence.error}保存失败，本次选择仍然有效，关闭应用后可能丢失。
        <button type="button" className="btn small" onClick={persistence.retry}>重试保存偏好</button>
      </div>}
      {page === 'general' && <GeneralPage theme={props.theme} />}
      {page === 'editor' && <EditorPage prose={props.prose} onChange={props.onProseChange} onReset={props.onResetProse}
        display={props.display} onDisplayChange={props.onDisplayChange} />}
      {page === 'keys' && <KeysPage />}
      {page === 'rules' && <RulesPage onOpenConsole={props.onOpenConsole} onOpenAgents={props.onOpenAgents} />}
    </div>
  </div></MkScope>;
}

function GeneralPage({ theme }: { theme: ThemeController }) {
  return <>
    <Sec title="界面">
      <Row label="主题" desc="按环境和阅读习惯选择，手稿纸面会跟随主题变化。">
        <div className="set-radios" role="radiogroup" aria-label="主题">{THEMES.map(choice => <label key={choice.value} className="set-opt">
          <input type="radio" name="theme-mode" value={choice.value} checked={theme.mode === choice.value}
            onChange={() => theme.setTheme(choice.value)} aria-label={choice.label} /><span>{choice.label}</span>
        </label>)}</div>
      </Row>
      {theme.mode === 'system' && <p className="hint">当前系统偏好为<strong>{theme.theme === 'dark' ? '深色' : '浅色'}</strong>。</p>}
    </Sec>
    <Sec title="当前状态" desc="以下为应用当前行为，无需设置。">
      <dl className="settings-status-list">
        <div><dt>界面语言</dt><dd>简体中文</dd></div>
        <div><dt>启动位置</dt><dd>自动恢复最近打开的作品和章节</dd></div>
        <div><dt>偏好保存</dt><dd>修改后写入当前设备，保存失败会提示</dd></div>
      </dl>
    </Sec>
  </>;
}
function EditorPage(props: {
  prose: ProsePreferences;
  onChange: (patch: Partial<ProsePreferences>) => void;
  onReset: () => void;
  display: EditorDisplay;
  onDisplayChange: (key: keyof EditorDisplay) => void;
}) {
  const { prose, onChange, display } = props;
  const displayRows: { key: keyof EditorDisplay; label: string }[] = [
    { key: 'goal', label: '章节目标' },
    { key: 'wordCount', label: '当前字数' },
    { key: 'aiMarks', label: 'AI 修改标记' },
    { key: 'lineNumbers', label: '行号' },
  ];
  return <>
    <Sec title="正文排版" desc="排版修改即时生效，并保存在当前设备。">
      <Row label="字体" desc="只改变正文的阅读与编辑排版。">
        <select
          className="set-sel"
          aria-label="字体"
          value={prose.font}
          onChange={event => onChange({ font: event.target.value })}
        >
          {PROSE_FONTS.map(font => <option key={font.label} value={font.value}>{font.label}</option>)}
        </select>
      </Row>

      <Row label="字号">
        <input
          type="number"
          className="set-num"
          aria-label="字号"
          value={prose.fontSize}
          min={12}
          max={24}
          onChange={event => onChange({ fontSize: Number(event.target.value) })}
        />
        <span className="hint">px</span>
      </Row>

      <Row label="行距">
        <input
          type="number"
          className="set-num"
          aria-label="行距"
          value={prose.lineHeight}
          min={1.4}
          max={2.4}
          step={0.1}
          onChange={event => onChange({ lineHeight: Number(event.target.value) })}
        />
        <span className="hint">倍</span>
      </Row>

      <Row label="正文区宽度" desc="过宽会降低长文阅读舒适度。16px 中文下 690px 约 36 字一行。">
        <input
          type="number"
          className="set-num"
          aria-label="正文区宽度"
          value={prose.pageWidth}
          min={520}
          max={900}
          step={10}
          onChange={event => onChange({ pageWidth: Number(event.target.value) })}
        />
        <span className="hint">px</span>
      </Row>

      <Row label="恢复默认排版">
        <button type="button" className="btn small" onClick={props.onReset}>恢复默认</button>
      </Row>
    </Sec>

    <Sec title="显示">
      <Row label="编辑器中显示" stack>
        <Checks>
          {displayRows.map(item => <Check
            key={item.key}
            label={item.label}
            on={display[item.key]}
            onToggle={() => props.onDisplayChange(item.key)}
          />)}
        </Checks>
      </Row>
    </Sec>
  </>;
}

function KeysPage() {
  return <>
    <div className="set-keys">{BOUND_KEYS.map(item => <div key={item.action} className="set-key"><span>{item.action}</span><kbd>{item.keys}</kbd></div>)}</div>
    <p className="hint">以上快捷键在工作区可用。自定义快捷键暂未开放。</p>
  </>;
}

function RulesPage({ onOpenConsole, onOpenAgents }: {
  onOpenConsole?: (() => void) | undefined; onOpenAgents?: (() => void) | undefined;
}) {
  return <>
    <Sec title="正文与事实确认" desc="以下是固定的运行规则。">
      <Row label="AI 修改正文" desc="先预览差异，由你接受后应用到草稿。"><span className="set-val">需确认</span></Row>
      <Row label="正式设定" desc="AI 和导入产生的候选先进入待确认，不能自行成为作品事实。"><span className="set-val">需作者确认</span></Row>
      <Row label="正文审阅" desc="审阅结论对应具体稿件；更换候选后重新审阅，再确认本章。"><span className="set-val">按稿件核对</span></Row>
    </Sec>
    <Sec title="任务与 Agent">
      <Row label="失败处理" desc="失败原因和已完成步骤会保留，可从任务页重试或继续。">
        {onOpenConsole !== undefined && <button type="button" className="btn small" onClick={onOpenConsole}>查看任务</button>}
      </Row>
      <Row label="角色分工" desc="各 Agent 保留独立职责、Prompt 和调用限制。">
        {onOpenAgents !== undefined && <button type="button" className="btn small" onClick={onOpenAgents}>查看 Agent</button>}
      </Row>
    </Sec>
    <details className="settings-availability"><summary>其他能力</summary>
      <p className="hint">桌面通知、自定义快捷键和实验性开关暂未开放。任务结果与失败提醒会显示在应用内。</p>
    </details>
  </>;
}
