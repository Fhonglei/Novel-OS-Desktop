/**
 * 通用设置。九个分类，左导航 + 右宽内容区。
 *
 * ## 这一页最重要的一条规矩
 *
 * **没有后端支撑的项一律置灰并说明原因，不做「可点但无效果」的开关。**
 * 一个点得动却什么也不改的开关，比一个灰掉的开关糟得多——用户会以为配好了，
 * 然后在别处纳闷为什么没生效。分级见 `generalSettingsPages.ts` 的 `backend` 字段。
 *
 * ## 为什么把没接后端的行也照稿画出来
 *
 * 此前「创作 / AI 行为 / 工作流 / 高级」四页是一段话（`NotWiredPage`），理由是
 * 「不给点了没反应的控件」。但那段话把**这个软件有哪些可调项**一起藏掉了：
 * 用户看不到「候选方案数量」「最大重试次数」这些概念存在，于是也不知道
 * 该期待什么。稿把这些行画出来并置灰（例如「开发者模式 · 暂未接入」
 * 4504、「并发任务数 · 需要后端支持」4509），是同一条规矩的更完整版本——
 * **灰掉的行仍然在告诉你这件事将来可配**，一段话则连这个都不说。
 *
 * 所以现在的分工是：
 * - 有消费点的行 → 真开关，改完立刻生效并记住
 * - 没消费点的行 → 照稿画出来，`.set-row.off` + `disabled` + `.desc` 里写清缺什么
 *
 * 每个置灰行的 `.desc` 必须说清**缺的是哪一环**（缺后端字段 / 缺接口 /
 * 缺消费点），不能只写「暂未接入」——那等于让用户无从判断什么时候能用。
 *
 * ## 主题为什么是三选一而不是 toggle
 *
 * toggle 只能在深浅之间翻，**表达不了「跟随系统」**。所以 `useTheme` 改成了
 * `mode`（含 system）+ `setTheme`，这里绑 mode。
 *
 * ## 哪些是真接上的
 *
 * - 编辑器 · 正文排版：`useProsePreferences` 早有持久化与范围钳制，
 *   字号行距本来就是运行时 CSS 变量，改一下立刻生效。
 * - 编辑器 · 显示：`useEditorDisplay`，四项都有真实消费点（见该文件头）。
 *
 * 其余各页的行没有消费点，照稿画出来但置灰。
 */

import { useState } from 'react';

import {
  DEFAULT_GENERAL_SETTINGS_PAGE,
  GENERAL_SETTINGS_PAGES,
  generalPageMetaOf,
  type GeneralSettingsPage,
} from '@/features/settings/generalSettingsPages';
import { MkScope } from '@/components/MkScope';
import type { EditorDisplay } from '@/hooks/useEditorDisplay';
import { PROSE_FONTS, type ProsePreferences } from '@/hooks/useProsePreferences';
import type { ThemeController } from '@/hooks/useTheme';
import type { ThemeMode } from '@/types/ui';

interface Props {
  theme: ThemeController;
  prose: ProsePreferences;
  onProseChange: (patch: Partial<ProsePreferences>) => void;
  onResetProse: () => void;
  /** 编辑器显示元素的开关。与手稿区共用同一份，见 `useEditorDisplay`。 */
  display: EditorDisplay;
  onDisplayChange: (key: keyof EditorDisplay) => void;
  /** 项目概况。没有项目时传 null——那时数据页不能给删除入口。 */
  project: { name: string; chapters: number; totalChapters: number; words: number } | null;
  onOpenArchive: () => void;
}

/**
 * 一行设置（稿 `.set-row`）。
 *
 * `off` 不只是加个灰样式，它同时是**这一行的控件必须 disabled** 的信号——
 * 两者分开写过一次就会漏，于是出现「看着是灰的但点得动」。所以由这一个组件
 * 同时决定外观，控件的 `disabled` 由调用方传，`off` 与它保持一致。
 */
function Row(props: {
  label: string;
  desc?: React.ReactNode;
  /** 置灰行。稿里对应 `.set-row.off`。 */
  off?: boolean;
  /** 控件竖排在标签下方（稿 `.set-row.stack`），复选框组用。 */
  stack?: boolean;
  children: React.ReactNode;
}) {
  const cls = ['set-row', props.off === true && 'off', props.stack === true && 'stack']
    .filter(Boolean).join(' ');
  return <div className={cls}>
    <div>
      <div className="lbl">{props.label}</div>
      {props.desc !== undefined && <div className="desc">{props.desc}</div>}
    </div>
    <div className="set-ctl">{props.children}</div>
  </div>;
}

/**
 * 开关（稿 `.sw`，一个 `role="switch"` 的按钮）。
 *
 * 用按钮而不是 `<input type="checkbox">`：稿的 `.sw` 是一个自绘的胶囊滑块，
 * 复选框的原生外观要整个盖掉才行，而 `role="switch"` 的按钮本来就是这个语义。
 */
function Switch(props: { label: string; on: boolean; disabled?: boolean; onToggle?: () => void }) {
  return <button
    type="button"
    className="sw"
    role="switch"
    aria-checked={props.on}
    aria-label={props.label}
    disabled={props.disabled === true}
    onClick={props.onToggle}
  />;
}

/** 复选框组（稿 `.set-checks`）。 */
function Checks(props: { children: React.ReactNode }) {
  return <div className="set-checks">{props.children}</div>;
}

/** 一个复选项。`disabled` 时把文字也压暗，与稿 4354 的写法一致。 */
function Check(props: { label: string; on: boolean; disabled?: boolean; onToggle?: () => void }) {
  return <label className="set-opt">
    <input
      type="checkbox"
      checked={props.on}
      disabled={props.disabled === true}
      onChange={props.onToggle}
    />
    <span style={props.disabled === true ? { opacity: 0.55 } : undefined}>{props.label}</span>
  </label>;
}

/**
 * 单选组（稿 `.set-radios`，`col` 是竖排）。
 *
 * `name` 必须每组唯一：同名的两组单选会互相抢选中态，表现是在「审核未通过时」
 * 里选一项，把「Agent 执行失败」那一组清空了。
 */
function Radios(props: {
  name: string;
  label: string;
  options: { value: string; label: string }[];
  value: string;
  col?: boolean;
  disabled?: boolean;
  onPick?: (value: string) => void;
}) {
  return <div
    className={`set-radios${props.col === true ? ' col' : ''}`}
    role="radiogroup"
    aria-label={props.label}
  >
    {props.options.map(option => <label key={option.value} className="set-opt">
      <input
        type="radio"
        name={props.name}
        value={option.value}
        checked={props.value === option.value}
        disabled={props.disabled === true}
        aria-label={option.label}
        onChange={() => props.onPick?.(option.value)}
      />
      <span>{option.label}</span>
    </label>)}
  </div>;
}

/** 分区（稿 `.sec` + `.sec-h`）。标题走 `role="group"` 的无障碍名，测试也按它取。 */
function Sec(props: { title: string; desc?: string; children: React.ReactNode }) {
  return <section className="sec" aria-label={props.title}>
    <div className="sec-h">{props.title}</div>
    {props.desc !== undefined && <p className="sec-desc">{props.desc}</p>}
    {props.children}
  </section>;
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
      {page === 'write' && <WritePage />}
      {page === 'editor' && <EditorPage
        prose={props.prose}
        onChange={props.onProseChange}
        onReset={props.onResetProse}
        display={props.display}
        onDisplayChange={props.onDisplayChange}
      />}
      {page === 'ai' && <AiPage />}
      {page === 'flow' && <FlowPage />}
      {page === 'notify' && <NotifyPage />}
      {page === 'keys' && <KeysPage />}
      {page === 'data' && <DataPage project={props.project} onOpenArchive={props.onOpenArchive} />}
      {page === 'adv' && <AdvancedPage />}
    </div>
  </div></MkScope>;
}

function GeneralPage({ theme }: { theme: ThemeController }) {
  return <>
    <Sec title="界面">
      <Row
        label="主题"
        stack
        /*
          这句以前写的是「手稿纸面恒定浅色，不随主题变」。阶段 13 已经改成
          跟随主题（设计稿 `.ed-paper` 深浅两档各有一组值），文案没跟上——
          照旧文案理解的用户会以为切深色主题时纸面不该变，看到变了以为是 bug。
        */
        desc="深色适合长时间写作。手稿纸面跟随主题：深色档是深底浅字，想在浅色纸面上写就切到浅色主题。"
      >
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
      </Row>
      {theme.mode === 'system' && <p className="hint">
        当前系统偏好解析为<strong>{theme.theme === 'dark' ? '深色' : '浅色'}</strong>。
      </p>}

      {/*
        语言与启动页面收进「界面」分区里（稿 4330 的 `</div>` 才收口，
        这两行在 `.sec` 内）。此前它们散在分区外，于是视觉上像是页脚的两条
        补充说明，而它们和主题是同一类东西。
      */}
      <Row label="语言" desc="目前只有中文。" off>
        <select className="set-sel" disabled aria-label="语言">
          <option>中文</option>
        </select>
      </Row>

      <Row
        label="启动页面"
        desc="缺一处偏好存储，还没接。现在固定落在驾驶舱。"
        off
      >
        <select className="set-sel" disabled aria-label="启动页面">
          <option>驾驶舱</option>
        </select>
      </Row>
    </Sec>

    {/*
      「确认」这一组（稿 4325-4330）。两项都置灰，理由各不相同，所以逐行写：
      删除项目根本没有那个接口（后端无 `DELETE /projects/{id}`），
      停止生成的确认要改 `Composer` 的停止钮——那里现在是直接 abort。
    */}
    <Sec title="确认">
      <Row
        label="删除项目时确认"
        desc="后端还没有删除项目的接口，这个确认暂时没有对象。见「数据 · 危险区域」。"
        off
      >
        <Switch label="删除项目时确认" on={false} disabled />
      </Row>
      <Row
        label="停止 AI 生成时确认"
        desc="避免误操作丢失已生成内容。要改助手坞停止钮的行为，还没接。"
        off
      >
        <Switch label="停止生成时确认" on={false} disabled />
      </Row>
    </Sec>
  </>;
}

/**
 * 创作页（稿 mpWrite 4333-4358）。
 *
 * 整页置灰：这三项默认值要落在章节生成向导的初值上，而向导现在每次都用
 * 代码里的常量。给个能改的输入框而不接过去，用户改完再开向导会看到原值——
 * 那比灰着更让人怀疑是不是没保存。
 *
 * 「生成后自动执行」下面那条 note 照抄稿 4356，它是这一页唯一不可协商的一条：
 * **Canon 变更永远要人工确认，不提供跳过开关**。写在这里是因为用户看到一排
 * 「自动执行」复选框时，第一个念头就是找「自动写入 Canon」。
 */
function WritePage() {
  const autoRuns = ['三视角审校', '人物一致性检查', '剧情逻辑检查', '伏笔检查'];
  return <>
    <Sec title="默认行为">
      <Row label="默认章节目标字数" desc="缺一处偏好存储，向导现在用代码里的常量。" off>
        <input className="set-num" value="5000" disabled aria-label="默认章节目标字数" />
        <span className="hint">字</span>
      </Row>
      <Row label="默认创作模式" desc="缺一处偏好存储，向导现在固定从「创作」开始。" off>
        <Radios
          name="write-mode"
          label="默认创作模式"
          value="write"
          disabled
          options={[{ value: 'write', label: '创作' }, { value: 'chat', label: '对话' }]}
        />
      </Row>
      <Row
        label="候选方案数量"
        desc="每次生成同时产出几份备选稿。要后端在生成请求里支持这个参数，还没接。"
        off
      >
        <input className="set-num" value="3" disabled aria-label="候选方案数量" />
        <span className="hint">个</span>
      </Row>
    </Sec>

    <Sec title="生成后自动执行">
      <Row label="正文生成完成后立即执行" desc="要后端在生成流程后串起这几步，还没接。" off stack>
        <Checks>
          {autoRuns.map(name => <Check key={name} label={name} on disabled />)}
          {/*
            连续性检查单独一项且额外标注原因：它不是「没接」，是**槽位没绑**。
            这两件事的处理方式不同——前者等实现，后者用户自己去模型路由绑一下
            就能用。不区分的话用户会一起等。
          */}
          <Check label="连续性检查（槽位未绑定）" on={false} disabled />
        </Checks>
      </Row>
      {/*
        照抄稿 4356。这是一条产品红线，不是说明文字：把它写进设置页，是为了
        在用户寻找「自动写入 Canon」开关的那一刻直接回答「没有这个开关」。
      */}
      <p className="note" role="note">
        这里没有「自动写入 Canon」这一项。Canon 变更永远需要人工确认，不提供跳过开关。
      </p>
    </Sec>
  </>;
}

/**
 * AI 行为页（稿 mpAi 4386-4405）。
 *
 * 两组都置灰，缺的东西不同：修改前确认要改 diff 应用那条路径上的判断，
 * 历史消息数要 `AiDock` 在组装请求时按它截断——后者其实只差一个消费点，
 * 但它现在是「取全部历史」，改成可配得同时决定截断后如何提示用户，不是一行的事。
 */
function AiPage() {
  const hints = ['剧情漏洞', '人物性格冲突', '时间线冲突', '伏笔遗漏'];
  return <>
    <Sec title="AI 修改行为">
      <Row
        label="修改正文前确认"
        desc="AI 改写正文前先展示 diff 并等你确认。现在恒为开——没有跳过确认的通路。"
        off
      >
        <Switch label="修改正文前确认" on disabled />
      </Row>
      <Row
        label="历史消息数量"
        desc="助手对话里保留的最近消息条数。现在取全部历史，还没有按条数截断的逻辑。"
        off
      >
        <input className="set-num" value="20" disabled aria-label="历史消息数量" />
        <span className="hint">条</span>
      </Row>
    </Sec>

    <Sec title="主动提示">
      <Row label="写作过程中主动提示的问题" desc="只提示，不自动改写正文。这一组还没有触发通路。" off stack>
        <Checks>
          {hints.map(name => <Check key={name} label={name} on disabled />)}
        </Checks>
      </Row>
    </Sec>
  </>;
}

/**
 * 工作流页（稿 mpFlow 4407-4427）。
 *
 * 置灰理由：这四项都要作为参数进后端的工作流编排，而现在的编排是固定流程。
 * 「审核未通过时」的第二个选项特意保留了稿上那句括注——**自动生成修订补丁
 * 仍需 diff 确认**：不写的话这一项看起来像是「让 AI 自己改」，而它不是。
 */
function FlowPage() {
  return <>
    <Sec title="审核">
      <Row
        label="审核模式"
        desc="三重审核依次执行读者、专业、编辑三视角。现在固定走三重，还不可选。"
        off
      >
        <select className="set-sel" disabled aria-label="审核模式">
          <option>三重审核</option>
        </select>
      </Row>
      <Row label="审核未通过时" desc="要后端在审校流程里支持分支，还没接。" off>
        <Radios
          name="review-fail"
          label="审核未通过时"
          value="list"
          col
          disabled
          options={[
            { value: 'list', label: '输出问题列表，等我处理' },
            { value: 'patch', label: '自动生成修订补丁（仍需 diff 确认）' },
          ]}
        />
      </Row>
    </Sec>

    <Sec title="异常处理">
      <Row label="Agent 执行失败" desc="现在固定自动重试，重试策略写在后端，还不可配。" off>
        <Radios
          name="agent-fail"
          label="Agent 执行失败"
          value="retry"
          disabled
          options={[{ value: 'retry', label: '自动重试' }, { value: 'stop', label: '停止任务' }]}
        />
      </Row>
      <Row label="最大重试次数" desc="要后端把这个数读成配置，还没接。" off>
        <input className="set-num" value="3" disabled aria-label="最大重试次数" />
        <span className="hint">次</span>
      </Row>
    </Sec>
  </>;
}

/**
 * 高级页（稿 mpAdv 4498-4511）。
 *
 * 稿上「详细 Agent 日志」是开着的实开关，这里置灰：日志级别在后端配置里，
 * 前端没有改它的接口。那一行的 `.desc` 保留稿上那句「不记明文 prompt，只记 hash」——
 * 它回答的是用户开这个开关时最该担心的事，与开关本身能不能点无关。
 */
function AdvancedPage() {
  return <>
    <Sec title="调试">
      <Row
        label="详细 Agent 日志"
        desc="记录每个 Agent 的输入输出摘要。不记明文 prompt，只记 hash。日志级别在后端配置里，前端还没有改它的接口。"
        off
      >
        <Switch label="详细 Agent 日志" on={false} disabled />
      </Row>
      <Row label="开发者模式" desc="暂未接入。" off>
        <Switch label="开发者模式" on={false} disabled />
      </Row>
    </Sec>

    <Sec title="性能">
      <Row label="并发任务数" desc="需要后端支持，暂未接入。" off>
        <select className="set-sel" disabled aria-label="并发任务数">
          <option>自动</option>
        </select>
      </Row>
    </Sec>
  </>;
}

/**
 * 编辑器页（稿 mpEditor 4360-4384）。这一页两组都是真接上的。
 *
 * 「显示」那一组的四项走 `useEditorDisplay`，与手稿区共用一份 state——
 * 所以在这里勾掉行号，手稿工具条上那个「行号」钮会跟着变成未按下。
 */
function EditorPage(props: {
  prose: ProsePreferences;
  onChange: (patch: Partial<ProsePreferences>) => void;
  onReset: () => void;
  display: EditorDisplay;
  onDisplayChange: (key: keyof EditorDisplay) => void;
}) {
  const { prose, onChange, display } = props;
  /** 稿 4378-4381 的四项，顺序照稿。 */
  const displayRows: { key: keyof EditorDisplay; label: string }[] = [
    { key: 'goal', label: '章节目标' },
    { key: 'wordCount', label: '当前字数' },
    { key: 'aiMarks', label: 'AI 修改标记' },
    { key: 'lineNumbers', label: '行号' },
  ];
  return <>
    <Sec title="正文排版" desc="这几项是运行时 CSS 变量，改完立刻生效，也会记住。">
      <Row label="字体" desc="界面一律无衬线；正文是文档内容，默认宋体。">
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

/** 快捷键页（稿 mpKeys 4442-4452）。类名从 `key-list/key-row` 改成稿上的 `set-keys/set-key`。 */
function KeysPage() {
  return <>
    <p className="note" role="note">
      项目实际只绑了这四条。其余动作还没有快捷键——列出来会变成按了没反应。
    </p>
    <div className="set-keys">
      {BOUND_KEYS.map(item => <div key={item.action} className="set-key">
        <span>{item.action}</span>
        <kbd>{item.keys}</kbd>
      </div>)}
    </div>
    {/* `.desc` 只在 `.set-row` 内有样式，这一句在行外，所以用 `.hint`。 */}
    <p className="hint">自定义绑定还没做。</p>
  </>;
}

/**
 * 通知页（稿 mpNotify 4429-4440）。
 *
 * 类名从 `setting-row is-off` / `switch` 改成稿上的 `set-row off` / `sw`——
 * 前者在移植过来的 CSS 里没有规则，所以那四行此前是无样式的裸文字。
 */
function NotifyPage() {
  const events = ['章节生成完成', '审核完成', 'Canon 变更待确认', '任务失败'];
  return <>
    {events.map(name => <Row key={name} label={name} off>
      <Switch label={name} on={false} disabled />
    </Row>)}
  </>;
}

/**
 * 数据页（稿 mpData 4454-4496）。
 *
 * ## 为什么「还没有项目」不再整页替换
 *
 * 稿把这一档放在「当前项目」分区**里面**（`data-st="first"`，4468-4470），
 * 下面的导出与还原点两组照旧画出来。原先的写法是整页换成一句话，于是用户
 * 连「这个软件能导出、有还原点、有回收站」都看不到——而那正是他新建项目
 * 之后要用的东西。分区内替换只藏掉真的没有对象的那三行。
 *
 * ## 危险区域为什么是灰的
 *
 * 后端没有 `DELETE /projects/{id}`（全 `backend/api/*.py` 里找不到）。
 * 稿上那个红色「删除项目」钮点下去无处可去，所以置灰并直说缺的是接口，
 * 顺带保留稿上那句「建议先导出」——将来接上了，这句话仍然成立。
 */
function DataPage(props: {
  project: Props['project'];
  onOpenArchive: () => void;
}) {
  const { project } = props;
  return <>
    <Sec title="当前项目">
      {project === null
        ? <p className="note" role="note">
            还没有项目。新建之后这里显示章节数与字数，下面的导出、还原点与删除也才有对象。
          </p>
        : <>
            <Row label="项目"><span className="set-val">{project.name}</span></Row>
            <Row label="章节">
              {/*
                章节数为 0 时压暗（稿 4465 的 `color:var(--faint)`）。
                「0 / 500」用正常色会和「35 / 500」一样醒目，而它表达的是
                「这里还什么都没有」——压暗让人一眼看出是空的，不是数字小。
              */}
              <span
                className="set-val"
                style={project.chapters === 0 ? { color: 'var(--faint)' } : undefined}
              >{project.chapters} / {project.totalChapters}</span>
            </Row>
            <Row label="总字数">
              <span
                className="set-val"
                style={project.words === 0 ? { color: 'var(--faint)' } : undefined}
              >{project.words.toLocaleString('zh-CN')}</span>
            </Row>
          </>}
    </Sec>

    <Sec title="导出与还原点">
      <Row label="导出项目" desc="含章节、设定与知识库的归档文件。">
        <button type="button" className="btn small" onClick={props.onOpenArchive}>导出</button>
      </Row>
      <Row label="还原点" desc="本地快照，比导出轻。归档面板里新建与还原。">
        <button type="button" className="btn small" onClick={props.onOpenArchive}>管理 / 还原</button>
      </Row>
      <Row label="回收站" desc="删掉的章节先进这里，可以还原。">
        <button type="button" className="btn small" onClick={props.onOpenArchive}>查看</button>
      </Row>
    </Sec>

    <Sec title="危险区域">
      <div className="set-danger">
        <Row
          label="删除当前项目"
          desc={<>
            将删除这个项目的章节、设定与索引，不可恢复。建议先导出。
            后端还没有删除项目的接口，所以这个入口暂时是灰的。
          </>}
          off
        >
          <button type="button" className="btn small danger" disabled>删除项目</button>
        </Row>
      </div>
    </Sec>
  </>;
}
