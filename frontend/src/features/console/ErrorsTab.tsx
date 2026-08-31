/**
 * 控制台「错误」分页（设计稿 `#csErrors` 的 `.errow`）。
 *
 * ## 为什么这一页不是「把日志按 level 过一遍」
 *
 * 改版前它就是 `entries.filter(level === 'error')`——那只有**前端自己**的错误
 * （请求失败、界面操作出错）。真正需要排查的是模型调用层的失败：
 * 上游 503、结构化输出不合 schema、槽位未绑定被阻断。那些记在 `agent_runs`
 * 的 `error_type` / `error_detail` 里，前端此前一次都没读过。
 *
 * 所以这一页有两个来源，分开列且各自标明：
 *
 * | 来源 | 是什么 | 从哪来 |
 * |---|---|---|
 * | 模型调用失败 | 上游报错、schema 不合、槽位未绑定 | `UsageSummary.recent_runs` |
 * | 界面操作失败 | 请求发不出去、本地操作出错 | 前端 `ConsoleEntry` |
 *
 * 合成一列会让「后端调用挂了」和「我这次点击失败了」长得一样，
 * 而这两件事的下一步完全不同。
 *
 * ## 不做的事
 *
 * 设计稿给每条错误配了「从检查点续跑」「忽略本次」两个按钮。这里只给
 * 「去绑定这个槽位」与「检查该 Provider」——前两个都需要按 run 定位到 job
 * 再定位到检查点，而 `recent_runs` 只有 `job_id`，没有节点位置；
 * 「忽略本次」在后端没有对应状态可写。放一个点了不知道发生了什么的按钮，
 * 比不放更糟。续跑入口在「后台任务」页，那里有 job 粒度的控制。
 */

import { Icon } from '@/components/IconSprite';
import { StateBlock } from '@/components/StateBlock';
import { usePanelData } from '@/hooks/usePanelData';
import { fetchUsageSummary } from '@/services/inspectorClient';
import type { ConsoleEntry } from '@/types/ui';

/**
 * `error_type` 的中文名与严重度。
 *
 * key 是后端写进 `agent_runs.error_type` 的值。未知取值原样显示并按错误处理——
 * 悄悄归到「其他」会让新出现的错误类型在界面上消失。
 *
 * `blocked` 刻意是**警示色而不是错误色**：它不是坏了，是槽位没绑定所以
 * 按规格 3.2 拒绝回退。用红色会让用户以为程序出了故障去查日志，
 * 而实际上他要做的是去绑一个模型。
 */
const ERROR_META: Record<string, { label: string; tone: 'err' | 'wait' }> = {
  model_error: { label: 'model_error', tone: 'err' },
  schema_error: { label: 'schema_error', tone: 'err' },
  blocked: { label: 'blocked', tone: 'wait' },
  timeout: { label: 'timeout', tone: 'err' },
};

interface Props {
  projectId: string;
  /** 前端操作日志，用来列「界面操作失败」那一节。 */
  entries: ConsoleEntry[];
}

export function ErrorsTab({ projectId, entries }: Props) {
  const { data, loading, error, reload } = usePanelData(
    () => fetchUsageSummary(projectId || undefined),
    [projectId],
    '读取错误记录失败。',
  );

  const uiErrors = entries.filter(entry => entry.level === 'error');
  const runErrors = (data?.recent_runs ?? []).filter(run =>
    run.error_type !== null || run.error_detail !== null);

  if (loading && data === null) {
    return <StateBlock type="loading" title="读取错误记录……" />;
  }

  if (error !== null && data === null) {
    return <StateBlock
      type="error"
      title="读不到错误记录"
      /* 这一页本身是排查工具，它也读不到时通常说明后端整体不可用。 */
      description={`${error} 这一页本身就是用来排查问题的，而它现在也读不到——通常说明后端整体不可用。`}
      nextStep="直接看运行数据目录下的 logs\\ 文件，那是不依赖后端的最后手段。"
      action={<button type="button" className="btn primary small" onClick={() => void reload()}>重试</button>}
    />;
  }

  if (runErrors.length === 0 && uiErrors.length === 0) {
    /*
      与 ConsoleOverlay 同一个问题：手搓 `.state-box` 且用了裸类名 `.why` / `.next`，
      那两段在 MkScope 之外拿不到任何样式。这里另外还有三条内联样式在拼那个绿图标，
      而绿色这一档现在是 StateBlock 的 `ok` 态（`.state-ico.is-ok`）——
      「没有错误」是好消息，中性灰会让人以为检查没跑。
    */
    return <StateBlock
      description={data !== null && data.run_count === 0
        ? '还没有跑过任何模型调用，所以也没有调用层的错误。'
        : '至今没有出现过失败的模型调用。'}
      // 保留原来的 sprite 勾图标；`ok` 态的默认图标是字符 ✓，和旁边的 SVG 不同粗细。
      icon={<Icon name="check" />}
      nextStep={'这里收录 agent_runs 里带 error_type 的记录'
        + '（model_error / schema_error / blocked / timeout），以及界面操作失败。'}
      title="没有错误"
      type="ok"
    />;
  }

  return <>
    <div className="cs-toolbar">
      <span className="chipf on">全部 {runErrors.length + uiErrors.length}</span>
      {runErrors.length > 0 && <span className="chipf">模型调用 {runErrors.length}</span>}
      {uiErrors.length > 0 && <span className="chipf">界面操作 {uiErrors.length}</span>}
      <span className="grow" />
      <button type="button" className="btn small" onClick={() => void reload()}>刷新</button>
    </div>

    <div style={{ padding: '10px 16px 16px' }}>
      {runErrors.length > 0 && <>
        <div className="sec-h">模型调用失败</div>
        {runErrors.map(run => {
          const meta = ERROR_META[run.error_type ?? ''] ?? {
            label: run.error_type ?? '未分类',
            tone: 'err' as const,
          };
          return <div className="errow" key={run.run_id}>
            <div className="errow-h">
              <i className={`dot ${meta.tone}`} />
              <b style={meta.tone === 'wait' ? { color: 'var(--amber)' } : undefined}>
                {meta.label}
              </b>
              <span className="tag">{run.agent_id}</span>
              {run.node_name !== null && <span className="tag">{run.node_name}</span>}
              <span className="tag">{run.capability_slot}</span>
              <span className="when">{run.created_at}</span>
            </div>
            {/*
              `error_detail` 是后端已脱敏过的文本。原样显示，不再加工——
              截断或改写会把「上游返回 413」这种唯一线索弄没。
            */}
            {run.error_detail !== null && <p className="trace">{run.error_detail}</p>}
            <p className="where">
              {meta.tone === 'wait'
                ? '这不是故障：能力槽位没绑定模型，按规格 3.2 不回退到任何内置模型。'
                : `调用 ${run.model_name} 失败。provider：${run.provider}。`}
            </p>
          </div>;
        })}
        <p className="hint">
          错误文案由后端脱敏：检测到 authorization / bearer / messages / prompt
          字样时整段替换，避免回显凭据或正文。
        </p>
      </>}

      {uiErrors.length > 0 && <>
        <div className="sec-h" style={{ marginTop: 18 }}>界面操作失败</div>
        {uiErrors.map(entry => <div className="errow" key={entry.id}>
          <div className="errow-h">
            <i className="dot err" />
            <b>界面操作</b>
            <span className="when">{entry.time}</span>
          </div>
          <p className="where">{entry.message}</p>
        </div>)}
        <p className="hint">
          这一节是前端自己的操作日志，与上面的模型调用错误不是同一个来源——
          它记的是「这次点击没成功」，不是「模型调用挂了」。
        </p>
      </>}
    </div>
  </>;
}
