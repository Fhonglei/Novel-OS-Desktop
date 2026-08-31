/**
 * 红线管理页（设计稿模型中心左栏第八项）。
 *
 * ## 为什么红线管理在模型中心，而设定页也有一个「红线」分类
 *
 * 两处看的是同一批数据（`bible` 的 `redline` 资产），但回答的问题不同：
 *
 * - **设定页的红线分类**：写作时查「这本书有哪些红线」，与角色、地点并列，
 *   属于浏览设定。
 * - **这一页**：配置时查「红线这套机制现在到底生不生效」。它必须和
 *   `redline_checker` 的槽位绑定状态放在一起——只列规则不说清「模型层没接，
 *   现在只跑规则层」，用户会以为红线已经在被 AI 检查了。
 *
 * 那句状态说明是这一页存在的理由，不是附注。所以它取 readiness 的真实数据，
 * 不写死。
 *
 * ## 为什么这一页不做增删改
 *
 * 红线是 Canon 资产，写入必须经 State Manager 且必须带变更原因
 * （最高原则 11、12，`updateAssetPayload` 的 `reason` 不可省）。在这里做一套
 * 编辑表单等于把那条通路复制一份，两份迟早分叉。所以「添加红线」与「编辑」
 * 都跳去设定页的红线分类——那里本来就是改设定的地方。
 */

import { useCallback, useEffect, useMemo, useState } from 'react';

import { StateBlock } from '@/components/StateBlock';
import { fetchAssets } from '@/services/inspectorClient';
import type { AssetView } from '@/types/inspector';
import type { ReadinessReport } from '@/types/models';

interface RedlinePageProps {
  /** 红线是项目级资产，没有选项目时这一页没有可显示的内容。 */
  projectId: string;
  readiness: ReadinessReport | null;
  /** 跳去设定页的红线分类。增删改都在那边做。 */
  onOpenBibleRedlines: () => void;
}

/** 稿里「类型」那一列。后端 payload 的 redline_type 是自由文本，缺省时留空。 */
function redlineTypeOf(asset: AssetView): string {
  const raw = asset.payload.redline_type;
  return typeof raw === 'string' && raw.trim() !== '' ? raw : '—';
}

/**
 * 稿里「规则」那一列显示的是禁止项的正面陈述（payload.statement），
 * 不是资产名。名字是给人索引用的短标签，而红线要判定的是那句话本身。
 */
function statementOf(asset: AssetView): string {
  const raw = asset.payload.statement;
  if (typeof raw === 'string' && raw.trim() !== '') return raw;
  // 没有 statement 的红线是数据异常，但不要显示空行——那看起来像渲染坏了。
  return asset.summary ?? asset.name;
}

/*
 * 表头与数据行共用这一套列模板，写成常量而不是两处各写一遍：
 * 分开写迟早有一处被改，表现是表头与内容错开一列。
 * 稿是四列 `minmax(0,1fr) 90px 76px 80px`（2490 行），这里多一列「范围」。
 */
const REDLINE_COLS = 'minmax(0,1fr) 90px 76px 84px 72px';

const SCOPE_LABELS: Record<string, string> = {
  global: '全书',
  volume: '本卷',
  character: '角色',
  plot: '情节',
};

function scopeOf(asset: AssetView): string {
  const raw = asset.payload.scope;
  // 后端 scope 缺省是 global（schemas/bible.py 的 RedlineScope.GLOBAL），
  // 未知取值原样显示——把它显示成「全书」会把一条范围不明的红线
  // 说成是全局生效的，那是更危险的猜测。
  if (typeof raw !== 'string') return '全书';
  return SCOPE_LABELS[raw] ?? raw;
}

export function RedlinePage({ projectId, readiness, onOpenBibleRedlines }: RedlinePageProps) {
  const [assets, setAssets] = useState<AssetView[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!projectId) return;
    setLoading(true);
    setError(null);
    try {
      // 不传 status：待确认的红线提案也要看得见——一条等着确认的红线
      // 和一条已生效的红线，在「机制是否生效」这个问题上意义完全不同。
      setAssets(await fetchAssets(projectId, 'redline'));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '读取红线失败。');
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => { void load(); }, [load]);

  /*
   * 红线检测 Agent 用 continuity_check 槽位（迁移 003 的种子数据）。
   * 槽位没绑时红线只跑规则层，模型层的判断不发生——这件事必须写在界面上。
   */
  const slotBound = readiness === null
    ? null
    : !readiness.unbound_required_slots.includes('continuity_check');

  const activeCount = useMemo(
    () => assets.filter(a => a.status === 'canon').length,
    [assets],
  );

  /*
    段标题写「红线条目」而不是「红线管理」。
    「红线管理」是这一页的名字，已经由外层 `.ov-hd h1` 写着了——同一个词
    上下叠两遍，用户会以为下面是另一块内容。这一段实际列的是条目本身。

    动作按钮就放在段标题这一行：设计稿的 `.sec-h` 是 flex，且有
    `.sec-h .btn{margin-left:0}` 专门为此准备（mockup.css:412），
    标题后的发丝线会把按钮推到右端。
  */
  return <section className="sec" aria-labelledby="redline-heading">
    <h3 className="sec-h" id="redline-heading">
      红线条目
      <button type="button" className="btn primary" onClick={onOpenBibleRedlines}>
        添加红线
      </button>
      <button type="button" className="btn" onClick={() => void load()} disabled={loading}>
        刷新
      </button>
    </h3>
    <p className="sec-desc">绝对不能出现的内容。检出会阻断提交，不是提示。</p>

    {/*
      槽位状态。放在表格**之前**：用户读完规则列表再看到「其实模型层没接」
      的顺序是错的——那会让他先建立一个错误的安心感。
    */}
    {slotBound === false && <p className="note warn" role="status">
      红线检测 Agent（redline_checker）用「连续性检查」槽位，当前<b>未绑定</b>，
      所以只跑规则层：红线文本会被原样注入上下文，但没有模型去判断正文是否违反。
      到「模型路由」把这个槽位绑上，模型层判断才会生效。
    </p>}
    {slotBound === true && <p className="note" role="status">
      红线检测 Agent（redline_checker）已绑定「连续性检查」槽位，规则层与模型层都生效。
    </p>}
    {slotBound === null && <p className="note" role="status">
      读不到槽位绑定状态，因此无法确认红线的模型层判断是否生效。
      在确认之前，不要假设红线已经在被 AI 检查。
    </p>}

    {error !== null && <StateBlock
      type="error"
      title="读不到红线"
      description={error}
      nextStep="红线数据在本地数据库里，通常重试一次就好。反复失败就看运行日志。"
      action={<button type="button" className="btn primary small" onClick={() => void load()}>重试</button>}
    />}

    {error === null && projectId === '' && <StateBlock
      type="empty"
      title="先选一个项目"
      description="红线是每本书各自的设定，不是全局配置——不同的书禁止的东西不一样。"
      nextStep="在顶栏选一个项目后回到这一页。"
    />}

    {error === null && projectId !== '' && loading && assets.length === 0
      && <StateBlock type="loading" title="正在读取红线…" />}

    {error === null && projectId !== '' && !loading && assets.length === 0 && <StateBlock
      type="empty"
      title="这个项目还没有红线"
      description="红线是硬约束，只能你自己定：什么内容绝对不能出现，系统不替你猜。"
      nextStep="到设定页的「红线」分类添加。添加后它会永远注入上下文，不参与裁剪。"
      action={<button type="button" className="btn primary small" onClick={onOpenBibleRedlines}>
        去设定页添加
      </button>}
    />}

    {assets.length > 0 && <>
      {/*
        设计稿的 `.rtbl` 是 `<div>` 栅格，不是 `<table>`（稿 2489-2497）。
        这里此前写成 `<table className="rtbl">`，边框和圆角看着对，但**每一列的
        宽度都静默失效**了：`.rrow` 的 `grid-template-columns` 要作用在行盒子上，
        而 `<tr>` 不是 `.rrow`，表格自己按内容宽度排。结果是规则那一列被挤窄、
        右边三列各占一片空白。

        列数比稿多一个「范围」：那一列有真数据（`payload.scope`），
        不为了对齐稿把它删掉。列宽照稿的思路给——规则吃掉剩余宽度，
        后面几列定宽，这样九条红线的类型/范围/状态是上下对齐的。

        `role="table"` 系列属性得手写：换成 div 之后无障碍树里就不再是表格，
        而这确实是一张表，读屏用户要能按行列走。
      */}
      <div className="rtbl" role="table" aria-label="红线列表">
        <div className="rrow head" role="row" style={{ gridTemplateColumns: REDLINE_COLS }}>
          <span role="columnheader">规则</span>
          <span role="columnheader">类型</span>
          <span role="columnheader">范围</span>
          <span role="columnheader">状态</span>
          <span role="columnheader"><span className="sr-only">操作</span></span>
        </div>
        {assets.map(asset => <div
          className="rrow"
          role="row"
          key={asset.asset_id}
          style={{ gridTemplateColumns: REDLINE_COLS }}
        >
          <span role="cell">{statementOf(asset)}</span>
          <span role="cell">{redlineTypeOf(asset)}</span>
          <span role="cell">{scopeOf(asset)}</span>
          <span role="cell">
            {/*
              待确认的提案与已生效的红线必须区分：提案还没有约束力，
              显示成「启用」会让用户以为已经在拦了。

              用稿在这张表里用的 `.route-st`（带状态点），不用本项目的
              `.status-chip`：同一屏的路由表状态列已经是这一套，两套并存
              会让「绿点」在一页里有两种画法。待确认走 `wait`（琥珀）——
              它不是错误，是还没生效。
            */}
            {asset.status === 'canon'
              ? <span className="route-st st-txt done"><i className="dot" aria-hidden="true" />启用</span>
              : <span className="route-st st-txt wait"><i className="dot wait" aria-hidden="true" />待确认</span>}
          </span>
          <span role="cell">
            <button type="button" className="btn small" onClick={onOpenBibleRedlines}>
              编辑
            </button>
          </span>
        </div>)}
      </div>
      <p className="hint">
        共 {assets.length} 条，其中 {activeCount} 条已生效。
        增删改都在设定页的「红线」分类里做——红线是 Canon 资产，
        改动必须带变更原因才能留痕。
      </p>
    </>}
  </section>;
}
