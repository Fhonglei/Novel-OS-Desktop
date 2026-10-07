/**
 * 章节维度状态矩阵（J-a）：严重度 × 类别。
 *
 * ## 为什么不是 0–100 评分
 *
 * 原方案是让审核 Agent 打分。改掉的理由不止「规格 17.2 禁止把百分制总分当唯一
 * 门禁」，还有三条实际的：
 *
 * 1. 同一章跑两次会得 84 和 91，那 7 分之差是采样噪声，不是质量差别。
 * 2. 换审校模型所有分数会整体漂移，历史分数之间不可比。
 * 3. **分数会把 findings 挤掉。** 看到「节奏 84」的用户不会再去读那三条可以
 *    动手改的意见——而那三条才是他真正能用的东西。
 *
 * 另外「伏笔」与「AI 味」本来就由代码算（前者是 COUNT，后者规格 15.1 有规则层
 * 与统计层），把它们和「节奏」并排成同一种分数是类别错误。
 *
 * 这条在库层也是硬的：`findings` 表没有 score 列，
 * `test_migrations.py::test_findings_has_no_score_column` 钉住它。
 *
 * ## 每格三态，这是本组件存在的主要理由
 *
 * | 状态 | 显示 | 含义 |
 * |---|---|---|
 * | 有问题 | 数字，可点开 | 查过，找到 N 条 |
 * | 查过、没问题 | `·` | 查过，没找到 |
 * | **没查过** | `—` 灰 | 这一类**没查**，所以什么都不知道 |
 *
 * 第三态少了就会出事：风格审校没跑时，矩阵会显示「无风格问题」——那是凭空捏造
 * 的结论。而这不是边缘情况，`ai_style_detection` 是刻意的可选槽位（规格 3.1），
 * 用户没绑定时它本来就不跑，未绑定时必须在 UI 明示、不得静默跳过。
 *
 * 判据来自后端的 `category_status.checked`，它只读所选稿件和轮次的成功来源。
 * 旧记录缺少来源时保留未知；审校通过时即使没有意见，也有独立完成记录。
 */

import { useEffect, useMemo, useState } from 'react';

import { FindingItem, PanelShell, type FindingActions } from '@/features/inspector/FindingItem';
import { ReviewScopeFilters } from '@/features/inspector/ReviewScopeFilters';
import { DEFAULT_REVIEW_SCOPE, findingSourceLabel, reviewScopeQuery, type ReviewScopeProps } from '@/features/inspector/reviewScope';
/*
 * 表头与行名的文案来自共用表。这一屏原来自己写的两份取值是对的（与后端一致），
 * 但另两处组件各写了一份不同的——统一到一处，别处改了这里才不会漂。
 * 见 `findingLabels.ts` 文件头。
 *
 * 用函数而不是直接索引那两张表：函数带未知取值兜底，而这个文件里原先有
 * 四处是不带 `?? category` 的裸索引，枚举加值时会显示 undefined。
 */
import {
  findingCategoryLabel, findingSeverityLabel,
} from '@/features/inspector/findingLabels';
import { usePanelData } from '@/hooks/usePanelData';
import { fetchChapterFindingMatrix, fetchChapterFindings } from '@/services/inspectorClient';
import type { ChapterFindingMatrix, FindingsByChapter } from '@/types/inspector';

/** 选中的那一格。null 表示没展开。 */
type Picked = { severity: string; category: string } | null;

export function FindingMatrixPanel({ chapterId, refreshKey = 0, scope: sharedScope, onScopeChange, ...actions }: {
  chapterId: string;
  refreshKey?: number;
} & FindingActions & ReviewScopeProps) {
  const [localScope, setLocalScope] = useState(DEFAULT_REVIEW_SCOPE);
  const scope = sharedScope ?? localScope;
  const setScope = onScopeChange ?? setLocalScope;
  const query = reviewScopeQuery(scope);
  const { data, loading, error, reload } = usePanelData<ChapterFindingMatrix>(
    () => (chapterId ? fetchChapterFindingMatrix(chapterId, query) : null),
    [chapterId, refreshKey, scope.history, scope.source, scope.round, scope.version],
    '读取状态矩阵失败。',
  );
  /*
   * 意见列表单独取一次。
   *
   * 矩阵只给 finding_id，点开某一格时要按 id 过滤出那几条。让矩阵端点直接返回
   * 全部意见正文会让它变成第二个 findings 端点——那两个响应就得同步维护。
   */
  const findings = usePanelData<FindingsByChapter>(
    () => (chapterId ? scope.history
      ? fetchChapterFindings(chapterId, { includeResolved: true }) : fetchChapterFindings(chapterId) : null),
    [chapterId, refreshKey, scope.history],
    '读取审校意见失败。',
  );
  const [picked, setPicked] = useState<Picked>(null);
  useEffect(() => { setLocalScope(DEFAULT_REVIEW_SCOPE); }, [chapterId]);
  useEffect(() => { setPicked(null); }, [chapterId, refreshKey, scope.history, scope.source, scope.round, scope.version]);

  const cellIndex = useMemo(() => {
    const index = new Map<string, ChapterFindingMatrix['cells'][number]>();
    for (const cell of data?.cells ?? []) {
      index.set(`${cell.severity}|${cell.category}`, cell);
    }
    return index;
  }, [data]);

  const statusIndex = useMemo(() => {
    const index = new Map<string, ChapterFindingMatrix['category_status'][number]>();
    for (const item of data?.category_status ?? []) index.set(item.category, item);
    return index;
  }, [data]);

  const blockers = (data?.cells ?? [])
    .filter(cell => cell.severity === 'blocker')
    .reduce((total, cell) => total + cell.count, 0);

  const pickedCell = picked === null
    ? null
    : cellIndex.get(`${picked.severity}|${picked.category}`) ?? null;
  const pickedFindings = pickedCell === null
    ? []
    : (findings.data?.items ?? []).filter(
        item => pickedCell.finding_ids.includes(item.finding_id),
      );

  return <PanelShell
    title="状态矩阵"
    loading={loading}
    error={error ?? findings.error}
    onRetry={() => { void reload(); void findings.reload(); }}
    blockedHint={chapterId ? null : '选一章之后这里会显示它的状态矩阵。'}
    controls={chapterId ? <ReviewScopeFilters scope={scope} onChange={setScope} data={findings.data} /> : null}
    badge={scope.history ? <span className="round-tag">只读</span> : blockers > 0
      ? <span className="status-chip status-error">{blockers} 阻塞</span>
      : null}
  >
    {data && <>
      {data.current_draft_reviewed === false && <p className="hint">当前保存稿尚未完成审稿。下方矩阵统计所选记录的检查范围，不代表当前稿已通过。</p>}
      <p className="hint">{data.message}</p>

      <div className="finding-matrix-scroll" tabIndex={0} role="region" aria-label="审校覆盖矩阵，可横向滚动">
      <table className="finding-matrix">
        <caption className="sr-only">
          按严重度与类别统计的审校意见。空格分「查过没问题」与「没查过」两种。
        </caption>
        <thead>
          <tr>
            <th scope="col" className="matrix-corner">
              <span className="sr-only">严重度</span>
            </th>
            {data.categories.map(category => {
              const status = statusIndex.get(category);
              return <th
                key={category}
                scope="col"
                className={`matrix-col${status?.checked ? '' : ' is-unchecked'}`}
                title={status?.reason ?? status?.scope_note ?? undefined}
              >
                {findingCategoryLabel(category)}
              </th>;
            })}
          </tr>
        </thead>
        <tbody>
          {data.severities.map(severity => <tr key={severity}>
            <th scope="row" className={`matrix-row-head severity-${severity}`}>
              {findingSeverityLabel(severity)}
            </th>
            {data.categories.map(category => {
              const status = statusIndex.get(category);
              const cell = cellIndex.get(`${severity}|${category}`);
              const isPicked = picked?.severity === severity
                && picked?.category === category;

              /*
               * 空格先判断覆盖状态；已有历史意见仍能点开，来源未知也不能隐藏意见。
               */
              if (!status?.checked && !cell?.count) {
                return <td
                  key={category}
                  className="matrix-cell is-unchecked"
                  title={status?.reason ?? '没查过'}
                >
                  <span aria-hidden="true">—</span>
                  {/*
                    读屏文本里的分隔符用「/」而不是「·」：`·` 是「查过没问题」
                    那一格的可见标记，出现在「没查过」的朗读里会让两种状态在
                    听觉上撞车——看得见的区别，听不见就不算区别。
                  */}
                  <span className="sr-only">
                    {findingSeverityLabel(severity)}/{findingCategoryLabel(category)}：
                    没查过。{status?.reason ?? ''}
                  </span>
                </td>;
              }
              if (cell === undefined || cell.count === 0) {
                return <td key={category} className="matrix-cell is-clean">
                  <span aria-hidden="true">·</span>
                  <span className="sr-only">
                    {findingSeverityLabel(severity)}/{findingCategoryLabel(category)}：
                    查过，没有问题。
                  </span>
                </td>;
              }
              return <td key={category} className="matrix-cell" title={status?.checked ? undefined : status?.reason ?? '覆盖来源未记录'}>
                <button
                  type="button"
                  className={`matrix-count severity-${severity}${isPicked ? ' is-picked' : ''}`}
                  aria-pressed={isPicked}
                  onClick={() => setPicked(
                    isPicked ? null : { severity, category },
                  )}
                >
                  {cell.count}
                  {/*
                    flat 与 defect 分开标：`blocker/flat`（没错但完不成叙事功能）
                    与 `blocker/defect`（有错）要用户做的事不一样，
                    规格增补文档 4.3 把这两个维度定为完全正交。
                  */}
                  {cell.flat_count > 0 && cell.defect_count > 0 && <span
                    className="matrix-kind"
                  >{cell.defect_count}错{cell.flat_count}平</span>}
                  {cell.flat_count > 0 && cell.defect_count === 0 && <span
                    className="matrix-kind"
                  >平</span>}
                </button>
              </td>;
            })}
          </tr>)}
        </tbody>
      </table>
      </div>

      {/* 图例。三种空格看起来只差一个字符，不解释用户分不出来。 */}
      <p className="matrix-legend">
        <span><b>·</b> 查过，没问题</span>
        <span className="is-unchecked"><b>—</b> 没查过</span>
        <span><b>平</b> 平庸项（无错但未达效果）</span>
      </p>
      {data.category_status.filter(status => status.scope_note).map(status => <p key={status.category} className="hint">
        {findingCategoryLabel(status.category)}：{status.scope_note}
      </p>)}

      {pickedCell !== null && <div className="matrix-detail">
        <p className="matrix-detail-head">
          <strong>
            {findingSeverityLabel(pickedCell.severity)} /{' '}
            {findingCategoryLabel(pickedCell.category)}
          </strong>
          <button
            type="button"
            className="btn-icon"
            aria-label="收起这一格"
            onClick={() => setPicked(null)}
          >×</button>
        </p>
        {findings.loading && <p className="hint">正在读取意见……</p>}
        {pickedFindings.length > 0
          ? <ul className="finding-group">
              {pickedFindings.map(item => (
                <FindingItem key={item.finding_id} finding={item}
                  sourceLabel={findingSourceLabel(item, findings.data?.review_rounds)} {...actions} readOnly={scope.history} />
              ))}
            </ul>
          : !findings.loading && <p className="hint">
              这一格有 {pickedCell.count} 条，但意见正文没取到。可点上方重试。
            </p>}
      </div>}
    </>}
  </PanelShell>;
}
