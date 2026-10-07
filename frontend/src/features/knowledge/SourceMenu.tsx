/**
 * 「添加数据源」的四个入口（文件 / 目录 / 笔记 / 链接）。
 *
 * ## 为什么是四个并列的入口，而不是一个「导入」钮加一个下拉
 *
 * 四种来源的下一步动作完全不同：选文件、选目录、打字、粘地址。收进一个下拉
 * 里的话，用户得先点开才知道有「粘贴笔记」这条路 —— 而那恰恰是链接失败时
 * （需要登录、脚本渲染）唯一的出路。让它一直看得见，失败提示才有地方可指。
 *
 * ## 目录导入为什么在前端展开
 *
 * `webkitdirectory` 让浏览器把整个目录的文件一次交给我们，逐个走已有的上传
 * 端点即可。后端加一个「传目录路径」的端点是另一回事：那意味着后端会去读
 * 用户机器上任意路径，而它现在只读自己收到的字节。
 *
 * 代价是 N 个请求而不是一个。可以接受：导入是同步的（要解析、切分、索引），
 * 一次性打包上传也只是把等待挪到一个请求里，而逐个上传能逐个报成败 ——
 * 一份文件编码猜错不会连带毁掉其余几十份的结果。
 *
 * ## 「链接」这一项的性质要写在界面上
 *
 * 这是本程序唯一一处会去访问用户临时输入的地址的功能。别处的出网请求都打
 * 用户在设置里配好的 Provider。所以这里明说「会从本机访问这个地址」——
 * 一个以「数据不出本机」为前提的工具，不该悄悄发出一次外连。
 */

import { useState } from 'react';

import { Icon } from '@/components/IconSprite';

/** 允许选的扩展名。与后端 `SUPPORTED_FORMATS` 一致。 */
const ACCEPT = '.txt,.md';

/** 目录导入时最多处理多少份。 */
const MAX_BATCH = 50;

export function SourceMenu({
  busy, disabled, onFiles, onNote, onUrl,
}: {
  /** 正在进行的操作 key。非空时四个入口全禁用。 */
  busy: string;
  /** 整块不可用（比如项目还没加载出来）。 */
  disabled?: boolean;
  onFiles: (files: File[]) => void;
  onNote: (title: string, text: string) => Promise<boolean>;
  onUrl: (url: string) => Promise<boolean>;
}) {
  /** 展开哪个面板。null = 都收起。 */
  const [open, setOpen] = useState<'note' | 'url' | null>(null);
  const [noteTitle, setNoteTitle] = useState('');
  const [noteText, setNoteText] = useState('');
  const [url, setUrl] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState('');
  const [selectionNote, setSelectionNote] = useState('');

  const locked = busy !== '' || disabled === true || submitting;

  async function submitNote() {
    if (locked || noteText.trim() === '') return;
    setSubmitting(true);
    setSubmitError('');
    try {
      // 只有服务端确认保存成功才清空，失败时保留标题和正文供重试。
      if (await onNote(noteTitle.trim(), noteText)) {
        setNoteTitle('');
        setNoteText('');
        setOpen(null);
      }
    } catch (caught) {
      setSubmitError(caught instanceof Error ? caught.message : '笔记未保存，请重试。');
    } finally {
      setSubmitting(false);
    }
  }

  async function submitUrl() {
    if (locked || url.trim() === '') return;
    setSubmitting(true);
    setSubmitError('');
    try {
      if (await onUrl(url.trim())) {
        setUrl('');
        setOpen(null);
      }
    } catch (caught) {
      setSubmitError(caught instanceof Error ? caught.message : '链接未导入，请重试。');
    } finally {
      setSubmitting(false);
    }
  }

  /**
   * 目录里的文件要先筛一遍。
   *
   * `webkitdirectory` 交回来的是目录下**全部**文件，包括 .docx、图片、
   * 还有 .git 里的东西。不筛就逐个发上去的话，用户会收到一长串
   * 「暂不支持 .png 格式」——每一条都对，但合起来看像是导入功能坏了。
   */
  function pickFromDirectory(list: FileList | null) {
    const all = Array.from(list ?? []);
    const usable = all.filter(file => /\.(txt|md)$/i.test(file.name));
    const selected = usable.slice(0, MAX_BATCH);
    setSelectionNote(usable.length === 0
      ? '目录中没有 TXT 或 MD 文件，请选择其他目录。'
      : `本次处理 ${selected.length} 份资料。`
        + (all.length > usable.length ? `已跳过 ${all.length - usable.length} 份不支持的文件。` : '')
        + (usable.length > MAX_BATCH ? `还有 ${usable.length - MAX_BATCH} 份超过本批 ${MAX_BATCH} 份上限，请分批导入。` : ''));
    onFiles(selected);
  }

  return <div className="kb-src">
    <details className="kb-add-menu">
      <summary className="btn primary">添加资料</summary>
    <div className="kb-src-row">
      {/*
        文件与目录都是 label 包着隐藏 input：文件选择只能由 input 触发，
        而设计稿画的是按钮。label 让它看起来与用起来都是按钮。
      */}
      <label className={`btn primary${locked ? ' is-locked' : ''}`}>
        <Icon name="upload" small />
        {busy === 'import' ? '正在解析并切分…' : '导入文件'}
        <input
          type="file"
          accept={ACCEPT}
          multiple
          aria-label="选择要导入的文件"
          disabled={locked}
          style={{ display: 'none' }}
          onChange={event => {
            setSelectionNote('');
            onFiles(Array.from(event.target.files ?? []));
            // 清掉值，否则同一批文件第二次选不触发 change。
            event.target.value = '';
          }}
        />
      </label>

      {/*
        目录与笔记没有图标：sprite 是设计稿的原样搬运（25 个 symbol），
        里面没有「文件夹」与「编辑」。硬凑一个近似的（layers / diff）会让人
        猜不出它是干什么的，而想加新图标的正确顺序是先改设计稿。
      */}
      <label className={`btn${locked ? ' is-locked' : ''}`}>
        导入目录
        <input
          type="file"
          multiple
          /*
            这两个属性 TS 的 InputHTMLAttributes 里没有（不是标准属性），
            所以要绕过类型。webkitdirectory 在 Chromium 内核里可用，
            而 Tauri 的 webview 在 Windows 上是 WebView2（Chromium）。
          */
          {...{ webkitdirectory: '', directory: '' }}
          aria-label="选择要导入的目录"
          disabled={locked}
          style={{ display: 'none' }}
          onChange={event => {
            pickFromDirectory(event.target.files);
            event.target.value = '';
          }}
        />
      </label>

      <button
        type="button"
        className="btn"
        disabled={locked}
        aria-expanded={open === 'note'}
        onClick={() => { setOpen(open === 'note' ? null : 'note'); setSubmitError(''); }}
      >
        粘贴笔记
      </button>

      <button
        type="button"
        className="btn"
        disabled={locked}
        aria-expanded={open === 'url'}
        onClick={() => { setOpen(open === 'url' ? null : 'url'); setSubmitError(''); }}
      >
        <Icon name="globe" small />
        添加链接
      </button>
    </div>
    </details>

    {selectionNote && <p className="hint" role="status">{selectionNote}</p>}
    {submitError && <p className="error-note" role="alert">{submitError}</p>}

    {open === 'note' && <div className="kb-src-panel">
      <label className="field">
        <span className="hint">标题（可留空）</span>
        <input
          type="text"
          value={noteTitle}
          maxLength={80}
          placeholder="例如：主角动机的三个版本"
          aria-label="笔记标题"
          disabled={locked}
          onChange={event => setNoteTitle(event.target.value)}
        />
      </label>
      <label className="field">
        <span className="hint">正文</span>
        <textarea
          value={noteText}
          rows={7}
          placeholder="把想留作参考的文字粘在这里。"
          aria-label="笔记正文"
          disabled={locked}
          onChange={event => setNoteText(event.target.value)}
        />
      </label>
      {/*
        这句话要在这里再说一遍。粘贴笔记是四个入口里最像「写进设定」的一个
        ——用户是在这一屏里打字，而不是选一个外部文件（最高原则 17）。
      */}
      <p className="hint">
        存成一份知识库资料（.md），只作检索用，<b>不会</b>成为本作的设定。
        想让其中一条成为设定，仍要走设定那边的确认通路。
      </p>
      <div className="kb-src-ops">
        <button
          type="button"
          className="btn primary small"
          disabled={locked || noteText.trim() === ''}
          onClick={() => void submitNote()}
        >{submitting ? '正在保存…' : '存为资料'}</button>
        <button type="button" className="btn small" disabled={locked} onClick={() => setOpen(null)}>取消</button>
      </div>
    </div>}

    {open === 'url' && <div className="kb-src-panel">
      <label className="field">
        <span className="hint">网址</span>
        <input
          type="url"
          value={url}
          maxLength={2000}
          placeholder="https://…"
          aria-label="要导入的网址"
          disabled={locked}
          onChange={event => setUrl(event.target.value)}
          onKeyDown={event => { if (event.key === 'Enter') void submitUrl(); }}
        />
      </label>
      {/*
        说清这会发生一次外连，以及取不到时怎么办。
        「以数据不出本机为前提的工具突然连了外网」是必须先讲明的事。
      */}
      <p className="hint">
        会从<b>本机</b>访问这个地址，把正文抽出来存成一份资料。
        只支持公网的 http / https 网页；需要登录的页面、以及打开后由脚本再取
        内容的页面取不到正文——那时把正文复制到「粘贴笔记」里。
      </p>
      <div className="kb-src-ops">
        <button
          type="button"
          className="btn primary small"
          disabled={locked || url.trim() === ''}
          onClick={() => void submitUrl()}
        >{submitting ? '正在导入…' : '取回并导入'}</button>
        <button type="button" className="btn small" disabled={locked} onClick={() => setOpen(null)}>取消</button>
      </div>
    </div>}
  </div>;
}
