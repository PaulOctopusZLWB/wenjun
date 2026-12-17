// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
export type ReviewStatus = "pending_review" | "accepted" | "rejected" | "needs_fix";

export interface TranscriptSegment {
  segment_id: string;
  text: string;
  speaker: string;
  start_ms: number;
  end_ms: number;
  // Absolute wall-clock timeline (a session can fan in many files, so start_ms is per-file
  // and not comparable across them). May be null/"" for legacy chunk-mode rows.
  absolute_start_at: string | null;
  absolute_end_at: string | null;
  review_status: ReviewStatus;
  note: string | null;
  // Resolved global person (voiceprint identity) for this segment; null when unattributed.
  // Lets 审核 group/display by the re-identifiable person rather than the diarizer's spk_NN.
  person_id: string | null;
  person_label: string | null;
}

export interface TranscriptSession {
  session_id: string;
  /** User-given session name (rename dialog); null when unset. */
  name?: string | null;
  review_status: ReviewStatus | "blocked";
  segments: TranscriptSegment[];
}

/* ---- AI 预审 (rule-based triage, GET /api/sessions/{id}/triage) ---- */

export interface TriageReason {
  /** Machine-matchable kind: low_confidence | speaker_doubt | hallucination | context_break. */
  kind: string;
  /** Display-ready Chinese pill copy, e.g. 「置信 0.41」「说话人存疑 → 可能是 李四」. */
  label: string;
}

export interface TriageSegment {
  segment_id: string;
  /** high = 高置信可折叠批量接受;suspect = 可疑前置;manual = 正常人工审。 */
  bin: "high" | "suspect" | "manual";
  reasons: TriageReason[];
  confidence: number | null;
  review_status: ReviewStatus;
  /** 预留:ASR 备选/LLM 纠错文本;存在时审核页出现「采纳 AI 修正」。 */
  suggested_text: string | null;
  suggested_speaker: { person_id: string; person_label: string } | null;
}

/* ---- /api/events 细粒度事件(design handoff Phase 4,管道控制室) ---- */

/** 新落库的转写段(实时转写流)。 */
export interface LiveSegment {
  segment_id: string;
  session_id: string | null;
  text: string;
  speaker: string;
  start_ms: number;
  end_ms: number;
  absolute_start_at: string | null;
  confidence: number | null;
}

export interface StageChanged {
  stage: string;
  previous: string | null;
  target: string | null;
}

export interface TaskFailed {
  task_id: string;
  task_type: string;
  target_id: string;
  error: string | null;
}

export interface TaskProgress {
  task_type: string;
  target_id: string | null;
  done_total: number;
  total: number;
  eta_seconds: number | null;
}

export interface RunCompleted {
  total: number;
  done_total: number;
  failed_total: number;
}

export interface SessionTriage {
  session_id: string;
  thresholds: { high: number; low: number };
  summary: {
    total: number;
    bins: { high: number; suspect: number; manual: number };
    pending_high: number;
    pending_suspect: number;
    pending_manual: number;
    reasons: Record<string, number>;
  };
  segments: TriageSegment[];
}

export interface TaskRow {
  task_id: string;
  task_type: string;
  target_type: string;
  target_id: string;
  status: string;
  attempt_count: number;
  last_error: string | null;
  duration_ms: number | null;
}

export interface Person {
  person_id: string;
  display_name: string;
  person_type: string;
  is_self: number;
}

export type ParticipantStatus = "present" | "absent" | "uncertain";

export interface IdentityParticipant {
  person_id: string;
  display_name: string;
  status: ParticipantStatus;
}

export interface IdentityCandidate {
  session_id?: string | null;
  person_id?: string | null;
  display_name?: string | null;
  speaker?: string | null;
  status: "trusted" | "suggested" | "excluded" | "unknown" | "noise";
  safe_label: string;
  segment_count: number;
  total_speech_ms?: number;
  text_chars?: number;
  eligible?: boolean;
  filter_reason?: string | null;
  segment_ids: string[];
  sample_text?: string | null;
  evidence_sources?: string[];
}

export interface IdentityReview {
  session_id: string;
  can_summarize: boolean;
  /** 定稿门槛:至少一位确认出席，且没有达到有效发言量的未决候选人。 */
  can_finalize?: boolean;
  gate?: {
    present_count: number;
    unresolved_candidate_count: number;
    incidental_candidate_count: number;
    min_candidate_segments: number;
    min_candidate_speech_ms: number;
    min_candidate_text_chars: number;
  };
  /** 已定稿时的导出状态;null/缺省 = 尚未定稿。 */
  finalized?: SessionFinalized | null;
  participants: IdentityParticipant[];
  candidates: IdentityCandidate[];
  new_person_candidates: IdentityCandidate[];
  incidental_candidates?: IdentityCandidate[];
  mixed_clusters?: unknown[];
  excluded_people?: IdentityCandidate[];
  negative_feedback_count: number;
}

/** 定稿状态:导出产物(md+json)的位置与时间。 */
export interface SessionFinalized {
  finalized_at: string;
  export_md_path: string;
  export_json_path?: string;
  present_count?: number;
  segment_count?: number;
}

/** 定稿动作的返回(POST /api/sessions/{id}/finalize)。 */
export interface FinalizeResult {
  session_id: string;
  finalized_at: string;
  export_md_path: string;
  export_json_path: string;
  present_count: number;
  segment_count: number;
  unidentified_voices: Array<{ label: string; segment_count: number }>;
}

export interface FinalizeReadyResult {
  finalized: FinalizeResult[];
  skipped: Array<{ session_id: string; gate?: IdentityReview["gate"] }>;
}

/** 收件箱里的一张会话卡(GET /api/inbox)。 */
export interface InboxSession {
  session_id: string;
  date_key: string;
  name: string | null;
  started_at: string;
  ended_at: string;
  segment_count: number;
  attributed_count: number;
  unidentified_count: number;
  present: string[];
  absent_count: number;
  finalized: { finalized_at: string; export_md_path: string } | null;
}

/** A read-only meeting view over complete source sessions. */
export interface MeetingGroup {
  group_id: string;
  title: string | null;
  source: "confirmed" | "continuous";
  date_key: string;
  started_at: string;
  ended_at: string;
  segment_count: number;
  session_ids: string[];
  /** The accepted recording boundary still matches, but identity evidence was updated. */
  identity_revision_changed?: boolean;
}

export interface MeetingPart {
  session_id: string;
  audio_file_id?: string;
  first_segment_id: string;
  last_segment_id: string;
  started_at: string;
  ended_at: string;
  segment_count: number;
  segment_ids?: string[];
}

export interface MeetingFinalization {
  finalized_at: string;
  export_md_path: string;
  export_json_path: string;
  current: boolean;
  files_verified?: boolean;
}

export interface MeetingFinalizeResult {
  meeting_id: string;
  finalized_at: string;
  segment_count: number;
  present_count: number;
  export_md_path: string;
  export_json_path: string;
  revision: string;
}

export interface MeetingExportHistory {
  version: string;
  finalized_at: string;
  segment_count: number;
  files_verified: boolean;
  current: boolean;
}

export type ContextRoute =
  | "unreviewed"
  | "work_internal"
  | "work_external"
  | "course"
  | "private_excluded"
  | "low_value_excluded";

export interface DingTalkPriorAttendee {
  name: string;
  email?: string | null;
  person_id?: string | null;
}

export interface DingTalkPrior {
  prior_id: string;
  source: string;
  title: string;
  started_at: string;
  ended_at: string;
  overlap_minutes: number;
  attendees: DingTalkPriorAttendee[];
  matched_person_ids: string[];
}

export interface MeetingSummary {
  meeting_id: string;
  title: string;
  state: "accepted" | "proposed" | "suggested";
  date_key: string;
  started_at: string;
  ended_at: string;
  segment_count: number;
  recording_count: number;
  parts: MeetingPart[];
  finalized: MeetingFinalization | null;
  legacy_finalized: boolean;
  virtual: boolean;
  context_route?: ContextRoute;
  context_note?: string;
  knowledge_state?: string;
}

export interface MeetingSegment {
  segment_id: string;
  session_id: string;
  audio_file_id: string;
  absolute_start_at: string | null;
  absolute_end_at: string | null;
  text: string;
  person_id: string | null;
  person_type: string | null;
  override_source: string | null;
  speaker_display: string;
  meeting_identity: "confirmed" | "unknown" | "noise";
  identity_status: "confirmed" | "auto_accepted" | "inferred" | "noise" | "unknown" | "skipped_attribution";
  unknown_accepted: boolean;
  audio_url: string;
}

export interface MeetingDetail {
  meeting_id: string;
  title: string;
  state: "accepted" | "proposed" | "suggested";
  virtual: boolean;
  revision: string;
  started_at: string;
  ended_at: string;
  segment_count: number;
  parts: MeetingPart[];
  participants: Array<IdentityParticipant & { source: string }>;
  candidates: IdentityCandidate[];
  unknown_candidates: IdentityCandidate[];
  segments: MeetingSegment[];
  needs_scope_review: boolean;
  can_confirm_scope: boolean;
  legacy_exports: Array<{ session_id: string; started_at: string; ended_at: string; finalized_at: string; has_markdown: boolean; has_json: boolean }>;
  gate: { present_count: number; unresolved_candidate_count: number; unknown_segment_count: number };
  can_finalize: boolean;
  finalized: MeetingFinalization | null;
  context_route?: ContextRoute;
  context_note?: string;
  knowledge_state?: string;
  dingtalk_priors?: DingTalkPrior[];
}

export interface AvailableMeetingRecording {
  meeting_id: string;
  title: string;
  revision: string;
  part: MeetingPart;
}

export interface MeetingScopeOptions {
  meeting_id: string;
  revision: string;
  spans: Array<{ session_id: string; first_segment_id: string; last_segment_id: string;
    segments: Array<{ segment_id: string; started_at: string; text: string }> }>;
  source_versions: Record<string, string>;
}

export interface ImportProgress {
  active: boolean;
  phase?: "scanning" | "importing" | "complete";
  scanned_files?: number;
  duplicate_files?: number;
  new_files?: number;
  imported_files?: number;
  done: number;
  total: number;
  current: string;
  bytes_done?: number;
  bytes_total?: number;
  eta_seconds?: number | null;
}

/** Live per-segment coverage for the active extract_features audio file. */
export interface FeatureProgress {
  active: boolean;
  target_id: string;
  current: string;
  total_segments: number;
  embedded: number;
  emoted: number;
  done: number;
  total: number;
  elapsed_seconds: number;
}

export interface StatusSnapshot {
  tasks: TaskRow[];
  worker_running: boolean;
  import_progress?: ImportProgress | null;
}

/**
 * Compact per-tick status pushed over SSE (`status.summary`) — replaces the old
 * full task array so the stream stays small at ~1881 tasks. Counts are keyed by
 * task status; `active_stage` is the task_type of the in-flight task.
 */
export interface StatusSummary {
  status_counts: Record<string, number>;
  total: number;
  stage_counts?: Record<string, { done: number; total: number }>;
  /** Tasks that will not progress on their own (succeeded + terminal/exhausted failures). */
  done_total?: number;
  /** Subset of done_total that ended in failure (terminal, or retryable with retries exhausted). */
  failed_total?: number;
  eta_seconds?: number | null;
  eta_confidence?: "live" | "historical" | "partial" | "learning" | "none";
  active_stage: string | null;
  current_target: string | null;
  import_progress?: ImportProgress | null;
  feature_progress?: FeatureProgress | null;
  worker_running: boolean;
}

/** One session in the global review queue (`/api/transcripts/review-queue`): everything the
 *  inbox needs to rank + render a row without a per-session fetch. */
export interface ReviewQueueItem {
  session_id: string;
  /** sessions.date_key — the day this session belongs to. */
  day: string;
  started_at: string;
  /** User-chosen session name, or null when unnamed (then show the time label). */
  name?: string | null;
  /** Active segments with no review row yet. */
  pending: number;
  /** Active segment count. */
  total: number;
  /** Distinct speaker count among active segments. */
  speakers: number;
  /** 1 if any of the session's reviews is 'needs_fix', else 0. */
  has_flag: number;
}

/** Per-day processing/ready aggregate from `/api/transcripts/day-status`. */
export interface DayStatusRow {
  day: string;
  session_count: number;
  active_count: number;
  total_count: number;
  status: "processing" | "ready" | "empty";
}

export interface Health {
  status?: string;
  product?: string;
  version?: string;
  license?: string;
  commercial_use_allowed?: boolean;
  host?: string;
  data_dir?: string;
  obsidian_vault?: string;
  knowledge_vault?: string | null;
  knowledge_runner?: string;
  enable_emotion_extraction?: boolean;
  require_accepted_transcripts: boolean;
}

export interface UploadAudioResult {
  status: string;
  uploaded_files: string[];
  imported_files: number;
  duplicate_files: number;
  rejected_files: Array<{ filename: string; reason: string }>;
  worker_started: boolean;
  worker_running: boolean;
  batch_dir?: string;
}

export interface IcsSyncResult {
  source: string;
  sources_loaded: string[];
  fetched: number;
  upserted: number;
  skipped_cancelled: number;
  skipped_out_of_window: number;
  errors: string[];
  total_priors: number;
  synced_at: string;
}

export interface ContextAudioFileIssue {
  audio_file_id: string;
  file_name: string;
  recorded_at?: string | null;
  duration_ms: number;
  classification: string;
  asr_status?: string;
  last_error?: string | null;
}

export interface ContextCoverageOverview {
  generated_at: string;
  audio: {
    total_audio_files: number;
    counts: Record<string, number>;
    recoverable_files?: ContextAudioFileIssue[];
    untranscribed_files?: ContextAudioFileIssue[];
  };
  corpus: {
    sessions_total: number;
    active_segments: number;
    embedded_segments: number;
    missing_embeddings: number;
    unattributed_segments: number;
    unresolved_anonymous_voices: number;
    dingtalk_priors_synced: number;
  };
  knowledge: {
    coverage_states: Record<string, number>;
    meeting_routes: Record<string, number>;
    publication_receipts: number;
    runner: string;
    vault: string | null;
  };
  health: {
    db_bytes: number;
    segment_cache_bytes: number;
    backups_bytes: number;
    evidence_revisions_total: number;
    evidence_revisions_uncompressed: number;
    poisoned_unknown_centroids: number;
    poisoned_unknown_overrides: number;
    emotion_extraction_enabled: boolean;
  };
}

export interface MeetingContextPack {
  schema_version: string;
  exported_at: string;
  meeting: {
    meeting_id: string;
    title: string;
    state: string;
    context_route: ContextRoute;
    context_note: string;
    started_at: string;
    ended_at: string;
    session_ids: string[];
    segment_count: number;
    verified_segment_count: number;
    anonymous_segment_count: number;
    confirmed_participants: string[];
    existing_knowledge_notes: string[];
    finalized: MeetingFinalization | null;
  };
  dingtalk_priors: DingTalkPrior[];
  speaker_distribution: Record<string, number>;
  identity_contract: string;
  turns: Array<{
    speaker: string;
    person_id: string | null;
    eligible_for_person_claims: boolean;
    identity_status: string;
    start_at: string | null;
    end_at: string | null;
    segment_ids: string[];
    text: string;
  }>;
}

export interface ResolveAnonymousVoiceResult {
  entity_id: string;
  action: string;
  state: string;
  person_id?: string | null;
  display_name?: string | null;
  labeled_segments: number;
  skipped_protected_segments: number;
  affected_session_ids: string[];
}

export interface SegmentLocation {
  segment_id: string;
  session_id: string | null;
  meeting_id: string | null;
  meeting_title: string | null;
  date_key: string | null;
  speaker_display: string;
  person_id: string | null;
  text: string;
  absolute_start_at: string | null;
  absolute_end_at: string | null;
  audio_url: string;
  deep_link_url: string;
  markdown_citation: string;
}

export interface ObsidianPersonCard {
  name: string;
  relative_path: string;
  obsidian_uri: string;
  description: string;
  updated: string;
  status: string;
  aliases: string[];
}

export interface ObsidianTopicHub {
  name: string;
  relative_path: string;
  obsidian_uri: string;
  description: string;
  aliases: string[];
}

export interface ObsidianGlossary {
  vault_configured: boolean;
  vault_name: string | null;
  vault_path?: string;
  topic_hubs: ObsidianTopicHub[];
  person_cards: ObsidianPersonCard[];
  active_concepts: string[];
  hotwords: string[];
  asr_confusion_hints: Record<string, string>;
}

export interface ObsidianMeetingContext {
  vault_configured: boolean;
  vault_name?: string;
  hot_md: {
    present: boolean;
    updated?: string | null;
    description?: string;
    obsidian_uri?: string | null;
    matched_lines: string[];
  };
  participant_cards: ObsidianPersonCard[];
  existing_notes: Array<{ label: string; relative_path: string; obsidian_uri: string }>;
  matched_hubs: ObsidianTopicHub[];
  asr_confusion_hints: Record<string, string>;
  agents_contract: string;
}

export interface ObsidianProposalDiff {
  path: string;
  kind: "create" | "update";
  layer: "episodic" | "semantic" | "index";
  reason: string;
  added_lines: number;
  removed_lines: number;
  obsidian_uri: string;
  diff: string;
  truncated: boolean;
}

export interface ObsidianProposal {
  proposal_id: string;
  meeting_id: string | null;
  session_ids: string[];
  title: string;
  summary: string;
  submitted_by: string;
  status: "pending_review" | "approved" | "rejected";
  diffs: ObsidianProposalDiff[];
  lint: {
    available?: boolean;
    errors?: Array<{ path: string; code: string; message: string }>;
    warnings?: Array<{ path: string; code: string; message: string }>;
  };
  lint_error_count: number;
  lint_warn_count: number;
  feedback: string;
  receipt_id: string | null;
  created_at: string;
  updated_at: string;
  decided_at: string | null;
}

export interface CalibrationVoiceItem {
  entity_id: string;
  display_label: string;
  leverage_score: number;
  segment_count: number;
  session_count: number;
  speech_seconds: number;
  dates: string[];
  tier: "high_confidence" | "external_guest" | "needs_listening";
  reason: string;
  top_candidate_name: string | null;
  top_candidate_id: string | null;
  top_score: number;
  top_margin: number;
  sample_segment_id: string;
  sample_text: string;
  sample_timestamp: string;
  audio_deep_link: string;
}

export interface CalibrationQueue {
  generated_at: string;
  total_unresolved_entities: number;
  top_unlockable_segments: number;
  voice_items: CalibrationVoiceItem[];
}

export interface McpConfigInfo {
  server_name: string;
  protocol_version: string;
  tool_count: number;
  snippet: Record<string, unknown>;
  cli_command: string;
}

export interface ImportSource {
  kind: "device" | "known";
  device_id: string;
  label: string;
  root_path: string;
  audio_count: number;
  access_status?: string;
  access_hint?: string;
}

export interface AutoIngestRunSummary {
  status: "auto_completed" | "needs_speaker_review" | "busy" | "interrupted";
  source_label: string;
  source_root: string;
  started_at: string;
  finished_at: string;
  detected_files: number;
  imported_files: number;
  new_sessions: number;
  new_unknown_voices: number;
  new_unattributed_segments: number;
  needs_human_attention: boolean;
  review_url: string;
  priors_synced?: number;
}

export interface AutoIngestStatus {
  enabled: boolean;
  running: boolean;
  poll_seconds: number;
  phase: string;
  active_source: string | null;
  last_scan_at: string | null;
  blocked_sources: ImportSource[];
  last_run: AutoIngestRunSummary | null;
}

export type AsrMode = "chunk" | "diarize";

/** Web-settable model/runtime overrides. Effective current values (overrides merged over
 *  env/config defaults). `GLM_API_KEY` is intentionally NOT here — it stays env-managed. */
export interface Settings {
  asr_mode: AsrMode;
  asr_preset_spk_num: number | null;
  glm_model: string;
  glm_base_url: string;
  glm_thinking: boolean;
}

/** One diarization cluster (`spk_NN`) for a day, with its current person mapping + a sample. */
export interface SpeakerClusterSample {
  segment_id: string;
  text: string;
}

export interface SpeakerCluster {
  speaker_cluster_id: string;
  person_id: string | null;
  person_label: string | null;
  segment_count: number;
  total_speech_ms: number;
  sample_segment_id: string;
  sample_text: string;
  /** Global cluster list only: representative segments used as assignment evidence. */
  sample_segments?: SpeakerClusterSample[];
  /** Global cluster list only: how many of the cluster's segments are manually labeled. */
  labeled_count?: number;
}

/** Embedding (voiceprint) extraction coverage for a session/day. */
export interface EmbeddingStatus {
  total: number;
  embedded: number;
  pending: number;
}

/** Acoustic-emotion (emotion2vec) extraction coverage for a session/day. */
export interface EmotionStatus {
  total: number;
  emoted: number;
  pending: number;
}

/** One speaker's acoustic-emotion breakdown within a scope. */
export interface EmotionSpeaker {
  /** Resolved attribution label (person_label override, else raw speaker). */
  label: string;
  /** Total in-scope segments with an emotion for this speaker. */
  total: number;
  /** {emotion_label: count} over this speaker's segments. */
  emotions: Record<string, number>;
  /** Most frequent emotion label for this speaker. */
  dominant: string;
}

/** Per-segment acoustic-emotion distribution over a session/day scope. */
export interface EmotionDistribution {
  /** {emotion_label: count} across all in-scope segments by dominant label. */
  overall: Record<string, number>;
  /** Per-speaker emotion profiles, sorted by total desc. */
  per_speaker: EmotionSpeaker[];
  /** Total in-scope segments that have an emotion. */
  n: number;
}

/** {segment_id: dominant_emotion_label} for the map's color-by-emotion mode. */
export interface EmotionLabels {
  labels: Record<string, string>;
}

/** Outcome of a CAM++ similarity re-cluster pass driven by labeled anchors. */
export interface ReclusterResult {
  assigned: number;
  unassigned: number;
  total: number;
  per_person: Record<string, number>;
  threshold: number;
}

export type ProjectionMethod = "umap" | "pca" | "tsne";

/** One voiceprint projected to 2D (x/y in [0,1]) for the scatter "voiceprint map". */
export interface ProjectionPoint {
  segment_id: string;
  x: number;
  y: number;
  speaker: string | null;
  person_id: string | null;
  person_label: string | null;
  text: string | null;
  /** Originating session — lets the multi-scope map color/compare by session. */
  session_id: string | null;
}

/** Result of the embedding-projection endpoint: 2D points plus the method actually used. */
export interface ProjectionResult {
  points: ProjectionPoint[];
  /** The method actually used (umap/tsne fall back to pca below their min points or on failure). */
  method: ProjectionMethod;
  n: number;
  projection_id?: string;
  /** True when the in-scope set was evenly subsampled down to max_points to stay responsive. */
  capped?: boolean;
  /** Total in-scope segments before any subsampling. */
  total_in_scope?: number;
}

/** Multi-scope, tunable projection request: project a union of sessions + days together. */
export interface ProjectionRequest {
  session_ids?: string[];
  days?: string[];
  method?: ProjectionMethod;
  /** UMAP: neighborhood size. */
  n_neighbors?: number;
  /** UMAP: minimum embedded distance. */
  min_dist?: number;
  /** PCA: which principal components to plot on x / y. */
  pca_x?: number;
  pca_y?: number;
  /** t-SNE: perplexity. */
  perplexity?: number;
  /** Evenly subsample the scope down to this many points before projecting. */
  max_points?: number;
  projection_job_id?: string;
}

export interface ProjectionScopeStatus {
  total: number;
  embedded: number;
  pending: number;
  limit: number;
}

export interface NeighborCorrectionGroup {
  from_person_id: string | null;
  from_person_label: string | null;
  to_person_id: string | null;
  to_person_label: string | null;
  count: number;
  segment_ids: string[];
}

export interface NeighborCorrectionItem {
  segment_id: string;
  from_person_id: string | null;
  from_person_label: string | null;
  to_person_id: string | null;
  to_person_label: string | null;
  neighbor_count: number;
  majority_count: number;
  confidence: number;
}

export interface NeighborCorrectionPreview {
  total: number;
  total_before_cap?: number;
  changed: number;
  skipped_manual: number;
  protected_count?: number;
  protected_conflicts?: NeighborCorrectionItem[];
  protected_groups?: NeighborCorrectionGroup[];
  no_suggestion?: number;
  groups: NeighborCorrectionGroup[];
  corrections: NeighborCorrectionItem[];
  params?: {
    k: number;
    min_neighbours: number;
    majority_ratio: number;
    similarity_floor: number;
    max_points: number;
  };
  applied?: number;
}

/** A person enriched with enrollment + attribution state (People panel). */
export interface PersonRow {
  person_id: string;
  display_name: string;
  /** 'contact' | 'self' | 'non_speaker' (噪音/多人) — render non_speaker specially / exclude from speaker analytics. */
  person_type: string;
  is_self: number;
  /** Has a stored voiceprint centroid (person_voiceprints row). */
  enrolled: boolean;
  /** Number of segment_person_overrides rows attributed to this person (manual + voiceprint). */
  attributed_count: number;
  /** Confirmed ground-truth labels (source='manual') — the enroll-able segment count. */
  manual_count: number;
}

/** Result of enrolling a person's voiceprint (centroid summary). */
export interface EnrollResult {
  person_id: string;
  n_segments: number;
  dim: number;
}

/** One nearest-enrolled-person suggestion for a speaker cluster in a session. */
export interface Suggestion {
  speaker: string;
  person_id: string;
  person_label: string;
  /** Cosine similarity of the cluster mean to the person's centroid, rounded 3dp. */
  score: number;
}

/** Outcome of auto-attributing in-scope segments to enrolled person centroids. */
export interface AutoAttributeResult {
  assigned: number;
  unassigned: number;
  total: number;
  per_person: Record<string, number>;
  threshold: number;
}

/** Outcome of the automatic per-session identify pass (match → prune → smooth → cluster). */
export interface ResolveShortResult {
  session_id?: string;
  resolved: number;
  inherited: number;
  centroid_matched: number;
  marked_noise: number;
  remaining_unassigned: number;
}

export interface IdentifySessionResult {
  session_id: string;
  excluded_absent: string[];
  attributed: AutoAttributeResult & { skipped?: boolean };
  pruned: { pruned: Record<string, number>; total_segments: number };
  corrections_applied: number;
  short_resolved?: ResolveShortResult;
  clusters: { clusters: number; assigned: number; unassigned: number; scope_segments: number };
}

/** The absent-verdict cascade attached to a participant write. */
export interface ParticipantCascade {
  cascade: "none" | "absent";
  cleared?: number;
  identify?: IdentifySessionResult;
}

/** A candidate segment to label as an anchor (voiceprint flow). */
export interface LabelSegment {
  segment_id: string;
  text: string;
  speaker: string;
  absolute_start_at: string | null;
  has_embedding: boolean;
}

/** One global transcript-search hit: enough to render a snippet and jump to the utterance. */
export interface SearchResult {
  segment_id: string;
  session_id: string;
  day: string;
  speaker: string;
  text: string;
  absolute_start_at: string | null;
}

/** One speaker's share of a session's conversation dynamics. */
export interface DynamicsSpeaker {
  /** Resolved attribution label (person_label override, else raw speaker). */
  label: string;
  /** Total talk time in ms (sum of segment end-start). */
  talk_ms: number;
  /** talk_ms / total_ms, rounded 3dp. */
  talk_share: number;
  /** Number of turns (maximal same-label runs in time order). */
  turns: number;
  segment_count: number;
  avg_segment_ms: number;
}

/** One turn-taking transition between consecutive turns. */
export interface DynamicsTransition {
  from: string;
  to: string;
  count: number;
}

/** One merged turn on the conversation timeline; offsets are ms relative to the
 *  session's earliest absolute start (cross-file safe). */
export interface DynamicsTurn {
  label: string;
  start_ms_rel: number;
  end_ms_rel: number;
  segment_ids: string[];
}

/** Per-session conversation dynamics: talk-share, turn-taking, timeline. */
export interface SessionDynamics {
  session_id: string;
  total_ms: number;
  speakers: DynamicsSpeaker[];
  transitions: DynamicsTransition[];
  timeline: DynamicsTurn[];
}

/** One row in the 首页 (home) "最近会话" list: enough to deep-link into 审核. */
export interface HomeRecentSession {
  session_id: string;
  /** sessions.date_key — the day this session belongs to. */
  day: string;
  started_at: string;
  /** User-given session name (rename dialog); null → fall back to a time label. */
  name?: string | null;
  segment_count: number;
  /** Segments still pending review in this session(状态列「待审 N」). */
  pending_segments?: number;
  /** Confirmed-present participants joined with ' · '(身份审核);null when none. */
  participants?: string | null;
  review_status: ReviewStatus | "blocked";
}

/** The 首页 (home/landing) dashboard payload (`/api/home/overview`). */
export interface HomeOverview {
  /** Review backlog headline: sessions still needing review + total pending segments. */
  review: { pending_sessions: number; pending_segments: number };
  /** Person roster size + how many have an enrolled voiceprint. */
  people: { total: number; enrolled: number };
  /** Corpus coverage: distinct days, sessions, active segments, embedded + emoted counts. */
  coverage: { days: number; sessions: number; segments: number; embedded: number; emoted: number };
  /** The 5 most recent sessions, newest first. */
  recent_sessions: HomeRecentSession[];
  /** The most recent day string (for deep-linking 观点), or null when empty. */
  latest_day: string | null;
  /** 今日标题行:今天的段数与语音时长(「已录 n 段 · 时长」)。 */
  today?: { day: string; segments: number; speech_ms: number };
  /** 待确认记忆卡 + 侧栏「记忆」徽标。 */
  memory?: { pending: number; confirmed: number };
}

/* ---- 记忆确认 (design handoff Phase 5, /api/memory/*) ---- */

export interface MemoryEvidence {
  evidence_id: string;
  source_type: string;
  /** transcript_segment 证据的段 id(播放 / 跳到转写);其它来源为 null。 */
  segment_id: string | null;
  /** 该段所属会话(跳到转写时打开);其它来源为 null。 */
  session_id: string | null;
  quote: string;
  summary: string | null;
}

export interface MemoryCandidate {
  candidate_id: string;
  day: string | null;
  claim: string;
  candidate_claim: string;
  claim_type: string;
  confidence: number | null;
  source_type: string;
  status: "pending_review" | "confirmed" | "rejected" | "deferred";
  memory_card_id: string | null;
  reviewed_at: string | null;
  evidence: MemoryEvidence[];
  created_at: string;
}

export interface MemoryCandidates {
  /** 本机身份(头部 🔑 Ed25519 · did:key:…)。 */
  did: string;
  pending: number;
  total: number;
  candidates: MemoryCandidate[];
}

/** 聚类的 AI 猜测(design Phase 6, GET /api/clusters/{id}/suggestion)。 */
export interface ClusterSuggestion {
  cluster_id: string;
  segment_count: number;
  embedded_count: number;
  suggestion: { person_id: string; person_label: string; score: number } | null;
}

export interface MemoryConfirmReceipt {
  candidate_id: string;
  card_id: string;
  event_type: string;
  signature: string;
  note_path: string | null;
}

/** One cited claim/viewpoint with the transcript segment ids that back it. Refs are preserved
 *  verbatim through edits (the backend validates refs ⊆ the session's segment ids). */
export interface ViewpointClaim {
  text: string;
  evidence_refs: string[];
}

/** One to-do extracted from the session: a claim plus an owner. */
export interface ViewpointTodo {
  text: string;
  owner: string;
  evidence_refs: string[];
}

/** One speaker cluster's distilled stance within the session. `speaker_cluster_id` is preserved
 *  verbatim (the backend validates it ∈ the session's cluster labels). */
export interface ViewpointSpeaker {
  speaker_cluster_id: string;
  viewpoints: ViewpointClaim[];
  sentiment: string;
  stance: string;
  latent_needs: string[];
}

/** session_summary.v1 — the editable 观点 document for one session. */
export interface ViewpointContent {
  headline: string;
  summary: string;
  topics: string[];
  decisions: ViewpointClaim[];
  todos: ViewpointTodo[];
  open_questions: string[];
  core_conclusions: string[];
  per_speaker: ViewpointSpeaker[];
}

/** One transcript turn as surfaced by the viewpoint workspace (editable text + resolved speaker). */
export interface ViewpointSegment {
  segment_id: string;
  text: string;
  speaker: string;
  person_label: string | null;
}

/** The effective/default 观点 prompt for a session (per-session override over the global default). */
export interface ViewpointPrompt {
  effective: string;
  default: string;
  is_override: boolean;
}

/** The full per-session 观点 workspace state (`GET /api/sessions/{id}/viewpoint`). */
export interface ViewpointState {
  session_id: string;
  segments: ViewpointSegment[];
  prompt: ViewpointPrompt;
  identity_review?: Pick<IdentityReview, "can_summarize" | "participants" | "negative_feedback_count">;
  generated: ViewpointContent | null;
  edited: ViewpointContent | null;
  effective: ViewpointContent | null;
  status: "draft" | "edited" | "published";
  stale: boolean;
  has_generated: boolean;
  generating: boolean;
  published_at: string | null;
  note_path: string | null;
}

/** Per-task_type latency + outcome breakdown from `GET /api/pipeline/metrics` — 管道控制室
 *  「阶段耗时」面板的数据源。`duration_ms` 及 `success_rate` 在该 task_type 尚无已完成任务时为 null。 */
export interface PipelineTaskDuration {
  count: number;
  avg: number;
  p50: number;
  p95: number;
  max: number;
}

export interface PipelineTaskMetric {
  task_type: string;
  counts: { succeeded: number; failed_terminal: number; pending: number };
  total: number;
  success_rate: number | null;
  duration_ms: PipelineTaskDuration | null;
}

export interface PipelineMetrics {
  task_types: PipelineTaskMetric[];
  generated_at: string;
}

export interface DailyLlmResult {
  day: string;
  context: { content: Record<string, unknown>; model_name: string | null; updated_at: string } | null;
  memory_candidates: Array<{
    candidate_id: string;
    candidate_claim: string;
    edited_claim: string | null;
    claim_type: string;
    confidence: number;
    status: string;
    evidence_segment_ids: string[];
  }>;
}

export interface SegmentSuggestionCandidate {
  person_id: string;
  display_name: string;
  confidence: "high" | "medium" | "low";
  confidence_label: string;
  is_session_prior?: boolean;
}

export interface LabelGuardWarning {
  type: "mixed_selection" | "stronger_other_candidate" | "low_self_sim_not_top1" | "looks_like_existing_person";
  severity: "high" | "medium";
  title: string;
  message: string;
  recommended_person_id?: string | null;
  recommended_display_name?: string | null;
  mixed_people?: Array<{ person_id: string; display_name: string }>;
}

export interface SegmentSuggestionResponse {
  candidates: SegmentSuggestionCandidate[];
  warning: LabelGuardWarning | null;
  mixed_risk: boolean;
  analyzed_segment_count: number;
}
