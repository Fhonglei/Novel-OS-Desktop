/**
 * 通用设置。九个分类，左导航 + 右宽内容区。
 *
 * ## 这一页最重要的一条规矩
 *
 * **没有后端支撑的项一律置灰并说明原因，不做「可点但无效果」的开关。**
 * 一个点得动却什么也不改的开关，比一个灰掉的开关糟得多——用户会以为配好了，
 * 然后在别处纳闷为什么没生效。分级见 `generalSettingsPages.ts` 的 `backend` 字段。
 *
 * ## 主题为什么是三选一而不是 toggle
 *
 * toggle 只能在深浅之间翻，**表达不了「跟随系统」**。所以 `useTheme` 改成了
 * `mode`（含 system）+ `setTheme`，这里绑 mode。
 *
 * ## 编辑器那一页是真接上的
 *
 * `useProsePreferences` 早就有持久化与范围钳制，字号行距本来就是运行时 CSS 变量，
 * 所以那一页改一下立刻生效。其余几页多为占位或本地偏好。
 */

import { useState } from 'react';

import {
  DEFAULT_GENERAL_SETTINGS_PAGE,
  GENERAL_SETTINGS_PAGES,
  generalPageMetaOf,
  type GeneralSettingsPage,
} from '@/features/settings/generalSettingsPages';
import { MkScope } from '@/components/MkScope';
import { PROSE_FONTS, type ProsePreferences } from '@/hooks/useProsePreferences';
import type { ThemeController } from '@/hooks/useTheme';
import type { ThemeMode } from '@/types/ui';

interface Props {
  theme: ThemeController;
  prose: ProsePreferences;
  onProseChange: (patch: Partial<ProsePreferences>) => void;
  onResetProse: () => void;
  /** 项目概况。没有项目时传 null——那时数据页不能给删除入口。 */
  project: { name: string; chapters: number; totalChapters: number; words: number } | null;
  onOpenArchive: () => void;
}

const THEME_CHOICES: { value: ThemeMode; label: string; note: string }[] = [
  { value: 'dark', label: '深色', note: '默认。长时间写作更省眼' },
  { value: 'light', label: '浅色', note: '' },
  { value: 'system', label: '跟随系统', note: '随操作系统的深浅色设置变化' },
];

/** 实际已绑定的快捷键。没绑的不列——列出来会变成按了没反应。 */
const BOUND_KEYS: { action: string; keys: string }[] = [
  { action: '命令面板', keys: 'Ctrl + K' },
  { action: '开关 AI 坞', keys: 'Ctrl + J' },
  { action: '专注模式', keys: 'Ctrl + Shift + F' },
  { action: '开关左栏', keys: 'Ctrl + \\' },
];

export function GeneralSettingsPanel(props: Props) {
  const [page, setPage] = useState<GeneralSettingsPage>(DEFAULT_GENERAL_SETTINGS_PAGE);
  const meta = generalPageMetaOf(page);

  return <MkScope><div className="ov-split" style={{ gridTemplateColumns: '198px minmax(0,1fr)' }}>
    <nav className="ov-nav" aria-label="设置分类">
      {GENERAL_SETTINGS_PAGES.map(item => <button
        key={item.id}
        type="button"
        className={`ov-nav-item${item.id === page ? ' on' : ''}`}
        aria-current={item.id === page}
        onClick={() => setPage(item.id)}
        title={item.hint}
      >
        <span>{item.label}</span>
        {item.backend === 'pending' && <span className="count" title="这一页还没接后端">未接入</span>}
      </button>)}
    </nav>

    {/*
      主区限宽 760px（设计稿 `.ov-main` 上的内联值）。表单为主的窄页仍然
      限宽居中：一行输入框拉到 1800px 会让眼睛在标签与控件之间跑很远。
    */}
    <div className="ov-main" style={{ maxWidth: 760 }}>
      <div className="ov-hd">
        <div>
          <h1>{meta.label}</h1>
          <p>{meta.hint}</p>
        </div>
      </div>

      {meta.backend === 'pending' && <p className="note warn" role="note">{meta.pendingReason}</p>}

      {page === 'general' && <GeneralPage theme={props.theme} />}
      {page === 'editor' && <EditorPage
        prose={props.prose}
        onChange={props.onProseChange}
        onReset={props.onResetProse}
      />}
      {page === 'keys' && <KeysPage />}
      {page === 'data' && <DataPage project={props.project} onOpenArchive={props.onOpenArchive} />}
      {page === 'notify' && <NotifyPage />}
      {(page === 'write' || page === 'ai' || page === 'flow' || page === 'adv')
        && <NotWiredPage id={page} />}
    </div>
  </div></MkScope>;
}

function GeneralPage({ theme }: { theme: ThemeController }) {
  return <>
    <div className="sec">
      <div className="sec-h">界面</div>
      <div className="set-row stack">
        <div>
          <div className="lbl">主题</div>
          {/*
            这句以前写的是「手稿纸面恒定浅色，不随主题变」。阶段 13 已经改成
            跟随主题（设计稿 `.ed-paper` 深浅两档各有一组值），文案没跟上——
            照旧文案理解的用户会以为切深色主题时纸面不该变，看到变了以为是 bug。
          */}
          <div className="desc">
            深色适合长时间写作。手稿纸面跟随主题：深色档是深底浅字，
            想在浅色纸面上写就切到浅色主题。
          </div>
        </div>
        <div className="set-ctl">
          <div className="set-radios" role="radiogroup" aria-label="主题">
            {THEME_CHOICES.map(choice => <label key={choice.value} className="set-opt">
              <input
                type="radio"
                name="theme-mode"
                value={choice.value}
                checked={theme.mode === choice.value}
                onChange={() => theme.setTheme(choice.value)}
                /*
                  显式 aria-label：说明文字写在 label 内，会被算进无障碍名。
                  「跟随系统」的说明里含「深浅色」，于是按名字找「浅色」会同时命中两个。
                */
                aria-label={choice.label}
              />
              <span>{choice.label}</span>
            </label>)}
          </div>
        </div>
      </div>
      {theme.mode === 'system' && <p className="hint">
        当前系统偏好解析为<strong>{theme.theme === 'dark' ? '深色' : '浅色'}</strong>。
      </p>}
    </div>

    <div className="set-row">
      <div>
        <div className="lbl">语言</div>
        <p className="desc">目前只有中文。</p>
      </div>
      <div className="set-ctl">
        <select className="set-sel" disabled aria-label="语言">
          <option>中文</option>
        </select>
      </div>
    </div>

    <div className="set-row">
      <div>
        <div className="lbl">启动页面</div>
        <p className="desc">
          需要新增一处偏好存储，还没接。现在固定落在驾驶舱。
        </p>
      </div>
      <div className="set-ctl">
        <select className="set-sel" disabled aria-label="启动页面">
          <option>驾驶舱</option>
        </select>
      </div>
    </div>
  </>;
}

function EditorPage(props: {
  prose: ProsePreferences;
  onChange: (patch: Partial<ProsePreferences>) => void;
  onReset: () => void;
}) {
  const { prose, onChange } = props;
  return <>
    <p className="sec-desc">
      这几项是运行时 CSS 变量，改完立刻生效，也会记住。
    </p>

    <div className="set-row">
      <div>
        <div className="lbl">正文字体</div>
        <p className="desc">界面一律无衬线；正文是文档内容，默认宋体。</p>
      </div>
      <div className="set-ctl">
        <select
          className="set-sel"
          aria-label="正文字体"
          value={prose.font}
          onChange={event => onChange({ font: event.target.value })}
        >
          {PROSE_FONTS.map(font => <option key={font.label} value={font.value}>{font.label}</option>)}
        </select>
      </div>
    </div>

    <div className="set-row">
      <div><div className="lbl">字号</div></div>
      <div className="set-ctl">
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
      </div>
    </div>

    <div className="set-row">
      <div><div className="lbl">行距</div></div>
      <div className="set-ctl">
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
      </div>
    </div>

    <div className="set-row">
      <div>
        <div className="lbl">正文区宽度</div>
        <p className="desc">过宽会降低长文阅读舒适度。16px 中文下 690px 约 36 字一行。</p>
      </div>
      <div className="set-ctl">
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
      </div>
    </div>

    <div className="set-row">
      <div><div className="lbl">恢复默认排版</div></div>
      <button type="button" onClick={props.onReset}>恢复默认</button>
    </div>
  </>;
}

function KeysPage() {
  return <>
    <p className="sec-desc">
      只列已经绑定的。其余动作还没有快捷键——列出来会变成按了没反应。
    </p>
    <div className="key-list">
      {BOUND_KEYS.map(item => <div key={item.action} className="key-row">
        <span>{item.action}</span>
        <kbd>{item.keys}</kbd>
      </div>)}
    </div>
    {/* `.desc` 只在 `.set-row` 内有样式，这一句在行外，所以用 `.hint`。 */}
    <p className="hint">自定义绑定还没做。</p>
  </>;
}

function NotifyPage() {
  const events = ['章节生成完成', '审核完成', 'Canon 变更待确认', '任务失败'];
  return <>
    {events.map(name => <div key={name} className="setting-row is-off">
      <div><div className="lbl">{name}</div></div>
      <button type="button" className="switch" role="switch" aria-checked="false" disabled aria-label={name} />
    </div>)}
  </>;
}

function NotWiredPage({ id }: { id: GeneralSettingsPage }) {
  const meta = generalPageMetaOf(id);
  return <p className="warning" role="note">
    「{meta.label}」这一页的多数项要先在后端加对应字段才有意义，暂未接入。
    已经能用的相关设置分散在别处：生成参数在章节生成向导里，
    审核模式与重试次数属于工作流，模型相关的一律在「模型与设置」。
  </p>;
}

function DataPage(props: {
  project: Props['project'];
  onOpenArchive: () => void;
}) {
  const { project } = props;
  if (project === null) {
    return <p className="warning" role="note">
      还没有项目。新建之后这里显示它的章节数与字数，导出、还原点与删除也才有对象。
    </p>;
  }
  return <>
    <div className="set-row">
      <div><div className="lbl">项目</div></div>
      <span className="mono">{project.name}</span>
    </div>
    <div className="set-row">
      <div><div className="lbl">章节</div></div>
      <span className="mono">{project.chapters} / {project.totalChapters}</span>
    </div>
    <div className="set-row">
      <div><div className="lbl">总字数</div></div>
      <span className="mono">{project.words.toLocaleString('zh-CN')}</span>
    </div>
    <div className="set-row">
      <div>
        <div className="lbl">导出与还原点</div>
        <p className="desc">导出含章节、设定与知识库；还原点是本地快照，比导出轻。</p>
      </div>
      <button type="button" onClick={props.onOpenArchive}>打开归档</button>
    </div>
  </>;
}
