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
