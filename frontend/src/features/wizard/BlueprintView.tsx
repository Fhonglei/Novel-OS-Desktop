/**
 * 章节蓝图的可读呈现（向导第 3 步）。
 *
 * ## 这一步原先展示不了它声称要展示的东西
 *
 * 第 3 步标题是「查看任务产物」，说明写着「原样显示后端返回的任务对象，
 * 不做美化——这里是用来核对的」。但那个对象是 `JobView`，里面只有
 * status / current_node / tokens_used 这类状态与计量字段，产物一个都没有。
 * 也就是说：用户在这一步核对不了任何产物，却必须点完它才能开始生成
 * （`canGenerate` 要求前四步全完成）。
 *
 * 所以这里不是「把 JSON 美化一下」，是接上了新增的 `GET /api/jobs/{id}/blueprint`
 * ——蓝图原先只活在 LangGraph 检查点里，没有任何读接口把它送出来。
 *
 * ## 仍然保留原始 JSON
 *
 * 结构化视图按已知字段渲染，但 `scene_list` 的元素在后端是 `dict[str, Any]`，
 * 形状随 Planning Crew 版本变。所以下面折叠一份原始 JSON：核对的人需要看到
 * 全部内容，而不是只看到这个组件认识的那些键。
 */

import { useState } from 'react';

import type { ChapterBlueprint } from '@/types/blueprint';

/** 从形状不固定的场景对象里取一句能显示的话。 */
function sceneLine(scene: Record<string, unknown>, index: number): string {
  for (const key of ['summary', 'description', 'goal', 'title', 'name']) {
    const value = scene[key];
    if (typeof value === 'string' && value.trim() !== '') return value;
  }
  // 一个已知键都没有时不能显示成空行——那看起来像场景丢了。
  return `场景 ${index + 1}：${JSON.stringify(scene)}`;
}

export function BlueprintView({ blueprint, onSave, saving = false, onEditingChange }: {
  blueprint: ChapterBlueprint;
  /**
   * 保存改动。不传就是纯查看态。
   *
   * 只交回整份蓝图，不做增量：后端 `UpdateBlueprintRequest.blueprint` 收的是
   * 完整 `ChapterBlueprint`，传部分字段会让没传的那些被 Schema 拒掉。
   */
  onSave?: (next: ChapterBlueprint) => void | boolean | Promise<void | boolean>;
  saving?: boolean;
  onEditingChange?: (editing: boolean) => void;
}) {
  const [rawOpen, setRawOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [goalDraft, setGoalDraft] = useState(blueprint.chapter_goal);
  const [beatsDraft, setBeatsDraft] = useState(blueprint.key_beats.join('\n'));
  const pullType = typeof blueprint.reader_pull?.hook_type === 'string'
    ? blueprint.reader_pull.hook_type
    : null;

  const beats = beatsDraft.split('\n').map(line => line.trim()).filter(line => line !== '');
  // 后端两个字段都是 min_length=1，空的存不进去。在这里就拦住，
  // 让按钮置灰并说明原因，比让用户点了之后吃一个 422 好。
  const invalid = goalDraft.trim() === '' || beats.length === 0;

  async function save() {
    if (invalid || !onSave) return;
    // scene_list 与 reader_pull 原样回传：这个界面不编辑它们，
    // 而 PUT 收的是整份蓝图，漏传会被 Schema 拒。
    const saved = await onSave({ ...blueprint, chapter_goal: goalDraft.trim(), key_beats: beats });
    // 保存失败仍保留作者正在编辑的文字，避免一次网络错误吃掉蓝图修改。
    if (saved !== false) { setEditing(false); onEditingChange?.(false); }
  }

  return <div className="blueprint-view">
    <section className="bp-block">
      <h4>本章目标</h4>
      {editing
        ? <textarea aria-label="蓝图章节目标" rows={3} value={goalDraft} onChange={event => setGoalDraft(event.target.value)} />
        : <p className="bp-goal">{blueprint.chapter_goal}</p>}
    </section>

    <section className="bp-block">
      <h4>关键节拍（{editing ? beats.length : blueprint.key_beats.length}）</h4>
      {editing
        ? <label>一行一条
            <textarea rows={5} value={beatsDraft} onChange={event => setBeatsDraft(event.target.value)} />
          </label>
        : <ol className="bp-beats">
            {blueprint.key_beats.map((beat, index) => <li key={index}>{beat}</li>)}
          </ol>}
    </section>

    <section className="bp-block">
      <h4>场景（{blueprint.scene_list.length}）</h4>
      <ol className="bp-scenes">
        {blueprint.scene_list.map((scene, index) => <li key={index}>{sceneLine(scene, index)}</li>)}
      </ol>
    </section>

    {pullType !== null && <section className="bp-block">
      <h4>读者驱动力</h4>
      <p className="hint">钩子类型：{({ crisis: '危机', suspense: '悬念', twist: '反转', promise: '承诺', emotion: '情绪', conflict: '冲突', cliffhanger: '悬念收尾' } as Record<string, string>)[pullType] ?? pullType}</p>
    </section>}

    <div className="actions">
      {onSave && !editing && <button type="button" className="btn small" onClick={() => {
        // 每次进编辑态都从当前蓝图重取：上一轮取消掉的草稿不该复活。
        setGoalDraft(blueprint.chapter_goal);
        setBeatsDraft(blueprint.key_beats.join('\n'));
        setEditing(true);
        onEditingChange?.(true);
      }}>编辑目标与节拍</button>}
      {onSave && editing && <>
        <button type="button" className="btn primary small" disabled={invalid || saving}
          title={invalid ? '本章目标与关键节拍都不能为空' : undefined}
          onClick={() => void save()}>{saving ? '保存中…' : '保存'}</button>
        <button type="button" className="btn small" disabled={saving}
          onClick={() => { setEditing(false); onEditingChange?.(false); }}>取消</button>
      </>}
      <button type="button" className="btn small" onClick={() => setRawOpen(open => !open)}>
        {rawOpen ? '收起原始 JSON' : '查看原始 JSON'}
      </button>
    </div>
    {/* 场景表不在这个界面里编辑——它的元素形状随 Planning Crew 版本变，
        做成表单等于把一个没有稳定契约的结构固化进 UI。要改场景请重跑规划。 */}
    {editing && <p className="hint">场景表与读者驱动力不在这里编辑，保存时原样保留。</p>}
    {rawOpen && <pre className="job-output">{JSON.stringify(blueprint, null, 2)}</pre>}
  </div>;
}
