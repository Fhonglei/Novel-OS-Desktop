/**
 * 文风档案（交接文档阶段 7，mockup `#scrStyle`）。
 *
 * ## 这一页管的是「写作类 Agent 反复读的那份文风样本」
 *
 * 写手 Agent 每次生成正文都会读它，用来对齐句长、词汇密度、对白比例这些
 * 统计特征。所以样本的来源决定了整本书的文风走向。
 *
 * ## 样本必须由用户手动确认
 *
 * **AI 自己生成的章节默认不进样本。**
 *
 * 理由是一条正反馈回路：AI 写的正文进了样本 → 下次生成对齐的是 AI 自己的
 * 文风 → 输出更像 AI → 再进样本。几十章之后整本书的文风会收敛到模型的
 * 平均值上，而那正是「AI 味」的来源。
 *
 * 所以这一页只接受用户粘贴的本人样章（后端 `source_type` 固定为
 * `self_written`），并且把这条理由写在界面上——不写的话下一个人会「顺手」
 * 加一个「用已生成章节蒸馏」的按钮。
 *
 * ## 统计层与模型层是两件事
 *
 * 蒸馏本身是统计计算，但当前实现走 `setting_structuring` 槽位。未绑定时
 * 按钮置灰并说明去哪配（规格 18.5），不静默失败。
 *
 * ## 与设计稿的三处偏差，都是「后端没有这个数据」
 *
 * 设计稿（`#scrStyle`）主区第一块是一段散文式的风格描述
 * （「第三人称限知视角，跟随主角。叙述句偏短……」），第三块是一张样本章节表
 * （第 34 章 · 4,120 字 · 平均句长 23）。两者在 `StyleProfile` 里都不存在：
 *
 * 1. **没有散文风格描述字段。** 档案是纯统计的（句长、词汇、句法、情绪四组
 *    数值 + 容差）。稿子里那段文字是写出来示意的，不是接口返回的。
 * 2. **没有样本章节关系。** 蒸馏接口收的是一段**文本**，`source_type` 固定
 *    `self_written`。后端不记「第 34 章是样本」这种关系，所以也没有
 *    「选择样本章节」这个操作。
 * 3. **不写「读它的 Agent 6 个」。** Agent 清单来自 `/api/models/agents`，
 *    这个组件没有它；写死一个数字违反交接文档 3.3。
 *
 * 所以主区改成「统计特征四格 + 全部指标表 + 蒸馏区」——同样的信息密度，
 * 但每个数字都有出处。
 */

import { InterceptBar } from '@/components/InterceptBar';
import { MkScope } from '@/components/MkScope';
import { StateBlock } from '@/components/StateBlock';
import type { StyleProfile } from '@/types/phase8';
import type { SettingsFocus } from '@/types/ui';

/** 来源类型的中文名。当前只有本人样章一种进得来。 */
const SOURCE_LABEL: Record<string, string> = {
  self_written: '本人样章（手动确认）',
  reference: '参考资料',
  ai_generated: 'AI 生成（不应出现在这里）',
};

interface Props {
  profile: StyleProfile | null;
  /** 已经读过一次了。用来区分「还没读」与「读过但没有档案」。 */
  loaded: boolean;
  sample: string;
  onSampleChange: (value: string) => void;
  onLoad: () => void;
  onDistill: () => void;
  disabled: boolean;
  /**
   * 被什么挡住了，以及去哪解决。`null` 表示没被挡。
   *
   * 原因与落点一起传：这一页的去处按钮原先只把设置打开，而蒸馏要的那枚
   * 同意钮在设置面板整屏最底部，点了仍然看不见（缺陷 B2）。
   */
  intercept: { reason: string; focus: SettingsFocus } | null;
  onOpenSettings: (focus: SettingsFocus) => void;
}

export function StyleProfilePanel({
  profile, loaded, sample, onSampleChange, onLoad, onDistill,
  disabled, intercept, onOpenSettings,
}: Props) {
  const sampleWords = sample.trim().length;
  const blockedReason = intercept?.reason ?? null;

  return <MkScope><div className="cx-wrap">
    <div className="cx-main">
      {/*
        样本来源规矩常驻。这段不能收起——它是这一页唯一真正重要的约束，
        而它的后果（文风自我强化）要几十章之后才显现，那时已经很难回头。
      */}
      <p className="note warn style-rule" style={{ marginBottom: 16 }}>
        <b>样本只收你自己写的正文。</b>
        AI 生成的章节<b>默认不进</b>样本：AI 写的进了样本，下次生成就会对齐
        AI 自己的文风，越写越像 AI。这条回路一旦形成，几十章后整本书的文风
        会收敛到模型的平均值上。
      </p>

      {/* ---------------- 当前档案 ---------------- */}
      {/*
        稿在这里画了「当前风格描述」——一段由模型蒸馏出的散文式描述
        （2898-2907），下面才是「统计特征」。

        后端没有这个字段：`schemas/style_profile.py` 的 `StyleProfile` 只有
        统计量（句长、对白占比、修饰密度……）加 `source_note`，没有任何
        存放描述文本的地方。所以这一档如实说明，不编一段描述填进去——
        那段文字会被用户当成模型对自己文风的判断来读，而它会是假的。

        标题仍然照稿摆出来：用户需要知道「散文式描述」这件事存在且暂时没有，
        否则他会以为下面那些数字就是全部。
      */}
      <div className="sec-h" style={{ marginBottom: 4 }}>当前风格描述</div>
      <p className="sec-desc">
        稿上这里是一段模型蒸馏出的散文描述。后端的文风档案目前只存统计量，
        没有存放这段文字的字段，所以先给下面的统计特征——写作类 Agent 实际
        读的也是那些数。
      </p>

      {!loaded
        ? <StateBlock
            type="empty"
            title="还没有读取文风档案"
            description="文风档案是按项目存的统计基线。"
            nextStep="点右栏的「读取文风档案」看当前基线，或在下面粘贴样章重新蒸馏。"
          />
        : profile === null
          ? <StateBlock
              type="empty"
              title="这个项目还没有文风档案"
              description="没有档案时写手 Agent 没有可对齐的文风基线，AI 味检测的统计层也会显示为跳过而不是通过。"
              nextStep="在下面粘贴一段你自己写的正文，蒸馏出第一版基线。"
            />
          : <ProfileFacts profile={profile} />}

      {/* ---------------- 蒸馏 ---------------- */}
      <div className="sec-h" style={{ margin: '22px 0 4px' }}>用本人样章蒸馏新版本</div>
      <p className="sec-desc">
        蒸馏是统计计算加一次模型总结。样本越长越准，但不要粘 AI 生成的内容。
      </p>
      <label className="field">
        <span className="hint">本人样章</span>
        <textarea
          value={sample}
          rows={8}
          placeholder="粘贴一段你自己写的正文。越长越准，但不要粘 AI 生成的内容。"
          disabled={disabled}
          aria-label="本人样章"
          onChange={event => onSampleChange(event.target.value)}
        />
      </label>
      <p className="hint">
        当前 {sampleWords.toLocaleString('zh-CN')} 字。
        后端把来源固定记为 <code>self_written</code>——这一页没有「用已生成章节蒸馏」
        这个选项，理由见上面那段。
      </p>

      <div className="actions" style={{ marginTop: 10 }}>
        <button
          type="button"
          className="btn small primary"
          disabled={disabled || sample.trim() === '' || blockedReason !== null}
          title={blockedReason ?? undefined}
          onClick={onDistill}
        >蒸馏新版本</button>
        {/*
          置灰必须说明去哪配（规格 18.5），不能只让按钮变灰。
          用公共拦截条而不是自己再写一份：这一条曾是四份各自演化的实现之一，
          它坏的地方是落点（见 InterceptBar 文件头）。
        */}
        {intercept !== null && <InterceptBar
          reason={intercept.reason}
          focus={intercept.focus}
          onOpenSettings={onOpenSettings}
          label="打开模型设置"
          className="warning"
          buttonClassName="btn small"
        />}
      </div>
    </div>

    {/* ---------------- 右栏：档案信息与操作 ---------------- */}
    <aside className="cx-side" aria-label="文风档案信息">
      <div className="ctx-grp">
        <h4>档案</h4>
        {profile === null
          ? <p className="hint">还没有档案。蒸馏出第一版后这里显示版本与来源。</p>
          : <>
              <div className="kv"><span>版本</span><strong className="mono">v{profile.version}</strong></div>
              <div className="kv">
                <span>算法</span>
                <strong className="mono" style={{ fontSize: 10 }}>{profile.algorithm_version}</strong>
              </div>
              <div className="kv">
                <span>最后蒸馏</span>
                <strong className="mono" style={{ fontSize: 10 }}>
                  {profile.distilled_at ?? '未记录'}
                </strong>
              </div>
              <div className="kv">
                <span>样本字数</span>
                <strong className="mono">
                  {profile.sample_word_count.toLocaleString('zh-CN')}
                </strong>
              </div>
              {/*
                来源类型必须显示。如果哪天这里出现 ai_generated，就说明文风
                自我强化的回路已经形成了——那是这一页最需要被发现的一种状态。
              */}
              <div className="kv">
                <span>来源</span>
                <strong>
                  <span className={`tag ${profile.source_type === 'self_written' ? '' : 'amber'}`}>
                    {SOURCE_LABEL[profile.source_type] ?? profile.source_type}
                  </span>
                </strong>
              </div>
              {profile.source_note !== null && <p className="hint" style={{ marginTop: 7 }}>
                {profile.source_note}
              </p>}
            </>}
      </div>

      <div className="ctx-grp">
        {/* 标题用稿上的「使用情况」（2941）。原先叫「谁在读它」，说的是同一件事。 */}
        <h4>使用情况</h4>
        {/*
          设计稿写「读它的 Agent 6 个」并列了六个名字。真实的 Agent 清单在
          `/api/models/agents`，这个组件没有它，而写死一个数字就是编造
          （交接文档 3.3：Agent 数量必须来自真实 API）。所以这里只说职责，
          不给计数。
        */}
        <p className="hint" style={{ margin: 0 }}>
          写作类 Agent 每次生成正文都会读这份基线，用来对齐句长、
          对白比例、修饰密度这些统计特征。具体哪几个 Agent 在读，
          看 Agent 中心里能力槽位为写作类的那些。
        </p>
      </div>

      <div className="ctx-grp" style={{ borderBottom: 0 }}>
        <h4>操作</h4>
        <button
          type="button"
          className="btn small"
          style={{ width: '100%' }}
          onClick={onLoad}
          disabled={disabled}
        >{loaded ? '重新读取' : '读取文风档案'}</button>
        {/*
          设计稿还有「选择样本章节」。后端不按章节取样——蒸馏接口收的是
          一段文本（`source_type` 固定 self_written），没有「把第 34 章标为
          样本」这种关系。做一个选章界面而背后存不下去，比不做更糟。
        */}
        <p className="hint" style={{ marginTop: 7 }}>
          样本是粘贴进来的文本，不是「勾选某几章」——后端不存章节与样本的关系。
        </p>
      </div>
    </aside>
  </div></MkScope>;
}

/**
 * 当前档案的统计事实。
 *
 * 只列后端真的算出来的那些字段，不加「文风评分」这类没有数据源的东西。
 * 每个数字旁边给一句它是什么意思——`show_vs_tell: 0.62` 单独摆着，
 * 用户没法判断这个数是高了还是低了。
 */
function ProfileFacts({ profile }: { profile: StyleProfile }) {
  const rows: { label: string; value: string; note: string }[] = [
    {
      label: '样本字数',
      value: profile.sample_word_count.toLocaleString('zh-CN'),
      note: '样本越长，统计基线越稳',
    },
    {
      label: '句长均值',
      value: profile.sentence_length.mean.toFixed(1),
      note: '写手 Agent 对齐的主要指标之一',
    },
    {
      label: '词汇丰富度',
      value: profile.vocabulary.richness.toFixed(3),
      note: '不同词数 / 总词数，越高越少重复用词',
    },
    {
      label: '成语密度',
      value: profile.vocabulary.idiom_density.toFixed(3),
      note: '过高会显得堆砌',
    },
    {
      label: '对白占比',
      value: `${(profile.syntax.dialogue_ratio * 100).toFixed(1)}%`,
      note: '对白与叙述的配比',
    },
    {
      label: '直接点名情绪',
      value: `${(profile.emotion.direct_naming_ratio * 100).toFixed(1)}%`,
      note: '「他很愤怒」这类直说，比例过高是典型 AI 味',
    },
    {
      label: '展示优于陈述',
      value: profile.emotion.show_vs_tell.toFixed(2),
      note: '越高越偏向用动作与细节表达',
    },
  ];

  /*
   * 四格摘要挑的是「写手 Agent 真正对齐的那几项」，不是随便取前四个：
   * 句长与对白占比决定读起来的节奏，直接点名情绪是典型 AI 味的指标，
   * 段均句数决定段落密度。其余在下面的明细表里。
   */
  return <>
    <div className="sec-h" style={{ marginBottom: 4 }}>统计特征</div>
    <p className="sec-desc">
      这些是从样本正文直接统计出来的，不经模型。写作类 Agent 每次生成都会读它们。
    </p>
    <div className="cx-sum">
      <div className="cx-cell">
        <label>平均句长</label>
        <b className="mono">{profile.sentence_length.mean.toFixed(1)}</b>
        <span>
          字 · 样本区间 {profile.sentence_length.p10}–{profile.sentence_length.p90}
        </span>
      </div>
      <div className="cx-cell">
        <label>对白占比</label>
        <b className="mono">{(profile.syntax.dialogue_ratio * 100).toFixed(1)}%</b>
        <span>按引号内字数计</span>
      </div>
      <div className="cx-cell">
        <label>段均句数</label>
        <b className="mono">{profile.paragraph_length.mean.toFixed(1)}</b>
        <span>越小越偏短段</span>
      </div>
      {/* 直接点名情绪比例过高是典型 AI 味，所以它值一格而不是埋在表里。 */}
      <div className="cx-cell">
        <label>直接点名情绪</label>
        <b className="mono">{(profile.emotion.direct_naming_ratio * 100).toFixed(1)}%</b>
        <span>比例过高是典型 AI 味</span>
      </div>
    </div>

    <div className="sec-h" style={{ margin: '22px 0 9px' }}>全部指标</div>
    <div className="cx-tbl">
      <div className="cx-r head" style={{ gridTemplateColumns: FACT_COLUMNS }}>
        <span>指标</span><span>值</span><span>含义</span>
      </div>
      {rows.map(row => <div
        key={row.label}
        className="cx-r"
        style={{ gridTemplateColumns: FACT_COLUMNS }}
      >
        <span className="nm">{row.label}</span>
        <span className="mono">{row.value}</span>
        <span className="why" style={{ color: 'var(--faint)' }}>{row.note}</span>
      </div>)}
    </div>

    {/* 容差决定 AI 味检测在多大偏离下报警，不是装饰性数字。 */}
    {Object.keys(profile.tolerance).length > 0 && <p className="hint" style={{ marginTop: 10 }}>
      {Object.keys(profile.tolerance).length} 项容差已设定。容差决定 AI 味检测
      在多大偏离下报警——它不是装饰性数字，改小了会让检测频繁误报。
    </p>}
  </>;
}

/** 指标明细表的列宽。头行与数据行共用。 */
const FACT_COLUMNS = 'minmax(0,1fr) 92px minmax(0,1.6fr)';
