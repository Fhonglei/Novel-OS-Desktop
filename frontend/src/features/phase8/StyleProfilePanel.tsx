/** 只展示算法实际统计的特征，不把启发式指标称作写作质量评分。 */
import type { StyleProfile } from '@/types/phase8';

export function StyleProfilePanel({ profile }: { profile: StyleProfile }) {
  const rows = [
    ['不同汉字占比', `${(profile.vocabulary.richness * 100).toFixed(1)}%`, '不同汉字数 / 样本有效汉字数'],
    ['连续四字片段比例', profile.vocabulary.idiom_density.toFixed(3), '按四字片段估算，不等同于成语识别'],
    ['修饰词标记率', `${(profile.vocabulary.modifier_density * 100).toFixed(1)}%`, '按预设修饰词表匹配'],
    ['情绪词出现率', `${(profile.emotion.direct_naming_ratio * 100).toFixed(1)}%`, '按预设情绪词表匹配'],
    ['动作细节标记占比', `${(profile.emotion.show_vs_tell * 100).toFixed(1)}%`, '动作细节标记 / 动作与直述标记之和'],
    ['并列句标记率', `${(profile.syntax.parallel_freq * 100).toFixed(1)}%`, '按句内分隔符估算'],
    ['总结句标记率', `${(profile.syntax.summary_sentence_freq * 100).toFixed(1)}%`, '匹配“总之”“因此”等表达'],
  ];
  return <section className="style-profile-facts" aria-label="文风统计特征">
    <div className="style-stat-grid">
      <div><span>样本有效汉字</span><strong>{profile.sample_word_count.toLocaleString('zh-CN')}</strong><small>不计标点与空白</small></div>
      <div><span>平均句长</span><strong>{profile.sentence_length.mean.toFixed(1)}<small> 字</small></strong><small>常见区间 {profile.sentence_length.p10}–{profile.sentence_length.p90} 字</small></div>
      <div><span>对白占比</span><strong>{(profile.syntax.dialogue_ratio * 100).toFixed(1)}<small>%</small></strong><small>按引号内汉字计</small></div>
      <div><span>平均段长</span><strong>{profile.paragraph_length.mean.toFixed(1)}<small> 字</small></strong><small>按空行分段统计</small></div>
    </div>
    <p className="hint">这些数值用于对照写作习惯，不代表质量高低。词表类指标是启发式估算。</p>
    <details className="style-stat-details">
      <summary>更多统计与算法信息</summary>
      <table><thead><tr><th>指标</th><th>数值</th><th>统计方式</th></tr></thead>
        <tbody>{rows.map(([label, value, note]) => <tr key={label}><th scope="row">{label}</th><td>{value}</td><td>{note}</td></tr>)}</tbody>
      </table>
      <p className="hint">算法版本：{profile.algorithm_version} · 句长方差：{profile.sentence_length.variance.toFixed(1)} · 段长方差：{profile.paragraph_length.variance.toFixed(1)}</p>
      {Object.keys(profile.tolerance).length > 0 && <details>
        <summary>查看 {Object.keys(profile.tolerance).length} 项检测容差</summary>
        <dl className="style-tolerances">{Object.entries(profile.tolerance).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl>
      </details>}
    </details>
  </section>;
}
