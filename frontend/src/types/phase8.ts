export type PatchStatus = 'pending' | 'applied' | 'rejected' | 'stale';
export type StyleSourceType = 'self_written' | 'revised_from_ai' | 'preset';

export interface CraftReference {
  genre: string | null;
  core_appeal: string | null;
  golden_finger: { what: string | null; limits: string | null; first_failure_chapter: number | null };
  protagonist_arc: { wants: string | null; obstacle: string | null; cost_per_volume: string | null };
  pacing: { payoff_interval_words: number | null; conflict_mix: { character: number | null; environment: number | null; self_conflict: number | null }; volume_length: number | null };
  cast: { female_lead_count: number | null; debut_chapters: number[]; role_differentiation: string[] };
  foreshadow: { typical_span: number | null; max_open_count: number | null };
  hook: { type_distribution: Record<string, number>; max_same_type_streak: number | null };
  opening: { first_200_words: string | null };
  hard_constraints: string[];
  version: number | null;
  updated_at: string | null;
}

export interface CraftReferenceResponse {
  project_id: string;
  asset_id: string;
  status: 'canon' | 'plan' | 'candidate';
  craft_reference: CraftReference;
  created_at: string | null;
  updated_at: string | null;
}

export interface SentenceLengthStats { mean: number; variance: number; p10: number; p50: number; p90: number }
export interface StyleProfile {
  source_type: StyleSourceType;
  sample_word_count: number;
  sentence_length: SentenceLengthStats;
  paragraph_length: { mean: number; variance: number };
  vocabulary: { richness: number; idiom_density: number; modifier_density: number };
  syntax: { dialogue_ratio: number; parallel_freq: number; summary_sentence_freq: number; rhetorical_freq: number };
  emotion: { direct_naming_ratio: number; show_vs_tell: number };
  tolerance: Record<string, number>;
  distilled_at: string | null;
  version: number;
  algorithm_version: string;
  source_note: string | null;
}
export interface StyleProfileResponse { profile: StyleProfile | null; message: string | null }
export interface StyleProfileVersion { asset_id: string; profile: StyleProfile }
export interface StyleProfileVersionsResponse { items: StyleProfileVersion[]; current_asset_id: string | null }

export interface RevisionPatch {
  patch_id: string;
  target_finding_id: string;
  original_text: string;
  replacement_text: string;
  start_offset: number;
  end_offset: number;
  reason: string;
  status: PatchStatus;
  base_draft_hash: string;
  created_at: string;
  reject_reason: string | null;
  stale_reason?: string | null;
  unresolved_finding_ids: string[];
  summary: string;
}
export interface RevisionPatchListResponse { items: RevisionPatch[]; message: string | null }
