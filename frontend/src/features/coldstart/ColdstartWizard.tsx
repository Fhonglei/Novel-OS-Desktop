/**
 * 冷启动向导：新建项目（规格 29.1，设计稿 `#scrColdstart`）。
 *
 * ## 为什么要有这一屏
 *
 * 顶栏那个「新建项目」只有一个标题输入框，其余十项创作参数走数据库默认值。
 * 那十项——题材、单章字数、视角、修订轮数、候选条数——后端在
 * `POST /api/projects` 上全都收，`PUT` 也能改，但**界面上一个都没有**：
 * 用户没法把题材设成都市，也没法把单章字数从默认值改掉。能力一直在，
 * 只是没有入口。这一屏就是那个入口。
 *
 * 顶栏那条路**保留**：写到一半想开个新项目时，一个输入框按回车最快。
 * 两条路走同一个 `createProject`，参数缺席就用默认值。
 *
 * ## 与设计稿的两处不同，都是因为后端没有那个字段
 *
 * 1. 稿里第 1 步有「一句话简介」。后端 `ProjectCreateRequest` / `ProjectView`
 *    里没有简介字段，填了会被直接丢掉。**做一个填了不存的输入框，
 *    比没有这个输入框糟得多**——用户会以为 Agent 读得到这句话。
 * 2. 稿里写「预计总章数 500 章」。后端存的是 `target_total_words`（总字数），
 *    完成率也是按字数算的（`ProjectView.progress_ratio`）。这里就叫总字数：
 *    显示成章数要拿单章字数去除，那个数字会随单章字数变，而用户以为自己
 *    填的是一个固定的目标。
 *
 * ## 第 3 步为什么可以跳过
 *
 * 生成卷纲要用 planning_reasoning 槽位。没配模型的人也该能把项目建起来、
 * 手写卷纲——所以这一步是可跳过的，而且项目在第 2 步结束时**已经建好了**，
 * 不是等四步走完才落库。中途关掉不会丢掉已填的东西。
 */

import { useEffect, useRef, useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { StateBlock } from '@/components/StateBlock';
import { createProject, proposeFirstVolumeOutline } from '@/services/novelClient';
import type { CreationParamsInput, ProjectSummary } from '@/types/novel';

/** 题材。值是后端 `genre` 的取值，标签是中文。 */
const GENRES: Array<{ value: string; label: string }> = [
  { value: 'default', label: '通用' },
  { value: 'fantasy', label: '玄幻' },
  { value: 'urban', label: '都市' },
  { value: 'mystery', label: '悬疑' },
  { value: 'scifi', label: '科幻' },
];

/**
 * 叙述视角。值对应后端 `PovMode`。
 *
 * 只列后端真的收的两个值。稿里没有列举视角选项，这里按 `PovMode` 来——
 * 多列一个后端不认的值，提交时会被 422 拒掉。
 */
const POV_MODES: Array<{ value: string; label: string; desc: string }> = [
  { value: 'third_limited', label: '第三人称限知', desc: '网文最常见，跟着一个视角人物走' },
  { value: 'first_person', label: '第一人称', desc: '代入感强，但视角外的信息不好交代' },
];

interface ColdstartWizardProps {
  /** 向导仍打开时选中新建项目。 */
  onCreated: (project: ProjectSummary) => void;
  /** 创建落库后刷新列表，离开向导也不能漏掉已经成功的结果。 */
  onProjectsChanged?: () => void;
  /** 关掉这一屏。 */
  onClose: () => void;
  /** 去模型配置（第 3 步被阻断时）。 */
  onOpenModels: () => void;
  /**
   * 去导入旧稿（规格 29.1 第 2 步 c：已有前几章旧文）。
   *
   * 后端冷启动检测在这一步给的 `ui_hint.action = open_starting_point_picker`
   * 指的就是这三条起点；其中「导入旧文」这一条落在这里。可选：不传就不显示入口。
   */
  onOpenManuscriptImport?: () => void;
}

type StepIndex = 0 | 1 | 2 | 3;

const STEPS: Array<{ title: string; hint: string }> = [
  { title: '基本信息', hint: '手动填，不需要模型' },
  { title: '创作参数', hint: '字数、视角、修订轮数' },
  { title: '生成卷纲', hint: '需要 planning_reasoning' },
  { title: '初始设定', hint: '可手动，也可由卷纲推导' },
];

export function ColdstartWizard({
  onCreated, onProjectsChanged, onClose, onOpenModels, onOpenManuscriptImport,
}: ColdstartWizardProps) {
  const [step, setStep] = useState<StepIndex>(0);
  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => { aliveRef.current = false; };
  }, []);

  // 第 1 步
  const [title, setTitle] = useState('');
  const [genre, setGenre] = useState('default');
  const [totalWords, setTotalWords] = useState('');

  // 第 2 步
  const [chapterWords, setChapterWords] = useState('');
  const [pov, setPov] = useState('third_limited');
  const [rounds, setRounds] = useState('');
  const [candidates, setCandidates] = useState('');
  const [hookRequired, setHookRequired] = useState(true);

  /** 建好的项目。非 null 就表示已经落库，第 3、4 步针对它操作。 */
  const [created, setCreated] = useState<ProjectSummary | null>(null);
  const [outlineNote, setOutlineNote] = useState<string | null>(null);
  const [outlineFailed, setOutlineFailed] = useState<string | null>(null);
  const [createFailed, setCreateFailed] = useState<string | null>(null);
  /*
   * 哪一步正在跑。与 `ArchivePanel` 同一个写法（本地 key，不用 useOperation）：
   * 这一屏只有两个互斥的动作，而 useOperation 那套是给「要能取消、要写运行
   * 日志」的长任务用的。
   */
  const [busy, setBusy] = useState('');

  const trimmedTitle = title.trim();

  /**
   * 只收用户真的填了的字段。
   *
   * 空字符串要整个不传，不能传 0 或 null：后端靠字段缺席用数据库默认值，
   * 传 0 会被范围校验拒掉（`chapter_target_words` 下限 200），
   * 传 null 会把默认值覆盖成空。
   */
  function collectParams(): CreationParamsInput {
    const params: CreationParamsInput = { genre };
    const num = (raw: string): number | null => {
      const value = Number(raw.trim());
      return raw.trim() !== '' && Number.isFinite(value) ? value : null;
    };
    const total = num(totalWords);
    if (total !== null) params.target_total_words = total;
    const perChapter = num(chapterWords);
    if (perChapter !== null) params.chapter_target_words = perChapter;
    const maxRounds = num(rounds);
    if (maxRounds !== null) params.revision_max_rounds = maxRounds;
    const count = num(candidates);
    if (count !== null) params.candidate_count = count;
    params.pov_mode = pov;
    params.hook_required = hookRequired;
    return params;
  }

  async function submit(): Promise<void> {
    setCreateFailed(null);
    setBusy('create');
    try {
      const project = await createProject(trimmedTitle, collectParams());
      onProjectsChanged?.();
      // 请求已落库仍需更新列表，但晚到结果不能抢走作者后来选中的作品。
      if (!aliveRef.current) return;
      setCreated(project);
      onCreated(project);
      setStep(2);
    } catch (caught) {
      if (!aliveRef.current) return;
      /*
        建不出来就留在这一步，把原因说出来，别跳到第 3 步——
        第 3 步要 project_id，跳过去只会是一屏点不动的按钮。
      */
      setCreateFailed(caught instanceof Error ? caught.message : '创建项目失败。');
    } finally {
      if (aliveRef.current) setBusy('');
    }
  }

  async function generateOutline(): Promise<void> {
    if (created === null) return;
    setOutlineFailed(null);
    setBusy('outline');
    try {
      const result = await proposeFirstVolumeOutline(created.project_id);
      if (!aliveRef.current) return;
      setOutlineNote(result.message ?? '卷纲提案已生成，去大纲界面确认。');
    } catch (caught) {
      if (!aliveRef.current) return;
      /*
        这一步失败不算向导失败：项目已经建好了。
        所以错误就地显示并留下「跳过」，不往上抛——抛上去会让整屏变成错误态，
        而用户其实已经拿到项目了。
      */
      setOutlineFailed(caught instanceof Error ? caught.message : '生成卷纲失败。');
    } finally {
      if (aliveRef.current) setBusy('');
    }
  }

  /*
   * `mk-footed` 让底部的 `.ov-f` 真的贴在底部。设计稿里 `.ov-f` 的父级
   * (`.screen`) 是 column flex，本项目的 `.overlay-body` 不是——不加这个类，
   * 那两个按钮会被内容推到滚动区外面（实测过一次）。
   */
  return <div className="mk mk-footed">
    <div className="wiz">
      <nav aria-label="冷启动步骤" className="wiz-steps">
        {STEPS.map((entry, index) => {
          /*
            第 3、4 步在项目建好之前不能点：它们要 project_id。
            置灰而不是隐藏——用户要知道后面还有两步，以及为什么还去不了。
          */
          const locked = index >= 2 && created === null;
          return <button
            aria-current={step === index ? 'step' : undefined}
            className={`wiz-step${step === index ? ' on' : ''}`
              + (index < step || (index < 2 && created !== null) ? ' done' : '')}
            disabled={locked}
            key={entry.title}
            onClick={() => setStep(index as StepIndex)}
            title={locked ? '先填完前两步，项目建好后才能做这一步' : undefined}
            type="button"
          >
            <i className="n">{index + 1}</i>
            <span className="t">
              {entry.title}
              <span>{entry.hint}</span>
            </span>
          </button>;
        })}
      </nav>

      <div className="wiz-main">
        {step === 0 && <StepBasics
          genre={genre}
          onGenre={setGenre}
          onTitle={setTitle}
          onTotalWords={setTotalWords}
          title={title}
          totalWords={totalWords}
        />}

        {step === 1 && <StepParams
          candidates={candidates}
          chapterWords={chapterWords}
          failed={createFailed}
          hookRequired={hookRequired}
          onCandidates={setCandidates}
          onChapterWords={setChapterWords}
          onHookRequired={setHookRequired}
          onPov={setPov}
          onRounds={setRounds}
          pov={pov}
          rounds={rounds}
        />}

        {step === 2 && <StepOutline
          busy={busy === 'outline'}
          failed={outlineFailed}
          note={outlineNote}
          onGenerate={() => void generateOutline()}
          onOpenModels={onOpenModels}
        />}

        {step === 3 && <StepAssets
          {...(onOpenManuscriptImport === undefined ? {} : { onOpenManuscriptImport })}
        />}
      </div>
    </div>

    <div className="ov-f">
      <span className="grow">
        {created === null
          ? '前两步不需要模型，随时能填。项目在第 2 步结束时就会建好。'
          : `《${created.title}》已经建好了。后面两步可以现在做，也可以关掉之后再做。`}
      </span>
      {step > 0 && <button
        className="btn"
        onClick={() => setStep((step - 1) as StepIndex)}
        type="button"
      >上一步</button>}
      <button className="btn" onClick={onClose} type="button">
        {created === null ? '取消' : '关闭'}
      </button>
      {step === 0 && <button
        className="btn primary"
        disabled={trimmedTitle === ''}
        onClick={() => setStep(1)}
        title={trimmedTitle === '' ? '先填项目名' : undefined}
        type="button"
      >下一步：创作参数</button>}
      {step === 1 && created === null && <button
        className="btn primary"
        disabled={busy === 'create' || trimmedTitle === ''}
        onClick={() => void submit()}
        type="button"
      >{busy === 'create' ? '创建中…' : '创建项目'}</button>}
      {step === 1 && created !== null && <button
        className="btn primary"
        onClick={() => setStep(2)}
        type="button"
      >下一步：生成卷纲</button>}
      {step === 2 && <button className="btn" onClick={() => setStep(3)} type="button">
        跳过，之后手写卷纲
      </button>}
    </div>
  </div>;
}

interface StepBasicsProps {
  genre: string;
  onGenre: (value: string) => void;
  onTitle: (value: string) => void;
  onTotalWords: (value: string) => void;
  title: string;
  totalWords: string;
}

function StepBasics({
  genre, onGenre, onTitle, onTotalWords, title, totalWords,
}: StepBasicsProps) {
  return <>
    <div className="sec">
      <div className="sec-h">基本信息</div>

      <div className="set-row">
        <div><div className="lbl">项目名</div></div>
        <div className="set-ctl">
          <input
            aria-label="项目名"
            className="set-sel"
            onChange={event => onTitle(event.target.value)}
            placeholder="例如：九天剑主"
            style={{ minWidth: 220 }}
            value={title}
          />
        </div>
      </div>

      <div className="set-row">
        <div>
          <div className="lbl">题材</div>
          <div className="desc">影响审校权重与节奏标准（规格 29.4）</div>
        </div>
        <div className="set-ctl">
          <select
            aria-label="题材"
            className="set-sel"
            onChange={event => onGenre(event.target.value)}
            value={genre}
          >
            {GENRES.map(entry => (
              <option key={entry.value} value={entry.value}>{entry.label}</option>
            ))}
          </select>
        </div>
      </div>

      <div className="set-row">
        <div>
          <div className="lbl">预计总字数</div>
          {/*
            稿里写的是「预计总章数」。后端存的是总字数，完成率也按字数算，
            所以这里叫总字数——换成章数要拿单章字数去除，那个数会跟着
            单章字数变，而用户以为自己填的是一个固定目标。
          */}
          <div className="desc">用于算完成率，可以之后改。留空表示不设目标</div>
        </div>
        <div className="set-ctl">
          <input
            aria-label="预计总字数"
            className="set-num"
            inputMode="numeric"
            onChange={event => onTotalWords(event.target.value)}
            placeholder="1500000"
            value={totalWords}
          />
          <span className="hint">字</span>
        </div>
      </div>
    </div>

    {/*
      稿里第 1 步还有「一句话简介」。后端没有这个字段，填了会被丢掉，
      所以这里不放那个输入框，而是把原因说出来——比留一个填了不存的框好。
    */}
    <p className="note" style={{ marginTop: 14 }}>
      简介与题材设定放在<b>设定</b>里管（那边有八类设定与 Canon 分层）。
      这一屏只填后端会存的项。
    </p>
  </>;
}

interface StepParamsProps {
  candidates: string;
  chapterWords: string;
  /** 创建失败的原因。就地显示，不跳到下一步。 */
  failed: string | null;
  hookRequired: boolean;
  onCandidates: (value: string) => void;
  onChapterWords: (value: string) => void;
  onHookRequired: (value: boolean) => void;
  onPov: (value: string) => void;
  onRounds: (value: string) => void;
  pov: string;
  rounds: string;
}

function StepParams({
  candidates, chapterWords, failed, hookRequired, onCandidates, onChapterWords,
  onHookRequired, onPov, onRounds, pov, rounds,
}: StepParamsProps) {
  return <>
    <div className="sec">
      <div className="sec-h">创作参数</div>
      <p className="sec-desc">
        全部可以留空——留空就用系统默认值，之后也能改。这里填的是「这本书
        通常怎么写」，每一章都能单独覆盖。
      </p>

      <div className="set-row">
        <div>
          <div className="lbl">单章目标字数</div>
          <div className="desc">网文常见 2000 到 4000（规格 29.2）</div>
        </div>
        <div className="set-ctl">
          <input
            aria-label="单章目标字数"
            className="set-num"
            inputMode="numeric"
            onChange={event => onChapterWords(event.target.value)}
            placeholder="3000"
            value={chapterWords}
          />
          <span className="hint">字</span>
        </div>
      </div>

      <div className="set-row">
        <div>
          <div className="lbl">叙述视角</div>
          <div className="desc">
            {POV_MODES.find(entry => entry.value === pov)?.desc ?? ''}
          </div>
        </div>
        <div className="set-ctl">
          <select
            aria-label="叙述视角"
            className="set-sel"
            onChange={event => onPov(event.target.value)}
            value={pov}
          >
            {POV_MODES.map(entry => (
              <option key={entry.value} value={entry.value}>{entry.label}</option>
            ))}
          </select>
        </div>
      </div>

      <div className="set-row">
        <div>
          <div className="lbl">章末钩子</div>
          <div className="desc">要求每章结尾留悬念。审校会按这一条检查</div>
        </div>
        <div className="set-ctl">
          {/*
            不套 `.set-check`——设计稿里没有这个类（有的是 `.set-checks`，
            那是一列复选框的容器，这里只有一个）。`.set-ctl` 本身就是
            flex + gap，label 直接放进去就对齐了。
          */}
          <label>
            <input
              checked={hookRequired}
              onChange={event => onHookRequired(event.target.checked)}
              type="checkbox"
            />
            {' 每章必须有钩子'}
          </label>
        </div>
      </div>

      <div className="set-row">
        <div>
          <div className="lbl">修订轮数上限</div>
          {/*
            上限说清后果：修订每轮都要跑审校组，轮数高会烧掉整章的 token
            预算（规格 8.3 的终止条件之一）。
          */}
          <div className="desc">建议 2 到 3。每轮都要跑一遍审校组，轮数越高越费 token</div>
        </div>
        <div className="set-ctl">
          <input
            aria-label="修订轮数上限"
            className="set-num"
            inputMode="numeric"
            onChange={event => onRounds(event.target.value)}
            placeholder="3"
            value={rounds}
          />
          <span className="hint">轮</span>
        </div>
      </div>

      <div className="set-row">
        <div>
          <div className="lbl">候选条数</div>
          <div className="desc">一次生成几个候选给你挑。建议 1 到 3，越多越费 token</div>
        </div>
        <div className="set-ctl">
          <input
            aria-label="候选条数"
            className="set-num"
            inputMode="numeric"
            onChange={event => onCandidates(event.target.value)}
            placeholder="1"
            value={candidates}
          />
          <span className="hint">条</span>
        </div>
      </div>
    </div>

    <p className="note" style={{ marginTop: 14 }}>
      点「创建项目」就会落库。之后两步（卷纲、设定）失败或跳过都不影响
      这个项目——它已经能用了。
    </p>

    {failed !== null && <div style={{ marginTop: 14 }}>
      {/*
        建不出来就留在这一步。已填的内容还在输入框里，改完再点一次即可——
        所以这里不需要「重试」按钮，底部那个「创建项目」就是重试。
      */}
      <StateBlock
        description={`已填的内容还在，改完再点一次「创建项目」。原因：${failed}`}
        nextStep="项目名重复或超长是最常见的两种。若提示连不上后端，先看运行日志。"
        size="mini"
        title="创建项目失败"
        type="error"
      />
    </div>}
  </>;
}

interface StepOutlineProps {
  busy: boolean;
  failed: string | null;
  note: string | null;
  onGenerate: () => void;
  onOpenModels: () => void;
}

function StepOutline({ busy, failed, note, onGenerate, onOpenModels }: StepOutlineProps) {
  return <>
    <div className="sec">
      <div className="sec-h">生成卷纲</div>
      <p className="sec-desc">
        由大纲导演读题材与创作参数，提出第一卷的卷纲。
        产出的是<b>待确认提案</b>，不会直接变成正式卷纲——你要在大纲界面逐条确认。
      </p>

      <div className="set-row">
        <div>
          <div className="lbl">生成第一卷卷纲</div>
          <div className="desc">要用 planning_reasoning 槽位。没绑定的话这一步会失败</div>
        </div>
        <div className="set-ctl">
          <button className="btn small primary" disabled={busy} onClick={onGenerate} type="button">
            {busy ? '生成中…' : '生成卷纲提案'}
          </button>
        </div>
      </div>
    </div>

    {note !== null && <p className="note" role="status" style={{ marginTop: 14 }}>{note}</p>}

    {failed !== null && <div style={{ marginTop: 14 }}>
      {/*
        走 StateBlock 的错误态，并且把「项目已经建好了」说在前面：
        这一步失败最容易被读成「项目没建成」，而那是错的。
      */}
      <StateBlock
        action={<>
          <button className="btn small primary" onClick={onGenerate} type="button">重试</button>
          <button className="btn small" onClick={onOpenModels} type="button">去配模型</button>
        </>}
        description={`项目已经建好了，这一步失败不影响它。原因：${failed}`}
        nextStep="生成卷纲要用 planning_reasoning 槽位。没配模型就先跳过，自己手写卷纲。"
        size="mini"
        title="生成卷纲失败"
        type="error"
      />
    </div>}
  </>;
}

function StepAssets({ onOpenManuscriptImport }: { onOpenManuscriptImport?: () => void }) {
  return <>
    <div className="sec">
      <div className="sec-h">初始设定</div>
      <p className="sec-desc">
        八类设定（角色、地点、势力、物品、功法、事件、伏笔、概念）都在
        <b>设定</b>界面录入，那里有 Canon / Plan / 待确认三层分层。
      </p>
    </div>

    {/*
      规格 29.1 第 2 步 c：已经写了前几章（甚至几十章）的旧稿，从这里搬进来。
      放在这一步而不是第 1 步：导入要写进某个项目，而项目在第 2 步结束时才建好。
    */}
    {onOpenManuscriptImport !== undefined && <div className="sec">
      <div className="sec-h">已有旧稿</div>
      <div className="set-row">
        <div>
          <div className="lbl">导入已写的章节</div>
          <div className="desc">txt / md 自动分章，先预览再写入；导入的是草稿，不调用模型</div>
        </div>
        <div className="set-ctl">
          <button className="btn small" onClick={onOpenManuscriptImport} type="button">
            导入旧稿
          </button>
        </div>
      </div>
    </div>}

    {/*
      这一步没有可点的动作，就明说没有，不放一个「开始录入」按钮把人
      引到别处再发现什么都没接通。手动新增设定确实还没接通（见 AssetList
      的空态），所以这里也不承诺。
    */}
    <div style={{ marginTop: 14 }}>
      <StateBlock
        description="项目已经建好了。设定可以现在录，也可以边写边补——写到哪一章需要哪个设定再加，比一开始想全更省事。"
        icon={<Icon name="layers" small />}
        nextStep="关掉这一屏，从命令面板进「设定」。卷纲确认后也可以从卷纲里推导出人物与地点。"
        size="mini"
        title="设定不用在这里填完"
        type="empty"
      />
    </div>
  </>;
}
