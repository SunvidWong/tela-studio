// 後端 /api/v1 domain schema 型別（對齊 integration branch 實際 FastAPI/Pydantic 模型）。
// 這裡只描述後端實際回傳／接受的 snake_case 形狀；前端畫面用的 view model 仍在 types.ts。

export type BackendAudioPolicy = 'native' | 'native_music_off' | 'external_dub';

export interface ApiErrorBody {
  code?: string;
  message?: string;
  details?: Record<string, unknown>;
  request_id?: string;
}

/* ── 系統 ─────────────────────────────────────────────────── */

export interface HealthResponse {
  status: string;
}

export interface HostResponse {
  system: string;
  machine: string;
  python: string;
}

export interface EngineHealth {
  ok: boolean;
  status: string;
  error: string | null;
  detail: Record<string, unknown>;
  latency: number | null;
}

export interface EngineCapability {
  engine: string;
  features: Record<string, string>;
  sync_render?: string;
  async_render?: string;
  progress?: string;
  cancel?: string;
  verified?: boolean;
  notes?: string[];
  error?: string | null;
}

export interface EngineInfo {
  id: string;
  type: string;
  enabled: boolean;
  provisional: boolean;
  note: string;
  health: EngineHealth;
  capability: EngineCapability | null;
  probe_status: string;
  checked_at: number | null;
}

export interface FreeEngineResult {
  engine: string;
  ok: boolean;
  freed_mb: number | null;
  error: string | null;
  freed_at: number;
}

/* ── 系列 / 集數 / 劇本分鏡 ──────────────────────────────── */

export interface SeriesOut {
  id: string;
  name: string | null;
  width: number;
  height: number;
  aspect: string;
  frame_count: number;
  fps: number;
  duration_seconds: number;
  audio_policy: BackendAudioPolicy;
  style_lora: string | null;
  rule_set_version: string;
  sampling_preset: string;
  segment_count: number;
  characters: string[];
  version: number;
  created_at: string | null;
  updated_at: string | null;
}

export interface SeriesCreateBody {
  id?: string | null;
  name: string;
  width?: number | null;
  height?: number | null;
  aspect?: '16:9' | '9:16' | null;
  frame_count?: number;
  fps?: number;
  audio_policy?: BackendAudioPolicy;
  style_lora?: string | null;
  rule_set_version?: string;
  sampling_preset?: string;
  segment_count?: number;
  characters?: string[];
}

export interface SeriesUpdateBody {
  expected_version: number;
  name?: string | null;
  width?: number | null;
  height?: number | null;
  aspect?: '16:9' | '9:16' | null;
  frame_count?: number | null;
  fps?: number | null;
  audio_policy?: BackendAudioPolicy | null;
  style_lora?: string | null;
  rule_set_version?: string | null;
  sampling_preset?: string | null;
  segment_count?: number | null;
  characters?: string[] | null;
}

export interface AudioPolicyUpdateBody {
  expected_version: number;
  audio_policy: BackendAudioPolicy;
}

export interface EpisodeSummaryOut {
  id: string;
  series_id: string;
  number: number | null;
  title: string | null;
  status: string | null;
  priority: number;
  target_sentences: string[];
  current_script_version: number;
  created_at: string | null;
}

export interface ShotOut {
  id: string;
  episode_id: string;
  position: number | null;
  mode: string;
  status: string | null;
  characters: string[];
  storyboard: SegmentOut | null;
}

export interface EpisodeOut extends EpisodeSummaryOut {
  shots: ShotOut[];
}

export interface EpisodeCreateBody {
  id?: string | null;
  number?: number | null;
  title?: string | null;
  target_sentences?: string[];
  segment_count?: number | null;
  priority?: number;
}

export interface BeatOut {
  order: number;
  start_frame: number;
  end_frame: number;
  characters: string[];
  action_camera_zh: string;
  dialogue_en: string;
  speaker: string | null;
  translation_zh: string;
  shot_id?: string | null;
}

export interface SegmentOut {
  shot_id: string;
  order: number;
  beats: BeatOut[];
}

export interface StoryboardIn {
  target_sentences: string[];
  segments: SegmentOut[];
}

export interface ProblemOut {
  code: string;
  path: string;
  message: string;
  severity: 'error' | 'warning';
}

export interface ValidationResultOut {
  valid: boolean;
  problems: ProblemOut[];
  rule_set_version: string;
  frame_count: number;
  fps: number;
  duration_seconds: number;
  error_count: number;
  warning_count: number;
}

export interface ScriptWriteBody {
  expected_version: number;
  source: 'manual' | 'generated' | 'imported';
  script: StoryboardIn;
}

export interface ScriptValidateBody {
  script: StoryboardIn;
  rule_set_version?: string | null;
}

export interface GenerateScriptBody {
  expected_version: number;
  outline: string;
  target_sentences: string[];
  characters?: string[] | null;
  scenes?: string[];
}

export interface ScriptVersionOut {
  episode_id: string;
  version: number;
  source: string;
  script: StoryboardIn;
  validation: ValidationResultOut | null;
  generator: string | null;
  model: string | null;
  author_agent: string | null;
  created_at: string | null;
}

export interface GenerateAttemptOut {
  attempt: number;
  ok: boolean;
  problem_codes: string[];
}

export interface GenerateAcceptedOut extends ScriptVersionOut {
  status: 'accepted';
  attempts: GenerateAttemptOut[];
}

export interface ScriptVersionSummaryOut {
  episode_id: string;
  version: number;
  source: string;
  valid: boolean;
  target_sentences: string[];
  segment_count: number;
  generator: string | null;
  model: string | null;
  author_agent: string | null;
  created_at: string | null;
}

export interface DiffChangeOut {
  path: string;
  op: 'add' | 'remove' | 'replace';
  before: unknown;
  after: unknown;
}

export interface DiffResponseOut {
  episode_id: string;
  from_version: number;
  to_version: number;
  identical: boolean;
  changes: DiffChangeOut[];
}

export interface RuleSetOut {
  version: string;
  default_frame_count: number;
  default_fps: number;
  beats_per_segment: number;
  max_dialogue_per_segment: number;
  min_target_occurrences: number;
  dedupe_across_series: boolean;
  require_character_presence: boolean;
  required_skill_version: string;
  banned_terms: Record<string, string[]>;
}

/* ── 提示詞工單 ─────────────────────────────────────────── */

export interface PromptTaskPayload {
  schema_version?: number;
  task_type?: string;
  series_id?: string;
  episode_id?: string;
  shot_id?: string;
  shot_position?: number | null;
  mode?: string;
  frame_count?: number;
  fps?: number;
  seconds?: number;
  timeline?: Record<string, unknown>;
  beats?: BeatOut[];
  characters?: string[];
  scenes?: string[];
  audio_policy?: BackendAudioPolicy;
  script_version?: number;
  first_frame_description?: string | null;
  rules?: {
    required_source?: string;
    required_skill_version?: string;
    trigger?: string;
    fields?: string[];
    timeline_end_frame?: number;
    timeline_end_seconds?: number;
    max_dialogue_per_segment?: number;
    audio_policy?: BackendAudioPolicy;
    music_instruction?: string;
  };
  provenance?: Record<string, unknown>;
  validation?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface PromptTaskOut {
  id: string;
  shot_id: string;
  episode_id: string;
  type: string;
  status: string;
  expected_version: number;
  prompt: string | null;
  source: string | null;
  skill_version: string | null;
  nonce: string | null;
  signature: string | null;
  author_agent: string | null;
  provider: string | null;
  model: string | null;
  request_id: string | null;
  validation: Record<string, unknown> | null;
  payload: PromptTaskPayload | null;
  lease_expires_at: number | null;
  created_at: string | null;
}

export interface PromptTaskCreateBody {
  type?: 'video' | 'first_frame';
  shot_ids?: string[] | null;
  expected_script_version?: number | null;
}

export interface PromptTaskCreateResponse {
  episode_id: string;
  script_version: number;
  type: string;
  count: number;
  tasks: PromptTaskOut[];
}

export interface PromptTaskListResponse {
  episode_id: string;
  count: number;
  tasks: PromptTaskOut[];
}

export interface ClaimResponse {
  lease_token: string;
  expires_at: number;
  expected_version: number;
  nonce: string;
  signature: string;
}

export interface LeaseResponse {
  lease_token: string;
  expires_at: number;
}

export interface PromptHeartbeatBody {
  lease_token: string;
}

export interface PromptSubmissionBody {
  lease_token: string;
  expected_version: number;
  source: 'h3-prompt-writing';
  skill_version: string;
  nonce: string;
  signature: string;
  prompt: string;
  provider?: string | null;
  model?: string | null;
}

/* ── 審核中心 ───────────────────────────────────────────── */

export type ReviewGate = 'Q0' | 'Q1' | 'Q1a' | 'Q2' | 'Q3';
export type SubjectType = 'prompt' | 'render' | 'cut';
export type ReviewVerdict = 'pass' | 'fail' | 'unsure' | 'pass-flagged';
export type ReviewStatus = 'pending' | 'decided' | 'shadow' | 'superseded';
export type ReviewMode = 'manual' | 'auto' | 'vlm_shadow';
export type CheckStatus = 'pass' | 'fail' | 'unsure';

export interface CheckItemOut {
  name: string;
  status: CheckStatus;
  measured?: unknown;
  threshold?: unknown;
  message?: string;
}

export interface ReviewRecordOut {
  id: string;
  subject_type: SubjectType;
  subject_id: string;
  expected_version: number;
  gate: ReviewGate;
  status: ReviewStatus;
  mode: ReviewMode;
  authoritative: boolean;
  verdict: ReviewVerdict | null;
  reason_code: string | null;
  tags: string[];
  notes: string | null;
  confidence: number | null;
  evidence: Record<string, unknown>;
  reviewer: string | null;
  agent_name: string | null;
  model_name: string | null;
  series_id: string | null;
  contact_sheet_url: string | null;
  supersedes_id: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface ReviewQueueFilters {
  subject_type?: SubjectType;
  gate?: ReviewGate;
  status?: ReviewStatus;
}

export interface VerdictBody {
  expected_version: number;
  verdict: ReviewVerdict;
  subject_type?: SubjectType;
  subject_id?: string;
  gate?: ReviewGate;
  reason_code?: string | null;
  tags?: string[];
  notes?: string | null;
  confidence?: number | null;
  evidence?: Record<string, unknown>;
  reviewer: string;
  agent_name?: string | null;
  model_name?: string | null;
}

export interface VlmCheckResultOut {
  name: string;
  verdict: CheckStatus;
  reason: string | null;
  reason_code: string | null;
  timecode: string | null;
  evidence: Record<string, unknown>;
  confidence: number | null;
}

export interface VlmReviewResultOut {
  provider: string;
  model: string;
  request_id: string;
  checks: VlmCheckResultOut[];
  confidence: number | null;
  summary: string | null;
  suggested_verdict: ReviewVerdict | null;
  shadow: boolean;
  authoritative: boolean;
  review_id: string | null;
}

export interface VlmReviewBody {
  provider?: string | null;
  model?: string | null;
  checklist?: string[] | null;
  frames?: string[];
  context?: Record<string, unknown>;
}

export interface AuditGateSummaryOut {
  total: number;
  by_status: Record<string, number>;
  verdicts: Record<string, number>;
  shadow_suggestions: Record<string, number>;
}

export interface AuditReviewOut {
  id: string;
  subject_type: SubjectType;
  subject_id: string;
  expected_version: number;
  gate: ReviewGate;
  status: ReviewStatus;
  mode: ReviewMode;
  authoritative: boolean;
  verdict: ReviewVerdict | null;
  reason_code: string | null;
  tags: string[];
  reviewer: string | null;
  agent_name: string | null;
  model_name: string | null;
  confidence: number | null;
  contact_sheet_url: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface AuditReportOut {
  episode_id: string;
  series_id: string;
  episode_status: string | null;
  generated_at: string;
  total_reviews: number;
  pending_review_ids: string[];
  by_status: Record<string, number>;
  by_mode: Record<string, number>;
  by_verdict: Record<string, number>;
  shadow_by_verdict: Record<string, number>;
  gates: Record<ReviewGate, AuditGateSummaryOut>;
  cuts: { id: string; version: number; status: string; approved_by: string | null; created_at: string | null }[];
  q3: {
    latest_cut_id: string | null;
    latest_cut_version: number | null;
    approved: boolean;
    delivery_blocked: boolean;
  };
  reviews: AuditReviewOut[];
}

/* ── 生成任務 / 引擎 / 模型路由 ─────────────────────────── */

export type BackendJobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'parked' | 'cancelled';

export interface LoraSpecBody {
  name: string;
  weight: number;
}

export interface GpuSpecBody {
  vram_mb?: number | null;
  mode?: 'shared' | 'exclusive';
  preemptible?: boolean;
  require_immediate?: boolean;
}

export interface ShotRenderBody {
  type?: 'first_frame' | 'video';
  engine?: string;
  prompt?: string | null;
  seed?: number | null;
  frames?: number | null;
  fps?: number | null;
  checkpoint?: string | null;
  lora?: LoraSpecBody[];
  sampling?: Record<string, unknown>;
  refs?: string[];
  audio?: 'generate' | 'none' | 'path' | null;
  audio_path?: string | null;
  provider?: string | null;
  model?: string | null;
  priority?: number;
  gpu?: GpuSpecBody | null;
}

export type RetakeBody = Omit<ShotRenderBody, 'type' | 'engine'> & {
  engine?: string | null;
  type?: 'first_frame' | 'video' | null;
  base_render_id?: string | null;
};

export interface FreeRenderBody extends ShotRenderBody {
  type?: 'first_frame' | 'video';
  prompt: string;
}

export interface JobCancelBody {
  expected_version?: number | null;
}

export interface JobPatchBody {
  priority?: number;
  expected_version?: number | null;
}

export interface RenderResponse {
  id: string;
  job_id: string;
  status: string;
  type: string;
  render_id: string;
  render_type: 'first_frame' | 'video' | string;
  render_version: number | null;
  shot_id: string | null;
  series_id: string | null;
  seed: number | null;
  priority: number;
  is_redo: boolean;
  version: number;
  gpu: {
    vram_mb: number | null;
    mode: string;
    preemptible: boolean;
    admitted: boolean;
    reason: string | null;
  };
  events: string;
  superseded?: string[];
}

export interface RenderOut {
  id: string;
  shot_id: string | null;
  series_id: string | null;
  type: 'first_frame' | 'video' | string;
  version: number;
  job_id: string | null;
  prompt: string | null;
  seed: number | null;
  frames: number | null;
  fps: number | null;
  engine: string | null;
  engine_version: string | null;
  checkpoint: string | null;
  lora: LoraSpecBody[];
  sampling: Record<string, unknown>;
  refs: string[];
  provider: string | null;
  model: string | null;
  audio_mode: string | null;
  audio_path: string | null;
  status: string;
  stale: boolean;
  stale_reason: string | null;
  superseded_by: string | null;
  output_path: string | null;
  engine_sidecar_path: string | null;
  sidecar_path: string | null;
  elapsed: number | null;
  error: string | null;
  created_at: string | null;
  updated_at: string | null;
  finished_at: string | null;
  sidecar_exists?: boolean;
  output_exists?: boolean;
}

export interface JobEventOut {
  cursor: number;
  type: string;
  payload: Record<string, unknown>;
  created_at: string | null;
}

export interface JobGpuInfo {
  vram_mb: number | null;
  mode: string;
  preemptible: boolean;
}

export interface JobRecord {
  id: string;
  type: string;
  target: string | null;
  priority: number;
  status: BackendJobStatus | string;
  retry_count?: number;
  error?: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  series_id: string | null;
  kind?: string;
  version?: number;
  attempts?: number;
  max_attempts?: number;
  is_redo?: boolean;
  consecutive_failures?: number;
  cancel_requested?: boolean;
  last_error?: string | null;
  gpu?: JobGpuInfo;
  engine?: string | null;
  render_id?: string | null;
  shot_id?: string | null;
  render_type?: string | null;
  result?: Record<string, unknown> | null;
  render?: RenderOut | null;
  render_status?: string | null;
  render_version?: number | null;
  render_stale?: boolean | null;
  events?: JobEventOut[];
  cancel_requested_state?: boolean;
}

export interface ProviderInfo {
  id: string;
  kind: string;
  local: boolean;
  enabled: boolean;
  models: string[];
  ok: boolean;
  error: string | null;
}

export interface ProviderModelsResponse {
  provider: string;
  ok: boolean;
  models: string[];
  count: number;
  error: string | null;
}

export interface ProviderTestResponse {
  provider: string;
  ok: boolean;
  latency_ms: number;
  error: string | null;
  tested_at: number;
}

export interface RouteTargetOut {
  provider: string;
  model: string;
  snapshot?: string | null;
  price?: Record<string, number> | null;
}

export interface RouteBudgetOut {
  per_episode: number | null;
  per_day: number | null;
  per_call: number | null;
}

export interface RouteOut {
  task: string;
  targets: RouteTargetOut[];
  local_only: boolean;
  budget: RouteBudgetOut;
  timeout: number | null;
  version: number;
  updated_by: string | null;
  updated_at: string | null;
}

export interface RouteBodyIn {
  targets: RouteTargetOut[];
  local_only: boolean;
  budget?: RouteBudgetOut;
  timeout?: number | null;
  expected_version?: number | null;
}

export interface ModelRoutePatchBody extends RouteBodyIn {
  task: string;
}

export interface UsageTotals {
  records: number;
  input_tokens: number;
  output_tokens: number;
  seconds: number;
  cost_microcredits: number;
  settled_records: number;
  pending_records: number;
}

export interface UsageItemOut {
  call_id: string;
  task: string;
  provider: string;
  model: string;
  model_snapshot: string | null;
  request_id: string | null;
  episode: string | null;
  series_id: string | null;
  day: string | null;
  status: string;
  usage: Record<string, unknown> | null;
  estimate: Record<string, unknown> | null;
  estimated_cost_microcredits: number | null;
  actual_cost_microcredits: number | null;
  cost_microcredits: number;
  cost: number;
  data_types: string[];
  content_hash: string | null;
  latency_ms: number | null;
  created_at: string | null;
}

export interface UsageResponse {
  source: string;
  mirrored_table: string;
  mirrored: number;
  filters: {
    provider: string | null;
    task: string | null;
    episode: string | null;
    status: string | null;
  };
  count: number;
  totals: UsageTotals;
  items: UsageItemOut[];
}

export interface UsageFilters {
  provider?: string;
  task?: string;
  episode?: string;
  status?: string;
}

/* ── 事件 SSE ───────────────────────────────────────────── */

export interface EventItemOut {
  cursor: number;
  id?: number;
  type: string;
  target: string;
  payload: Record<string, unknown>;
  series_id?: string | null;
  created_at?: string | null;
}

/* ── 剪輯時間線 / 交付（Delivery API） ───────────────────── */

export type BackendTrackType = 'native' | 'dialogue' | 'music' | 'sfx';

export interface TrackRefOut {
  type: BackendTrackType;
  asset_id: string;
  version: number | string;
  path?: string | null;
  meta?: Record<string, unknown>;
}

export interface TrackInputBody {
  type: BackendTrackType;
  asset_id: string;
  version: number | string;
  path?: string | null;
  meta?: Record<string, unknown>;
}

export interface ClipEditOut {
  render_id?: string;
  trim_head_frames?: number;
  trim_tail_frames?: number;
  fade_in_frames?: number;
  fade_out_frames?: number;
  has_audio?: boolean | null;
  volume_db?: number;
  total_frames?: number | null;
  speed?: number;
  preserve_pitch?: boolean;
}

export interface ClipEditBody {
  render_id: string;
  trim_head_frames?: number;
  trim_tail_frames?: number;
  fade_in_frames?: number;
  fade_out_frames?: number;
  has_audio?: boolean | null;
  volume_db?: number;
  total_frames?: number | null;
  speed?: number;
  preserve_pitch?: boolean;
}

export interface BookendBody {
  kind: 'intro' | 'outro';
  path: string;
  duration_sec: number;
  has_audio?: boolean;
  fade_in_sec?: number;
  fade_out_sec?: number;
}

export interface CutTimelineOut {
  clips?: Record<string, ClipEditOut>;
  intro?: BookendBody | null;
  outro?: BookendBody | null;
  [key: string]: unknown;
}

export interface CutOut {
  id: string;
  episode_id: string;
  series_id: string | null;
  render_ids: string[];
  tracks: TrackRefOut[];
  tracks_fingerprint: string;
  version: number;
  status: string;
  approved_by: string | null;
  approved_at: string | null;
  stale: boolean;
  stale_reason: string | null;
  timeline: CutTimelineOut;
  note: string | null;
  created_by: string | null;
  author_agent: string | null;
  author_model: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface CutListOut {
  episode_id: string;
  series_id: string | null;
  count: number;
  cuts: CutOut[];
  latest_cut_id: string | null;
  latest_frozen_id: string | null;
}

export interface CutCreateBody {
  render_ids?: string[];
  tracks?: TrackInputBody[] | null;
  clips?: ClipEditBody[] | null;
  intro?: BookendBody | null;
  outro?: BookendBody | null;
  note?: string | null;
}

export interface CutPatchBody {
  expected_version: number;
  render_ids?: string[];
  tracks?: TrackInputBody[] | null;
  clips?: ClipEditBody[] | null;
  intro?: BookendBody | null;
  outro?: BookendBody | null;
  note?: string | null;
}

export interface CutApproveBody {
  expected_version: number;
  note?: string | null;
}

export interface ImpactBody {
  change_type: 'first_frame' | 'render' | 'track';
  id?: string | null;
  target_id?: string | null;
  render_id?: string | null;
  shot_id?: string | null;
  asset_id?: string | null;
  track_type?: BackendTrackType | null;
  version?: number | string | null;
}

export interface ImpactClipOut {
  render_id: string;
  index: number;
  shot_id: string | null;
  path: string | null;
  action: string;
  trim?: Record<string, unknown>;
}

export interface ImpactAudioOut {
  track_type: BackendTrackType | string;
  asset_id: string;
  version: number | string;
  action: string;
}

export interface ImpactOut {
  cut_id: string;
  episode_id: string;
  cut_version: number;
  cut_status: string;
  change_type: string;
  target_id: string | null;
  track_type: string | null;
  version: number | string | null;
  clips: ImpactClipOut[];
  subtitles: Array<Record<string, unknown>>;
  audio: ImpactAudioOut[];
  assemble: {
    required: boolean;
    cut_id: string;
    cut_version: number;
    reason: string | null;
    actions: string[];
  };
  final: { required: boolean; variants: string[]; reason: string | null };
  requires_cut_update: boolean;
  requires_new_cut_version: boolean;
  executed: boolean;
  dry_run: boolean;
  summary: {
    clips: number;
    subtitles: number;
    audio: number;
    assemble_required: boolean;
    final_required: boolean;
    matched: number;
  };
  reasons: string[];
}

export interface StaleCutOut {
  cut_id: string;
  version: number;
  status?: string;
  stale?: boolean;
  stale_reason?: string;
}

export interface EpisodeTracksOut {
  episode_id: string;
  series_id: string | null;
  audio_policy: BackendAudioPolicy;
  tracks: TrackRefOut[];
  tracks_fingerprint: string;
  version: number;
  source: string;
  updated_by: string | null;
  updated_at: string | null;
  stale_cuts?: StaleCutOut[];
  updated_drafts?: { cut_id: string; version: number }[];
}

export interface TracksPatchBody {
  expected_version: number;
  tracks: TrackInputBody[];
  note?: string | null;
}

export interface AssembleBody {
  cut_id?: string | null;
  execute?: boolean;
  retry_job_id?: string | null;
  required_tracks?: BackendTrackType[] | null;
  priority?: number;
}

export interface AssembleOut {
  job_id: string;
  job: Record<string, unknown> | null;
  status: string;
  episode_id: string;
  series_id: string | null;
  cut_id: string;
  cut_version: number;
  audio_policy: BackendAudioPolicy;
  required_tracks: string[];
  tracks: Array<Record<string, unknown>>;
  tracks_fingerprint: string;
  empty_tracks: boolean;
  timeline: Record<string, unknown>;
  placements: Array<Record<string, unknown>>;
  clips: Array<Record<string, unknown>>;
  output: {
    path: string;
    video_cut_path: string;
    mix_path: string | null;
    stems_dir: string | null;
    workspace: string;
    placeholder: boolean;
  };
  plan: Record<string, unknown>;
  artifact: {
    artifact_id: string;
    url: string;
    path: string;
    kind: string;
    version: number;
    sha256: string;
    placeholder: boolean;
  };
  executed: boolean;
  retry_count: number;
  warnings: string[];
  events: { type: string; cursor: number }[];
  created_at: string;
}

export interface SubtitlesBody {
  cut_id?: string | null;
  retime?: boolean;
  beats?: Array<Record<string, unknown>> | null;
  lines?: Array<Record<string, unknown>> | null;
  script?: Record<string, unknown> | Array<Record<string, unknown>> | null;
  transcript?: Array<Record<string, unknown>> | Record<string, unknown> | null;
  language?: string;
  fps?: number | null;
  burn_in?: Record<string, unknown> | boolean | null;
  orientation?: 'landscape' | 'portrait';
  safe_area?: Record<string, unknown> | null;
  font_family?: string;
  font_size?: number | null;
  highlight_color?: string;
  target_sentences?: string[] | null;
  match_threshold?: number;
  snap_to_frame?: boolean;
  audio_path?: string | null;
}

export interface SubtitleCueOut {
  index: number;
  start_sec: number;
  end_sec: number;
  text: string;
  segment_id?: string | null;
  speaker?: string | null;
  meta?: Record<string, unknown>;
}

export interface SubtitleArtifactOut {
  artifact_id: string;
  url: string;
  path: string;
  sha256: string;
  size_bytes: number;
  version: number;
}

export interface SubtitlesOut {
  episode_id: string;
  series_id: string | null;
  cut_id: string | null;
  cut_version: number;
  version: number;
  cues: SubtitleCueOut[];
  count: number;
  target_indices: number[];
  retime: boolean;
  snap_to_frame: boolean;
  fps: number;
  total_duration_sec: number;
  timeline: Record<string, unknown> | null;
  srt: SubtitleArtifactOut;
  ass: SubtitleArtifactOut;
  burn_in: Record<string, unknown>;
  whisper: Record<string, unknown>;
  language: string;
  beats_origin: string;
  warnings: string[];
}

export interface DialogueCheckBody {
  cut_id?: string | null;
  retime?: boolean;
  beats?: Array<Record<string, unknown>> | null;
  lines?: Array<Record<string, unknown>> | null;
  script?: Record<string, unknown> | Array<Record<string, unknown>> | null;
  transcript?: Array<Record<string, unknown>> | Record<string, unknown> | null;
  audio_path?: string | null;
  match_threshold?: number;
  lookahead?: number;
  record?: boolean;
  language?: string;
}

export interface DialogueFlagOut {
  type: string;
  severity?: string;
  auto_reject?: boolean;
  script_index?: number | null;
  text?: string | null;
  transcript_text?: string | null;
  message?: string;
  expected_count?: number;
  actual_count?: number;
  suggested_clip?: {
    start_sec: number;
    end_sec: number;
    segment_id: string | null;
    source?: string;
  };
  [key: string]: unknown;
}

export interface DialogueCheckOut {
  episode_id: string;
  series_id: string | null;
  cut_id: string | null;
  cut_version: number | null;
  passed: boolean;
  verdict: string;
  auto_reject: boolean;
  rejection_reason: string | null;
  flags: DialogueFlagOut[];
  suggested_clips: Array<Record<string, unknown>>;
  summary: Record<string, unknown>;
  match_threshold: number;
  script_lines: Array<Record<string, unknown>>;
  transcript: Array<Record<string, unknown>>;
  whisper: Record<string, unknown>;
  note: string;
  version: number | null;
  artifact: {
    artifact_id: string;
    url: string;
    path: string;
    sha256: string;
    size_bytes: number;
    version: number;
  } | null;
}

export interface DeliverBody {
  cut_id?: string | null;
  note?: string | null;
}

export interface DeliveryGateOut {
  gate: string;
  passed: boolean;
  detail: Record<string, unknown>;
}

export interface DeliverableFileOut {
  path: string;
  relative: string;
  sha256?: string | null;
  size_bytes?: number | null;
  placeholder?: boolean;
  artifact_id?: string;
  url?: string;
  source_artifact_id?: string;
  [key: string]: unknown;
}

export interface DeliverOut {
  delivery_id: string;
  episode_id: string;
  series_id: string | null;
  version: number;
  idempotent_replay: boolean;
  created_at: string;
  created_by: string | null;
  audio_policy: BackendAudioPolicy;
  cut: Record<string, unknown>;
  gates: DeliveryGateOut[];
  review: Record<string, unknown>;
  license: Record<string, unknown>;
  subtitles: Record<string, unknown>;
  deliverables: {
    full_subs: DeliverableFileOut;
    full_nosubs: DeliverableFileOut;
    srt: DeliverableFileOut;
    ass: DeliverableFileOut;
    stems: DeliverableFileOut[];
    audit_report: DeliverableFileOut;
    manifest: DeliverableFileOut;
    checksums: DeliverableFileOut;
    [key: string]: unknown;
  };
  checksums: { algorithm: string; files: Record<string, string>; path?: string };
  manifest: Record<string, unknown>;
  audit_report: Record<string, unknown>;
  events: Array<{ type: string; cursor: number }>;
}

export interface ResolveExportOut {
  episode_id: string;
  series_id: string | null;
  cut_id: string;
  cut_version: number;
  format: 'fcpxml' | 'edl' | string;
  version: number;
  cached: boolean;
  path: string;
  url: string;
  sha256: string;
  size_bytes: number;
  content: string;
  validation: {
    passed: boolean;
    format: string;
    checks: Array<{ name: string; passed: boolean; detail?: unknown }>;
  };
  relink: {
    artifact_id: string | null;
    url: string | null;
    path: string | null;
    sha256: string | null;
    media: Array<Record<string, unknown>>;
    missing: number;
  };
  checksum_manifest: {
    artifact_id: string | null;
    url: string | null;
    path: string | null;
    sha256: string | null;
    algorithm: string;
    files: Record<string, string>;
  };
  timeline: {
    fps: number;
    total_frames: number;
    total_duration_sec: number;
    clips: Array<{
      name: string;
      path: string;
      offset_frames: number;
      effective_frames: number;
    }>;
    tracks: Array<{
      track_type: string;
      asset_id: string;
      version: number | string;
      path: string;
    }>;
  };
  resolve_bridge: {
    status: string;
    note: string;
    script?: string;
    script_exists?: boolean;
    installed?: boolean;
    install_dir?: string | null;
    verified?: boolean;
    last_receipt?: {
      artifact_id: string;
      url: string;
      path: string | null;
      status: string;
      ok: boolean;
      project?: Record<string, unknown> | null;
      timeline?: Record<string, unknown> | null;
      generated_at?: string | null;
    } | null;
    [key: string]: unknown;
  };
  generated_at: string | null;
}

export interface ArtifactOut {
  id: string;
  episode_id: string;
  series_id: string | null;
  cut_id: string | null;
  cut_version: number | null;
  kind: string;
  version: number;
  path: string | null;
  sha256: string | null;
  size_bytes: number | null;
  metadata: Record<string, unknown>;
  created_by: string | null;
  created_at: string | null;
  url?: string;
  download_url?: string;
}

export interface ArtifactListOut {
  episode_id: string;
  count: number;
  artifacts: ArtifactOut[];
}

/* ── 音樂與音效（Audio API） ─────────────────────────────── */

export type AudioLicenseStatus = 'unverified' | 'verified' | 'rejected' | 'pending';

export interface AudioAssetOut {
  id: string;
  type: string;
  version: number;
  path: string | null;
  sha256: string | null;
  license_status: AudioLicenseStatus | string;
  status: string | null;
  voice_id: string | null;
  voice_ids: string[];
  series_id: string | null;
  episode_id: string | null;
  shot_id: string | null;
  provider: string | null;
  model: string | null;
  model_snapshot: string | null;
  source_request_id: string | null;
  prompt: string | null;
  lyrics: string | null;
  language: string | null;
  duration_sec: number | null;
  lufs: number | null;
  true_peak_db: number | null;
  metadata: Record<string, unknown>;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  stale_at: string | null;
  deliverable: boolean;
  delivery_reasons: string[];
}

export interface AudioGenerationOut {
  id: string;
  kind: string;
  status: string;
  episode_id: string | null;
  series_id: string | null;
  provider: string | null;
  model: string | null;
  model_snapshot: string | null;
  request_id: string | null;
  route: string | null;
  asset_id: string | null;
  asset: AudioAssetOut | null;
  license_status: string | null;
  deliverable: boolean;
  delivery_reasons: string[];
  request: Record<string, unknown>;
  result: Record<string, unknown> | null;
  error: string | null;
  created_by: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string | null;
}

export interface MusicGenerateBody {
  prompt: string;
  style?: string | null;
  lyrics?: string | null;
  bpm?: number | null;
  duration_sec?: number;
  instrumental?: boolean;
  provider?: string | null;
  route?: string | null;
  language?: string | null;
  episode_id?: string | null;
  title?: string | null;
}

export type SfxGenerateBody = MusicGenerateBody;

export interface MusicSelectBody {
  asset_id: string;
  track_type?: 'music' | 'sfx';
  meta?: Record<string, unknown>;
}

export interface MusicSelectOut {
  id: string;
  episode_id: string;
  asset_id: string;
  track_type: string;
  cut_id: string;
  cut_version: number;
  cut_status: string;
  tracks: TrackRefOut[];
  previous_tracks: TrackRefOut[];
  license_status: string;
  deliverable: boolean;
  delivery_reasons: string[];
  warnings: string[];
  created_by: string | null;
  created_at: string;
}

export interface AudioDeliveryGateOut {
  ok: boolean;
  episode_id: string | null;
  checked: number;
  allowed: string[];
  blocked: Array<{ asset_id: string | null; reasons: string[] }>;
}

export interface DialogueStrategyBody {
  episode_id?: string | null;
  audio_policy?: string | null;
  whisper_issues?: unknown;
  retries?: number;
  external_audio_path?: string | null;
}

export interface DialogueStrategyOut {
  audio_policy: string;
  default_policy: string;
  retries: number;
  min_retries_before_replace: number;
  should_replace: boolean;
  recommended_action: string;
  tela_audio_args: string[] | string | null;
  reason: string;
}

/* ── 配音與聲音 / 審批（Voices / Dubbing / Approvals） ─────── */

export interface VoiceConsentOut {
  hash: string | null;
  scope: string[];
  signed_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
}

export interface VoiceConsentValidity {
  valid: boolean;
  reasons: string[];
}

export interface VoiceOut {
  id: string;
  name: string;
  role: string | null;
  language: string;
  description: string | null;
  style: string | null;
  tags: string[];
  ref_audio_path: string | null;
  provider: string | null;
  model: string | null;
  model_snapshot: string | null;
  status: string | null;
  clone_status: string | null;
  consent: VoiceConsentOut;
  consent_valid: { dubbing: VoiceConsentValidity; clone: VoiceConsentValidity };
  voice_design: Record<string, unknown>;
  metadata: Record<string, unknown>;
  version: number;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface VoiceCreateBody {
  name: string;
  role?: string | null;
  language?: string;
  description?: string | null;
  style?: string | null;
  ref_audio_path?: string | null;
  consent_hash?: string | null;
  consent_scope?: string[];
  consent_signed_at?: string | null;
  expires_at?: string | null;
  provider?: string | null;
  metadata?: Record<string, unknown>;
}

export interface VoiceDesignBody {
  name: string;
  description: string;
  language?: string;
  role?: string | null;
  style?: string | null;
  provider?: string | null;
  metadata?: Record<string, unknown>;
}

export interface VoiceDesignOut {
  voice: VoiceOut;
  design: Record<string, unknown>;
}

export interface VoiceCloneBody {
  ref_audio_path?: string | null;
  description?: string | null;
  style?: string | null;
  provider?: string | null;
  metadata?: Record<string, unknown>;
}

export interface VoiceCloneOut {
  status: string;
  approval_id: string;
  approval: ApprovalOut;
  voice: VoiceOut;
}

export interface VoiceRevokeBody {
  reason?: string | null;
}

export interface VoiceRevokeOut {
  voice: VoiceOut;
  revoked_at: string;
  cascade: {
    dubbing_jobs: string[];
    audio_assets: string[];
    rejected_approvals: string[];
  };
  event: string;
}

/** PATCH /api/v1/voices/{id}（僅非同意欄位；同意只能走 POST /voices/{id}/consent）。 */
export interface VoicePatchBody {
  name?: string;
  role?: string | null;
  language?: string;
  description?: string | null;
  style?: string | null;
  tags?: string[] | null;
  expected_version?: number | null;
}

export interface VoiceConsentAttachment {
  filename?: string | null;
  path?: string | null;
  sha256?: string | null;
  content_type?: string | null;
  size_bytes?: number | null;
  signed_by?: string | null;
  notes?: string | null;
}

/** POST /api/v1/voices/{id}/consent（只送 metadata；不可送文件內容）。 */
export interface VoiceConsentUpdateBody {
  consent_hash: string;
  consent_scope: string[];
  purpose?: string | null;
  expires_at: string;
  consent_signed_at?: string | null;
  attachment?: VoiceConsentAttachment | null;
  expected_version?: number | null;
}

export interface VoiceConsentRecordOut {
  id: string;
  voice_id: string;
  consent_hash: string;
  consent_scope: string[];
  purpose: string | null;
  signed_at: string | null;
  expires_at: string | null;
  document_path: string | null;
  attachment: VoiceConsentAttachment | null;
  granted_by: string | null;
  created_by: string | null;
  created_at: string | null;
  revoked_at: string | null;
}

export interface VoiceConsentUpdateOut {
  voice: VoiceOut;
  consent: VoiceConsentRecordOut;
  event: string;
}

export interface ApprovalOut {
  id: string;
  type: string;
  target: string;
  requested_by: string | null;
  status: string;
  decided_by: string | null;
  reason: string | null;
  payload: Record<string, unknown>;
  created_at: string | null;
  decided_at: string | null;
  updated_at: string | null;
}

export interface ApprovalCreateBody {
  type: string;
  target: string;
  payload?: Record<string, unknown>;
}

export interface ApprovalDecisionBody {
  reason?: string | null;
}

export interface ApprovalDecisionOut {
  approval: ApprovalOut;
  voice?: VoiceOut;
}

export interface DubbingLineInput {
  text: string;
  speaker?: string | null;
  start_frame?: number;
  end_frame?: number;
  start_sec?: number;
  end_sec?: number;
}

export interface DubbingJobBody {
  episode_id: string;
  script_version: number;
  target_language: string;
  voice_map: Record<string, string>;
  lines?: DubbingLineInput[];
  lip_sync?: boolean;
}

export interface DubbingEpisodeBody {
  script_version: number;
  target_language: string;
  voice_map: Record<string, string>;
  lines?: DubbingLineInput[];
  lip_sync?: boolean;
}

export interface DubbingJobOut {
  id: string;
  episode_id: string;
  series_id: string | null;
  script_version: number | null;
  target_language: string;
  language: string | null;
  voice_map: Record<string, string>;
  status: string;
  lip_sync: boolean;
  version: number;
  lines: Array<Record<string, unknown>>;
  results: Array<Record<string, unknown>>;
  stems: Array<Record<string, unknown>>;
  metrics: Record<string, unknown>;
  provider: string | null;
  model: string | null;
  provider_request_id: string | null;
  output_asset_id: string | null;
  output: AudioAssetOut | null;
  error: string | null;
  stale: boolean;
  stale_at: string | null;
  stale_reason: string | null;
  voice_consent: Record<string, VoiceConsentValidity>;
  created_by: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string | null;
}

export interface DubbingCancelBody {
  expected_version?: number | null;
  reason?: string | null;
}

/* ── 訓練 Skill 工坊（Training API） ─────────────────────── */

export type DatasetKind = 'style' | 'character' | 'concept' | 'first_frame' | 'video';
export type DatasetItemSourceType = 'render' | 'ff' | 'character' | 'asset';
export type TrainingJobStatus =
  | 'queued'
  | 'running'
  | 'checkpointing'
  | 'succeeded'
  | 'failed'
  | 'cancelled';
export type TrainingSkillStatus = 'draft' | 'evaluated' | 'promoted' | 'retired';
export type TrainingSkillKind = 'lora' | 'baked_checkpoint';

export interface TrainingDatasetItemOut {
  id: string;
  dataset_id: string;
  source_type: string;
  source_id: string;
  source_review_id: string | null;
  path: string | null;
  sha256: string | null;
  split: string;
  negative: boolean;
  status: string;
  caption: string | null;
  tags: string[];
  license: string | null;
  consent: unknown;
  approved_by: string | null;
  source_meta: Record<string, unknown>;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface TrainingDatasetOut {
  id: string;
  dataset_id: string;
  name: string;
  series_id: string | null;
  kind: string;
  type?: string;
  description: string;
  license: string | null;
  consent: unknown;
  status: string;
  version: number;
  item_count: number;
  train_count: number;
  val_count: number;
  negative_count: number;
  manifest_hash: string | null;
  manifest_path: string | null;
  frozen_at: string | null;
  manifest?: Record<string, unknown> | null;
  items?: TrainingDatasetItemOut[];
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface TrainingDatasetCreateBody {
  name: string;
  series_id?: string | null;
  kind: DatasetKind;
  description?: string;
  license?: string | null;
  consent?: unknown;
}

export interface TrainingDatasetItemBody {
  source_type: DatasetItemSourceType;
  source_id: string;
  source_review_id?: string | null;
  split?: 'train' | 'val' | null;
  negative?: boolean;
  caption?: string | null;
  tags?: string[];
  path?: string | null;
}

export interface TrainingSnapshotBody {
  expected_version?: number | null;
  note?: string | null;
}

export interface TrainingJobConfigBody {
  rank?: number | null;
  alpha?: number | null;
  steps?: number | null;
  lr?: number | null;
  batch?: number | null;
  epochs?: number | null;
  seed?: number | null;
  resolution?: number | null;
  num_ctx?: number | null;
  quant?: string | null;
  [key: string]: unknown;
}

export interface TrainingGpuBody {
  vram_mb?: number;
  mode?: 'shared' | 'exclusive';
  preemptible?: boolean;
}

export interface TrainingJobCreateBody {
  dataset_id: string;
  skill_type?: string | null;
  skill_name?: string | null;
  base_model?: string | null;
  base_checkpoint?: string | null;
  trainer_adapter?: string;
  trainer_version?: string | null;
  env_lock?: Record<string, unknown> | string | null;
  config?: TrainingJobConfigBody;
  priority?: number;
  budget?: Record<string, unknown> | number | null;
  gpu?: TrainingGpuBody;
  approval_request_id?: string | null;
  require_approval?: boolean;
  auto_start?: boolean;
}

export interface TrainingJobGpuOut {
  mode: string;
  vram_mb: number | null;
  lease_id: string | null;
  lease_token: string | null;
  leased: boolean;
}

export interface TrainingJobOut {
  id: string;
  job_id: string;
  dataset_id: string;
  manifest_hash: string | null;
  series_id: string | null;
  skill_type: string | null;
  skill_name: string | null;
  base_model: string | null;
  base_checkpoint: string | null;
  trainer_adapter: string | null;
  trainer_version: string | null;
  env_lock: Record<string, unknown>;
  config: Record<string, unknown>;
  config_hash: string | null;
  priority: number;
  budget: unknown;
  status: TrainingJobStatus | string;
  progress: number;
  current_step: number;
  total_steps: number;
  loss: number | null;
  metrics: Record<string, unknown>;
  result: Record<string, unknown>;
  model_sha256: string | null;
  artifact: Record<string, unknown>;
  error: string | null;
  error_code: string | null;
  gpu: TrainingJobGpuOut;
  approval_id: string | null;
  approval_status: string | null;
  latest_checkpoint: string | null;
  checkpoint_count: number;
  retry_count: number;
  created_by: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string | null;
  version: number;
  checkpoints?: TrainingCheckpointOut[];
}

export interface TrainingCheckpointOut {
  id: string;
  job_id: string;
  step: number | null;
  epoch: number | null;
  path: string | null;
  sha256: string | null;
  metrics: Record<string, unknown>;
  size_bytes: number;
  placeholder: boolean;
  meta_path: string | null;
  created_at: string | null;
}

export interface TrainingJobCancelBody {
  expected_version?: number | null;
  reason?: string | null;
}

export interface TrainingJobRetryBody {
  expected_version?: number | null;
  auto_start?: boolean;
  config?: TrainingJobConfigBody | null;
}

export interface TrainingEvalBody {
  eval_set?: string[] | null;
  seed?: number | null;
  skill_id?: string | null;
  baseline_metrics?: Record<string, number> | null;
  reviewer?: string | null;
  blind_review?: boolean;
}

export interface TrainingEvalOut {
  id: string;
  job_id: string;
  skill_id: string | null;
  eval_set: string[];
  eval_set_hash: string | null;
  sample_count: number;
  seed: number | null;
  metrics: Record<string, unknown>;
  thresholds: Record<string, number>;
  thresholds_met: boolean;
  verdict: string;
  ab_blind_review: {
    required: boolean;
    blind: boolean;
    completed: boolean;
    flag?: boolean;
    reviewer?: string | null;
  };
  ab_blind_review_required: boolean;
  ab_blind_review_completed: boolean;
  evaluator: { name: string; version: string; independent: boolean; self_evaluated: boolean };
  self_evaluated: boolean;
  baseline_metrics: Record<string, number> | null;
  baseline_comparison: Record<string, Record<string, unknown>> | null;
  sample_path: string | null;
  reviewer: string | null;
  status: string;
  created_by: string | null;
  created_at: string | null;
}

export interface TrainingEvalSummary {
  id?: string | null;
  verdict?: string | null;
  metrics?: Record<string, unknown> | null;
  thresholds_met?: boolean;
  seed?: number | null;
  ab_blind_review?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface TrainingSkillOut {
  id: string;
  skill_id: string;
  name: string;
  kind: string;
  base_model: string | null;
  training_job_id: string | null;
  job_id: string | null;
  dataset_id: string | null;
  config_hash: string | null;
  model_sha256: string | null;
  semver: string;
  trigger_word: string;
  trigger_word_conflict: boolean;
  recommended_strength: number | null;
  compatible_engine_versions: string[];
  known_failures: string[];
  prohibited_uses: string[];
  tags: string[];
  license: string | null;
  status: string;
  series_id: string | null;
  last_eval_id: string | null;
  last_eval: TrainingEvalSummary | null;
  approval_id: string | null;
  promoted_by: string | null;
  promoted_at: string | null;
  baked: TrainingBakeOut | null;
  retired_at: string | null;
  retire_reason: string | null;
  notes: string | null;
  model_card: Record<string, unknown>;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  version: number;
}

export interface TrainingSkillCreateBody {
  name: string;
  kind?: TrainingSkillKind;
  base_model?: string | null;
  training_job_id?: string | null;
  dataset_id?: string | null;
  config_hash?: string | null;
  model_sha256?: string | null;
  semver: string;
  trigger_word: string;
  recommended_strength?: number;
  compatible_engine_versions?: string[] | string | null;
  known_failures?: string[] | string | null;
  prohibited_uses?: string[] | string | null;
  license?: string | null;
  status?: 'draft' | 'evaluated';
  eval_id?: string | null;
  notes?: string | null;
}

/** PATCH /api/v1/training/skills/{id}（只改 metadata；不可改 status／kind／base_model）。 */
export interface TrainingSkillPatchBody {
  trigger_word?: string;
  recommended_strength?: number;
  compatible_engine_versions?: string[] | string;
  known_failures?: string[] | string;
  prohibited_uses?: string[] | string;
  notes?: string | null;
  tags?: string[] | string | null;
  license?: string;
  expected_version?: number | null;
}

export interface TrainingPromoteBody {
  expected_version?: number | null;
  approval_request_id?: string | null;
  reason?: string | null;
}

export interface TrainingBakeBody {
  expected_version?: number | null;
  base_checkpoint?: string | null;
  quant?: 'int4' | 'int8' | 'w4a4' | 'w4a8';
}

export interface TrainingBakeOut {
  id: string;
  skill_id: string;
  kind: string;
  quant: string | null;
  base_checkpoint: string | null;
  lora_sha256: string | null;
  model_sha256: string | null;
  path: string | null;
  checkpoint_path: string | null;
  baked_checkpoint: string | null;
  command: string[];
  placeholder: boolean;
  metadata: Record<string, unknown>;
  created_by: string | null;
  created_at: string | null;
}

export interface TrainingRetireBody {
  expected_version?: number | null;
  reason?: string | null;
}

export interface TrainingExportOut {
  export_version: number;
  export_id: string;
  generated_at: string;
  generated_by: string;
  skill: TrainingSkillOut;
  dataset: Record<string, unknown>;
  training_job: Record<string, unknown> | null;
  artifacts: Array<Record<string, unknown>>;
  approval: Record<string, unknown> | null;
  external_gpu: Record<string, unknown>;
  redactions: Record<string, unknown>;
  contains_secrets: boolean;
  approved: boolean;
}

export interface TrainingSkillFilters {
  status?: TrainingSkillStatus | string;
  kind?: TrainingSkillKind | string;
  trigger_word?: string;
}

export interface TrainingJobFilters {
  status?: TrainingJobStatus | string;
  dataset_id?: string;
  skill_type?: string;
  limit?: number;
}

/* ── Admin / Assets / Audit（W3 admin_api） ───────────────── */

export interface ApiKeyOut {
  id: string;
  name: string | null;
  agent: string;
  agent_name: string;
  scopes: string[];
  series_scope: string[] | null;
  rate_limit: number;
  daily_write_limit: number;
  /** backend api_key.last_used_at 是 REAL（Unix epoch 秒），少數來源可能是 ISO 字串。 */
  last_used_at: number | string | null;
  status: string;
  key_prefix: string | null;
  key_hint: string | null;
  created_at: string | null;
  created_by: string | null;
  revoked_at: string | null;
  revoked_by: string | null;
}

/** POST /api/v1/api-keys 回應：明文 key/token 只會出現在這個建立回應一次。 */
export interface ApiKeyCreateResult extends ApiKeyOut {
  key: string;
  token: string;
}

export interface ApiKeyCreateBody {
  name?: string | null;
  agent: string;
  scopes: string[];
  series_scope?: string[] | null;
  rate_limit?: number;
  daily_write_limit?: number;
}

export interface AgentConnectionOut {
  id: string;
  agent: string;
  agent_name: string;
  name: string | null;
  scopes: string[];
  series_scope: string[] | null;
  rate_limit: number;
  daily_write_limit: number;
  status: string;
  last_used_at: number | string | null;
  key_prefix: string | null;
  key_hint: string | null;
  created_at: string | null;
  revoked_at: string | null;
}

export interface AuditEventOut {
  cursor: number;
  series_id: string | null;
  type: string;
  target: string | null;
  actor: string | null;
  payload: Record<string, unknown>;
  created_at: string | null;
}

export interface AuditEventsResponse {
  events: AuditEventOut[];
  count: number;
  limit: number;
  cursor: number | null;
  next_cursor: number | null;
  after: number | null;
  has_more: boolean;
}

export interface AuditEventFilters {
  limit?: number;
  after?: number | null;
  type?: string;
  actor?: string;
  from?: string;
  to?: string;
  series?: string;
}

export interface AssetOut {
  id: string;
  kind: string;
  type: string | null;
  asset_type?: string | null;
  render_type?: string | null;
  artifact_kind?: string | null;
  name?: string | null;
  role?: string | null;
  language?: string | null;
  description?: string | null;
  version?: number | null;
  status?: string | null;
  stale?: boolean;
  stale_reason?: string | null;
  license_status?: string | null;
  series_id?: string | null;
  episode_id?: string | null;
  shot_id?: string | null;
  voice_id?: string | null;
  cut_id?: string | null;
  cut_version?: number | null;
  provider?: string | null;
  model?: string | null;
  model_snapshot?: string | null;
  source_request_id?: string | null;
  prompt?: string | null;
  lyrics?: string | null;
  duration_sec?: number | null;
  lufs?: number | null;
  true_peak_db?: number | null;
  sha256?: string | null;
  size_bytes?: number | null;
  path?: string | null;
  content_url?: string | null;
  thumb_url?: string | null;
  metadata?: Record<string, unknown>;
  created_by?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  stale_at?: string | null;
  consent_hash_present?: boolean;
  consent_scope?: unknown;
  consent_signed_at?: string | null;
  expires_at?: string | null;
  revoked_at?: string | null;
  clone_status?: string | null;
}

export interface AssetListPage {
  items: AssetOut[];
  total: number | null;
  limit: number;
  offset: number;
  nextOffset: number | null;
  /** 後端以 X-Total-Count／X-Next-Offset header 回分頁資訊；跨來源時若 CORS 未 expose 會是 false。 */
  headersAvailable: boolean;
}

export interface AssetListFilters {
  limit?: number;
  offset?: number;
  kind?: string;
}

export interface AssetBlobResult {
  blob: Blob;
  contentType: string;
}

/* ── Library（W4 library API：角色卡／場景卡／模型註冊／上傳／授權） ── */

export type LibraryLicenseStatus = 'unverified' | 'verified' | 'restricted' | 'rejected';
export type LibraryRecordStatus = 'active' | 'archived';
export type LibraryModelKind = 'checkpoint' | 'lora';
export type LibraryAssetKind = 'image' | 'audio' | 'video' | 'text' | 'other';

/** 角色卡／場景卡的參考圖 metadata（只有 data_root 相對路徑與描述，不讀外部檔案）。 */
export interface LibraryReferenceImage {
  path: string;
  caption?: string;
  kind?: string;
  label?: string;
  notes?: string;
  source?: string;
  [key: string]: unknown;
}

export interface LibraryCharacterOut {
  id: string;
  kind: 'character';
  name: string;
  role: string | null;
  description: string | null;
  appearance: string | null;
  prompt_tokens: string[];
  reference_images: LibraryReferenceImage[];
  voice_id: string | null;
  tags: string[];
  status: string;
  notes: string | null;
  series_id: string | null;
  version: number;
  created_by: string | null;
  updated_by: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface LibraryCharacterCreateBody {
  name: string;
  role?: string | null;
  description?: string | null;
  appearance?: string | null;
  prompt_tokens?: string[];
  reference_images?: LibraryReferenceImage[];
  voice_id?: string | null;
  tags?: string[];
  status?: LibraryRecordStatus;
  notes?: string | null;
  series_id?: string | null;
}

export interface LibraryCharacterUpdateBody {
  name?: string;
  role?: string | null;
  description?: string | null;
  appearance?: string | null;
  prompt_tokens?: string[];
  reference_images?: LibraryReferenceImage[];
  voice_id?: string | null;
  tags?: string[];
  status?: LibraryRecordStatus;
  notes?: string | null;
  expected_version?: number | null;
}

export interface LibrarySceneOut {
  id: string;
  kind: 'scene';
  name: string;
  location: string | null;
  time_of_day: string | null;
  lighting: string | null;
  description: string | null;
  prompt_tokens: string[];
  reference_images: LibraryReferenceImage[];
  tags: string[];
  status: string;
  notes: string | null;
  series_id: string | null;
  version: number;
  created_by: string | null;
  updated_by: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface LibrarySceneCreateBody {
  name: string;
  location?: string | null;
  time_of_day?: string | null;
  lighting?: string | null;
  description?: string | null;
  prompt_tokens?: string[];
  reference_images?: LibraryReferenceImage[];
  tags?: string[];
  status?: LibraryRecordStatus;
  notes?: string | null;
  series_id?: string | null;
}

export interface LibrarySceneUpdateBody {
  name?: string;
  location?: string | null;
  time_of_day?: string | null;
  lighting?: string | null;
  description?: string | null;
  prompt_tokens?: string[];
  reference_images?: LibraryReferenceImage[];
  tags?: string[];
  status?: LibraryRecordStatus;
  notes?: string | null;
  expected_version?: number | null;
}

export interface LibraryLicenseInfo {
  status: string;
  evidence: unknown;
  notes: string | null;
  verified_by: string | null;
  verified_at: string | null;
}

export interface LibraryModelOut {
  id: string;
  kind: string;
  name: string;
  path: string;
  base_model: string | null;
  sha256: string | null;
  size_bytes: number | null;
  trigger_word: string | null;
  recommended_strength: number | null;
  license_status: LibraryLicenseStatus | string;
  license: LibraryLicenseInfo;
  status: string;
  notes: string | null;
  tags: string[];
  metadata: Record<string, unknown>;
  /** 後端實際檢查 data_root 下檔案是否存在；false 時 UI 明確標示「檔案不存在」。 */
  availability: boolean;
  version: number;
  created_by: string | null;
  updated_by: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface LibraryModelCreateBody {
  name: string;
  kind?: LibraryModelKind;
  path: string;
  base_model?: string | null;
  sha256?: string | null;
  size_bytes?: number | null;
  trigger_word?: string | null;
  recommended_strength?: number | null;
  license_status?: LibraryLicenseStatus;
  status?: string;
  notes?: string | null;
  tags?: string[];
  metadata?: Record<string, unknown>;
}

export interface LibraryModelUpdateBody {
  name?: string;
  path?: string;
  base_model?: string | null;
  sha256?: string | null;
  size_bytes?: number | null;
  trigger_word?: string | null;
  recommended_strength?: number | null;
  status?: string;
  notes?: string | null;
  tags?: string[];
  metadata?: Record<string, unknown>;
  expected_version?: number | null;
}

export interface LibraryModelFilters {
  kind?: LibraryModelKind | string;
  status?: string;
  license_status?: string;
  limit?: number;
  offset?: number;
}

export interface LibraryCardFilters {
  status?: string;
  tag?: string;
  limit?: number;
  offset?: number;
}

export interface LibraryUploadBody {
  filename: string;
  content_type?: string | null;
  /** base64（可含 data:<mime>;base64, 前綴）；後端限制大小（預設 25 MiB，TELA_LIBRARY_UPLOAD_MAX_BYTES）。 */
  data_base64: string;
  source?: string | null;
  episode_id?: string | null;
  notes?: string | null;
  tags?: string[];
  metadata?: Record<string, unknown>;
}

export interface LibraryAssetOut {
  id: string;
  kind: string;
  filename: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  path: string;
  content_url: string;
  thumb_url: string;
  source: string | null;
  license_status: LibraryLicenseStatus | string;
  license: LibraryLicenseInfo;
  episode_id: string | null;
  series_id: string | null;
  tags: string[];
  metadata: Record<string, unknown>;
  notes: string | null;
  status: string;
  version: number;
  created_by: string | null;
  updated_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  deleted_at: string | null;
  /** 上傳回應才有：同 sha256＋檔名已存在時回 reused=true（HTTP 200）。 */
  reused?: boolean;
}

export interface LibraryAssetFilters {
  kind?: string;
  episode_id?: string;
  license_status?: string;
  status?: string;
  source?: string;
  limit?: number;
  offset?: number;
}

export interface LibraryAssetListPage {
  items: LibraryAssetOut[];
  total: number | null;
  limit: number;
  offset: number;
  nextOffset: number | null;
  headersAvailable: boolean;
}

export interface LibraryAssetDeleteResult {
  id: string;
  deleted: boolean;
  already_deleted: boolean;
  purged: boolean;
  status: string;
  deleted_at: string | null;
  event: string;
}

/** 角色卡／場景卡／模型 DELETE 回應（軟刪除，無 purge）。 */
export interface LibraryCardDeleteResult {
  id: string;
  deleted: boolean;
  already_deleted: boolean;
  deleted_at: string | null;
  event: string;
}

export interface LibraryLicenseUpdateBody {
  license_status: LibraryLicenseStatus;
  evidence?: string | Record<string, unknown> | unknown[] | null;
  notes?: string | null;
  expected_version?: number | null;
}

export interface LibraryLicenseUpdateResult {
  id: string;
  license_status: string;
  evidence: unknown;
  notes: string | null;
  verified_by: string | null;
  verified_at: string | null;
  synced: string[];
  skipped: { table: string; reason: string }[];
  asset: LibraryAssetOut | null;
  model: LibraryModelOut | null;
  event: string;
}

/* ── Operations（W4 read-only：磁碟／C: 掃描 baseline／備份／GPU 租約） ── */

export interface SystemDiskOut {
  path: string;
  drive: string;
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  percent_used: number;
  min_free_bytes: number;
  low_space: boolean;
  read_only: boolean;
  checked_at: string;
}

export interface CScanM0FinalFile {
  name: string;
  path: string;
  size_bytes: number;
  modified_at: string;
}

export interface CScanM0Final {
  present: boolean;
  path: string;
  count: number;
  files: CScanM0FinalFile[];
}

export interface CScanStatusOut {
  /** unknown（沒有 baseline 檔案）／available／invalid */
  status: string;
  source: string | null;
  allowlist: unknown[];
  latest: Record<string, unknown> | null;
  baseline: unknown;
  m0_final: CScanM0Final;
  /** 後端只讀 baseline 與 allowlist，永不主動執行掃描。 */
  scan_executed: boolean;
  checked_at: string;
  error?: string;
}

export interface BackupEntryOut {
  name: string;
  path: string;
  size_bytes: number;
  modified_at: string;
  manifest: unknown;
}

export interface BackupsStatusOut {
  status: string;
  backups: BackupEntryOut[];
  count: number;
  checked_at: string;
}

export interface GpuLeaseOut {
  id: string | null;
  job_type: string | null;
  target: string | null;
  vram_mb: number | null;
  mode: string | null;
  preemptible: boolean;
  origin?: string | null;
  owner?: string | null;
  ttl_sec?: number | null;
  state: string | null;
  expired: boolean;
  lease_expires_at: number | string | null;
  heartbeat_at: number | string | null;
  created_at: number | string | null;
  lease_token_present: boolean;
}

export interface GpuLeasesResponse {
  leases: GpuLeaseOut[];
  count: number;
  total: number;
  counts: { active: number; expired: number; released: number; other: number };
  active_count: number;
  checked_at: string;
}

export interface GpuLeaseFilters {
  state?: string;
  job_type?: string;
  active?: boolean;
  limit?: number;
}

/** GET /system/principal：目前 token 的 scope／admin 能力（供前端隱藏 admin-only 操作）。 */
export interface SystemPrincipalOut {
  agent: string;
  scopes: string[];
  admin: boolean;
  series_restricted: boolean;
}

export interface OpsRunOut {
  run_id: string;
  kind: string;
  action: string | null;
  status: string;
  outcome: string | null;
  returncode: number | null;
  timed_out: boolean;
  started_at: string | null;
  finished_at: string | null;
  duration_sec: number | null;
  params: Record<string, unknown>;
  actor: string | null;
  script: string | null;
  argv: string[];
  timeout_sec: number | null;
  error: string | null;
  stdout_tail: string | null;
  stderr_tail: string | null;
  backup_receipt?: string | null;
  receipt_path: string | null;
}

export interface OpsRunsResponse {
  runs: OpsRunOut[];
  count: number;
  checked_at: string;
}

export interface OpsRunFilters {
  kind?: string;
  limit?: number;
}

export interface CScanRunBody {
  hours?: number;
  max_list?: number;
  update_baseline?: boolean;
}

export interface BackupRunBody {
  force?: boolean;
  verify_only?: boolean;
}

/** GET /system/gpu：唯讀 nvidia-smi 即時指標（unknown 不偽造） */
export interface GpuMetricOut {
  index: number;
  name: string;
  utilization_percent: number | null;
  memory_used_mb: number | null;
  memory_total_mb: number | null;
  memory_used_percent: number | null;
  temperature_c: number | null;
}

export interface GpuMetricsOut {
  /** available（有讀數）／unknown（無輸出、無 GPU、非 NV、逾時、停用） */
  status: string;
  source: string;
  read_only: boolean;
  gpus: GpuMetricOut[];
  count: number;
  reason: string | null;
  detail: string | null;
  checked_at: string;
}

/* ── 系統彙總／GPU 歷史／C: 掃描歷史／OpenAPI 摘要（tela-ui3） ── */

export interface GpuHistoryMetricSummary {
  avg: number | null;
  min: number | null;
  max: number | null;
  last: number | null;
}

export interface GpuHistoryGpuSummary {
  index: number;
  name: string | null;
  samples: number;
  utilization_percent: GpuHistoryMetricSummary;
  memory_used_mb: GpuHistoryMetricSummary;
  memory_used_percent: GpuHistoryMetricSummary;
  temperature_c: GpuHistoryMetricSummary;
}

export interface GpuHistoryProcessSummary {
  pid: number | null;
  process_name: string | null;
  samples: number;
  last_used_memory_mb: number | null;
  max_used_memory_mb: number | null;
}

export interface GpuHistoryProcess {
  pid: number | null;
  process_name: string | null;
  used_memory_mb: number | null;
}

export interface GpuHistorySample {
  ts: string;
  epoch: number;
  source: string;
  gpus: GpuMetricOut[];
  processes: GpuHistoryProcess[];
}

export interface GpuHistoryOut {
  status: string;
  source: string;
  read_only: boolean;
  window_hours: number;
  retention_hours: number;
  max_samples: number;
  gpu_index: number | null;
  count: number;
  total: number;
  stored: number;
  samples: GpuHistorySample[];
  latest: GpuHistorySample | null;
  summary: {
    gpus: GpuHistoryGpuSummary[];
    processes: GpuHistoryProcessSummary[];
    processes_latest: GpuHistoryProcess[];
  };
  checked_at: string;
}

export interface GpuHistoryFilters {
  hours?: number;
  limit?: number;
  gpu_index?: number;
}

export interface CScanHistoryAlert {
  code: string;
  severity: string;
  message?: string | null;
  details?: Record<string, unknown>;
}

export interface CScanHistoryDiff {
  new_findings?: string[];
  resolved_findings?: string[];
  retained_findings_count?: number;
  findings_delta?: number;
  complete?: boolean;
  paths_omitted?: boolean;
  [key: string]: unknown;
}

export interface CScanHistoryEntry {
  id?: string;
  run_id: string;
  status?: string | null;
  outcome?: string | null;
  verdict?: string | null;
  verdict_line?: string | null;
  mode?: string | null;
  since?: string | number | null;
  scanned_at?: string | null;
  baseline_updated?: boolean | null;
  stats?: {
    dirs_scanned?: number | null;
    files_scanned?: number | null;
    errors?: number | null;
    elapsed_sec?: number | null;
    [key: string]: unknown;
  } | null;
  findings_count?: number | null;
  findings_truncated?: boolean;
  diff?: CScanHistoryDiff | null;
  alerts?: CScanHistoryAlert[];
  alert?: boolean;
  alert_policy?: Record<string, unknown> | null;
  [key: string]: unknown;
}

export interface CScanHistoryThresholds {
  findings_threshold: number;
  alert_on_new_findings: boolean;
}

export interface CScanHistoryOut {
  status: string;
  entries: CScanHistoryEntry[];
  count: number;
  total: number;
  alert_entries: number;
  latest: CScanHistoryEntry | null;
  latest_diff: CScanHistoryDiff | null;
  latest_alerts: CScanHistoryAlert[];
  thresholds: CScanHistoryThresholds;
  include_findings?: boolean;
  paths_included?: boolean;
  alerts_only?: boolean;
  checked_at?: string;
}

export interface CScanHistoryFilters {
  limit?: number;
  include_findings?: boolean;
  alerts_only?: boolean;
}

export interface OpenApiGroupOut {
  group: string;
  paths: number;
  operations: number;
  methods: Record<string, number>;
}

export interface OpenApiTagOut {
  tag: string;
  operations: number;
}

export interface OpenApiSummaryOut {
  title: string | null;
  version: string | null;
  openapi: string | null;
  path_count: number;
  operation_count: number;
  method_path_count: number;
  deprecated_operations: number;
  groups: OpenApiGroupOut[];
  tags: OpenApiTagOut[];
  schema_count: number;
  security_schemes: string[];
  schema_sha256: string | null;
  generated_at: string;
}

export interface SystemStatusJobEntry {
  id: string | null;
  type: string | null;
  target: string | null;
  status: string | null;
  priority: number | null;
  retry_count: number | null;
  series_id: string | null;
  error: string | null;
  created_at: string | number | null;
  started_at: string | number | null;
  finished_at: string | number | null;
}

export interface SystemStatusJobsOut {
  total: number;
  by_status: Record<string, number>;
  active: number;
  recent_renders: SystemStatusJobEntry[];
  recent_failures: SystemStatusJobEntry[];
}

export interface SystemStatusOut {
  status: string;
  read_only: boolean;
  checked_at: string;
  service: { status: string };
  disk: SystemDiskOut;
  gpu: GpuMetricsOut;
  gpu_history: {
    status: string;
    window_hours: number;
    retention_hours: number;
    max_samples: number;
    count: number;
    total: number;
    latest: GpuHistorySample | null;
    summary: GpuHistoryOut['summary'];
  };
  c_scan: {
    status: string;
    source: string | null;
    latest: Record<string, unknown> | null;
    allowlist_count: number;
    m0_final: CScanM0Final | null;
    scan_executed: boolean;
    error?: string;
  };
  c_scan_history: {
    status: string;
    count: number;
    total: number;
    alert_entries: number;
    latest: CScanHistoryEntry | null;
    latest_diff: CScanHistoryDiff | null;
    latest_alerts: CScanHistoryAlert[];
    thresholds: CScanHistoryThresholds;
  };
  backups: {
    status: string;
    count: number;
    latest: BackupEntryOut | null;
    names: Array<string | null>;
  };
  jobs: SystemStatusJobsOut;
}

/* ── Webhook 訂閱管理（admin，限本機） ───────────────────── */

export interface WebhookSubscriptionOut {
  id: string;
  name: string;
  url: string;
  host: string | null;
  events: string[];
  description: string | null;
  enabled: boolean;
  signed: boolean;
  secret_present: boolean;
  secret_masked: string | null;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  last_delivery_at: string | null;
  last_status: string | null;
  last_status_code: number | null;
  last_error: string | null;
  /** Only present in create / rotate_secret responses (returned once). */
  secret?: string;
  secret_returned_once?: boolean;
}

export interface WebhookLegacySummaryOut {
  configured: boolean;
  events: string[];
  signed: boolean;
  host: string | null;
  allow_online: boolean;
  allowed_hosts: string[];
}

export interface WebhookSubscriptionListOut {
  count: number;
  items: WebhookSubscriptionOut[];
  legacy: WebhookLegacySummaryOut;
  checked_at: string;
}

export interface WebhookSubscriptionCreateBody {
  name: string;
  url: string;
  events: string[];
  description?: string | null;
  enabled?: boolean;
}

export interface WebhookSubscriptionUpdateBody {
  name?: string;
  url?: string;
  events?: string[];
  description?: string | null;
  enabled?: boolean;
  rotate_secret?: boolean;
}

export interface WebhookDeliveryOut {
  id: string;
  subscription_id: string;
  event: string;
  payload_id: string | null;
  status: string;
  delivered: boolean;
  status_code: number | null;
  attempts: number | null;
  duration_ms: number | null;
  error: string | null;
  trigger: string | null;
  receipt: Record<string, unknown>;
  created_at: string | null;
}

export interface WebhookDeliveryListOut {
  subscription_id: string;
  count: number;
  items: WebhookDeliveryOut[];
}

export interface WebhookTestResultOut {
  webhook_id: string;
  event: string;
  webhook: Record<string, unknown>;
  delivery_id: string | null;
  subscription: WebhookSubscriptionOut | null;
}

export interface WebhookDeleteResultOut {
  deleted: boolean;
  id: string;
}

/* ── 每日營運報表 ────────────────────────────────────────── */

export interface DailyReportSnapshotOut {
  captured_at: string;
  is_current_day: boolean;
  note?: string;
  preserved?: boolean;
  preserved_from_generated_at?: string;
  preserved_fields?: string[];
}

export interface DailyReportOut {
  schema: string;
  id: string;
  day: string;
  generated_at: string;
  trigger: string;
  generated_by: string | null;
  timezone: string;
  window: { start: string; end: string };
  revision: number;
  stored: boolean;
  cached: boolean;
  snapshot: DailyReportSnapshotOut;
  redaction?: Record<string, unknown>;
  renders: Record<string, unknown>;
  jobs: Record<string, unknown>;
  qa: Record<string, unknown>;
  deliveries: Record<string, unknown>;
  failures: Record<string, unknown>;
  disk: Record<string, unknown>;
  gpu: Record<string, unknown>;
  gpu_leases: Record<string, unknown>;
  backups: Record<string, unknown>;
  webhook: Record<string, unknown> | null;
}

export interface DailyReportGenerateBody {
  day?: string | null;
  push?: boolean;
}

/* ── GPU 租約申請／釋放 ─────────────────────────────────── */

export interface GpuLeaseCreateBody {
  job_type: string;
  target: string;
  vram_mb: number;
  mode?: 'shared' | 'exclusive';
  preemptible?: boolean;
  ttl_sec?: number;
}

export interface GpuLeaseReleaseResultOut extends GpuLeaseOut {
  released?: boolean;
  already_released?: boolean;
  was_active?: boolean;
}

/* ── A/B 盲審 session ───────────────────────────────────── */

export type BlindReviewVoteChoice = 'a' | 'b' | 'tie' | 'both_bad' | 'skip';

export interface BlindReviewPairIn {
  id?: string | null;
  prompt?: string;
  base_image: string;
  candidate_image: string;
}

export interface BlindReviewCreateBody {
  title?: string;
  job_id?: string | null;
  skill_id?: string | null;
  series_id?: string | null;
  pairs: BlindReviewPairIn[];
}

export interface BlindReviewItemOut {
  id: string;
  pair_id: string;
  position: number;
  prompt: string;
  base_image: string;
  candidate_image: string;
  base_sha256: string;
  candidate_sha256: string;
  a_is_candidate: boolean;
}

export interface BlindReviewVoteOut {
  item_id: string;
  reviewer_id: string;
  reviewer: string | null;
  vote: BlindReviewVoteChoice | string;
  created_at: string | null;
  updated_at: string | null;
}

export interface BlindReviewSessionOut {
  id: string;
  title: string;
  job_id: string | null;
  skill_id: string | null;
  series_id: string | null;
  status: string;
  item_count: number;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  closed_by: string | null;
  closed_at: string | null;
  salt_present: boolean;
  items: BlindReviewItemOut[];
  votes: BlindReviewVoteOut[];
  reviewer_count: number;
  warning: string;
}

export interface BlindReviewProgressOut {
  total: number;
  answered: number;
  remaining: number;
}

export interface BlindReviewNextOut {
  session_id: string;
  title: string;
  done: boolean;
  item: {
    id: string;
    number: number;
    prompt: string;
    a_url: string;
    b_url: string;
  } | null;
  progress: BlindReviewProgressOut;
}

export interface BlindReviewVoteIn {
  item_id: string;
  vote: BlindReviewVoteChoice;
}

export interface BlindReviewVoteResultOut {
  session_id: string;
  item_id: string;
  vote: BlindReviewVoteChoice;
  recorded: boolean;
  updated: boolean;
  progress: BlindReviewProgressOut;
}

export interface BlindReviewCloseOut {
  session_id: string;
  closed: boolean;
  already_closed: boolean;
  status: string;
  closed_at: string | null;
}

export interface BlindReviewAggregateItemOut {
  item_id: string;
  pair_id: string;
  a_is_candidate: boolean;
  votes: number;
  counts: Record<BlindReviewVoteChoice, number>;
  candidate_wins: number;
  base_wins: number;
  ties: number;
  both_bad: number;
  skipped: number;
}

export interface BlindReviewAggregateReviewerOut {
  reviewer_id: string;
  reviewer: string | null;
  votes: number;
  candidate_wins?: number;
  base_wins?: number;
  ties?: number;
  both_bad?: number;
  skipped?: number;
}

export interface BlindReviewAggregateOut {
  session_id: string;
  title: string;
  status: string;
  mapping_source: string;
  items_total: number;
  items_voted: number;
  votes_received: number;
  votes_total: number;
  unblinded_votes: Array<{
    item_id: string;
    reviewer_id: string;
    reviewer: string | null;
    vote: string;
    reason: string;
  }>;
  unblinded_count: number;
  unblinded_excluded: boolean;
  include_unblinded: boolean;
  total: number;
  voted: number;
  decided: number;
  completed: boolean;
  reviewers: BlindReviewAggregateReviewerOut[];
  reviewer_count: number;
  counts: Record<BlindReviewVoteChoice, number>;
  candidate_wins: number;
  base_wins: number;
  ties: number;
  both_bad: number;
  skipped: number;
  scored: number;
  candidate_win_rate: number | null;
  base_win_rate: number | null;
  tie_rate: number | null;
  preference_score: number | null;
  conclusion: string;
  per_item: BlindReviewAggregateItemOut[];
  by_reviewer: BlindReviewAggregateReviewerOut[];
}

/* ── 角色相似度（POST /library/characters/{id}/similarity） ── */

export interface CharacterSimilarityRequestBody {
  candidate_ids?: string[] | null;
  threshold?: number | null;
  mode?: 'auto' | 'hybrid' | 'text' | 'image';
  include_details?: boolean;
}

export interface CharacterSimilarityComparisonOut {
  candidate: {
    id: string;
    name: string;
    role: string | null;
    status: string;
    series_id: string | null;
    reference_image_count: number;
  };
  score: number;
  suggestion: string;
  within_threshold: boolean;
  advisory: boolean;
  components?: Record<string, unknown>;
  details?: Record<string, unknown>;
}

export interface CharacterSimilarityOut {
  character_id: string;
  name: string;
  mode: string;
  backend: string;
  provider: string;
  model: string;
  model_version: string;
  semantic: boolean;
  reliability: 'low' | 'high' | string;
  advisory: boolean;
  thresholds: { duplicate: number; related: number };
  duplicate_threshold: number;
  related_threshold: number;
  compared_count: number;
  truncated: boolean;
  comparisons: CharacterSimilarityComparisonOut[];
  best_match: CharacterSimilarityComparisonOut | null;
  suggestions: Array<{ character_id: string; name: string; score: number; suggestion: string }>;
  reference_images_considered: number;
  missing_reference_images: string[];
  computed_at: string;
  notes?: string[];
}

/* ── artifact／render 刪除（admin；guard 409 帶 references） ── */

export interface ArtifactDeleteOptions {
  cascade?: boolean;
  force?: boolean;
}

export interface ArtifactDeleteResultOut {
  id: string;
  episode_id: string;
  kind: string;
  deleted: boolean;
  already_deleted: boolean;
  soft_deleted: boolean;
  deleted_at: string | null;
  deleted_by?: string | null;
  file_deleted: boolean;
  file_deleted_reason?: string | null;
  reclaimed_bytes: number;
  cascaded: Array<Record<string, unknown>>;
  forced?: boolean;
  references_at_force?: Array<Record<string, unknown>>;
  warning?: string;
  event: string;
}

export interface RenderDeleteOptions {
  cascade?: boolean;
  force?: boolean;
}

export interface RenderDeleteResultOut {
  id: string;
  deleted: boolean;
  already_deleted: boolean;
  soft_deleted: boolean;
  series_id: string | null;
  file_deleted: boolean;
  reclaimed_bytes: number;
  files_deleted: Array<Record<string, unknown>>;
  references: Array<Record<string, unknown>>;
  forced: boolean;
  warnings?: string[];
  override_alias?: string;
  event: string;
}

/* ── 生圖（本地 ComfyUI：Krea2 白玉 AIO 文生圖） ─────────────── */

export interface ComfyUINodeAvailability {
  layer_color?: boolean;
  layer_filter?: boolean;
  seedvr2_dit?: boolean;
  seedvr2_vae?: boolean;
  seedvr2_upscaler?: boolean;
  sage_attention?: boolean;
  tt_resolution?: boolean;
  rgthree_seed?: boolean;
  [key: string]: boolean | undefined;
}

export interface ComfyUIResourcesOut {
  checkpoints: string[];
  loras: string[];
  samplers: string[];
  schedulers: string[];
  upscale_models: string[];
  seedvr2_dit_models: string[];
  seedvr2_vae_models: string[];
  nodes: ComfyUINodeAvailability;
}

export interface ComfyUIErrorInfoOut {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export interface ComfyUIStatusOut {
  available: boolean;
  ok: boolean;
  base_url: string;
  checked_at: string;
  latency_ms: number | null;
  server: {
    comfyui_version?: string | null;
    python_version?: string | null;
    device_count?: number | null;
  } | null;
  system: {
    os?: string | null;
    comfyui_version?: string | null;
    python_version?: string | null;
    ram_free?: number | null;
    devices?: Array<Record<string, unknown>>;
  } | null;
  resources: ComfyUIResourcesOut;
  warnings: Array<{ code?: string; message: string }>;
  error: ComfyUIErrorInfoOut | null;
}

export interface ImageResolutionPresetOut {
  id: string;
  label: string;
  width: number;
  height: number;
}

export interface ImageUpscaleDefaultsOut {
  enabled?: boolean;
  resolution?: number | null;
  scale?: number | null;
  max_resolution?: number | null;
  dit_model?: string | null;
  vae_model?: string | null;
  device?: string | null;
  blocks_to_swap?: number | null;
  swap_io_components?: boolean | null;
  offload_device?: string | null;
  attention_mode?: string | null;
  color_correction?: string | null;
  pre_scale_megapixels?: number | null;
  pre_scale_method?: string | null;
  effective_scale?: number | null;
  [key: string]: unknown;
}

export interface ImagePostprocessDefaultsOut {
  enabled?: boolean;
  brightness?: number | null;
  contrast?: number | null;
  saturation?: number | null;
  grain_power?: number | null;
  grain_scale?: number | null;
  grain_sat?: number | null;
  [key: string]: unknown;
}

export interface ImagePresetDefaultsOut {
  checkpoint?: string;
  lora_name?: string | null;
  lora_weight?: number | null;
  positive_prompt?: string;
  negative_prompt?: string | null;
  resolution?: string;
  width?: number;
  height?: number;
  steps?: number;
  cfg?: number;
  sampler?: string;
  scheduler?: string;
  denoise?: number;
  batch_size?: number;
  sage_attention?: string | null;
  filename_prefix?: string | null;
  upscale?: ImageUpscaleDefaultsOut;
  postprocess?: ImagePostprocessDefaultsOut;
  [key: string]: unknown;
}

export interface ImagePresetOut {
  id: string;
  name: string;
  description?: string | null;
  workflow?: string | null;
  source_workflow?: string | null;
  defaults: ImagePresetDefaultsOut;
  resolutions: ImageResolutionPresetOut[];
  upscale_resolutions?: number[];
  checkpoint_hints?: string[];
  notes?: string[];
}

export interface ImagePresetsOut {
  count: number;
  presets: ImagePresetOut[];
}

export interface ImageUpscaleOptionsIn {
  enabled?: boolean;
  resolution?: number | null;
  scale?: number | null;
  max_resolution?: number | null;
  dit_model?: string | null;
  vae_model?: string | null;
  device?: string | null;
  blocks_to_swap?: number | null;
  swap_io_components?: boolean | null;
  offload_device?: string | null;
  attention_mode?: string | null;
  color_correction?: string | null;
  pre_scale_megapixels?: number | null;
  pre_scale_method?: string | null;
}

export interface ImagePostprocessOptionsIn {
  enabled?: boolean;
  brightness?: number | null;
  contrast?: number | null;
  saturation?: number | null;
  grain_power?: number | null;
  grain_scale?: number | null;
  grain_sat?: number | null;
}

export interface ImageGenerateBody {
  preset?: string;
  checkpoint?: string | null;
  lora_name?: string | null;
  lora_weight?: number | null;
  prompt: string;
  negative_prompt?: string | null;
  resolution?: string | null;
  width?: number | null;
  height?: number | null;
  steps?: number | null;
  cfg?: number | null;
  sampler?: string | null;
  scheduler?: string | null;
  seed?: number | null;
  batch_size?: number | null;
  denoise?: number | null;
  upscale?: ImageUpscaleOptionsIn | null;
  postprocess?: ImagePostprocessOptionsIn | null;
  sage_attention?: string | null;
  filename_prefix?: string | null;
}

export interface ImageArtifactOut {
  index: number;
  filename: string;
  comfy_filename?: string | null;
  subfolder?: string | null;
  type?: string | null;
  node_id?: string | null;
  asset_id: string;
  artifact_id?: string;
  content_url: string;
  thumb_url?: string | null;
  content_type: string;
  size_bytes: number;
  sha256: string;
  width: number;
  height: number;
  path?: string;
}

export interface ImageJobOut {
  id: string;
  kind?: string;
  status: 'queued' | 'submitted' | 'running' | 'completed' | 'failed' | 'cancelled' | string;
  preset: string;
  workflow: string | null;
  comfy_prompt_id: string | null;
  model: string | null;
  checkpoint: string | null;
  lora: { name: string; weight: number } | null;
  lora_name: string | null;
  lora_weight: number | null;
  prompt: string;
  positive_prompt?: string;
  negative_prompt: string | null;
  width: number;
  height: number;
  steps: number;
  cfg: number;
  sampler: string;
  scheduler: string;
  seed: number;
  batch_size: number;
  resolution?: string | null;
  upscale: Record<string, unknown>;
  postprocess: Record<string, unknown>;
  params?: Record<string, unknown>;
  request?: Record<string, unknown>;
  workflow_api?: Record<string, unknown>;
  workflow_node_count?: number;
  images: ImageArtifactOut[];
  image_urls: string[];
  duration_ms: number | null;
  submit_ms?: number | null;
  elapsed_ms?: number;
  created_by?: string | null;
  created_at: string;
  started_at?: string | null;
  updated_at?: string | null;
  finished_at?: string | null;
  error: ComfyUIErrorInfoOut | null;
  result?: Record<string, unknown>;
}

export interface ImageHistoryOut {
  count: number;
  jobs: ImageJobOut[];
}

/* ── 影片換臉 / 換人（本地 ComfyUI H3 FaceRefine） ─────────────── */

export interface FaceSwapErrorOut {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export interface FaceSwapShotOut {
  index: number;
  name: string;
  start_frame: number;
  end_frame: number;
  frame_count: number;
  status: string;
  face_count?: number | null;
  faces_found_frames?: number | null;
  lost_frames?: number | null;
  redrawn?: boolean | null;
  duration_ms?: number | null;
  ref_source?: string | null;
  comfy_prompt_id?: string | null;
  output_filename?: string | null;
  params?: Record<string, unknown> | null;
  report?: string | null;
  report_parsed?: Record<string, unknown> | null;
  error?: FaceSwapErrorOut | null;
}

export interface FaceSwapOutputOut {
  asset_id: string;
  artifact_id?: string;
  filename: string;
  content_url: string;
  thumb_url?: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  width?: number | null;
  height?: number | null;
  fps?: number | null;
  frame_count?: number | null;
  duration_ms?: number | null;
  has_audio?: boolean | null;
  path?: string;
}

export interface FaceSwapCompareOut {
  frame: number;
  t: number;
  source_asset_id: string;
  source_content_url: string;
  source_filename?: string;
  output_asset_id: string;
  output_content_url: string;
  output_filename?: string;
  pair_asset_id: string;
  pair_content_url: string;
  pair_filename?: string;
}

export interface FaceSwapQaOut {
  status: string;
  verdict: string;
  identity_score?: number | null;
  checks: Record<string, unknown>;
  metrics: Record<string, unknown>;
  face_check?: { available: boolean; reason?: string | null };
  warnings: string[];
}

export interface FaceSwapProgressOut {
  stage: string;
  percent: number;
  shot_index?: number;
  shot_total?: number;
  current_shot?: string | null;
  current_shot_index?: number | null;
  current_shot_range?: string | null;
  current_shot_frames?: number | null;
  message?: string | null;
  warnings?: string[];
  updated_at?: string;
}

export interface FaceSwapJobOut {
  id: string;
  kind?: string;
  status: string;
  mode: string;
  source_asset_id: string | null;
  source_filename?: string | null;
  reference_asset_id?: string | null;
  reference_source?: string | null;
  cuts: number[];
  cuts_method?: string | null;
  params: Record<string, unknown>;
  request?: Record<string, unknown>;
  video: Record<string, unknown>;
  shots: FaceSwapShotOut[];
  progress: FaceSwapProgressOut;
  output: FaceSwapOutputOut | null;
  comparisons: FaceSwapCompareOut[];
  artifacts: Array<Record<string, unknown>>;
  qa: FaceSwapQaOut | null;
  result?: Record<string, unknown>;
  comfy_prompt_id?: string | null;
  cancel_requested?: boolean;
  created_by?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_ms?: number | null;
  error: FaceSwapErrorOut | null;
}

export interface FaceSwapHistoryOut {
  count: number;
  jobs: FaceSwapJobOut[];
}

export interface FaceSwapJobBody {
  source_video: string;
  mode: 'refine' | 'swap' | 'character_swap' | 'replace';
  reference_image?: string | null;
  auto_shot_split?: boolean;
  cuts?: number[] | null;
  cut_threshold?: number | null;
  denoise?: number | null;
  steps?: number | null;
  seed?: number | null;
  canvas?: number | null;
  crop_factor?: number | null;
  feather?: number | null;
  mask_dilation?: number | null;
  face_select?: string | null;
  face_select_index?: number | null;
  shot_options?: Array<Record<string, unknown>>;
  consent_confirmed?: boolean;
  prompt?: string | null;
  details?: string | null;
  action?: string | null;
  auto_details?: boolean;
  width?: number | null;
  height?: number | null;
  prompt_clip_name?: string | null;
  turbo_lora?: string | null;
  turbo_lora_strength?: number | null;
  swap_lora?: string | null;
  swap_lora_strength?: number | null;
  guide_frame_idx?: number | null;
}

export interface FaceSwapModeStatusOut {
  available: boolean;
  reasons?: string[];
  reserved?: boolean;
  reason?: string;
}

export interface FaceSwapModelCheckOut {
  name: string;
  available: boolean;
}

export interface FaceSwapStatusOut {
  available: boolean;
  ok: boolean;
  base_url: string;
  checked_at?: string | null;
  latency_ms?: number | null;
  server?: Record<string, unknown> | null;
  system?: Record<string, unknown> | null;
  resources: {
    nodes: Record<string, boolean>;
    optional_nodes: Record<string, boolean>;
    models: {
      unets: string[];
      loras: string[];
      clips: string[];
      vaes: string[];
      detectors: string[];
      defaults: Record<string, FaceSwapModelCheckOut>;
      missing_defaults: Array<{ key: string; name: string }>;
      character_swap_defaults?: Record<string, FaceSwapModelCheckOut>;
      missing_character_swap_defaults?: Array<{ key: string; name: string }>;
    };
    missing_nodes: string[];
  };
  modes: {
    refine: FaceSwapModeStatusOut;
    swap: FaceSwapModeStatusOut;
    character_swap?: FaceSwapModeStatusOut;
    replace: FaceSwapModeStatusOut;
  };
  prerequisites: Record<string, Record<string, unknown>>;
  defaults: {
    denoise?: Record<string, number>;
    steps?: number;
    canvas?: number;
    crop_factor?: number;
    feather?: number;
    mask_dilation?: number;
    models?: Record<string, string>;
    modes?: string[];
    [key: string]: unknown;
  };
  warnings: Array<{ code: string; message: string }>;
  error: FaceSwapErrorOut | null;
}

/* ---------- ComfyUI 視頻生成（SingularityV3） ---------- */

export interface ComfyVideoErrorOut {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export interface ComfyVideoProgressOut {
  stage: string;
  percent?: number | null;
  value?: number | null;
  max?: number | null;
  node?: string | null;
  queue_state?: string | null;
  position?: number | null;
  queue_length?: number | null;
  message?: string | null;
  elapsed_ms?: number | null;
  updated_at?: string | null;
}

export interface ComfyVideoOutputOut {
  asset_id: string;
  artifact_id?: string;
  filename: string;
  content_type: string;
  content_url: string;
  thumb_url?: string | null;
  size_bytes: number;
  sha256: string;
  path: string;
  mp4_path?: string;
  video_url?: string;
  thumbnail_asset_id?: string | null;
  thumbnail_url?: string | null;
  thumbnail_path?: string | null;
  width?: number;
  height?: number;
  fps?: number | null;
  frame_count?: number | null;
  duration_ms?: number | null;
  has_audio?: boolean | null;
  video_codec?: string | null;
  audio_codec?: string | null;
  comfy_filename?: string | null;
  subfolder?: string | null;
  type?: string | null;
  node_id?: string | null;
}

export interface ComfyVideoSegmentOut {
  start_frame: number;
  end_frame: number;
}

export interface ComfyVideoJobOut {
  id: string;
  kind?: string;
  status: 'queued' | 'submitted' | 'running' | 'completed' | 'failed' | 'cancelled' | string;
  template: string;
  comfy_prompt_id: string | null;
  model: string | null;
  unet_name?: string | null;
  seed: number | null;
  width: number;
  height: number;
  segments: number;
  fps: number;
  duration_seconds: number | null;
  prompt: string | null;
  prompts: string[];
  global_prompt?: string;
  segment_ranges?: ComfyVideoSegmentOut[];
  steps?: number | null;
  denoise?: number | null;
  scheduler?: string | null;
  sampler?: string | null;
  second_pass?: boolean | null;
  second_pass_model?: string | null;
  second_pass_high_steps?: number | null;
  input_image_asset_id?: string | null;
  input_image_name?: string | null;
  params: Record<string, unknown>;
  request?: Record<string, unknown>;
  progress: ComfyVideoProgressOut;
  output: ComfyVideoOutputOut | null;
  workflow_api?: Record<string, unknown>;
  workflow_node_count?: number;
  duration_ms: number | null;
  submit_ms?: number | null;
  elapsed_ms?: number | null;
  gpu_lease_id?: string | null;
  cancel_requested?: boolean;
  created_by?: string | null;
  created_at: string | null;
  updated_at?: string | null;
  submitted_at?: string | null;
  finished_at?: string | null;
  error: ComfyVideoErrorOut | null;
  result?: Record<string, unknown>;
}

export interface ComfyVideoHistoryOut {
  count: number;
  jobs: ComfyVideoJobOut[];
}

export interface ComfyVideoJobBody {
  template?: string;
  prompt?: string | null;
  segment_prompts?: string[] | null;
  global_prompt?: string;
  seed?: number | null;
  input_image?: string | null;
  input_image_name?: string | null;
  input_image_width?: number | null;
  input_image_height?: number | null;
  resolution?: string | null;
  width?: number | null;
  height?: number | null;
  segment_count?: number | null;
  overlap_frames?: number | null;
  fps?: number | null;
  unet_name?: string | null;
  clip_name?: string | null;
  video_vae?: string | null;
  audio_vae?: string | null;
  steps?: number | null;
  denoise?: number | null;
  scheduler?: string | null;
  sampler?: string | null;
  second_pass?: boolean | null;
  second_pass_model?: string | null;
  second_pass_high_steps?: number | null;
  video_audio_enabled?: boolean | null;
  continue_audio_latent?: boolean | null;
  ref_image_size?: string | null;
  filename_prefix?: string | null;
}

export interface ComfyVideoModelCheckOut {
  name: string | null;
  available: boolean;
}

export interface ComfyVideoResolutionOut {
  id: string;
  label: string;
  width: number;
  height: number;
}

export interface ComfyVideoStatusOut {
  available: boolean;
  ok: boolean;
  base_url: string;
  checked_at?: string | null;
  latency_ms?: number | null;
  server?: { comfyui_version?: string | null; python_version?: string | null; device_count?: number } | null;
  system?: Record<string, unknown> | null;
  gpu?: {
    devices: Array<{
      name?: string | null;
      type?: string | null;
      index?: number | null;
      vram_total_mb?: number | null;
      vram_free_mb?: number | null;
    }>;
    device_count: number;
    name?: string | null;
    total_vram_mb?: number | null;
    free_vram_mb?: number | null;
  };
  resources: {
    nodes: Record<string, boolean>;
    node_count: number;
    models: {
      unets: string[];
      clips: string[];
      vaes: string[];
      upscalers: string[];
      defaults: Record<string, ComfyVideoModelCheckOut>;
      missing_defaults: Array<{ key: string; name: string | null }>;
    };
    missing_nodes: string[];
  };
  template?: string;
  defaults: Record<string, unknown>;
  resolutions?: ComfyVideoResolutionOut[];
  models?: Array<Record<string, unknown>>;
  lease_policy?: Record<string, unknown>;
  prerequisites?: Record<string, Record<string, unknown>>;
  templates?: Array<{ id: string; name?: string | null }>;
  warnings: Array<{ code: string; message: string }>;
  error: ComfyVideoErrorOut | null;
}

export interface ComfyVideoTemplateOut {
  id: string;
  name?: string | null;
  description?: string | null;
  defaults: Record<string, unknown>;
  resolutions: ComfyVideoResolutionOut[];
  models: Array<Record<string, unknown>>;
  nodes: Record<string, { class_type?: string; role?: string }>;
  node_count: number;
  nodes_present: string[];
  notes: string[];
}

export interface ComfyVideoTemplatesOut {
  count: number;
  templates: ComfyVideoTemplateOut[];
}

/* ---------- 專案體檢（GET /health/project） ---------- */

export interface ProjectHealthItemOut {
  code: string;
  area: string;
  message: string;
  suggestion?: string;
  details?: Record<string, unknown>;
}

export interface ProjectHealthNextStepOut {
  code: string;
  priority: string;
  area?: string;
  message: string;
  reason?: string;
}

export interface ProjectHealthOut {
  schema: string;
  checked_at: string;
  status: string;
  ok: boolean;
  ready: ProjectHealthItemOut[];
  blocking: ProjectHealthItemOut[];
  warnings: ProjectHealthItemOut[];
  next_steps: ProjectHealthNextStepOut[];
  summary: string;
  scope: {
    series_id?: string | null;
    episode_id?: string | null;
    series: string[];
    episodes: string[];
    shot_count: number;
  };
  counts: Record<string, unknown>;
  last_failure: Record<string, unknown> | null;
  config_diagnosis: Array<Record<string, unknown>>;
  services: Record<string, unknown>;
}

/* ---------- 模型接入助手（/providers/setup*） ---------- */

export interface ProviderSetupAdapterOut {
  type: string;
  path: string;
  poll_url: string | null;
  result_json_path: string | null;
  models_path?: string | null;
  auth_header?: string;
  auth_prefix?: string;
  field_placeholders?: Record<string, string>;
  models_fetch?: Record<string, unknown>;
  workflow_template?: string | null;
  [key: string]: unknown;
}

export interface ProviderSetupDraftOut {
  schema: string;
  source: string;
  kind: string;
  provider_id: string;
  name: string;
  base_url: string | null;
  models: string[];
  default_model: string | null;
  local: boolean;
  adapter: ProviderSetupAdapterOut;
  env: Record<string, unknown>;
  route: Record<string, unknown> | null;
  notes: string | null;
  warnings: string[];
  missing: string[];
  user_actions: string[];
  llm: {
    used: boolean;
    reason: string | null;
    provider: string | null;
    model: string | null;
    error?: string | null;
    latency_ms?: number;
  };
}

export interface ProviderSetupDraftBody {
  docs: string;
  kind?: string;
  provider_id?: string;
  name?: string;
  task?: string;
  prefer_llm?: boolean;
  provider?: string;
  model?: string;
}

export interface ProviderSetupTestBody {
  base_url: string;
  models_path?: string;
  auth_header?: string;
  auth_prefix?: string;
  api_key?: string;
  timeout?: number;
  allow_private?: boolean;
}

export interface ProviderSetupTestOut {
  schema: string;
  ok: boolean;
  status_code: number | null;
  latency_ms: number | null;
  url: string;
  models: string[];
  model_count: number;
  warning: string | null;
  error: { code: string; message: string } | null;
  key_persisted: boolean;
  tested_at: string;
}

export interface ProviderSetupSaveBody {
  provider_id: string;
  name: string;
  kind: string;
  base_url: string;
  models: string[];
  default_model?: string | null;
  adapter: Record<string, unknown>;
  env?: Record<string, unknown>;
  route?: Record<string, unknown> | null;
  notes?: string | null;
  source?: string | null;
  expected_version?: number | null;
}

export interface ProviderSetupRecordOut {
  provider_id: string;
  name: string;
  kind: string;
  base_url: string;
  models: string[];
  default_model: string | null;
  adapter: Record<string, unknown>;
  env: Record<string, unknown>;
  route: Record<string, unknown> | null;
  notes: string | null;
  source: string | null;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  version: number;
}

export interface ProviderSetupSaveOut {
  saved: boolean;
  setup: ProviderSetupRecordOut;
  persisted_key: boolean;
  env_snippet: {
    api_key_env: string | null;
    export_lines: string[];
    env_vars: Record<string, string>;
    note: string;
  };
  next_steps: string[];
}

export interface ProviderSetupListOut {
  setups: ProviderSetupRecordOut[];
  count: number;
}
