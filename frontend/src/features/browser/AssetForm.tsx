/**
 * 设定录入表单：新建与编辑七类设定。
 *
 * 在主内容区录入，保存操作粘在底部，长表单无需滚到底才能保存。
 *
 * ## 三条不能省的约束
 *
 * 1. **分层必须由用户选**（最高原则 11、12、13）。默认建成 Canon 等于绕过
 *    确认闸门；默认建成待确认又会让用户「明明填了设定，生成时却不认」。
 *    所以两个选项都摆出来，各自写清后果。
 * 2. **改 Canon 必须填原因**（规格 10.1）。没有原因的 Canon 变更几十章后
 *    无法回溯，等于没留痕。所以编辑一条 Canon 时「原因」是必填。
 * 3. **payload 是整体替换**。编辑时必须把表单不管的键原样带回，否则会静默
 *    清掉 `custom_fields`、`notes` 与 Agent 写入的引用字段。
 */

import { useMemo, useState } from 'react';

import { StateBlock } from '@/components/StateBlock';
import {
  NAME_ERROR_KEY,
  buildPayload,
  emptyValues,
  isFormSupported,
  unmappedPayload,
  validate,
  valuesFromPayload,
  visibleFields,
} from '@/features/browser/assetFormFields';
import type { FormErrors, FormField, FormValues } from '@/features/browser/assetFormFields';
import { createAsset, updateAsset, fetchAssets } from '@/services/inspectorClient';
import { usePanelData } from '@/hooks/usePanelData';
import type { AssetStatus, AssetView } from '@/types/inspector';

interface Props {
  projectId: string;
  assetType: string;
  /** 分类中文名，用在标题与提示里。 */
  label: string;
  /** 传入表示编辑这一条；不传是新建。 */
  editing?: AssetView | null;
  /** 保存成功。调用方据此刷新列表与计数。 */
  onSaved: (asset: AssetView) => void;
  onCancel: () => void;
}

export function AssetForm({
  projectId, assetType, label, editing = null, onSaved, onCancel,
}: Props) {
  const isEdit = editing !== null;
  const characters = usePanelData(() => assetType === 'character_relation' ? fetchAssets(projectId, 'character') : Promise.resolve([]),
    [projectId, assetType], '人物列表读取失败，请重试。');

  const [name, setName] = useState(editing?.name ?? '');
  const [summary, setSummary] = useState(editing?.summary ?? '');
  const [tags, setTags] = useState((editing?.tags ?? []).join('、'));
  const [values, setValues] = useState<FormValues>(
    () => (editing !== null
      ? valuesFromPayload(assetType, editing.payload)
      : emptyValues(assetType)),
  );

  /*
   * 新建默认建成待确认提案。
   *
   * 这是刻意的保守默认：手工录入的设定绝大多数确实该是 Canon，但把 Canon
   * 设成默认意味着用户一路回车就写进了正式事实。写错一条 Canon 的代价
   * （几十章后设定莫名其妙变了）远高于多点一次单选框。
   */
  const [status, setStatus] = useState<AssetStatus>(
    () => (editing?.status ?? 'candidate') as AssetStatus,
  );
  const [reason, setReason] = useState('');

  const [errors, setErrors] = useState<FormErrors>({});
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const fields = useMemo(() => visibleFields(assetType, values), [assetType, values]);

  /** 编辑一条已经是 Canon 的设定时，原因必填（规格 10.1）。 */
  const reasonRequired = isEdit && editing.status === 'canon';

  if (!isFormSupported(assetType)) {
    return <StateBlock
      size="mini"
      type="empty"
      title={`${label}还不能用表单录入`}
      description="这一类的字段结构与其他七类不同，需要单独实现。"
      nextStep="其余七类都可以在这里新建与编辑。"
    />;
  }

  function setField(key: string, value: string | boolean) {
    setValues(current => ({ ...current, [key]: value }));
    // 改过的那一栏立刻清掉它自己的错误：留着旧提示会让用户以为改了也没用。
    setErrors(current => {
      if (current[key] === undefined) return current;
      const next = { ...current };
      delete next[key];
      return next;
    });
  }

  async function submit() {
    if (saving) return;
    const found = validate(assetType, name, values);
    if (reasonRequired && reason.trim() === '') {
      found['__reason__'] = '这条设定已经是 Canon，改动必须写明原因，否则几十章后无法回溯。';
    }
    if (Object.keys(found).length > 0) {
      setErrors(found);
      setFailure(null);
      return;
    }

    setSaving(true);
    setFailure(null);
    try {
      const payload = buildPayload(assetType, values);
      const tagList = tags.split(/[,，、\n]/).map(item => item.trim()).filter(item => item !== '');
      const trimmedSummary = summary.trim();

      const saved = isEdit
        ? await updateAsset(assetType, editing.asset_id, {
          name: name.trim(),
          summary: trimmedSummary === '' ? null : trimmedSummary,
          // 表单不管的键原样带回：PUT 是整体替换，漏了就等于删。
          payload: { ...unmappedPayload(assetType, editing.payload), ...payload },
          tags: tagList,
          // 非 Canon 资产后端不强制原因，但给了就会进变更历史，所以照传。
          reason: reason.trim() === '' ? `修改${label}：${name.trim()}` : reason.trim(),
        })
        : await createAsset(projectId, assetType, {
          name: name.trim(),
          summary: trimmedSummary === '' ? null : trimmedSummary,
          payload,
          status,
          tags: tagList,
          reason: reason.trim() === '' ? null : reason.trim(),
        });
      onSaved(saved);
    } catch (caught: unknown) {
      /*
       * 后端 422 的字段路径对用户没有意义，但也不能吞掉——前端校验规则若
       * 与后端不一致，这里是唯一能看出「为什么保存不了」的地方。所以原样显示，
       * 并在前面加一句人能读的定位提示。
       */
      setFailure(caught instanceof Error ? caught.message : '保存失败，原因未知。');
    } finally {
      setSaving(false);
    }
  }

  /**
   * 分层选择。只在新建时出现。
   *
   * 编辑时不给改分层：candidate → canon 是「确认提案」，有独立的确认流程
   * （`AssetProposalsPanel`）会记录确认人与原因。在编辑表单里顺手改掉分层，
   * 等于绕过那条闸门，而闸门本身就是最高原则 11、12 的落点。
   */
  function statusBlock() {
    if (isEdit) {
      return <p className="hint" style={{ marginTop: 10 }}>
        当前分层：{editing.status === 'canon' ? '正式设定（Canon）'
          : editing.status === 'plan' ? '计划' : '待确认提案'}。
        {editing.status === 'candidate' ? '保存后可到待确认设定里选择正式或计划。' : '保存字段改动会保留当前分层。'}
      </p>;
    }
    return <fieldset className="field" style={{ marginTop: 10, border: 'none', padding: 0 }}>
      <legend style={{ color: 'var(--ink-3)', fontSize: 'var(--fs-1)', padding: 0 }}>存成哪一层</legend>
      <label className="inline-field">
        <input
          type="radio"
          name="asset-status"
          checked={status === 'candidate'}
          onChange={() => setStatus('candidate' as AssetStatus)}
        />
        <span>待确认提案 —— 不参与生成，之后在待确认设定里再拍板</span>
      </label>
      <label className="inline-field">
        <input type="radio" name="asset-status" checked={status === 'plan'} onChange={() => setStatus('plan')} />
        <span>计划 —— 作为可调整的剧情计划参与写作</span>
      </label>
      <label className="inline-field">
        <input
          type="radio"
          name="asset-status"
          checked={status === 'canon'}
          onChange={() => setStatus('canon' as AssetStatus)}
        />
        <span>正式设定（Canon）—— 立刻生效，写作时会注入上下文</span>
      </label>
      <span className="helper">
        确定的事实选正式设定；尚在构思的内容可选计划或待确认。
      </span>
    </fieldset>;
  }

  /** 原因。编辑 Canon 时必填，其余情况可选。 */
  function reasonBlock() {
    return <div className="field" style={{ marginTop: 10 }}>
      <label htmlFor="asset-reason">
        {reasonRequired ? '改动原因（必填）' : '原因 / 备注'}
      </label>
      <textarea
        id="asset-reason"
        aria-describedby="asset-reason-help"
        value={reason}
        maxLength={1000}
        rows={2}
        onChange={event => {
          setReason(event.target.value);
          setErrors(current => {
            if (current['__reason__'] === undefined) return current;
            const next = { ...current };
            delete next['__reason__'];
            return next;
          });
        }}
        placeholder={reasonRequired ? '为什么要改这条已确认的设定' : '会写进变更历史，之后回看用'}
        aria-invalid={errors['__reason__'] !== undefined}
      />
      {errors['__reason__'] !== undefined
        ? <span className="helper is-error" id="asset-reason-help" role="alert">
          {errors['__reason__']}
        </span>
        : <span className="helper" id="asset-reason-help">
          写进变更历史。几十章后回看，「当初为什么这么定」比设定本身更难想起来。
        </span>}
    </div>;
  }

  return <form
    className="asset-form"
    aria-label={isEdit ? `编辑${label}` : `新建${label}`}
    onSubmit={event => { event.preventDefault(); void submit(); }}
  >
    <div className="sec-h">
      {isEdit ? `编辑${label}` : `新建${label}`}
    </div>
    <fieldset className="asset-form-fields" disabled={saving}>
    <div className="field">
      <label htmlFor="asset-name">名称</label>
      <input
        id="asset-name"
        value={name}
        onChange={event => {
          setName(event.target.value);
          setErrors(current => {
            if (current[NAME_ERROR_KEY] === undefined) return current;
            const next = { ...current };
            delete next[NAME_ERROR_KEY];
            return next;
          });
        }}
        placeholder={`这个${label}叫什么`}
        aria-invalid={errors[NAME_ERROR_KEY] !== undefined}
        {...(errors[NAME_ERROR_KEY] !== undefined
          ? { 'aria-describedby': 'asset-name-help' }
          : {})}
      />
      {errors[NAME_ERROR_KEY] !== undefined
        && <span className="helper is-error" id="asset-name-help" role="alert">
          {errors[NAME_ERROR_KEY]}
        </span>}
    </div>

    <div className="field">
      <label htmlFor="asset-summary">一句话摘要</label>
      <textarea
        id="asset-summary"
        value={summary}
        rows={2}
        onChange={event => setSummary(event.target.value)}
        placeholder="列表里显示这一句。写清「这条设定是什么」就够。"
      />
    </div>

    {fields.map(field => assetType === 'character_relation' && ['from_asset_id', 'to_asset_id'].includes(field.key)
      ? <div className="field" key={field.key}>
          <label htmlFor={`asset-${field.key}`}>{field.label}</label>
          <select id={`asset-${field.key}`} value={String(values[field.key] ?? '')} onChange={event => setField(field.key, event.target.value)}>
            <option value="">选择人物</option>
            {characters.data?.map(item => <option key={item.asset_id} value={item.asset_id}>{item.name}</option>)}
          </select>
          {errors[field.key] && <span className="error-note" role="alert">{errors[field.key]}</span>}
          {characters.error && <div role="alert">{characters.error}<button type="button" onClick={() => void characters.reload()}>重试</button></div>}
        </div>
      : <FieldControl
      key={field.key}
      field={field}
      value={values[field.key] ?? ''}
      error={errors[field.key]}
      onChange={next => setField(field.key, next)}
    />)}

    {/* 说明放 label 外并用 aria-describedby 关联，理由见 FieldControl。 */}
    <div className="field">
      <label htmlFor="asset-tags">标签</label>
      <input
        id="asset-tags"
        value={tags}
        onChange={event => setTags(event.target.value)}
        placeholder="主角、青岚宗"
        aria-describedby="asset-tags-help"
      />
      <span className="helper" id="asset-tags-help">
        用逗号或顿号分隔。标签用来在设定库里筛选。
      </span>
    </div>
    {statusBlock()}
    {reasonBlock()}
    {failure !== null && <p className="error-note" role="alert">
      保存没有成功。下面是后端返回的原文，如果里面提到某个字段名，就是那一栏的值不合要求：{failure}
    </p>}
    </fieldset>
    <div className="acts asset-form-actions">
      <span className="hint">{isEdit ? '保存字段改动，保留原分层与变更历史。' : status === 'candidate' ? '保存为待确认，确认后才生效。' : status === 'plan' ? '保存为可调整的计划。' : '保存即确认正式设定。'}</span>
      <button type="submit" className="btn primary small" disabled={saving}>
        {saving ? '正在保存……' : isEdit ? '保存修改' : `新建${label}`}
      </button>
      <button type="button" className="btn small" onClick={onCancel} disabled={saving}>
        取消
      </button>
    </div>
  </form>;
}

/**
 * 一栏输入。
 *
 * 勾选框单独走一支：它的标签必须在框**右边**（`.inline-field`），
 * 而其余控件的标签在上方（`.field`）。用同一套结构会让勾选框上面顶一行标签、
 * 右边空着，看起来像漏了内容。
 */
function FieldControl({ field, value, error, onChange }: {
  field: FormField;
  value: string | boolean;
  error: string | undefined;
  onChange: (next: string | boolean) => void;
}) {
  const invalid = error !== undefined;
  /*
   * 说明与错误必须放在 `<label>` **外面**，用 aria-describedby 关联。
   *
   * 放在 label 里面的文字会被并进控件的可访问名称：「退场章节」会变成
   * 「退场章节 填了就意味着此章之后不该再出场。必须不早于首次出场章节。」
   * 屏幕阅读器把整段说明当字段名念，而且不同字段的名称会互相包含
   * （「退场章节」的说明里有「首次出场章节」），按名字定位就会撞。
   *
   * 名称归名称，描述归描述——这也是 aria-describedby 存在的原因。
   */
  const inputId = `asset-field-${field.key}`;
  const helpId = `${inputId}-help`;
  const describedBy = invalid || field.help !== undefined ? helpId : undefined;

  if (field.kind === 'bool') {
    return <div className="field" style={{ marginTop: 8 }}>
      <label className="inline-field">
        <input
          type="checkbox"
          checked={value === true}
          onChange={event => onChange(event.target.checked)}
          aria-describedby={describedBy}
        />
        <span>{field.label}</span>
      </label>
      {field.help !== undefined && <span className="helper" id={helpId}>{field.help}</span>}
    </div>;
  }

  const text = typeof value === 'string' ? value : '';

  return <div className="field" style={{ marginTop: 8 }}>
    <label htmlFor={inputId}>{field.label}{field.required === true && ' *'}</label>
    {field.kind === 'enum'
      ? <select
          id={inputId}
          value={text}
          onChange={event => onChange(event.target.value)}
          aria-invalid={invalid}
          aria-describedby={describedBy}
        >
          {/* 空选项保留：不选也是一种状态，后端多数枚举字段有自己的默认值。 */}
          <option value="">（用默认值）</option>
          {(field.options ?? []).map(option => <option key={option.value} value={option.value}>
            {option.label}
          </option>)}
        </select>
      : field.kind === 'textarea'
        ? <textarea
            id={inputId}
            value={text}
            rows={3}
            onChange={event => onChange(event.target.value)}
            placeholder={field.placeholder}
            aria-invalid={invalid}
            aria-describedby={describedBy}
          />
        : <input
            id={inputId}
            aria-describedby={describedBy}
            /*
             * 章节号用 `inputMode` 而不是 `type="number"`：数字输入框在滚动时
             * 会静默改值，而这一屏是可滚动的长表单——用户滚过去的时候章节号
             * 就变了，且不会有任何提示。
             */
            {...(field.kind === 'chapter' || field.kind === 'int'
              ? { inputMode: 'numeric' as const }
              : {})}
            value={text}
            onChange={event => onChange(event.target.value)}
            placeholder={field.placeholder}
            aria-invalid={invalid}
          />}
    {invalid
      ? <span className="helper is-error" id={helpId} role="alert">{error}</span>
      : field.help !== undefined
        && <span className="helper" id={helpId}>
          {field.help}
          {/* 列表字段的分隔符说明并进同一段：两个 id 相同的元素只有第一个会被读到。 */}
          {field.kind === 'list' && ' 多个值用逗号或顿号分隔。'}
        </span>}
    {invalid && field.kind === 'list'
      && <span className="hint">多个值用逗号或顿号分隔。</span>}
  </div>;
}
