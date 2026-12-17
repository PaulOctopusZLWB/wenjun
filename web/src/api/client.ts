// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import type { AutoAttributeResult, CalibrationQueue, ContextCoverageOverview, ContextRoute, SessionTriage, McpConfigInfo, MemoryCandidates, MemoryConfirmReceipt, ClusterSuggestion, DailyLlmResult, DayStatusRow, EmbeddingStatus, EmotionDistribution, EmotionLabels, EmotionStatus, EnrollResult, FinalizeResult, Health, HomeOverview, IcsSyncResult, IdentifySessionResult, IdentityReview, InboxSession, MeetingContextPack, MeetingGroup, MeetingSummary, MeetingDetail, MeetingPart, MeetingFinalizeResult, MeetingExportHistory, MeetingScopeOptions, AvailableMeetingRecording, LabelSegment, NeighborCorrectionPreview, ObsidianGlossary, ObsidianMeetingContext, ObsidianProposal, ParticipantCascade, ParticipantStatus, Person, PersonRow, PipelineMetrics, ProjectionRequest, ProjectionResult, ProjectionScopeStatus, ReclusterResult, ResolveAnonymousVoiceResult, ResolveShortResult, ReviewQueueItem, ReviewStatus, SearchResult, SegmentLocation, SegmentSuggestionResponse, SessionDynamics, Settings, SpeakerCluster, Suggestion, TaskRow, TranscriptSession, UploadAudioResult, ViewpointContent, ViewpointPrompt, ViewpointState } from "./types";

/** Build a `?a=1&b=2` query string, dropping null/undefined values. */
function query(params: Record<string, string | number | null | undefined>): string {
  const parts = Object.entries(params)
    .filter(([, v]) => v !== null && v !== undefined)
    .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`);
  return parts.length ? `?${parts.join("&")}` : "";
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, { headers: { "Content-Type": "application/json" }, ...init });
  if (!response.ok) {
    // Surface the backend's validation message (FastAPI's `detail`, or a plain message) so
    // callers — e.g. the 观点 editor on a 400 — can show what's wrong instead of "failed: 400".
    let detail = "";
    try {
      const body = (await response.clone().json()) as { detail?: unknown; message?: unknown };
      const d = body?.detail ?? body?.message;
      if (typeof d === "string") detail = d;
      else if (Array.isArray(d)) detail = d.map((e) => (e as { msg?: string })?.msg ?? String(e)).join("; ");
    } catch {
      /* non-JSON error body — fall back to the status line */
    }
    throw new Error(detail || `${init?.method ?? "GET"} ${path} failed: ${response.status}`);
  }
  return (await response.json()) as T;
}

export const api = {
  // pipeline control
  importDir: (source_dir: string) =>
    request<{ imported_files: number; queued: boolean }>("/api/pipeline/import", { method: "POST", body: JSON.stringify({ source_dir }) }),
  uploadAudioFiles: async (files: File[], autoRun = true): Promise<UploadAudioResult> => {
    const form = new FormData();
    for (const file of files) {
      form.append("files", file);
    }
    form.append("auto_run", autoRun ? "true" : "false");
    const response = await fetch("/api/ingest/upload", { method: "POST", body: form });
    if (!response.ok) {
      let detail = "";
      try {
        const body = (await response.clone().json()) as { detail?: unknown };
        const d = body?.detail;
        if (typeof d === "string") detail = d;
        else if (d && typeof d === "object" && "message" in d) detail = String((d as { message?: unknown }).message ?? "");
      } catch {
        /* ignore non-JSON body */
      }
      throw new Error(detail || `上传失败 (${response.status})`);
    }
    return (await response.json()) as UploadAudioResult;
  },
  syncIcsCalendar: (payload?: { ics_paths?: string[]; ics_urls?: string[]; inline_ics_text?: string; days_back?: number; days_ahead?: number }) =>
    request<IcsSyncResult>("/api/context/priors/ics/sync", { method: "POST", body: JSON.stringify(payload ?? {}) }),
  run: () => request<{ worker_running: boolean }>("/api/pipeline/run", { method: "POST" }),
  stop: () => request<{ stop_requested: boolean }>("/api/pipeline/stop", { method: "POST" }),
  retry: (taskId: string) => request<{ task_id: string; status: string }>(`/api/pipeline/tasks/${taskId}/retry`, { method: "POST" }),
  retryFailed: () => request<{ retried: number }>("/api/pipeline/retry-failed", { method: "POST" }),
  // 阶段耗时统计(管道控制室「阶段耗时」面板):按 task_type 聚合的成功率 + 时长分位数。
  pipelineMetrics: () => request<PipelineMetrics>("/api/pipeline/metrics"),
  // status
  statusTasks: () => request<{ tasks: TaskRow[] }>("/api/status/tasks"),
  health: () => request<Health>("/api/health"),
  // 首页 (home/landing) dashboard: review backlog, people, coverage, recent sessions
  homeOverview: () => request<HomeOverview>("/api/home/overview"),
  // transcript navigation + review
  days: () => request<{ days: Array<{ day: string; session_count: number; meeting_count?: number }> }>("/api/transcripts/days"),
  dayStatus: () => request<{ days: DayStatusRow[] }>("/api/transcripts/day-status"),
  // global review queue: one ranked list of sessions still needing review, across every day
  reviewQueue: (limit?: number) =>
    request<{ queue: ReviewQueueItem[] }>(`/api/transcripts/review-queue${query({ limit })}`),
  sessionsForDay: (day: string) =>
    request<{ day: string; sessions: Array<{ session_id: string; started_at: string; segment_count: number; review_status: string; name?: string | null }>; meeting_groups?: MeetingGroup[] }>(`/api/transcripts/days/${day}/sessions`),
  // Name a session (empty string clears it) — surfaces in the 审核 list + 声纹 scope picker.
  renameSession: (id: string, name: string) =>
    request<{ session_id: string; name: string | null }>(`/api/transcripts/sessions/${id}/name`, { method: "PUT", body: JSON.stringify({ name }) }),
  // Delete a session and cascade-remove all its segments' rows.
  deleteSession: (id: string) =>
    request<{ deleted: boolean; segments: number }>(`/api/transcripts/sessions/${id}`, { method: "DELETE" }),
  session: (id: string) => request<TranscriptSession>(`/api/transcripts/sessions/${id}`),
  // AI 预审:rule-based triage bins for the review page (read-only).
  sessionTriage: (id: string) => request<SessionTriage>(`/api/sessions/${id}/triage`),
  // 记忆确认闭环:候选列表 + confirm(Ed25519 签名)/reject/defer/restore(z 撤销)。
  memoryCandidates: () => request<MemoryCandidates>("/api/memory/candidates"),
  confirmMemory: (id: string, edited_claim?: string) =>
    request<MemoryConfirmReceipt>(`/api/memory/${id}/confirm`, { method: "POST", body: JSON.stringify({ edited_claim: edited_claim ?? null }) }),
  rejectMemory: (id: string) => request<{ ok: boolean }>(`/api/memory/${id}/reject`, { method: "POST" }),
  deferMemory: (id: string) => request<{ ok: boolean }>(`/api/memory/${id}/defer`, { method: "POST" }),
  restoreMemory: (id: string) => request<{ ok: boolean }>(`/api/memory/${id}/restore`, { method: "POST" }),
  // 聚类的 AI 猜测(声纹页「采纳 → XX」)。
  clusterSuggestion: (clusterId: string) => request<ClusterSuggestion>(`/api/clusters/${clusterId}/suggestion`),
  // conversation dynamics for a session: talk-share, turn-taking, timeline
  sessionDynamics: (id: string) => request<SessionDynamics>(`/api/sessions/${id}/dynamics`),
  // global transcript search: substring match across every day, newest utterance first
  search: (q: string, limit?: number) =>
    request<{ results: SearchResult[] }>(`/api/transcripts/search${query({ q, limit })}`),
  reviewSegment: (id: string, status: ReviewStatus, note = "") =>
    request(`/api/transcripts/segments/${id}/review`, { method: "POST", body: JSON.stringify({ status, note }) }),
  batchReview: (segment_ids: string[], status: ReviewStatus, note = "") =>
    request<{ updated: number }>("/api/transcripts/segments/batch-review", { method: "POST", body: JSON.stringify({ segment_ids, status, note }) }),
  clearReview: (segment_ids: string[]) =>
    request<{ cleared: number }>("/api/transcripts/segments/clear-review", { method: "POST", body: JSON.stringify({ segment_ids }) }),
  acceptRemaining: (sessionId: string) =>
    request<{ accepted: number }>(`/api/transcripts/sessions/${sessionId}/accept-remaining`, { method: "POST" }),
  // persons / speakers
  persons: () => request<{ persons: Person[] }>("/api/persons"),
  createPerson: (display_name: string, person_type?: string) =>
    request<Person>("/api/persons", {
      method: "POST",
      body: JSON.stringify(person_type ? { display_name, person_type } : { display_name }),
    }),
  renamePerson: (id: string, display_name: string, expected_display_name: string) =>
    request<Person>(`/api/persons/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify({ display_name, expected_display_name }),
    }),
  // Remove an accidental duplicate person (cascades across every referencing table).
  deletePerson: (id: string) =>
    request<{ deleted: boolean }>(`/api/persons/${id}`, { method: "DELETE" }),
  // Merge a duplicate person into another without losing their labels.
  mergePeople: (fromId: string, intoId: string) =>
    request<{ moved: number }>("/api/people/merge", { method: "POST", body: JSON.stringify({ from_id: fromId, into_id: intoId }) }),
  assignPerson: (speaker: string, person_id: string) =>
    request(`/api/speakers/${speaker}/assign-person`, { method: "POST", body: JSON.stringify({ person_id }) }),
  overridePerson: (segmentId: string, person_id: string) =>
    request(`/api/transcripts/segments/${segmentId}/person-override`, { method: "POST", body: JSON.stringify({ person_id }) }),
  speakerClusters: (day: string) =>
    request<{ clusters: SpeakerCluster[] }>(`/api/speakers/clusters?day=${encodeURIComponent(day)}`),
  assignPersonBulk: (speakers: string[], person_id: string) =>
    request<{ assigned: number }>("/api/speakers/assign-person-bulk", { method: "POST", body: JSON.stringify({ speakers, person_id }) }),
  // voiceprint (CAM++) re-clustering: extract embeddings, label anchors, propagate by similarity
  embeddingStatus: (scope: { session_id?: string | null; day?: string | null }) =>
    request<EmbeddingStatus>(`/api/speakers/embedding-status${query(scope)}`),
  extractEmbeddings: (scope: { session_id?: string | null; day?: string | null }) =>
    request<{ started: boolean }>("/api/speakers/extract-embeddings", { method: "POST", body: JSON.stringify(scope) }),
  // acoustic emotion (emotion2vec): per-segment 8-class emotion over existing audio slices
  emotionStatus: (scope: { session_id?: string | null; day?: string | null }) =>
    request<EmotionStatus>(`/api/emotions/status${query(scope)}`),
  extractEmotions: (scope: { session_id?: string | null; day?: string | null }) =>
    request<{ started: boolean }>("/api/emotions/extract", { method: "POST", body: JSON.stringify(scope) }),
  // per-segment emotion aggregates: overall + per-speaker distribution, and the map's label map
  emotionDistribution: (scope: { session_id?: string | null; day?: string | null }) =>
    request<EmotionDistribution>(`/api/emotions/distribution${query(scope)}`),
  emotionLabels: (scope: { session_id?: string | null; day?: string | null }) =>
    request<EmotionLabels>(`/api/emotions/labels${query(scope)}`),
  recluster: (body: { anchors: Record<string, string>; threshold: number; session_id?: string | null; day?: string | null }) =>
    request<ReclusterResult>("/api/speakers/recluster", { method: "POST", body: JSON.stringify(body) }),
  // Bulk-mark meaningless segments as noise: filler/backchannel text and/or short segments.
  markNoise: (body: { filler?: boolean; max_duration_ms?: number | null; noise_person_id?: string | null; session_id?: string | null; day?: string | null }) =>
    request<{ marked: number; noise_label: string; scope_segments: number }>("/api/speakers/mark-noise", { method: "POST", body: JSON.stringify(body) }),
  // Smartly resolve ultra-short & filler unidentified segments (pure-channel inherit -> centroid -> noise).
  resolveShortSegments: (sessionId: string) =>
    request<ResolveShortResult>("/api/speakers/resolve-short", { method: "POST", body: JSON.stringify({ session_id: sessionId }) }),
  // Identification progress (gate + stepper): total/embedded/clusters/identified/unidentified.
  identificationStatus: () =>
    request<{ total: number; embedded: number; clusters: number; identified: number; unidentified: number }>("/api/speakers/identification-status"),
  // GLOBAL voiceprint clusters (vp_*), largest-first — feeds the cluster→person panel.
  globalClusters: (minSize = 1) =>
    request<{ clusters: SpeakerCluster[] }>(`/api/speakers/global-clusters${query({ min_size: minSize })}`),
  // Coarse unsupervised re-clustering (UMAP→HDBSCAN) → global vp_* groups.
  autoCluster: (body?: { min_cluster_size?: number; session_id?: string | null; day?: string | null }) =>
    request<{ clusters: number; assigned: number; unassigned: number; scope_segments: number }>("/api/speakers/auto-cluster", { method: "POST", body: JSON.stringify(body ?? {}) }),
  // Assign an ENTIRE voiceprint cluster to one person (per-segment manual overrides).
  assignCluster: (clusterId: string, person_id: string) =>
    request<{ cluster_id: string; person_id: string; labeled: number }>(`/api/speakers/clusters/${encodeURIComponent(clusterId)}/assign-person`, { method: "POST", body: JSON.stringify({ person_id }) }),
  speakerSegments: (params: { session_id?: string | null; speaker?: string | null; limit?: number | null }) =>
    request<{ segments: LabelSegment[] }>(`/api/speakers/segments${query(params)}`),
  // 2D voiceprint map: project stored CAM++ embeddings to a scatter (UMAP default, PCA fallback)
  embeddingProjection: (params: { session_id?: string | null; day?: string | null; method?: "umap" | "pca" | null }) =>
    request<ProjectionResult>(`/api/speakers/embedding-projection${query(params)}`),
  // Multi-scope, tunable voiceprint projection: project a union of sessions + days together
  // (UMAP / PCA-component selection / t-SNE) with a perf cap for cross-session comparison.
  projection: (body: ProjectionRequest, signal?: AbortSignal) =>
    request<ProjectionResult>("/api/speakers/projection", { method: "POST", body: JSON.stringify(body), signal }),
  cancelProjection: (jobId: string) =>
    request<{ cancelled: boolean }>(`/api/speakers/projection-cancel/${encodeURIComponent(jobId)}`, { method: "POST" }),
  projectionScope: (body: ProjectionRequest) =>
    request<ProjectionScopeStatus>("/api/speakers/projection-scope", { method: "POST", body: JSON.stringify(body) }),
  // "People taught once": enroll a voiceprint, then suggest/auto-attribute everywhere; plus the
  // lasso-to-label bulk primitive (label a set of segments as one person).
  people: () => request<{ people: PersonRow[] }>("/api/people"),
  labelSegments: (personId: string, segment_ids: string[]) =>
    request<{ labeled: number }>(`/api/people/${personId}/label-segments`, { method: "POST", body: JSON.stringify({ segment_ids }) }),
  clearSegmentAttributions: (segment_ids: string[]) =>
    request<{ cleared: number }>("/api/people/clear-segment-attributions", { method: "POST", body: JSON.stringify({ segment_ids }) }),
  previewNeighborCorrection: (body: ProjectionRequest) =>
    request<NeighborCorrectionPreview>("/api/people/neighbor-correction/preview", { method: "POST", body: JSON.stringify(body) }),
  applyNeighborCorrection: (body: ProjectionRequest) =>
    request<NeighborCorrectionPreview>("/api/people/neighbor-correction/apply", { method: "POST", body: JSON.stringify(body) }),
  enrollPerson: (personId: string, segment_ids?: string[]) =>
    request<EnrollResult>(`/api/people/${personId}/enroll`, { method: "POST", body: JSON.stringify({ segment_ids }) }),
  suggestPeople: (session_id: string) =>
    request<{ suggestions: Suggestion[] }>("/api/speakers/suggest", { method: "POST", body: JSON.stringify({ session_id }) }),
  suggestForSegments: (body: {
    segment_ids: string[];
    session_id?: string | null;
    target_person_id?: string | null;
    new_person_name?: string | null;
    top_k?: number;
  }) =>
    request<SegmentSuggestionResponse>("/api/speakers/suggest-for-segments", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  autoAttribute: (params: { session_id?: string | null; day?: string | null; threshold?: number | null }) =>
    request<AutoAttributeResult>("/api/people/auto-attribute", { method: "POST", body: JSON.stringify(params) }),
  identityReview: (sessionId: string) =>
    request<IdentityReview>(`/api/sessions/${sessionId}/identity-review`),
  // 收件箱:最近会话 + 出席/定稿状态(默认页数据源)。
  inbox: (limit = 20) => request<{ sessions: InboxSession[]; pending: number; meeting_groups?: MeetingGroup[] }>(`/api/inbox${query({ limit })}`),
  meetings: (limit = 100) => request<{ meetings?: MeetingSummary[]; total?: number; pending?: number }>(`/api/meetings${query({ limit })}`),
  meeting: (id: string) => request<MeetingDetail>(`/api/meetings/${encodeURIComponent(id)}`),
  meetingExportUrl: (id: string, kind: "markdown" | "json", version?: string) => `/api/meetings/${encodeURIComponent(id)}/exports/${kind}${query({ version })}`,
  meetingExportHistory: (id: string) => request<{ exports: MeetingExportHistory[] }>(`/api/meetings/${encodeURIComponent(id)}/export-history`),
  meetingLegacyExportUrl: (id: string, sessionId: string, kind: "markdown" | "json") => `/api/meetings/${encodeURIComponent(id)}/legacy-exports/${encodeURIComponent(sessionId)}/${kind}`,
  meetingParticipant: (id: string, body: { person_id: string; status: ParticipantStatus; expected_revision: string }) =>
    request<MeetingDetail>(`/api/meetings/${encodeURIComponent(id)}/participants`, { method: "POST", body: JSON.stringify(body) }),
  confirmMeetingScope: (id: string, expected_revision: string) =>
    request<MeetingDetail>(`/api/meetings/${encodeURIComponent(id)}/confirm-scope`, { method: "POST", body: JSON.stringify({ expected_revision }) }),
  meetingScopeOptions: (id: string) => request<MeetingScopeOptions>(`/api/meetings/${encodeURIComponent(id)}/scope-options`),
  replaceMeetingScope: (id: string, body: { expected_revision: string; spans: Array<Pick<MeetingPart, "session_id" | "first_segment_id" | "last_segment_id">>; source_versions: Record<string, string> }) =>
    request<{ meeting: MeetingDetail; new_meeting_ids: string[] }>(`/api/meetings/${encodeURIComponent(id)}/replace-scope`, { method: "POST", body: JSON.stringify(body) }),
  meetingUnknown: (id: string, body: { segment_ids: string[]; expected_revision: string }) =>
    request<MeetingDetail>(`/api/meetings/${encodeURIComponent(id)}/unknown`, { method: "POST", body: JSON.stringify(body) }),
  meetingLabel: (id: string, body: { segment_ids: string[]; person_id: string; expected_revision: string; allow_reassign?: boolean }) =>
    request<MeetingDetail>(`/api/meetings/${encodeURIComponent(id)}/label`, { method: "POST", body: JSON.stringify(body) }),
  meetingNewPerson: (id: string, body: { segment_ids: string[]; display_name: string; expected_revision: string }) =>
    request<MeetingDetail>(`/api/meetings/${encodeURIComponent(id)}/new-person`, { method: "POST", body: JSON.stringify(body) }),
  meetingNoise: (id: string, body: { segment_ids: string[]; expected_revision: string }) =>
    request<MeetingDetail>(`/api/meetings/${encodeURIComponent(id)}/noise`, { method: "POST", body: JSON.stringify(body) }),
  meetingNotPerson: (id: string, body: { segment_ids: string[]; person_id: string; expected_revision: string }) =>
    request<MeetingDetail>(`/api/meetings/${encodeURIComponent(id)}/not-person`, { method: "POST", body: JSON.stringify(body) }),
  meetingExclude: (id: string, body: Pick<MeetingPart, "session_id" | "first_segment_id" | "last_segment_id"> & { expected_revision: string }) =>
    request<{ meeting: MeetingDetail; new_meeting_id: string }>(`/api/meetings/${encodeURIComponent(id)}/exclude-recording`, { method: "POST", body: JSON.stringify(body) }),
  meetingAvailable: (id: string) => request<{ recordings: AvailableMeetingRecording[] }>(`/api/meetings/${encodeURIComponent(id)}/available-recordings`),
  meetingInclude: (id: string, body: Pick<MeetingPart, "session_id" | "first_segment_id" | "last_segment_id"> & { expected_revision: string; source_meeting_id: string; source_expected_revision: string }) =>
    request<{ meeting: MeetingDetail; source_meeting_id: string }>(`/api/meetings/${encodeURIComponent(id)}/include-recording`, { method: "POST", body: JSON.stringify(body) }),
  finalizeMeeting: (id: string, expected_revision: string) =>
    request<MeetingFinalizeResult>(`/api/meetings/${encodeURIComponent(id)}/finalize`, { method: "POST", body: JSON.stringify({ expected_revision }) }),
  finalizeReadyMeetings: () => request<{ finalized: Array<{ meeting_id: string }>; skipped: Array<{ meeting_id: string }> }>("/api/meetings/finalize-ready", { method: "POST" }),
  updateMeeting: (id: string, body: { title?: string | null; context_route?: ContextRoute | null; note?: string | null }) =>
    request<MeetingDetail>(`/api/meetings/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) }),
  splitMeeting: (id: string, body: { segment_id: string; expected_revision: string; new_title?: string | null }) =>
    request<{ meeting: MeetingDetail; new_meeting_id: string }>(`/api/meetings/${encodeURIComponent(id)}/split`, { method: "POST", body: JSON.stringify(body) }),
  // Context Engine v2: 100% coverage audit, self-healing, DingTalk priors, anonymous resolution & packs
  contextCoverage: (rescan = false) =>
    request<ContextCoverageOverview>(`/api/context/coverage${query({ rescan: rescan ? 1 : undefined })}`),
  meetingContextPack: (id: string) =>
    request<MeetingContextPack>(`/api/context/meetings/${encodeURIComponent(id)}/pack`),
  recoverAudio: (audioFileId: string) =>
    request<{ status: string; audio_file_id: string; segments_created?: number; classification?: string }>(`/api/context/audio/${encodeURIComponent(audioFileId)}/recover`, { method: "POST" }),
  syncDingTalkPriors: (days_back = 14) =>
    request<{ source: string; fetched: number; upserted: number; total_priors: number; synced_at: string; minutes?: { fetched?: number; upserted?: number; error?: string } | null }>("/api/context/priors/dingtalk/sync", { method: "POST", body: JSON.stringify({ days_back, include_minutes: true }) }),
  locateSegment: (segmentId: string) =>
    request<SegmentLocation>(`/api/context/segments/${encodeURIComponent(segmentId)}/locate`),
  calibrationQueue: (limit = 6) =>
    request<CalibrationQueue>(`/api/context/calibration-queue${query({ limit })}`),
  obsidianGlossary: (refresh = false) =>
    request<ObsidianGlossary>(`/api/context/obsidian/glossary${query({ refresh: refresh ? 1 : undefined })}`),
  obsidianMeetingContext: (meetingId: string) =>
    request<ObsidianMeetingContext>(`/api/context/obsidian/meeting-context/${encodeURIComponent(meetingId)}`),
  obsidianProposals: (status?: string) =>
    request<{ proposals: ObsidianProposal[]; pending: number; total: number }>(`/api/context/obsidian/proposals${query({ status })}`),
  approveObsidianProposal: (proposalId: string) =>
    request<ObsidianProposal>(`/api/context/obsidian/proposals/${encodeURIComponent(proposalId)}/approve`, { method: "POST" }),
  rejectObsidianProposal: (proposalId: string, feedback = "") =>
    request<ObsidianProposal>(`/api/context/obsidian/proposals/${encodeURIComponent(proposalId)}/reject`, { method: "POST", body: JSON.stringify({ feedback }) }),
  mcpConfig: () => request<McpConfigInfo>("/api/context/mcp-config"),
  resolveAnonymousVoice: (entityId: string, body: { action: "known_person" | "new_person" | "noise" | "dismiss_guest"; person_id?: string | null; display_name?: string | null }) =>
    request<ResolveAnonymousVoiceResult>(`/api/context/anonymous-voices/${encodeURIComponent(entityId)}/resolve`, { method: "POST", body: JSON.stringify(body) }),
  enqueueMissingEmbeddings: () =>
    request<{ enqueued_files: number; total_missing_embeddings: number }>("/api/context/maintenance/enqueue-missing-embeddings", { method: "POST" }),
  pruneSegmentCache: (max_mb = 2048) =>
    request<{ files_before: number; files_deleted: number; bytes_before: number; bytes_freed: number }>("/api/context/maintenance/prune-cache", { method: "POST", body: JSON.stringify({ max_mb }) }),
  cleanPoisonedVoiceprints: () =>
    request<{ unknown_voice_persons: number; deleted_centroids: number; deleted_voiceprint_overrides: number }>("/api/context/maintenance/clean-voiceprints", { method: "POST" }),
  compactDb: (body: { prune_unreferenced?: boolean; vacuum?: boolean } = {}) =>
    request<{ total_before: number; pruned: number; compressed: number; remaining: number; raw_bytes_before: number; compressed_bytes_after: number; vacuumed: boolean }>("/api/context/maintenance/compact-db", { method: "POST", body: JSON.stringify(body) }),
  reconcileKnowledge: () =>
    request<{ checked?: number; updated?: number; errors?: unknown[] }>("/api/context/knowledge/reconcile", { method: "POST" }),
  // 定稿:把会话事实冻结成 exports/sessions/ 下的 md+json(codex 的输入)。
  finalizeSession: (sessionId: string) =>
    request<FinalizeResult>(`/api/sessions/${sessionId}/finalize`, { method: "POST" }),
  finalizeReadySessions: () =>
    request<import("./types").FinalizeReadyResult>("/api/inbox/finalize-ready", { method: "POST" }),
  // Full automatic identify pass (match → prune <1% → smooth → cluster leftovers) under the
  // CURRENT review constraints — the review panel's 重新识别 button.
  identifySession: (sessionId: string) =>
    request<IdentifySessionResult>(`/api/sessions/${sessionId}/identify`, { method: "POST" }),
  setSessionParticipant: (sessionId: string, person_id: string, status: ParticipantStatus) =>
    request<{
      person_id: string;
      display_name: string;
      status: ParticipantStatus;
      cascade?: ParticipantCascade;
      summary_enqueued?: boolean;
    }>(`/api/sessions/${sessionId}/participants`, { method: "POST", body: JSON.stringify({ person_id, status }) }),
  notPerson: (body: { session_id: string; segment_ids: string[]; person_id: string; note?: string | null }) =>
    request<{ recorded: number }>("/api/identity/not-person", { method: "POST", body: JSON.stringify(body) }),
  confirmIdentityCandidate: (body: { session_id: string; action: "known_person" | "new_person" | "noise" | "unknown"; person_id?: string | null; display_name?: string | null; segment_ids?: string[] }) =>
    request<{ accepted: boolean; action: string; person_id: string; labeled: number }>("/api/identity/confirm-candidate", { method: "POST", body: JSON.stringify(body) }),
  // settings (model/runtime overrides; take effect on the next run)
  settings: () => request<Settings>("/api/settings"),
  updateSettings: (body: Partial<Settings>) =>
    request<Settings>("/api/settings", { method: "PUT", body: JSON.stringify(body) }),
  // read-only llm (daily rollup)
  dailyLlm: (day: string) => request<DailyLlmResult>(`/api/llm/days/${day}`),
  // 观点 (per-session viewpoint workspace): the editable transcript/prompt/result single source
  // of truth. Every step is manual — edit segment text, (re)generate, edit the result, publish.
  viewpoint: (id: string) => request<ViewpointState>(`/api/sessions/${id}/viewpoint`),
  // Edit a transcript turn's text in place (makes the generated 观点 stale).
  editSegmentText: (id: string, text: string) =>
    request<{ segment_id: string; text: string }>(`/api/transcripts/segments/${id}`, { method: "PATCH", body: JSON.stringify({ text }) }),
  // Enqueue (re)generation of the session's 观点; poll viewpoint() until generating flips false.
  generateViewpoint: (id: string) =>
    request<{ enqueued: boolean; session_id: string }>(`/api/sessions/${id}/viewpoint/generate`, { method: "POST" }),
  // Save a hand-edited 观点 document; 400 (with a validation message) when refs/clusters are bad.
  editViewpoint: (id: string, content: ViewpointContent) =>
    request<ViewpointState>(`/api/sessions/${id}/viewpoint`, { method: "PUT", body: JSON.stringify({ content }) }),
  // Discard the manual edits, reverting to the generated baseline.
  clearViewpointEdit: (id: string) =>
    request<ViewpointState>(`/api/sessions/${id}/viewpoint/edit`, { method: "DELETE" }),
  // Confirm + write the effective 观点 to Obsidian; 409 when nothing has been generated yet.
  publishViewpoint: (id: string) =>
    request<{ note_path: string; published_at: string }>(`/api/sessions/${id}/viewpoint/publish`, { method: "POST" }),
  // The global 观点 prompt template + its built-in default.
  getSessionPrompt: () => request<{ template: string; default: string }>("/api/prompts/session_viewpoint"),
  setSessionPrompt: (template: string) =>
    request<{ template: string; default: string }>("/api/prompts/session_viewpoint", { method: "PUT", body: JSON.stringify({ template }) }),
  // Per-session prompt override (null clears it, falling back to the global default).
  setSessionPromptOverride: (id: string, template: string | null) =>
    request<ViewpointPrompt>(`/api/sessions/${id}/viewpoint/prompt`, { method: "PUT", body: JSON.stringify({ template }) }),
  audioUrl: (segmentId: string) => `/api/audio/segments/${segmentId}`,
  devices: () =>
    request<{ sources: import("./types").ImportSource[]; auto_ingest?: import("./types").AutoIngestStatus | null }>("/api/devices"),
  autoIngestStatus: () => request<import("./types").AutoIngestStatus>("/api/devices/auto-ingest"),
  setAutoIngest: (enabled: boolean) =>
    request<import("./types").AutoIngestStatus>("/api/devices/auto-ingest", { method: "POST", body: JSON.stringify({ enabled }) }),
  scanDevicesNow: () =>
    request<import("./types").AutoIngestStatus>("/api/devices/auto-ingest/scan-now", { method: "POST" }),
};
