/**
 * 草稿候选（「抽卡」）的前端类型。
 *
 * 字段照抄后端 `schemas/jobs.py` 的 `JobCandidateView`。
 *
 * 候选的权威数据在 LangGraph checkpoint 里，这个投影**不是章节正文**，
 * 更不是 Canon（后端那个 DTO 的文档注释明确写了这一点）。选中一个候选
 * 只是让它进入审校链，仍要走 Findings、修订、Canon 确认。
 */

/**
 * 候选状态。
 *
 * `stale` 是「已失效，不能再选」——后端 `select_candidate` 对它直接返回 409。
 * 界面上必须显示出来并禁用选择，不能让用户点了才被拒绝。
 */
export type CandidateStatus = 'available' | 'selected' | 'stale';

export interface Candidate {
  candidate_id: string;
  /** 1 起的序号，界面上的「候选 1 / 2 / 3」。 */
  ordinal: number;
  /** 产出它的节点名，例如 write_prose。 */
  source_node: string;
  /** 完整正文。三卡并排就是靠它，不需要再单独取一次。 */
  content: string;
  content_hash: string;
  /** 修订轮次。0 是初稿。 */
  revision_round: number;
  status: CandidateStatus | string;
  selected: boolean;
}

export interface CandidateListResponse {
  items: Candidate[];
  message: string | null;
}
