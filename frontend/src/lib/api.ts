import {
  JOBS,
  MODEL_ROUTES,
  ONLINE_PROVIDERS,
  PROMPT_TASKS,
  REVIEW_QUEUE,
  SERIES_LIST,
  USAGE_ENTRIES,
  EP07_BEATS,
  EP07_SCRIPT_VERSIONS,
  EP07_SHOTS,
  findSeries,
} from './mock';
import type { Series } from './types';
import { clearAllOfflineStorage, clearServiceWorkerApiCaches, tokenFingerprint } from './offlineKeys';
import type {
  AgentConnectionOut,
  ApiErrorBody,
  ApiKeyCreateBody,
  ApiKeyCreateResult,
  ApiKeyOut,
  ApprovalCreateBody,
  ApprovalDecisionBody,
  ApprovalDecisionOut,
  ApprovalOut,
  ArtifactListOut,
  ArtifactOut,
  AssetBlobResult,
  AssetListFilters,
  AssetListPage,
  AssetOut,
  AssembleBody,
  AssembleOut,
  AudioAssetOut,
  AudioDeliveryGateOut,
  AudioGenerationOut,
  AuditReportOut,
  AuditEventFilters,
  AuditEventOut,
  AuditEventsResponse,
  BackupsStatusOut,
  BackupRunBody,
  ClaimResponse,
  ClipEditOut,
  CScanRunBody,
  CScanHistoryFilters,
  CScanHistoryOut,
  CScanStatusOut,
  CutApproveBody,
  CutCreateBody,
  CutListOut,
  CutOut,
  CutPatchBody,
  CutTimelineOut,
  DeliverBody,
  DeliverOut,
  DeliverableFileOut,
  DialogueCheckBody,
  DialogueCheckOut,
  DialogueStrategyBody,
  DialogueStrategyOut,
  DubbingCancelBody,
  DubbingEpisodeBody,
  DubbingJobBody,
  DubbingJobOut,
  EpisodeTracksOut,
  GpuLeaseFilters,
  GpuLeaseOut,
  GpuHistoryFilters,
  GpuHistoryOut,
  GpuLeasesResponse,
  GpuMetricsOut,
  ImpactBody,
  ImpactOut,
  LibraryAssetDeleteResult,
  LibraryAssetFilters,
  LibraryAssetListPage,
  LibraryAssetOut,
  LibraryCardFilters,
  LibraryCardDeleteResult,
  LibraryCharacterCreateBody,
  LibraryCharacterOut,
  LibraryCharacterUpdateBody,
  LibraryLicenseUpdateBody,
  LibraryLicenseUpdateResult,
  LibraryLicenseInfo,
  LibraryModelCreateBody,
  LibraryModelFilters,
  LibraryModelKind,
  LibraryModelOut,
  LibraryModelUpdateBody,
  LibraryReferenceImage,
  LibrarySceneCreateBody,
  LibrarySceneOut,
  LibrarySceneUpdateBody,
  LibraryUploadBody,
  MusicGenerateBody,
  MusicSelectBody,
  MusicSelectOut,
  OpsRunFilters,
  OpsRunOut,
  OpsRunsResponse,
  OpenApiSummaryOut,
  ResolveExportOut,
  SfxGenerateBody,
  SubtitlesBody,
  SubtitlesOut,
  SubtitleArtifactOut,
  SystemDiskOut,
  SystemPrincipalOut,
  SystemStatusOut,
  TracksPatchBody,
  TrainingBakeBody,
  TrainingBakeOut,
  TrainingCheckpointOut,
  TrainingDatasetCreateBody,
  TrainingDatasetItemBody,
  TrainingDatasetItemOut,
  TrainingDatasetOut,
  TrainingEvalBody,
  TrainingEvalOut,
  TrainingExportOut,
  TrainingJobCancelBody,
  TrainingJobCreateBody,
  TrainingJobFilters,
  TrainingJobOut,
  TrainingJobRetryBody,
  TrainingPromoteBody,
  TrainingRetireBody,
  TrainingSkillCreateBody,
  TrainingSkillFilters,
  TrainingSkillOut,
  TrainingSkillPatchBody,
  TrainingSnapshotBody,
  TrackRefOut,
  VoiceCloneBody,
  VoiceCloneOut,
  VoiceConsentUpdateBody,
  VoiceConsentUpdateOut,
  VoiceConsentRecordOut,
  VoiceCreateBody,
  VoiceDesignBody,
  VoiceDesignOut,
  VoiceOut,
  VoicePatchBody,
  VoiceRevokeBody,
  VoiceRevokeOut,
  DiffResponseOut,
  EngineInfo,
  EpisodeCreateBody,
  EpisodeOut,
  EpisodeSummaryOut,
  EventItemOut,
  FreeEngineResult,
  FreeRenderBody,
  GenerateAcceptedOut,
  GenerateScriptBody,
  HealthResponse,
  HostResponse,
  JobPatchBody,
  JobRecord,
  LeaseResponse,
  ModelRoutePatchBody,
  PromptTaskCreateBody,
  PromptTaskCreateResponse,
  PromptTaskListResponse,
  PromptTaskOut,
  PromptSubmissionBody,
  ProviderInfo,
  ProviderModelsResponse,
  ProviderTestResponse,
  ProviderSetupAdapterOut,
  ProviderSetupDraftBody,
  ProviderSetupDraftOut,
  ProviderSetupListOut,
  ProviderSetupSaveBody,
  ProviderSetupSaveOut,
  ProviderSetupTestBody,
  ProviderSetupTestOut,
  ProjectHealthOut,
  RenderOut,
  RenderResponse,
  RetakeBody,
  ReviewQueueFilters,
  ReviewRecordOut,
  RouteBodyIn,
  RouteOut,
  ScriptValidateBody,
  ScriptVersionOut,
  ScriptVersionSummaryOut,
  ScriptWriteBody,
  SeriesCreateBody,
  SeriesOut,
  SeriesUpdateBody,
  ShotRenderBody,
  AudioPolicyUpdateBody,
  UsageFilters,
  UsageResponse,
  ValidationResultOut,
  VerdictBody,
  VlmReviewBody,
  VlmReviewResultOut,
  WebhookDeliveryListOut,
  WebhookDeleteResultOut,
  WebhookSubscriptionCreateBody,
  WebhookSubscriptionListOut,
  WebhookSubscriptionOut,
  WebhookSubscriptionUpdateBody,
  WebhookTestResultOut,
  DailyReportGenerateBody,
  DailyReportOut,
  GpuLeaseCreateBody,
  GpuLeaseReleaseResultOut,
  BlindReviewAggregateOut,
  BlindReviewCloseOut,
  BlindReviewCreateBody,
  BlindReviewNextOut,
  BlindReviewProgressOut,
  BlindReviewSessionOut,
  BlindReviewVoteChoice,
  BlindReviewVoteIn,
  BlindReviewVoteResultOut,
  CharacterSimilarityOut,
  CharacterSimilarityRequestBody,
  ComfyUIStatusOut,
  ArtifactDeleteOptions,
  ArtifactDeleteResultOut,
  RenderDeleteOptions,
  RenderDeleteResultOut,
  ImageArtifactOut,
  ImageGenerateBody,
  ImageHistoryOut,
  ImageJobOut,
  ImagePresetOut,
  ImagePresetsOut,
  ComfyVideoHistoryOut,
  ComfyVideoJobBody,
  ComfyVideoJobOut,
  ComfyVideoStatusOut,
  ComfyVideoTemplatesOut,
  FaceSwapCompareOut,
  FaceSwapHistoryOut,
  FaceSwapJobBody,
  FaceSwapJobOut,
  FaceSwapModelCheckOut,
  FaceSwapOutputOut,
  FaceSwapShotOut,
  FaceSwapStatusOut,
} from './backendTypes';

/**
 * Tela Studio typed API client（對齊 integration branch 實際 /api/v1 路由）。
 *
 * 模式：
 *  - `VITE_API_MODE=mock`（預設）：MockTelaApi，不發任何網路請求，頁面使用既有 mock.ts 展示。
 *  - `VITE_API_MODE=live`：HttpTelaApi，fetch + AbortController/timeout + Bearer token。
 *
 * Base URL：`VITE_API_BASE_URL`（預設 `/api/v1`；vite dev server 已把 `/api` proxy 到 127.0.0.1:8000，可用 TELA_PORT／VITE_BACKEND_TARGET 覆寫）。
 * Token：設定頁／Agent 與 API 頁輸入，只存 localStorage（key: tela-api-token）；或開發用環境變數
 * `VITE_TELA_TOKEN`（相容舊名 `VITE_API_TOKEN`）。Token 不會出現在 console／log／DOM。
 */

export type ApiMode = 'mock' | 'live';

export const DEFAULT_API_BASE_URL = '/api/v1';
const TOKEN_STORAGE_KEY = 'tela-api-token';
const TOKEN_CHANGE_EVENT = 'tela-token-changed';
const DEFAULT_TIMEOUT_MS = 15000;
const SSE_TIMEOUT_SECONDS = 25;

/* ── 環境設定 ─────────────────────────────────────────────── */

function envString(name: string): string {
  const value = (import.meta.env as Record<string, unknown>)[name];
  return typeof value === 'string' ? value.trim() : '';
}

export function getApiMode(): ApiMode {
  return envString('VITE_API_MODE').toLowerCase() === 'live' ? 'live' : 'mock';
}

export function normalizeBaseUrl(raw: string): string {
  const trimmed = (raw || '').trim();
  if (!trimmed) return DEFAULT_API_BASE_URL;
  // 保留相對路徑（/api/v1），只移除結尾斜線。
  return trimmed.replace(/\/+$/, '') || DEFAULT_API_BASE_URL;
}

export function getApiBaseUrl(): string {
  return normalizeBaseUrl(
    envString('VITE_API_BASE_URL') || envString('VITE_API_BASE') || DEFAULT_API_BASE_URL,
  );
}

/* ── Token 儲存（只存 localStorage，不寫 log） ────────────── */

function storageAvailable(): boolean {
  try {
    return typeof window !== 'undefined' && typeof window.localStorage !== 'undefined';
  } catch {
    return false;
  }
}

export function readStoredToken(): string {
  if (!storageAvailable()) return '';
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY) ?? '';
  } catch {
    return '';
  }
}

export function configuredEnvToken(): string {
  return envString('VITE_TELA_TOKEN') || envString('VITE_API_TOKEN');
}

export function currentToken(): string {
  return readStoredToken() || configuredEnvToken();
}

function emitTokenChange(): void {
  if (typeof window === 'undefined') return;
  try {
    window.dispatchEvent(new Event(TOKEN_CHANGE_EVENT));
  } catch {
    /* 忽略事件派送失敗 */
  }
}

export function setApiToken(token: string): void {
  const value = token.trim();
  if (!value) {
    clearApiToken();
    return;
  }
  const previousFingerprint = tokenFingerprint(currentToken());
  if (storageAvailable()) {
    try {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, value);
    } catch {
      /* localStorage 不可用時忽略（仍有 env token 可用） */
    }
  }
  if (tokenFingerprint(currentToken()) !== previousFingerprint) {
    clearAllOfflineStorage();
    clearServiceWorkerApiCaches();
  }
  emitTokenChange();
}

export function clearApiToken(): void {
  if (storageAvailable()) {
    try {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY);
    } catch {
      /* 忽略 */
    }
  }
  // Never leave a previous user's cached review queue / pending verdicts or
  // service-worker API buckets readable after logout or token clear.
  clearAllOfflineStorage();
  clearServiceWorkerApiCaches();
  emitTokenChange();
}

if (typeof window !== 'undefined') {
  window.addEventListener('storage', (event) => {
    if (event.key === TOKEN_STORAGE_KEY) {
      clearAllOfflineStorage();
      clearServiceWorkerApiCaches();
    }
  });
}

export function maskToken(token: string): string {
  if (!token) return '（未設定）';
  if (token.length <= 8) return '••••••••';
  return `${token.slice(0, 4)}••••••••${token.slice(-4)}`;
}

export interface TokenSummary {
  hasToken: boolean;
  masked: string;
  source: 'localStorage' | 'env' | 'none';
  stored: boolean;
  envConfigured: boolean;
}

export function tokenSummary(): TokenSummary {
  const stored = readStoredToken();
  const env = configuredEnvToken();
  const token = stored || env;
  return {
    hasToken: Boolean(token),
    masked: maskToken(token),
    source: stored ? 'localStorage' : env ? 'env' : 'none',
    stored: Boolean(stored),
    envConfigured: Boolean(env),
  };
}

export function subscribeToken(listener: () => void): () => void {
  if (typeof window === 'undefined') return () => undefined;
  const handler = () => listener();
  window.addEventListener(TOKEN_CHANGE_EVENT, handler);
  window.addEventListener('storage', handler);
  return () => {
    window.removeEventListener(TOKEN_CHANGE_EVENT, handler);
    window.removeEventListener('storage', handler);
  };
}

export function newIdempotencyKey(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID();
    }
  } catch {
    /* fallback below */
  }
  return `idem-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

/* ── 錯誤型別與友善訊息 ─────────────────────────────────── */

export type ApiErrorKind = 'http' | 'network' | 'timeout';

export class ApiError extends Error {
  status: number;
  code: string;
  details: Record<string, unknown>;
  requestId?: string;
  kind: ApiErrorKind;

  constructor(
    status: number,
    code: string,
    message?: string,
    opts?: { details?: Record<string, unknown>; requestId?: string; kind?: ApiErrorKind },
  ) {
    super(message ?? code);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = opts?.details ?? {};
    this.requestId = opts?.requestId;
    this.kind = opts?.kind ?? (status === 0 ? 'network' : 'http');
  }
}

export interface ApiErrorInfo {
  title: string;
  message: string;
  hint: string;
  status: number;
  code: string;
  auth: boolean;
  stale: boolean;
  validation: boolean;
  offline: boolean;
  requestId?: string;
  problems: string[];
}

function problemsFromDetails(details: Record<string, unknown>): string[] {
  const problems: string[] = [];
  const raw = details.problems;
  if (Array.isArray(raw)) {
    for (const item of raw) {
      if (typeof item === 'string') problems.push(item);
      else if (item && typeof item === 'object') {
        const p = item as Record<string, unknown>;
        const path = typeof p.path === 'string' ? p.path : '';
        const message = typeof p.message === 'string' ? p.message : '';
        const code = typeof p.code === 'string' ? p.code : '';
        const text = [path, message || code].filter(Boolean).join('：');
        if (text) problems.push(text);
      }
    }
  }
  const fields = details.fields;
  if (Array.isArray(fields)) {
    for (const field of fields) {
      if (typeof field === 'string') problems.push(`欄位錯誤：${field}`);
      else if (Array.isArray(field)) problems.push(`欄位錯誤：${field.join('.')}`);
    }
  }
  const missing = details.missing;
  if (Array.isArray(missing)) {
    for (const item of missing) {
      if (typeof item === 'string') problems.push(`缺少 required 項目：${item}`);
      else if (item && typeof item === 'object') {
        const entry = item as Record<string, unknown>;
        const label = typeof entry.type === 'string' ? entry.type : typeof entry.track_type === 'string' ? entry.track_type : '';
        if (label) problems.push(`缺少 required 項目：${label}`);
      }
    }
  }
  const reasons = details.reasons;
  if (Array.isArray(reasons)) {
    for (const item of reasons) {
      if (typeof item === 'string') {
        problems.push(item);
      } else if (item && typeof item === 'object') {
        const entry = item as Record<string, unknown>;
        const gate = typeof entry.gate === 'string' ? `[${entry.gate}] ` : '';
        const code = typeof entry.code === 'string' ? `${entry.code}：` : '';
        const message = typeof entry.message === 'string' ? entry.message : '';
        const line = `${gate}${code}${message}`.trim();
        if (line) problems.push(line);
      }
    }
  }
  const gates = details.gates;
  if (Array.isArray(gates)) {
    for (const item of gates) {
      if (item && typeof item === 'object') {
        const gate = item as Record<string, unknown>;
        if (gate.passed === false && typeof gate.gate === 'string') {
          if (!problems.some((line) => line.includes(gate.gate as string))) {
            problems.push(`交付 gate 未通過：${gate.gate}`);
          }
        }
      }
    }
  }
  const blocked = details.blocked;
  if (Array.isArray(blocked)) {
    for (const item of blocked) {
      if (item && typeof item === 'object') {
        const entry = item as Record<string, unknown>;
        const assetId = typeof entry.asset_id === 'string' ? entry.asset_id : '（cut／episode）';
        const reasons = Array.isArray(entry.reasons)
          ? entry.reasons.filter((reason): reason is string => typeof reason === 'string').join('、')
          : '';
        problems.push(`音訊交付阻擋：${assetId}（${reasons || 'unknown'}）`);
      }
    }
  }
  const conflict = details.conflict;
  if (conflict && typeof conflict === 'object') {
    const data = conflict as Record<string, unknown>;
    const label = typeof data.trigger_word === 'string' ? data.trigger_word : typeof data.skill_name === 'string' ? data.skill_name : typeof data.name === 'string' ? data.name : '';
    if (label) problems.push(`衝突對象：${label}${typeof data.message === 'string' ? `（${data.message}）` : ''}`);
  }
  if (typeof details.current_version === 'number') {
    problems.push(`目前版本：${details.current_version}（請重新整理後以最新 expected_version 重送）`);
  }
  if (typeof details.field === 'string' && details.field.trim()) {
    const reason = typeof details.reason === 'string' ? `（${details.reason}）` : '';
    problems.push(`欄位 ${details.field}${reason}`);
  } else if (typeof details.reason === 'string' && details.reason.trim()) {
    problems.push(`原因：${details.reason}`);
  }
  if (typeof details.limit_bytes === 'number') {
    problems.push(`大小上限：${details.limit_bytes} bytes`);
  }
  const references = details.references;
  if (Array.isArray(references)) {
    for (const item of references) {
      if (typeof item === 'string') {
        problems.push(`參照：${item}`);
      } else if (item && typeof item === 'object') {
        const entry = item as Record<string, unknown>;
        const type = typeof entry.type === 'string' ? entry.type : 'reference';
        const id = typeof entry.id === 'string' ? entry.id : '';
        const extra = [
          typeof entry.kind === 'string' ? entry.kind : '',
          typeof entry.episode_id === 'string' ? `episode ${entry.episode_id}` : '',
          typeof entry.gate === 'string' ? entry.gate : '',
          typeof entry.status === 'string' ? entry.status : '',
          typeof entry.artifact_id === 'string' ? `artifact ${entry.artifact_id}` : '',
        ]
          .filter(Boolean)
          .join(' · ');
        const line = [type, id].filter(Boolean).join(' ') + (extra ? `（${extra}）` : '');
        if (line.trim()) problems.push(`參照：${line}`);
      }
    }
  }
  const activeJobs = details.active_jobs;
  if (Array.isArray(activeJobs)) {
    for (const item of activeJobs) {
      if (item && typeof item === 'object') {
        const entry = item as Record<string, unknown>;
        const type = typeof entry.type === 'string' ? entry.type : 'job';
        const id = typeof entry.id === 'string' ? entry.id : '';
        const state = typeof entry.status === 'string' ? entry.status : typeof entry.state === 'string' ? entry.state : '';
        if (id || state) {
          problems.push(`進行中工作：${type} ${id}${state ? `（${state}）` : ''}`.trim());
        }
      } else if (typeof item === 'string') {
        problems.push(`進行中工作：${item}`);
      }
    }
  }
  const cascadeTargets = details.cascade_targets;
  if (Array.isArray(cascadeTargets) && cascadeTargets.length > 0) {
    const labels = cascadeTargets
      .map((item) => (typeof item === 'string' ? item : JSON.stringify(item)))
      .join('、');
    problems.push(`可 cascade 一併刪除：${labels}`);
  }
  const warnings = details.warnings;
  if (Array.isArray(warnings)) {
    for (const item of warnings) {
      if (typeof item === 'string') problems.push(`警告：${item}`);
    }
  }
  const detail = details.detail;
  if (typeof detail === 'string' && detail.trim()) problems.push(detail);
  const hint = details.hint;
  if (typeof hint === 'string' && hint.trim()) problems.push(`提示：${hint}`);
  return problems;
}

const CONFLICT_HINTS: Record<string, string> = {
  stale_version: '資料已被更新（expected_version 不符）；請重新整理取得最新版本後再送出。',
  cut_frozen: '此 cut 已凍結（frozen）：不可再 PATCH 或重複 approve；請建立新的 cut 版本。',
  cut_not_frozen: '此 cut 尚未凍結：請先 approve（POST /cuts/{id}/approve）再 assemble／deliver／resolve-export。',
  stale_tracks: 'cut 的 tracks 已變更（stale）：請重新 approve 新版本，或先更新 tracks 再凍結。',
  empty_cut: 'cut 沒有任何 render_ids：請先 PATCH 補上片段。',
  delivery_gate_failed: '交付 gate 未通過（見下方 gates／reasons：cut 凍結、tracks、Q3 成片審核、音訊授權／同意）。',
  delivery_blocked: '音訊交付 gate 未通過：license_status 未確認（unverified）或被撤銷同意的資產不可進入 delivered。',
  approval_pending: '此操作需要人工審批：請到「Agent 與 API」或本頁審批佇列，由 admin 審批後再重試（帶 approval_request_id）。',
  approval_required: '此操作需要 approval_request：請先建立審批並由 admin 通過（外部匯出／promote 等高風險操作）。',
  approval_type_mismatch: 'approval_request 的 type 與此操作不符；請建立對應 type 的審批。',
  approval_target_mismatch: 'approval_request 的 target 與此 skill／job 不符。',
  evaluation_required: 'promote 需要先完成留出集評估（POST /training/jobs/{id}/eval）。',
  evaluation_below_threshold: '留出集評估未達門檻／未勝過基準；請調整訓練或評估後再 promote。',
  trigger_word_conflict: 'trigger_word 已被其他 active skill 或系列 style_lora 使用（如 3dsrx）；請改用其他觸發詞。',
  skill_not_promoted: '只有 promoted 的 skill 可以 bake。',
  already_promoted: '此 skill 已經 promote。',
  already_retired: '此 skill 已經 retired。',
  invalid_state: '目前狀態不允許此操作（狀態已變更請重新整理）。',
  already_decided: '此審批已判定（approved／rejected），不可重複決定。',
  dataset_not_frozen: '資料集尚未凍結（draft）：請先建立快照（POST /training/datasets/{id}/snapshot）。',
  dataset_empty: '資料集沒有項目：請先加入已核准素材。',
  manifest_missing: '找不到 manifest：請先建立不可變快照。',
  manifest_hash_mismatch: '資料集 manifest hash 不符（可能被更動）；請重新建立快照。',
  negative_in_train_split: '負樣本不可放在 train split（只能 val／eval_only）。',
  job_not_succeeded: '訓練 job 尚未成功完成，不可執行留出集評估。',
  skill_version_conflict: '同名同 semver 的 Skill 已存在；請調整 semver。',
  asset_stale: '音訊資產已標 stale（例如聲音同意已撤銷），不可選用。',
  invalid_asset_type: 'asset type 與 track_type 不符。',
  idempotency_conflict: '同一個 Idempotency-Key 被用於不同內容；請用新的 key 重送。',
  engine_disabled: '引擎目前停用（provisional／disabled）。',
  gpu_busy: 'GPU 租約忙碌中（exclusive 訓練或渲染中）；請稍後再試或降低 vram_mb。',
  exclusive_required: 'GPU 模式需為 exclusive（training job 獨佔）。',
  name_conflict: '同名角色卡或場景卡已存在（409 name_conflict）；請改用其他名稱。',
  model_conflict: '同名或同路徑的模型已註冊（409 model_conflict）；請確認 name／path 唯一。',
  voice_consent_revoked: '聲音同意已撤銷（409 voice_consent_revoked）：不可再更新同意或使用此聲音克隆。',
  voice_consent_expired: '聲音同意已到期（409 voice_consent_expired）：請更新同意後再使用。',
  invalid_path: '路徑不合法（422 invalid_path）：必須是 data_root 內的相對路徑，且不可指向目錄。',
  payload_too_large: '上傳內容超過後端大小上限（413 payload_too_large）；請縮小檔案或調整 TELA_LIBRARY_UPLOAD_MAX_BYTES。',
  artifact_in_use: 'artifact 被 delivery receipt／webhook outbox／review evidence／其他 active artifact／進行中工作參照（409 artifact_in_use）；需先解除參照，或由 admin 使用 cascade／force（active job 一律阻擋）。',
  render_in_use: 'render 被 cut／review／dataset_item／delivery_artifact 或進行中工作參照（409 render_in_use）；admin 可用 force／cascade 覆寫非 job 參照，active job 一律阻擋。',
  blind_review_closed: 'A/B 盲審 session 已關閉（409 blind_review_closed）：不可再取得題目或投票。',
  webhook_not_found: '找不到 webhook 訂閱（404 webhook_not_found）；請重新整理清單。',
};

export function describeApiError(err: unknown): ApiErrorInfo {
  if (!(err instanceof ApiError)) {
    const message = err instanceof Error ? err.message : String(err ?? '未知錯誤');
    return {
      title: '請求失敗',
      message,
      hint: '請稍後重試；若持續失敗請查看後端日誌。',
      status: 0,
      code: 'unknown_error',
      auth: false,
      stale: false,
      validation: false,
      offline: false,
      problems: [],
    };
  }
  const problems = problemsFromDetails(err.details);
  if (err.kind === 'timeout') {
    return {
      title: '請求逾時',
      message: err.message,
      hint: '後端可能忙碌或未啟動；可重新整理再試。',
      status: err.status,
      code: err.code,
      auth: false,
      stale: false,
      validation: false,
      offline: true,
      problems,
    };
  }
  if (err.kind === 'network') {
    return {
      title: '無法連線到後端',
      message: err.message,
      hint: '請確認後端已啟動（core config 預設 127.0.0.1:8000，可用 TELA_PORT 覆寫；計劃書舊值 7860）、API base URL 正確，且瀏覽器 CORS 設定允許此來源（或改用 Vite dev proxy 的 /api/v1；proxy target 可用 VITE_BACKEND_TARGET／TELA_PORT 覆寫）。',
      status: err.status,
      code: err.code,
      auth: false,
      stale: false,
      validation: false,
      offline: true,
      problems,
    };
  }
  if (err.status === 401) {
    return {
      title: '401 未認證',
      message: '缺少有效 Bearer token 或 token 已失效／被撤銷。',
      hint: '請到「設定」或「Agent 與 API」頁輸入 admin／agent token（只存 localStorage）；確認 Authorization: Bearer <token> 已帶上。',
      status: 401,
      code: err.code,
      auth: true,
      stale: false,
      validation: false,
      offline: false,
      requestId: err.requestId,
      problems,
    };
  }
  if (err.status === 403) {
    return {
      title: '403 權限不足',
      message: 'Token scope 不足、系列受限，或 admin token 嘗試從非本機呼叫。',
      hint:
        err.code === 'allow_private_requires_admin'
          ? 'allow_private 需要本機 admin token（SSRF 防護）；請改用 admin token 或關閉 allow_private。'
          : '請確認 token 具備所需 scope（read／produce／review／models／train／voice／admin）與系列限制：聲音卡／同意管理需 voice、訓練與外部匯出需 train、審批決定需 admin（且只允許本機 REST）。',
      status: 403,
      code: err.code,
      auth: true,
      stale: false,
      validation: false,
      offline: false,
      requestId: err.requestId,
      problems,
    };
  }
  if (err.status === 409) {
    const staleCodes = new Set([
      'stale_version',
      'lease_expired',
      'idempotency_conflict',
      'already_claimed',
      'already_decided',
      'superseded_review',
      'shadow_not_verdictable',
      'task_exists',
      'job_not_cancellable',
      'job_not_editable',
      'engine_disabled',
      'gpu_busy',
      'retake_no_base',
      'script_missing',
    ]);
    return {
      title: `409 衝突（${err.code}）`,
      message: err.message || '版本、租約或冪等鍵衝突。',
      hint:
        CONFLICT_HINTS[err.code] ??
        (staleCodes.has(err.code)
          ? '資料可能已被更新或 lease 已過期；請重新整理取得最新 expected_version 後再送出（不沿用舊通過結果）。'
          : '請重新整理資料後再試。'),
      status: 409,
      code: err.code,
      auth: false,
      stale: true,
      validation: false,
      offline: false,
      requestId: err.requestId,
      problems,
    };
  }
  if (err.status === 422) {
    return {
      title: `422 校驗失敗（${err.code}）`,
      message: err.message || '輸入資料或校驗未通過。',
      hint:
        err.code === 'ssrf_blocked'
          ? 'SSRF 防護拒絕此連線目標：link-local／cloud metadata 位址永遠封鎖；loopback／私有網段需 admin token 明確勾選 allow_private。'
          : '請修正下列問題後重送；422 不會建立任務。',
      status: 422,
      code: err.code,
      auth: false,
      stale: false,
      validation: true,
      offline: false,
      requestId: err.requestId,
      problems,
    };
  }
  if (err.status === 410) {
    return {
      title: '410 SSE 游標過期',
      message: '事件游標早於保留範圍。',
      hint: '請重查目前狀態快照，並以 since=0 重新訂閱事件。',
      status: 410,
      code: err.code,
      auth: false,
      stale: true,
      validation: false,
      offline: false,
      requestId: err.requestId,
      problems,
    };
  }
  if (err.status === 413) {
    return {
      title: '413 內容過大（payload_too_large）',
      message: err.message || '上傳內容超過後端允許的大小上限。',
      hint: '請縮小檔案（預設上限 25 MiB，可用 TELA_LIBRARY_UPLOAD_MAX_BYTES 覆寫）；base64 會比原檔大約 33%。',
      status: 413,
      code: err.code,
      auth: false,
      stale: false,
      validation: true,
      offline: false,
      requestId: err.requestId,
      problems,
    };
  }
  if (err.status === 429) {
    return {
      title: '429 速率限制',
      message: 'token 已超過每分鐘請求或每日寫入上限。',
      hint: '請稍後再試，或調整 token 的 rate limit／每日寫入上限。',
      status: 429,
      code: err.code,
      auth: false,
      stale: false,
      validation: false,
      offline: false,
      requestId: err.requestId,
      problems,
    };
  }
  if (err.status === 503 && err.code === 'vlm_unavailable') {
    return {
      title: '503 VLM runner 尚未注入',
      message: '後端尚未設定 app.state.vlm_runner，無法執行 VLM 影子預審。',
      hint: '此為後端部署設定問題（非前端錯誤）；請確認後端已注入 VLM runner 後再試。',
      status: 503,
      code: err.code,
      auth: false,
      stale: false,
      validation: false,
      offline: false,
      requestId: err.requestId,
      problems,
    };
  }
  if (err.status === 501) {
    const planned = err.code === 'lipsync_planned';
    return {
      title: planned ? '501 口型同步為 P1 規劃中（lipsync_planned）' : `501 尚未實作（${err.code}）`,
      message: planned
        ? 'POST /audio/lipsync（TBDub 視覺配音）列 P1，後端目前明確回 501 planned：不是前端錯誤，也不會建立任何 job。'
        : err.message || '此端點為規劃中功能，後端尚未實作。',
      hint: planned
        ? '對白策略預設沿用 H3 原生音訊＋Whisper 核對；需要口型時請等 P1 TBDub 落地或改用 external_dub 後期替換。'
        : '請確認此端點是否屬於後續里程碑（P1）；UI 已標示為「後端待接」。',
      status: 501,
      code: err.code,
      auth: false,
      stale: false,
      validation: false,
      offline: false,
      requestId: err.requestId,
      problems,
    };
  }
  if (err.status === 502) {
    return {
      title: `502 上游服務失敗（${err.code}）`,
      message: err.message || 'adapter／供應商呼叫失敗。',
      hint: '請確認 adapter（fake 或實際供應商）狀態；音訊生成失敗仍會留下 failed generation 紀錄可供查詢。',
      status: 502,
      code: err.code,
      auth: false,
      stale: false,
      validation: false,
      offline: false,
      requestId: err.requestId,
      problems,
    };
  }
  if (err.status === 503) {
    return {
      title: `503 服務不可用（${err.code}）`,
      message: err.message || '後端依賴尚未注入或暫時不可用。',
      hint: '此為後端部署設定問題（非前端錯誤）；請確認 adapters／VLM runner／evaluator 已注入後再試。',
      status: 503,
      code: err.code,
      auth: false,
      stale: false,
      validation: false,
      offline: false,
      requestId: err.requestId,
      problems,
    };
  }
  if (err.status === 404) {
    return {
      title: `404 找不到資源（${err.code}）`,
      message: err.message || '指定的資源不存在。',
      hint: '請重新整理清單，確認 id 或集數／系列是否存在。',
      status: 404,
      code: err.code,
      auth: false,
      stale: false,
      validation: false,
      offline: false,
      requestId: err.requestId,
      problems,
    };
  }
  return {
    title: `HTTP ${err.status} 錯誤（${err.code}）`,
    message: err.message || '後端回傳錯誤。',
    hint: '請查看錯誤碼與 request_id；必要時重試或查看後端日誌。',
    status: err.status,
    code: err.code,
    auth: false,
    stale: false,
    validation: false,
    offline: false,
    requestId: err.requestId,
    problems,
  };
}

/* ── Client 介面 ─────────────────────────────────────────── */

export interface SubmitPromptPayload {
  leaseToken: string;
  expectedVersion: number;
  idempotencyKey?: string;
  source: 'h3-prompt-writing' | string;
  skillVersion: string;
  nonce: string;
  signature: string;
  prompt: string;
  provider?: string | null;
  model?: string | null;
}

export type SubmitPromptResult =
  | { status: 'ready'; problems: string[]; task: PromptTaskOut }
  | { status: 'rejected'; problems: string[]; httpStatus: 422; code?: string }
  | { status: 'conflict'; error: string; httpStatus: 409; details?: Record<string, unknown> };

export interface RequestOptions {
  method?: string;
  body?: unknown;
  headers?: Record<string, string>;
  idempotencyKey?: string;
  signal?: AbortSignal;
  timeoutMs?: number;
  auth?: boolean;
}

export interface TelaApiClient {
  mode: ApiMode;
  baseUrl: string;

  /* 系統 */
  health(): Promise<HealthResponse>;
  projectHealth(options?: { series_id?: string; episode_id?: string; probe_services?: boolean }): Promise<ProjectHealthOut>;
  systemHost(): Promise<HostResponse>;
  listEngines(): Promise<EngineInfo[]>;
  probeEngine(engineId: string): Promise<EngineInfo>;
  freeEngine(engineId: string): Promise<FreeEngineResult>;

  /* 系列／集數／劇本 */
  listSeries(): Promise<SeriesOut[]>;
  createSeries(body: SeriesCreateBody, idempotencyKey?: string): Promise<SeriesOut>;
  getSeries(seriesId: string): Promise<SeriesOut>;
  updateSeries(seriesId: string, body: SeriesUpdateBody, idempotencyKey?: string): Promise<SeriesOut>;
  updateAudioPolicy(seriesId: string, body: AudioPolicyUpdateBody, idempotencyKey?: string): Promise<SeriesOut>;
  listEpisodes(seriesId: string): Promise<EpisodeSummaryOut[]>;
  createEpisode(seriesId: string, body: EpisodeCreateBody, idempotencyKey?: string): Promise<EpisodeOut>;
  getEpisode(episodeId: string): Promise<EpisodeOut>;
  getScript(episodeId: string): Promise<ScriptVersionOut>;
  putScript(episodeId: string, body: ScriptWriteBody, idempotencyKey?: string): Promise<ScriptVersionOut>;
  validateScript(episodeId: string, body: ScriptValidateBody): Promise<ValidationResultOut>;
  generateScript(episodeId: string, body: GenerateScriptBody, idempotencyKey?: string): Promise<GenerateAcceptedOut>;
  listScriptVersions(episodeId: string): Promise<ScriptVersionSummaryOut[]>;
  getScriptVersion(episodeId: string, version: number): Promise<ScriptVersionOut>;
  diffScript(episodeId: string, fromVersion: number, toVersion: number): Promise<DiffResponseOut>;

  /* 提示詞工單 */
  listPromptTasks(status?: string): Promise<PromptTaskOut[]>;
  getPromptTask(taskId: string): Promise<PromptTaskOut>;
  createPromptTasks(episodeId: string, body: PromptTaskCreateBody, idempotencyKey?: string): Promise<PromptTaskCreateResponse>;
  listEpisodePromptTasks(episodeId: string): Promise<PromptTaskListResponse>;
  claimPromptTask(taskId: string, idempotencyKey?: string): Promise<ClaimResponse>;
  heartbeatPromptTask(taskId: string, leaseToken: string, idempotencyKey?: string): Promise<LeaseResponse>;
  submitPrompt(taskId: string, payload: SubmitPromptPayload): Promise<SubmitPromptResult>;

  /* 審核中心 */
  getReviewQueue(filters?: ReviewQueueFilters): Promise<ReviewRecordOut[]>;
  getReviewQueueWithMeta(filters?: ReviewQueueFilters): Promise<{ records: ReviewRecordOut[]; fromCache: boolean }>;
  getReview(reviewId: string): Promise<ReviewRecordOut>;
  submitVerdict(reviewId: string, body: VerdictBody, idempotencyKey?: string): Promise<ReviewRecordOut>;
  vlmReview(renderId: string, body?: VlmReviewBody, idempotencyKey?: string): Promise<VlmReviewResultOut>;
  getEpisodeAuditReport(episodeId: string): Promise<AuditReportOut>;

  /* 生成／任務 */
  renderShot(shotId: string, body: ShotRenderBody, idempotencyKey?: string): Promise<RenderResponse>;
  retakeShot(shotId: string, body: RetakeBody, idempotencyKey?: string): Promise<RenderResponse>;
  freeRender(body: FreeRenderBody, idempotencyKey?: string): Promise<RenderResponse>;
  getRender(renderId: string): Promise<RenderOut>;
  listShotRenders(shotId: string): Promise<RenderOut[]>;
  listJobs(status?: string): Promise<JobRecord[]>;
  getJob(jobId: string): Promise<JobRecord>;
  cancelJob(jobId: string, expectedVersion?: number): Promise<JobRecord>;
  patchJob(jobId: string, body: JobPatchBody): Promise<JobRecord>;

  /* 供應商／路由／用量 */
  listProviders(): Promise<ProviderInfo[]>;
  listProviderModels(providerId: string): Promise<ProviderModelsResponse>;
  testProvider(providerId: string): Promise<ProviderTestResponse>;
  draftProviderSetup(body: ProviderSetupDraftBody): Promise<ProviderSetupDraftOut>;
  testProviderSetup(body: ProviderSetupTestBody): Promise<ProviderSetupTestOut>;
  saveProviderSetup(body: ProviderSetupSaveBody): Promise<ProviderSetupSaveOut>;
  listProviderSetups(): Promise<ProviderSetupListOut>;
  listModelRoutes(): Promise<RouteOut[]>;
  getModelRoute(task: string): Promise<RouteOut>;
  saveModelRoute(task: string, body: RouteBodyIn): Promise<RouteOut>;
  patchModelRoute(body: ModelRoutePatchBody): Promise<RouteOut>;
  getUsage(filters?: UsageFilters): Promise<UsageResponse>;

  /* 剪輯時間線 / tracks / 後期 / 交付 */
  listCuts(episodeId: string): Promise<CutListOut>;
  createCut(episodeId: string, body: CutCreateBody, idempotencyKey?: string): Promise<CutOut>;
  patchCut(cutId: string, body: CutPatchBody, idempotencyKey?: string): Promise<CutOut>;
  approveCut(cutId: string, body: CutApproveBody, idempotencyKey?: string): Promise<CutOut>;
  impactCut(cutId: string, body: ImpactBody): Promise<ImpactOut>;
  getEpisodeTracks(episodeId: string): Promise<EpisodeTracksOut>;
  patchEpisodeTracks(episodeId: string, body: TracksPatchBody, idempotencyKey?: string): Promise<EpisodeTracksOut>;
  assembleEpisode(episodeId: string, body: AssembleBody, idempotencyKey?: string): Promise<AssembleOut>;
  generateSubtitles(episodeId: string, body: SubtitlesBody, idempotencyKey?: string): Promise<SubtitlesOut>;
  dialogueCheck(episodeId: string, body: DialogueCheckBody, idempotencyKey?: string): Promise<DialogueCheckOut>;
  deliverEpisode(episodeId: string, body: DeliverBody, idempotencyKey?: string): Promise<DeliverOut>;
  resolveExport(
    episodeId: string,
    format: 'fcpxml' | 'edl',
    options?: { force?: boolean; cutId?: string },
  ): Promise<ResolveExportOut>;
  listArtifacts(episodeId: string, kind?: string): Promise<ArtifactListOut>;
  getArtifact(episodeId: string, artifactId: string): Promise<ArtifactOut>;
  getArtifactContent(episodeId: string, artifactId: string): Promise<string>;

  /* 音樂與音效 */
  generateMusic(body: MusicGenerateBody, idempotencyKey?: string): Promise<AudioGenerationOut>;
  generateSfx(body: SfxGenerateBody, idempotencyKey?: string): Promise<AudioGenerationOut>;
  getAudioGeneration(generationId: string): Promise<AudioGenerationOut>;
  listAudioTracks(filters?: { type?: string; episode?: string; license_status?: string }): Promise<AudioAssetOut[]>;
  listMusicLibrary(filters?: { episode?: string; license_status?: string }): Promise<AudioAssetOut[]>;
  selectEpisodeMusic(episodeId: string, body: MusicSelectBody, idempotencyKey?: string): Promise<MusicSelectOut>;
  getAudioDeliveryGate(params: {
    episode_id?: string;
    asset_id?: string[];
    informative?: boolean;
  }): Promise<AudioDeliveryGateOut>;

  /* 生圖（本地 ComfyUI：Krea2 白玉 AIO 文生圖） */
  getComfyUIStatus(): Promise<ComfyUIStatusOut>;
  listImagePresets(): Promise<ImagePresetsOut>;
  generateImage(body: ImageGenerateBody, idempotencyKey?: string): Promise<ImageJobOut>;
  getImageJob(jobId: string): Promise<ImageJobOut>;
  cancelImageJob(jobId: string, idempotencyKey?: string): Promise<ImageJobOut>;
  listImageHistory(filters?: { limit?: number; status?: string }): Promise<ImageHistoryOut>;

  /* 影片換臉 / 換人（本地 ComfyUI H3 FaceRefine） */
  getFaceSwapStatus(): Promise<FaceSwapStatusOut>;
  createFaceSwapJob(body: FaceSwapJobBody, idempotencyKey?: string): Promise<FaceSwapJobOut>;
  getFaceSwapJob(jobId: string): Promise<FaceSwapJobOut>;
  cancelFaceSwapJob(jobId: string, idempotencyKey?: string): Promise<FaceSwapJobOut>;
  listFaceSwapHistory(filters?: { limit?: number; status?: string }): Promise<FaceSwapHistoryOut>;

  /* ComfyUI 視頻生成（SingularityV3） */
  getComfyVideoStatus(): Promise<ComfyVideoStatusOut>;
  listComfyVideoTemplates(): Promise<ComfyVideoTemplatesOut>;
  createComfyVideoJob(body: ComfyVideoJobBody, idempotencyKey?: string): Promise<ComfyVideoJobOut>;
  getComfyVideoJob(jobId: string): Promise<ComfyVideoJobOut>;
  cancelComfyVideoJob(jobId: string, idempotencyKey?: string): Promise<ComfyVideoJobOut>;
  listComfyVideoHistory(filters?: { limit?: number; status?: string }): Promise<ComfyVideoHistoryOut>;
  getDialogueStrategy(body: DialogueStrategyBody): Promise<DialogueStrategyOut>;

  /* 配音與聲音 / 審批 */
  listVoices(filters?: { status?: string; language?: string; role?: string }): Promise<VoiceOut[]>;
  getVoice(voiceId: string): Promise<VoiceOut>;
  createVoice(body: VoiceCreateBody, idempotencyKey?: string): Promise<VoiceOut>;
  designVoice(body: VoiceDesignBody, idempotencyKey?: string): Promise<VoiceDesignOut>;
  cloneVoice(voiceId: string, body: VoiceCloneBody, idempotencyKey?: string): Promise<VoiceCloneOut>;
  revokeVoice(voiceId: string, body?: VoiceRevokeBody, idempotencyKey?: string): Promise<VoiceRevokeOut>;
  listApprovals(filters?: { status?: string; type?: string }): Promise<ApprovalOut[]>;
  getApproval(approvalId: string): Promise<ApprovalOut>;
  createApproval(body: ApprovalCreateBody, idempotencyKey?: string): Promise<ApprovalOut>;
  approveApproval(approvalId: string, body?: ApprovalDecisionBody, idempotencyKey?: string): Promise<ApprovalDecisionOut>;
  rejectApproval(approvalId: string, body?: ApprovalDecisionBody, idempotencyKey?: string): Promise<ApprovalDecisionOut>;
  createDubbingJob(body: DubbingJobBody, idempotencyKey?: string): Promise<DubbingJobOut>;
  dubEpisode(episodeId: string, body: DubbingEpisodeBody, idempotencyKey?: string): Promise<DubbingJobOut>;
  getDubbingJob(jobId: string): Promise<DubbingJobOut>;
  cancelDubbingJob(jobId: string, body?: DubbingCancelBody, idempotencyKey?: string): Promise<DubbingJobOut>;
  requestLipsync(body?: Record<string, unknown>): Promise<unknown>;

  /* 訓練 Skill 工坊 */
  listTrainingDatasets(): Promise<TrainingDatasetOut[]>;
  createTrainingDataset(body: TrainingDatasetCreateBody, idempotencyKey?: string): Promise<TrainingDatasetOut>;
  getTrainingDataset(datasetId: string): Promise<TrainingDatasetOut>;
  addTrainingDatasetItem(
    datasetId: string,
    body: TrainingDatasetItemBody,
    idempotencyKey?: string,
  ): Promise<TrainingDatasetItemOut>;
  snapshotTrainingDataset(
    datasetId: string,
    body?: TrainingSnapshotBody,
    idempotencyKey?: string,
  ): Promise<TrainingDatasetOut>;
  getTrainingDatasetManifest(datasetId: string): Promise<Record<string, unknown>>;
  listTrainingJobs(filters?: TrainingJobFilters): Promise<TrainingJobOut[]>;
  createTrainingJob(body: TrainingJobCreateBody, idempotencyKey?: string): Promise<TrainingJobOut>;
  getTrainingJob(jobId: string): Promise<TrainingJobOut>;
  cancelTrainingJob(jobId: string, body?: TrainingJobCancelBody, idempotencyKey?: string): Promise<TrainingJobOut>;
  retryTrainingJob(jobId: string, body?: TrainingJobRetryBody, idempotencyKey?: string): Promise<TrainingJobOut>;
  evaluateTrainingJob(jobId: string, body?: TrainingEvalBody, idempotencyKey?: string): Promise<TrainingEvalOut>;
  listTrainingCheckpoints(jobId: string): Promise<TrainingCheckpointOut[]>;
  listTrainingSkills(filters?: TrainingSkillFilters): Promise<TrainingSkillOut[]>;
  createTrainingSkill(body: TrainingSkillCreateBody, idempotencyKey?: string): Promise<TrainingSkillOut>;
  getTrainingSkill(skillId: string): Promise<TrainingSkillOut>;
  promoteTrainingSkill(skillId: string, body?: TrainingPromoteBody, idempotencyKey?: string): Promise<TrainingSkillOut>;
  bakeTrainingSkill(skillId: string, body?: TrainingBakeBody, idempotencyKey?: string): Promise<TrainingBakeOut>;
  retireTrainingSkill(skillId: string, body?: TrainingRetireBody, idempotencyKey?: string): Promise<TrainingSkillOut>;
  exportTrainingSkill(skillId: string, approvalRequestId?: string): Promise<TrainingExportOut>;

  /* Admin / Assets / Audit（W3 admin_api） */
  listApiKeys(filters?: { status?: string; agent?: string }): Promise<ApiKeyOut[]>;
  createApiKey(body: ApiKeyCreateBody, idempotencyKey?: string): Promise<ApiKeyCreateResult>;
  revokeApiKey(keyId: string, idempotencyKey?: string): Promise<ApiKeyOut>;
  deleteApiKey(keyId: string, idempotencyKey?: string): Promise<ApiKeyOut>;
  listAgentConnections(): Promise<AgentConnectionOut[]>;
  listAuditEvents(filters?: AuditEventFilters): Promise<AuditEventsResponse>;
  listAssets(filters?: AssetListFilters): Promise<AssetListPage>;
  getAsset(assetId: string): Promise<AssetOut>;
  fetchAssetBlob(assetId: string, variant: 'thumb' | 'content'): Promise<AssetBlobResult>;

  /* Library（W4）：角色卡／場景卡／模型註冊／上傳／授權 */
  listLibraryCharacters(filters?: LibraryCardFilters): Promise<LibraryCharacterOut[]>;
  createLibraryCharacter(body: LibraryCharacterCreateBody, idempotencyKey?: string): Promise<LibraryCharacterOut>;
  getLibraryCharacter(characterId: string): Promise<LibraryCharacterOut>;
  patchLibraryCharacter(
    characterId: string,
    body: LibraryCharacterUpdateBody,
    idempotencyKey?: string,
  ): Promise<LibraryCharacterOut>;
  deleteLibraryCharacter(characterId: string, idempotencyKey?: string): Promise<LibraryCardDeleteResult>;
  listLibraryScenes(filters?: LibraryCardFilters): Promise<LibrarySceneOut[]>;
  createLibraryScene(body: LibrarySceneCreateBody, idempotencyKey?: string): Promise<LibrarySceneOut>;
  getLibraryScene(sceneId: string): Promise<LibrarySceneOut>;
  patchLibraryScene(sceneId: string, body: LibrarySceneUpdateBody, idempotencyKey?: string): Promise<LibrarySceneOut>;
  deleteLibraryScene(sceneId: string, idempotencyKey?: string): Promise<LibraryCardDeleteResult>;
  listLibraryModels(filters?: LibraryModelFilters): Promise<LibraryModelOut[]>;
  getLibraryModel(modelId: string): Promise<LibraryModelOut>;
  listLibraryCheckpoints(filters?: LibraryModelFilters): Promise<LibraryModelOut[]>;
  createLibraryCheckpoint(body: LibraryModelCreateBody, idempotencyKey?: string): Promise<LibraryModelOut>;
  getLibraryCheckpoint(modelId: string): Promise<LibraryModelOut>;
  patchLibraryCheckpoint(modelId: string, body: LibraryModelUpdateBody, idempotencyKey?: string): Promise<LibraryModelOut>;
  deleteLibraryCheckpoint(modelId: string, idempotencyKey?: string): Promise<LibraryCardDeleteResult>;
  listLibraryLoras(filters?: LibraryModelFilters): Promise<LibraryModelOut[]>;
  createLibraryLora(body: LibraryModelCreateBody, idempotencyKey?: string): Promise<LibraryModelOut>;
  getLibraryLora(modelId: string): Promise<LibraryModelOut>;
  patchLibraryLora(modelId: string, body: LibraryModelUpdateBody, idempotencyKey?: string): Promise<LibraryModelOut>;
  deleteLibraryLora(modelId: string, idempotencyKey?: string): Promise<LibraryCardDeleteResult>;
  uploadLibraryAsset(body: LibraryUploadBody, idempotencyKey?: string): Promise<LibraryAssetOut>;
  listLibraryAssets(filters?: LibraryAssetFilters): Promise<LibraryAssetListPage>;
  getLibraryAsset(assetId: string): Promise<LibraryAssetOut>;
  fetchLibraryAssetBlob(assetId: string, variant: 'thumb' | 'content'): Promise<AssetBlobResult>;
  deleteLibraryAsset(
    assetId: string,
    options?: { purge?: boolean },
    idempotencyKey?: string,
  ): Promise<LibraryAssetDeleteResult>;
  setLibraryAssetLicense(
    assetId: string,
    body: LibraryLicenseUpdateBody,
    idempotencyKey?: string,
  ): Promise<LibraryLicenseUpdateResult>;

  /* 聲音卡 PATCH／同意 metadata／Skill PATCH（W4） */
  patchVoice(voiceId: string, body: VoicePatchBody, idempotencyKey?: string): Promise<VoiceOut>;
  updateVoiceConsent(
    voiceId: string,
    body: VoiceConsentUpdateBody,
    idempotencyKey?: string,
  ): Promise<VoiceConsentUpdateOut>;
  patchTrainingSkill(skillId: string, body: TrainingSkillPatchBody, idempotencyKey?: string): Promise<TrainingSkillOut>;

  /* Operations（W4 唯讀）：磁碟／C: 掃描 baseline／備份／GPU 租約 */
  systemDisk(): Promise<SystemDiskOut>;
  systemCScan(): Promise<CScanStatusOut>;
  systemBackups(): Promise<BackupsStatusOut>;
  systemGpu(): Promise<GpuMetricsOut>;
  systemStatus(options?: { recent_limit?: number }): Promise<SystemStatusOut>;
  systemGpuHistory(filters?: GpuHistoryFilters): Promise<GpuHistoryOut>;
  systemCScanHistory(filters?: CScanHistoryFilters): Promise<CScanHistoryOut>;
  systemOpenApiSummary(): Promise<OpenApiSummaryOut>;
  listGpuLeases(filters?: GpuLeaseFilters): Promise<GpuLeasesResponse>;
  systemPrincipal(): Promise<SystemPrincipalOut>;
  runCScan(body?: CScanRunBody): Promise<OpsRunOut>;
  runBackup(body?: BackupRunBody): Promise<OpsRunOut>;
  listOpsRuns(filters?: OpsRunFilters): Promise<OpsRunsResponse>;
  getOpsRun(runId: string): Promise<OpsRunOut>;

  /* Webhook 訂閱管理（admin） */
  listWebhooks(filters?: { enabled?: boolean; event?: string; limit?: number }): Promise<WebhookSubscriptionListOut>;
  createWebhook(body: WebhookSubscriptionCreateBody): Promise<WebhookSubscriptionOut>;
  getWebhook(webhookId: string): Promise<WebhookSubscriptionOut>;
  updateWebhook(webhookId: string, body: WebhookSubscriptionUpdateBody): Promise<WebhookSubscriptionOut>;
  deleteWebhook(webhookId: string): Promise<WebhookDeleteResultOut>;
  testWebhook(webhookId: string): Promise<WebhookTestResultOut>;
  listWebhookDeliveries(webhookId: string, limit?: number): Promise<WebhookDeliveryListOut>;

  /* 每日報表 */
  getDailyReport(options?: { day?: string; refresh?: boolean }): Promise<DailyReportOut>;
  generateDailyReport(body?: DailyReportGenerateBody): Promise<DailyReportOut>;

  /* GPU 租約申請／釋放 */
  acquireGpuLease(body: GpuLeaseCreateBody): Promise<GpuLeaseOut>;
  releaseGpuLease(leaseId: string): Promise<GpuLeaseReleaseResultOut>;

  /* A/B 盲審 session */
  createBlindReview(body: BlindReviewCreateBody, idempotencyKey?: string): Promise<BlindReviewSessionOut>;
  getBlindReview(sessionId: string): Promise<BlindReviewSessionOut>;
  nextBlindReviewItem(sessionId: string): Promise<BlindReviewNextOut>;
  submitBlindReviewVote(
    sessionId: string,
    body: BlindReviewVoteIn,
    idempotencyKey?: string,
  ): Promise<BlindReviewVoteResultOut>;
  closeBlindReview(sessionId: string, idempotencyKey?: string): Promise<BlindReviewCloseOut>;
  aggregateBlindReview(sessionId: string, includeUnblinded?: boolean): Promise<BlindReviewAggregateOut>;
  fetchBlindReviewImage(imagePath: string): Promise<AssetBlobResult>;

  /* 角色相似度 */
  characterSimilarity(
    characterId: string,
    body?: CharacterSimilarityRequestBody,
  ): Promise<CharacterSimilarityOut>;

  /* artifact／render 刪除（admin；guard 409） */
  deleteArtifact(artifactId: string, options?: ArtifactDeleteOptions): Promise<ArtifactDeleteResultOut>;
  deleteRender(renderId: string, options?: RenderDeleteOptions): Promise<RenderDeleteResultOut>;
}

/* ── HttpTelaApi ─────────────────────────────────────────── */

function extractErrorFields(status: number, parsed: unknown): {
  code: string;
  message?: string;
  details: Record<string, unknown>;
  requestId?: string;
} {
  if (parsed && typeof parsed === 'object') {
    const body = parsed as ApiErrorBody & { error?: string; detail?: unknown };
    const code =
      (typeof body.code === 'string' && body.code) ||
      (typeof body.error === 'string' && body.error) ||
      `http_${status}`;
    const message =
      typeof body.message === 'string'
        ? body.message
        : typeof body.error === 'string'
          ? body.error
          : undefined;
    const details =
      body.details && typeof body.details === 'object' && !Array.isArray(body.details)
        ? (body.details as Record<string, unknown>)
        : body.detail !== undefined
          ? { detail: body.detail }
          : {};
    return {
      code,
      message,
      details,
      requestId: typeof body.request_id === 'string' ? body.request_id : undefined,
    };
  }
  return { code: `http_${status}`, details: {} };
}

function extractProblemsFromError(err: ApiError): string[] {
  return problemsFromDetails(err.details);
}

export class HttpTelaApi implements TelaApiClient {
  mode = 'live' as const;
  baseUrl: string;
  private timeoutMs: number;

  constructor(baseUrl: string = getApiBaseUrl(), timeoutMs: number = DEFAULT_TIMEOUT_MS) {
    this.baseUrl = normalizeBaseUrl(baseUrl);
    this.timeoutMs = timeoutMs;
  }

  private url(path: string): string {
    return `${this.baseUrl}${path.startsWith('/') ? path : `/${path}`}`;
  }

  private headers(init: RequestOptions, hasBody: boolean): Record<string, string> {
    const token = init.auth === false ? '' : currentToken();
    const headers: Record<string, string> = {
      Accept: 'application/json',
      ...(hasBody ? { 'Content-Type': 'application/json' } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init.idempotencyKey ? { 'Idempotency-Key': init.idempotencyKey } : {}),
      ...(init.headers ?? {}),
    };
    return headers;
  }

  async requestWithHeaders<T>(
    path: string,
    init: RequestOptions = {},
  ): Promise<{ data: T; headers: Headers; status: number }> {
    const method = init.method ?? 'GET';
    const hasBody = init.body !== undefined;
    const controller = new AbortController();
    let timedOut = false;
    const timeout = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, init.timeoutMs ?? this.timeoutMs);
    const external = init.signal;
    const onExternalAbort = () => controller.abort();
    if (external) {
      if (external.aborted) controller.abort();
      else external.addEventListener('abort', onExternalAbort, { once: true });
    }
    try {
      const res = await fetch(this.url(path), {
        method,
        headers: this.headers(init, hasBody),
        body: hasBody ? JSON.stringify(init.body) : undefined,
        signal: controller.signal,
      });
      const text = await res.text();
      let parsed: unknown;
      if (text) {
        try {
          parsed = JSON.parse(text);
        } catch {
          parsed = text;
        }
      }
      if (!res.ok) {
        const fields = extractErrorFields(res.status, parsed);
        throw new ApiError(res.status, fields.code, fields.message, {
          details: fields.details,
          requestId:
            fields.requestId ?? res.headers.get('X-Request-ID') ?? undefined,
        });
      }
      return { data: parsed as T, headers: res.headers, status: res.status };
    } catch (err) {
      if (err instanceof ApiError) throw err;
      if (timedOut) {
        throw new ApiError(0, 'timeout', `請求逾時（${(init.timeoutMs ?? this.timeoutMs) / 1000}s）`, {
          kind: 'timeout',
        });
      }
      if (err instanceof DOMException && err.name === 'AbortError') {
        throw new ApiError(0, 'aborted', '請求已取消', { kind: 'network' });
      }
      throw new ApiError(0, 'network_error', '無法連線到後端或請求被瀏覽器 CORS 封鎖', {
        kind: 'network',
      });
    } finally {
      clearTimeout(timeout);
      if (external) external.removeEventListener('abort', onExternalAbort);
    }
  }

  async request<T>(path: string, init: RequestOptions = {}): Promise<T> {
    const { data } = await this.requestWithHeaders<T>(path, init);
    return data;
  }

  private get<T>(path: string, options?: RequestOptions): Promise<T> {
    return this.request<T>(path, { ...options, method: 'GET' });
  }

  private post<T>(path: string, body?: unknown, options?: RequestOptions): Promise<T> {
    return this.request<T>(path, { ...options, method: 'POST', body });
  }

  private put<T>(path: string, body: unknown, options?: RequestOptions): Promise<T> {
    return this.request<T>(path, { ...options, method: 'PUT', body });
  }

  private patch<T>(path: string, body: unknown, options?: RequestOptions): Promise<T> {
    return this.request<T>(path, { ...options, method: 'PATCH', body });
  }

  private delete<T>(path: string, options?: RequestOptions): Promise<T> {
    return this.request<T>(path, { ...options, method: 'DELETE' });
  }

  private idem(options?: RequestOptions): RequestOptions {
    return { ...options, idempotencyKey: options?.idempotencyKey ?? newIdempotencyKey() };
  }

  /* 系統 */

  health(): Promise<HealthResponse> {
    return this.get<HealthResponse>('/health', { auth: false });
  }

  projectHealth(options: { series_id?: string; episode_id?: string; probe_services?: boolean } = {}): Promise<ProjectHealthOut> {
    const params = new URLSearchParams();
    if (options.series_id) params.set('series_id', options.series_id);
    if (options.episode_id) params.set('episode_id', options.episode_id);
    if (options.probe_services === false) params.set('probe_services', 'false');
    const qs = params.toString();
    return this.get<ProjectHealthOut>(`/health/project${qs ? `?${qs}` : ''}`);
  }

  systemHost(): Promise<HostResponse> {
    return this.get<HostResponse>('/system/host');
  }

  listEngines(): Promise<EngineInfo[]> {
    return this.get<EngineInfo[]>('/engines');
  }

  probeEngine(engineId: string): Promise<EngineInfo> {
    return this.post<EngineInfo>(`/engines/${encodeURIComponent(engineId)}/probe`);
  }

  freeEngine(engineId: string): Promise<FreeEngineResult> {
    return this.post<FreeEngineResult>(`/engines/${encodeURIComponent(engineId)}/free`);
  }

  /* 系列／集數／劇本 */

  listSeries(): Promise<SeriesOut[]> {
    return this.get<SeriesOut[]>('/series');
  }

  createSeries(body: SeriesCreateBody, idempotencyKey?: string): Promise<SeriesOut> {
    return this.post<SeriesOut>('/series', body, this.idem({ idempotencyKey }));
  }

  getSeries(seriesId: string): Promise<SeriesOut> {
    return this.get<SeriesOut>(`/series/${encodeURIComponent(seriesId)}`);
  }

  updateSeries(seriesId: string, body: SeriesUpdateBody, idempotencyKey?: string): Promise<SeriesOut> {
    return this.patch<SeriesOut>(
      `/series/${encodeURIComponent(seriesId)}`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  updateAudioPolicy(
    seriesId: string,
    body: AudioPolicyUpdateBody,
    idempotencyKey?: string,
  ): Promise<SeriesOut> {
    return this.put<SeriesOut>(
      `/series/${encodeURIComponent(seriesId)}/audio-policy`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  listEpisodes(seriesId: string): Promise<EpisodeSummaryOut[]> {
    return this.get<EpisodeSummaryOut[]>(`/series/${encodeURIComponent(seriesId)}/episodes`);
  }

  createEpisode(
    seriesId: string,
    body: EpisodeCreateBody,
    idempotencyKey?: string,
  ): Promise<EpisodeOut> {
    return this.post<EpisodeOut>(
      `/series/${encodeURIComponent(seriesId)}/episodes`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  getEpisode(episodeId: string): Promise<EpisodeOut> {
    return this.get<EpisodeOut>(`/episodes/${encodeURIComponent(episodeId)}`);
  }

  getScript(episodeId: string): Promise<ScriptVersionOut> {
    return this.get<ScriptVersionOut>(`/episodes/${encodeURIComponent(episodeId)}/script`);
  }

  putScript(
    episodeId: string,
    body: ScriptWriteBody,
    idempotencyKey?: string,
  ): Promise<ScriptVersionOut> {
    return this.put<ScriptVersionOut>(
      `/episodes/${encodeURIComponent(episodeId)}/script`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  validateScript(episodeId: string, body: ScriptValidateBody): Promise<ValidationResultOut> {
    return this.post<ValidationResultOut>(
      `/episodes/${encodeURIComponent(episodeId)}/script:validate`,
      body,
    );
  }

  generateScript(
    episodeId: string,
    body: GenerateScriptBody,
    idempotencyKey?: string,
  ): Promise<GenerateAcceptedOut> {
    return this.post<GenerateAcceptedOut>(
      `/episodes/${encodeURIComponent(episodeId)}/script:generate`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  listScriptVersions(episodeId: string): Promise<ScriptVersionSummaryOut[]> {
    return this.get<ScriptVersionSummaryOut[]>(
      `/episodes/${encodeURIComponent(episodeId)}/script/versions`,
    );
  }

  getScriptVersion(episodeId: string, version: number): Promise<ScriptVersionOut> {
    return this.get<ScriptVersionOut>(
      `/episodes/${encodeURIComponent(episodeId)}/script/versions/${version}`,
    );
  }

  diffScript(episodeId: string, fromVersion: number, toVersion: number): Promise<DiffResponseOut> {
    const params = new URLSearchParams({
      from_version: String(fromVersion),
      to_version: String(toVersion),
    });
    return this.get<DiffResponseOut>(
      `/episodes/${encodeURIComponent(episodeId)}/script/diff?${params.toString()}`,
    );
  }

  /* 提示詞工單 */

  listPromptTasks(status = 'open'): Promise<PromptTaskOut[]> {
    const params = new URLSearchParams({ status });
    return this.get<PromptTaskOut[]>(`/prompt-tasks?${params.toString()}`);
  }

  getPromptTask(taskId: string): Promise<PromptTaskOut> {
    return this.get<PromptTaskOut>(`/prompt-tasks/${encodeURIComponent(taskId)}`);
  }

  createPromptTasks(
    episodeId: string,
    body: PromptTaskCreateBody,
    idempotencyKey?: string,
  ): Promise<PromptTaskCreateResponse> {
    return this.post<PromptTaskCreateResponse>(
      `/episodes/${encodeURIComponent(episodeId)}/prompt-tasks`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  listEpisodePromptTasks(episodeId: string): Promise<PromptTaskListResponse> {
    return this.get<PromptTaskListResponse>(
      `/episodes/${encodeURIComponent(episodeId)}/prompt-tasks`,
    );
  }

  claimPromptTask(taskId: string, idempotencyKey?: string): Promise<ClaimResponse> {
    return this.post<ClaimResponse>(
      `/prompt-tasks/${encodeURIComponent(taskId)}/claim`,
      undefined,
      this.idem({ idempotencyKey }),
    );
  }

  heartbeatPromptTask(
    taskId: string,
    leaseToken: string,
    idempotencyKey?: string,
  ): Promise<LeaseResponse> {
    return this.post<LeaseResponse>(
      `/prompt-tasks/${encodeURIComponent(taskId)}/heartbeat`,
      { lease_token: leaseToken },
      this.idem({ idempotencyKey }),
    );
  }

  async submitPrompt(taskId: string, payload: SubmitPromptPayload): Promise<SubmitPromptResult> {
    const body: PromptSubmissionBody = {
      lease_token: payload.leaseToken,
      expected_version: payload.expectedVersion,
      source: payload.source as PromptSubmissionBody['source'],
      skill_version: payload.skillVersion,
      nonce: payload.nonce,
      signature: payload.signature,
      prompt: payload.prompt,
      ...(payload.provider ? { provider: payload.provider } : {}),
      ...(payload.model ? { model: payload.model } : {}),
    };
    try {
      const task = await this.put<PromptTaskOut>(
        `/prompt-tasks/${encodeURIComponent(taskId)}`,
        body,
        { idempotencyKey: payload.idempotencyKey ?? newIdempotencyKey() },
      );
      return { status: 'ready', problems: [], task };
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        return {
          status: 'conflict',
          error: err.code || 'stale_version_or_lease_expired',
          httpStatus: 409,
          details: err.details,
        };
      }
      if (err instanceof ApiError && err.status === 422) {
        return {
          status: 'rejected',
          problems: extractProblemsFromError(err),
          httpStatus: 422,
          code: err.code,
        };
      }
      throw err;
    }
  }

  /* 審核中心 */

  getReviewQueue(filters: ReviewQueueFilters = {}): Promise<ReviewRecordOut[]> {
    return this.getReviewQueueWithMeta(filters).then((result) => result.records);
  }

  async getReviewQueueWithMeta(
    filters: ReviewQueueFilters = {},
  ): Promise<{ records: ReviewRecordOut[]; fromCache: boolean }> {
    const params = new URLSearchParams();
    if (filters.subject_type) params.set('subject_type', filters.subject_type);
    if (filters.gate) params.set('gate', filters.gate);
    if (filters.status) params.set('status', filters.status);
    const qs = params.toString();
    const response = await this.requestWithHeaders<ReviewRecordOut[]>(
      `/reviews/queue${qs ? `?${qs}` : ''}`,
      { method: 'GET' },
    );
    return {
      records: response.data,
      fromCache: response.headers.get('X-Tela-Offline-Cache') === '1',
    };
  }

  getReview(reviewId: string): Promise<ReviewRecordOut> {
    return this.get<ReviewRecordOut>(`/reviews/${encodeURIComponent(reviewId)}`);
  }

  submitVerdict(
    reviewId: string,
    body: VerdictBody,
    idempotencyKey?: string,
  ): Promise<ReviewRecordOut> {
    return this.post<ReviewRecordOut>(
      `/reviews/${encodeURIComponent(reviewId)}/verdict`,
      body,
      { idempotencyKey: idempotencyKey ?? newIdempotencyKey() },
    );
  }

  vlmReview(
    renderId: string,
    body?: VlmReviewBody,
    idempotencyKey?: string,
  ): Promise<VlmReviewResultOut> {
    return this.post<VlmReviewResultOut>(
      `/renders/${encodeURIComponent(renderId)}/vlm-review`,
      body ?? {},
      this.idem({ idempotencyKey }),
    );
  }

  getEpisodeAuditReport(episodeId: string): Promise<AuditReportOut> {
    return this.get<AuditReportOut>(`/episodes/${encodeURIComponent(episodeId)}/audit-report`);
  }

  /* 生成／任務 */

  renderShot(shotId: string, body: ShotRenderBody, idempotencyKey?: string): Promise<RenderResponse> {
    return this.post<RenderResponse>(
      `/shots/${encodeURIComponent(shotId)}/render`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  retakeShot(shotId: string, body: RetakeBody, idempotencyKey?: string): Promise<RenderResponse> {
    return this.post<RenderResponse>(
      `/shots/${encodeURIComponent(shotId)}/retake`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  freeRender(body: FreeRenderBody, idempotencyKey?: string): Promise<RenderResponse> {
    return this.post<RenderResponse>('/renders', body, this.idem({ idempotencyKey }));
  }

  getRender(renderId: string): Promise<RenderOut> {
    return this.get<RenderOut>(`/renders/${encodeURIComponent(renderId)}`);
  }

  listShotRenders(shotId: string): Promise<RenderOut[]> {
    return this.get<RenderOut[]>(`/shots/${encodeURIComponent(shotId)}/renders`);
  }

  listJobs(status?: string): Promise<JobRecord[]> {
    const qs = status ? `?status=${encodeURIComponent(status)}` : '';
    return this.get<JobRecord[]>(`/jobs${qs}`);
  }

  getJob(jobId: string): Promise<JobRecord> {
    return this.get<JobRecord>(`/jobs/${encodeURIComponent(jobId)}`);
  }

  cancelJob(jobId: string, expectedVersion?: number): Promise<JobRecord> {
    const body = expectedVersion !== undefined ? { expected_version: expectedVersion } : undefined;
    return this.post<JobRecord>(`/jobs/${encodeURIComponent(jobId)}/cancel`, body);
  }

  patchJob(jobId: string, body: JobPatchBody): Promise<JobRecord> {
    return this.patch<JobRecord>(`/jobs/${encodeURIComponent(jobId)}`, body);
  }

  /* 供應商／路由／用量 */

  async listProviders(): Promise<ProviderInfo[]> {
    const data = await this.get<{ providers: ProviderInfo[] }>('/providers');
    return data.providers ?? [];
  }

  listProviderModels(providerId: string): Promise<ProviderModelsResponse> {
    return this.get<ProviderModelsResponse>(
      `/providers/${encodeURIComponent(providerId)}/models`,
    );
  }

  testProvider(providerId: string): Promise<ProviderTestResponse> {
    return this.post<ProviderTestResponse>(
      `/providers/${encodeURIComponent(providerId)}/test`,
    );
  }

  draftProviderSetup(body: ProviderSetupDraftBody): Promise<ProviderSetupDraftOut> {
    return this.post<ProviderSetupDraftOut>('/providers/setup:draft', body);
  }

  testProviderSetup(body: ProviderSetupTestBody): Promise<ProviderSetupTestOut> {
    return this.post<ProviderSetupTestOut>('/providers/setup:test', body);
  }

  saveProviderSetup(body: ProviderSetupSaveBody): Promise<ProviderSetupSaveOut> {
    return this.post<ProviderSetupSaveOut>('/providers/setup:save', body);
  }

  listProviderSetups(): Promise<ProviderSetupListOut> {
    return this.get<ProviderSetupListOut>('/providers/setup');
  }

  async listModelRoutes(): Promise<RouteOut[]> {
    const data = await this.get<{ routes: RouteOut[]; count: number }>('/model-routes');
    return data.routes ?? [];
  }

  getModelRoute(task: string): Promise<RouteOut> {
    return this.get<RouteOut>(`/model-routes/${encodeURIComponent(task)}`);
  }

  saveModelRoute(task: string, body: RouteBodyIn): Promise<RouteOut> {
    return this.post<RouteOut>(`/model-routes/${encodeURIComponent(task)}`, body);
  }

  patchModelRoute(body: ModelRoutePatchBody): Promise<RouteOut> {
    return this.patch<RouteOut>('/model-routes', body);
  }

  getUsage(filters: UsageFilters = {}): Promise<UsageResponse> {
    const params = new URLSearchParams();
    if (filters.provider) params.set('provider', filters.provider);
    if (filters.task) params.set('task', filters.task);
    if (filters.episode) params.set('episode', filters.episode);
    if (filters.status) params.set('status', filters.status);
    const qs = params.toString();
    return this.get<UsageResponse>(`/usage${qs ? `?${qs}` : ''}`);
  }

  /* 剪輯時間線 / tracks / 後期 / 交付 */

  listCuts(episodeId: string): Promise<CutListOut> {
    return this.get<CutListOut>(`/episodes/${encodeURIComponent(episodeId)}/cuts`);
  }

  createCut(episodeId: string, body: CutCreateBody, idempotencyKey?: string): Promise<CutOut> {
    return this.post<CutOut>(
      `/episodes/${encodeURIComponent(episodeId)}/cuts`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  patchCut(cutId: string, body: CutPatchBody, idempotencyKey?: string): Promise<CutOut> {
    return this.patch<CutOut>(`/cuts/${encodeURIComponent(cutId)}`, body, this.idem({ idempotencyKey }));
  }

  approveCut(cutId: string, body: CutApproveBody, idempotencyKey?: string): Promise<CutOut> {
    return this.post<CutOut>(
      `/cuts/${encodeURIComponent(cutId)}/approve`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  impactCut(cutId: string, body: ImpactBody): Promise<ImpactOut> {
    return this.post<ImpactOut>(`/cuts/${encodeURIComponent(cutId)}/impact`, body);
  }

  getEpisodeTracks(episodeId: string): Promise<EpisodeTracksOut> {
    return this.get<EpisodeTracksOut>(`/episodes/${encodeURIComponent(episodeId)}/tracks`);
  }

  patchEpisodeTracks(
    episodeId: string,
    body: TracksPatchBody,
    idempotencyKey?: string,
  ): Promise<EpisodeTracksOut> {
    return this.patch<EpisodeTracksOut>(
      `/episodes/${encodeURIComponent(episodeId)}/tracks`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  assembleEpisode(episodeId: string, body: AssembleBody, idempotencyKey?: string): Promise<AssembleOut> {
    return this.post<AssembleOut>(
      `/episodes/${encodeURIComponent(episodeId)}/assemble`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  generateSubtitles(episodeId: string, body: SubtitlesBody, idempotencyKey?: string): Promise<SubtitlesOut> {
    return this.post<SubtitlesOut>(
      `/episodes/${encodeURIComponent(episodeId)}/subtitles`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  dialogueCheck(episodeId: string, body: DialogueCheckBody, idempotencyKey?: string): Promise<DialogueCheckOut> {
    return this.post<DialogueCheckOut>(
      `/episodes/${encodeURIComponent(episodeId)}/dialogue-check`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  deliverEpisode(episodeId: string, body: DeliverBody, idempotencyKey?: string): Promise<DeliverOut> {
    return this.post<DeliverOut>(
      `/episodes/${encodeURIComponent(episodeId)}/deliver`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  resolveExport(
    episodeId: string,
    format: 'fcpxml' | 'edl',
    options?: { force?: boolean; cutId?: string },
  ): Promise<ResolveExportOut> {
    const params = new URLSearchParams({ format });
    if (options?.force) params.set('force', 'true');
    if (options?.cutId) params.set('cut_id', options.cutId);
    return this.get<ResolveExportOut>(
      `/episodes/${encodeURIComponent(episodeId)}/resolve-export?${params.toString()}`,
    );
  }

  listArtifacts(episodeId: string, kind?: string): Promise<ArtifactListOut> {
    const qs = kind ? `?kind=${encodeURIComponent(kind)}` : '';
    return this.get<ArtifactListOut>(`/episodes/${encodeURIComponent(episodeId)}/artifacts${qs}`);
  }

  getArtifact(episodeId: string, artifactId: string): Promise<ArtifactOut> {
    return this.get<ArtifactOut>(
      `/episodes/${encodeURIComponent(episodeId)}/artifacts/${encodeURIComponent(artifactId)}`,
    );
  }

  async getArtifactContent(episodeId: string, artifactId: string): Promise<string> {
    const controller = new AbortController();
    let timedOut = false;
    const timeout = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, this.timeoutMs);
    try {
      const token = currentToken();
      const res = await fetch(
        this.url(
          `/episodes/${encodeURIComponent(episodeId)}/artifacts/${encodeURIComponent(artifactId)}/content`,
        ),
        {
          method: 'GET',
          headers: {
            Accept: '*/*',
            ...(token ? { Authorization: `Bearer ${token}` } : {}),
          },
          signal: controller.signal,
        },
      );
      if (!res.ok) {
        const text = await res.text();
        let parsed: unknown;
        try {
          parsed = text ? JSON.parse(text) : undefined;
        } catch {
          parsed = undefined;
        }
        const fields = extractErrorFields(res.status, parsed);
        throw new ApiError(res.status, fields.code, fields.message, {
          details: fields.details,
          requestId: fields.requestId ?? res.headers.get('X-Request-ID') ?? undefined,
        });
      }
      return await res.text();
    } catch (err) {
      if (err instanceof ApiError) throw err;
      if (timedOut) {
        throw new ApiError(0, 'timeout', `請求逾時（${this.timeoutMs / 1000}s）`, { kind: 'timeout' });
      }
      throw new ApiError(0, 'network_error', '無法讀取 artifact 內容或請求被瀏覽器 CORS 封鎖', {
        kind: 'network',
      });
    } finally {
      clearTimeout(timeout);
    }
  }

  /* 音樂與音效 */

  generateMusic(body: MusicGenerateBody, idempotencyKey?: string): Promise<AudioGenerationOut> {
    return this.post<AudioGenerationOut>('/audio/music:generate', body, this.idem({ idempotencyKey }));
  }

  generateSfx(body: SfxGenerateBody, idempotencyKey?: string): Promise<AudioGenerationOut> {
    return this.post<AudioGenerationOut>('/audio/sfx:generate', body, this.idem({ idempotencyKey }));
  }

  getAudioGeneration(generationId: string): Promise<AudioGenerationOut> {
    return this.get<AudioGenerationOut>(`/audio/generations/${encodeURIComponent(generationId)}`);
  }

  listAudioTracks(filters: { type?: string; episode?: string; license_status?: string } = {}): Promise<AudioAssetOut[]> {
    const params = new URLSearchParams();
    if (filters.type) params.set('type', filters.type);
    if (filters.episode) params.set('episode', filters.episode);
    if (filters.license_status) params.set('license_status', filters.license_status);
    const qs = params.toString();
    return this.get<AudioAssetOut[]>(`/audio/tracks${qs ? `?${qs}` : ''}`);
  }

  listMusicLibrary(filters: { episode?: string; license_status?: string } = {}): Promise<AudioAssetOut[]> {
    const params = new URLSearchParams();
    if (filters.episode) params.set('episode', filters.episode);
    if (filters.license_status) params.set('license_status', filters.license_status);
    const qs = params.toString();
    return this.get<AudioAssetOut[]>(`/library/music${qs ? `?${qs}` : ''}`);
  }

  selectEpisodeMusic(episodeId: string, body: MusicSelectBody, idempotencyKey?: string): Promise<MusicSelectOut> {
    return this.post<MusicSelectOut>(
      `/episodes/${encodeURIComponent(episodeId)}/music:select`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  getAudioDeliveryGate(params: {
    episode_id?: string;
    asset_id?: string[];
    informative?: boolean;
  }): Promise<AudioDeliveryGateOut> {
    const query = new URLSearchParams();
    if (params.episode_id) query.set('episode_id', params.episode_id);
    for (const assetId of params.asset_id ?? []) query.append('asset_id', assetId);
    if (params.informative) query.set('informative', 'true');
    const qs = query.toString();
    return this.get<AudioDeliveryGateOut>(`/audio/delivery-gate${qs ? `?${qs}` : ''}`);
  }

  getDialogueStrategy(body: DialogueStrategyBody): Promise<DialogueStrategyOut> {
    return this.post<DialogueStrategyOut>('/audio/dialogue-strategy', body);
  }

  /* 生圖（本地 ComfyUI） */

  getComfyUIStatus(): Promise<ComfyUIStatusOut> {
    return this.get<ComfyUIStatusOut>('/images/comfyui/status', { timeoutMs: 30000 });
  }

  listImagePresets(): Promise<ImagePresetsOut> {
    return this.get<ImagePresetsOut>('/images/presets');
  }

  generateImage(body: ImageGenerateBody, idempotencyKey?: string): Promise<ImageJobOut> {
    return this.post<ImageJobOut>('/images/generate', body, {
      ...this.idem({ idempotencyKey }),
      timeoutMs: 120000,
    });
  }

  getImageJob(jobId: string): Promise<ImageJobOut> {
    return this.get<ImageJobOut>(`/images/jobs/${encodeURIComponent(jobId)}`, {
      timeoutMs: 120000,
    });
  }

  cancelImageJob(jobId: string, idempotencyKey?: string): Promise<ImageJobOut> {
    return this.post<ImageJobOut>(
      `/images/jobs/${encodeURIComponent(jobId)}/cancel`,
      {},
      this.idem({ idempotencyKey }),
    );
  }

  listImageHistory(filters: { limit?: number; status?: string } = {}): Promise<ImageHistoryOut> {
    const params = new URLSearchParams();
    if (filters.limit) params.set('limit', String(filters.limit));
    if (filters.status) params.set('status', filters.status);
    const qs = params.toString();
    return this.get<ImageHistoryOut>(`/images/history${qs ? `?${qs}` : ''}`);
  }

  /* 影片換臉 / 換人（本地 ComfyUI H3 FaceRefine） */

  getFaceSwapStatus(): Promise<FaceSwapStatusOut> {
    return this.get<FaceSwapStatusOut>('/face-swap/status', { timeoutMs: 30000 });
  }

  createFaceSwapJob(body: FaceSwapJobBody, idempotencyKey?: string): Promise<FaceSwapJobOut> {
    return this.post<FaceSwapJobOut>('/face-swap/jobs', body, {
      ...this.idem({ idempotencyKey }),
      timeoutMs: 120000,
    });
  }

  getFaceSwapJob(jobId: string): Promise<FaceSwapJobOut> {
    return this.get<FaceSwapJobOut>(`/face-swap/jobs/${encodeURIComponent(jobId)}`, {
      timeoutMs: 120000,
    });
  }

  cancelFaceSwapJob(jobId: string, idempotencyKey?: string): Promise<FaceSwapJobOut> {
    return this.post<FaceSwapJobOut>(
      `/face-swap/jobs/${encodeURIComponent(jobId)}/cancel`,
      {},
      this.idem({ idempotencyKey }),
    );
  }

  listFaceSwapHistory(filters: { limit?: number; status?: string } = {}): Promise<FaceSwapHistoryOut> {
    const params = new URLSearchParams();
    if (filters.limit) params.set('limit', String(filters.limit));
    if (filters.status) params.set('status', filters.status);
    const qs = params.toString();
    return this.get<FaceSwapHistoryOut>(`/face-swap/history${qs ? `?${qs}` : ''}`);
  }

  /* ComfyUI 視頻生成（SingularityV3） */

  getComfyVideoStatus(): Promise<ComfyVideoStatusOut> {
    return this.get<ComfyVideoStatusOut>('/comfyui-video/status', { timeoutMs: 30000 });
  }

  listComfyVideoTemplates(): Promise<ComfyVideoTemplatesOut> {
    return this.get<ComfyVideoTemplatesOut>('/comfyui-video/templates');
  }

  createComfyVideoJob(body: ComfyVideoJobBody, idempotencyKey?: string): Promise<ComfyVideoJobOut> {
    return this.post<ComfyVideoJobOut>('/comfyui-video/jobs', body, {
      ...this.idem({ idempotencyKey }),
      timeoutMs: 120000,
    });
  }

  getComfyVideoJob(jobId: string): Promise<ComfyVideoJobOut> {
    return this.get<ComfyVideoJobOut>(`/comfyui-video/jobs/${encodeURIComponent(jobId)}`, {
      timeoutMs: 120000,
    });
  }

  cancelComfyVideoJob(jobId: string, idempotencyKey?: string): Promise<ComfyVideoJobOut> {
    return this.post<ComfyVideoJobOut>(
      `/comfyui-video/jobs/${encodeURIComponent(jobId)}/cancel`,
      {},
      this.idem({ idempotencyKey }),
    );
  }

  listComfyVideoHistory(filters: { limit?: number; status?: string } = {}): Promise<ComfyVideoHistoryOut> {
    const params = new URLSearchParams();
    if (filters.limit) params.set('limit', String(filters.limit));
    if (filters.status) params.set('status', filters.status);
    const qs = params.toString();
    return this.get<ComfyVideoHistoryOut>(`/comfyui-video/history${qs ? `?${qs}` : ''}`);
  }

  /* 配音與聲音 / 審批 */

  listVoices(filters: { status?: string; language?: string; role?: string } = {}): Promise<VoiceOut[]> {
    const params = new URLSearchParams();
    if (filters.status) params.set('status', filters.status);
    if (filters.language) params.set('language', filters.language);
    if (filters.role) params.set('role', filters.role);
    const qs = params.toString();
    return this.get<VoiceOut[]>(`/voices${qs ? `?${qs}` : ''}`);
  }

  getVoice(voiceId: string): Promise<VoiceOut> {
    return this.get<VoiceOut>(`/voices/${encodeURIComponent(voiceId)}`);
  }

  createVoice(body: VoiceCreateBody, idempotencyKey?: string): Promise<VoiceOut> {
    return this.post<VoiceOut>('/voices', body, this.idem({ idempotencyKey }));
  }

  designVoice(body: VoiceDesignBody, idempotencyKey?: string): Promise<VoiceDesignOut> {
    return this.post<VoiceDesignOut>('/voices:design', body, this.idem({ idempotencyKey }));
  }

  cloneVoice(voiceId: string, body: VoiceCloneBody, idempotencyKey?: string): Promise<VoiceCloneOut> {
    return this.post<VoiceCloneOut>(
      `/voices/${encodeURIComponent(voiceId)}/clone`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  revokeVoice(voiceId: string, body?: VoiceRevokeBody, idempotencyKey?: string): Promise<VoiceRevokeOut> {
    return this.post<VoiceRevokeOut>(
      `/voices/${encodeURIComponent(voiceId)}/revoke`,
      body ?? {},
      this.idem({ idempotencyKey }),
    );
  }

  listApprovals(filters: { status?: string; type?: string } = {}): Promise<ApprovalOut[]> {
    const params = new URLSearchParams();
    if (filters.status) params.set('status', filters.status);
    if (filters.type) params.set('type', filters.type);
    const qs = params.toString();
    return this.get<ApprovalOut[]>(`/approvals${qs ? `?${qs}` : ''}`);
  }

  getApproval(approvalId: string): Promise<ApprovalOut> {
    return this.get<ApprovalOut>(`/approvals/${encodeURIComponent(approvalId)}`);
  }

  createApproval(body: ApprovalCreateBody, idempotencyKey?: string): Promise<ApprovalOut> {
    return this.post<ApprovalOut>('/approvals', body, this.idem({ idempotencyKey }));
  }

  approveApproval(
    approvalId: string,
    body?: ApprovalDecisionBody,
    idempotencyKey?: string,
  ): Promise<ApprovalDecisionOut> {
    return this.post<ApprovalDecisionOut>(
      `/approvals/${encodeURIComponent(approvalId)}/approve`,
      body ?? {},
      this.idem({ idempotencyKey }),
    );
  }

  rejectApproval(
    approvalId: string,
    body?: ApprovalDecisionBody,
    idempotencyKey?: string,
  ): Promise<ApprovalDecisionOut> {
    return this.post<ApprovalDecisionOut>(
      `/approvals/${encodeURIComponent(approvalId)}/reject`,
      body ?? {},
      this.idem({ idempotencyKey }),
    );
  }

  createDubbingJob(body: DubbingJobBody, idempotencyKey?: string): Promise<DubbingJobOut> {
    return this.post<DubbingJobOut>('/dubbing/jobs', body, this.idem({ idempotencyKey }));
  }

  dubEpisode(episodeId: string, body: DubbingEpisodeBody, idempotencyKey?: string): Promise<DubbingJobOut> {
    return this.post<DubbingJobOut>(
      `/episodes/${encodeURIComponent(episodeId)}/dub`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  getDubbingJob(jobId: string): Promise<DubbingJobOut> {
    return this.get<DubbingJobOut>(`/dubbing/jobs/${encodeURIComponent(jobId)}`);
  }

  cancelDubbingJob(jobId: string, body?: DubbingCancelBody, idempotencyKey?: string): Promise<DubbingJobOut> {
    return this.post<DubbingJobOut>(
      `/dubbing/jobs/${encodeURIComponent(jobId)}/cancel`,
      body ?? {},
      this.idem({ idempotencyKey }),
    );
  }

  requestLipsync(body?: Record<string, unknown>): Promise<unknown> {
    return this.post<unknown>('/audio/lipsync', body ?? {});
  }

  /* 訓練 Skill 工坊 */

  listTrainingDatasets(): Promise<TrainingDatasetOut[]> {
    return this.get<TrainingDatasetOut[]>('/training/datasets');
  }

  createTrainingDataset(body: TrainingDatasetCreateBody, idempotencyKey?: string): Promise<TrainingDatasetOut> {
    return this.post<TrainingDatasetOut>('/training/datasets', body, this.idem({ idempotencyKey }));
  }

  getTrainingDataset(datasetId: string): Promise<TrainingDatasetOut> {
    return this.get<TrainingDatasetOut>(`/training/datasets/${encodeURIComponent(datasetId)}`);
  }

  addTrainingDatasetItem(
    datasetId: string,
    body: TrainingDatasetItemBody,
    idempotencyKey?: string,
  ): Promise<TrainingDatasetItemOut> {
    return this.post<TrainingDatasetItemOut>(
      `/training/datasets/${encodeURIComponent(datasetId)}/items`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  snapshotTrainingDataset(
    datasetId: string,
    body?: TrainingSnapshotBody,
    idempotencyKey?: string,
  ): Promise<TrainingDatasetOut> {
    return this.post<TrainingDatasetOut>(
      `/training/datasets/${encodeURIComponent(datasetId)}/snapshot`,
      body ?? {},
      this.idem({ idempotencyKey }),
    );
  }

  getTrainingDatasetManifest(datasetId: string): Promise<Record<string, unknown>> {
    return this.get<Record<string, unknown>>(
      `/training/datasets/${encodeURIComponent(datasetId)}/manifest`,
    );
  }

  listTrainingJobs(filters: TrainingJobFilters = {}): Promise<TrainingJobOut[]> {
    const params = new URLSearchParams();
    if (filters.status) params.set('status', filters.status);
    if (filters.dataset_id) params.set('dataset_id', filters.dataset_id);
    if (filters.skill_type) params.set('skill_type', filters.skill_type);
    if (filters.limit) params.set('limit', String(filters.limit));
    const qs = params.toString();
    return this.get<TrainingJobOut[]>(`/training/jobs${qs ? `?${qs}` : ''}`);
  }

  createTrainingJob(body: TrainingJobCreateBody, idempotencyKey?: string): Promise<TrainingJobOut> {
    return this.post<TrainingJobOut>('/training/jobs', body, this.idem({ idempotencyKey }));
  }

  getTrainingJob(jobId: string): Promise<TrainingJobOut> {
    return this.get<TrainingJobOut>(`/training/jobs/${encodeURIComponent(jobId)}`);
  }

  cancelTrainingJob(jobId: string, body?: TrainingJobCancelBody, idempotencyKey?: string): Promise<TrainingJobOut> {
    return this.post<TrainingJobOut>(
      `/training/jobs/${encodeURIComponent(jobId)}/cancel`,
      body ?? {},
      this.idem({ idempotencyKey }),
    );
  }

  retryTrainingJob(jobId: string, body?: TrainingJobRetryBody, idempotencyKey?: string): Promise<TrainingJobOut> {
    return this.post<TrainingJobOut>(
      `/training/jobs/${encodeURIComponent(jobId)}/retry`,
      body ?? {},
      this.idem({ idempotencyKey }),
    );
  }

  evaluateTrainingJob(jobId: string, body?: TrainingEvalBody, idempotencyKey?: string): Promise<TrainingEvalOut> {
    return this.post<TrainingEvalOut>(
      `/training/jobs/${encodeURIComponent(jobId)}/eval`,
      body ?? {},
      this.idem({ idempotencyKey }),
    );
  }

  listTrainingCheckpoints(jobId: string): Promise<TrainingCheckpointOut[]> {
    return this.get<TrainingCheckpointOut[]>(`/training/jobs/${encodeURIComponent(jobId)}/checkpoints`);
  }

  listTrainingSkills(filters: TrainingSkillFilters = {}): Promise<TrainingSkillOut[]> {
    const params = new URLSearchParams();
    if (filters.status) params.set('status', filters.status);
    if (filters.kind) params.set('kind', filters.kind);
    if (filters.trigger_word) params.set('trigger_word', filters.trigger_word);
    const qs = params.toString();
    return this.get<TrainingSkillOut[]>(`/training/skills${qs ? `?${qs}` : ''}`);
  }

  createTrainingSkill(body: TrainingSkillCreateBody, idempotencyKey?: string): Promise<TrainingSkillOut> {
    return this.post<TrainingSkillOut>('/training/skills', body, this.idem({ idempotencyKey }));
  }

  getTrainingSkill(skillId: string): Promise<TrainingSkillOut> {
    return this.get<TrainingSkillOut>(`/training/skills/${encodeURIComponent(skillId)}`);
  }

  promoteTrainingSkill(
    skillId: string,
    body?: TrainingPromoteBody,
    idempotencyKey?: string,
  ): Promise<TrainingSkillOut> {
    return this.post<TrainingSkillOut>(
      `/training/skills/${encodeURIComponent(skillId)}/promote`,
      body ?? {},
      this.idem({ idempotencyKey }),
    );
  }

  bakeTrainingSkill(skillId: string, body?: TrainingBakeBody, idempotencyKey?: string): Promise<TrainingBakeOut> {
    return this.post<TrainingBakeOut>(
      `/training/skills/${encodeURIComponent(skillId)}/bake`,
      body ?? {},
      this.idem({ idempotencyKey }),
    );
  }

  retireTrainingSkill(skillId: string, body?: TrainingRetireBody, idempotencyKey?: string): Promise<TrainingSkillOut> {
    return this.post<TrainingSkillOut>(
      `/training/skills/${encodeURIComponent(skillId)}/retire`,
      body ?? {},
      this.idem({ idempotencyKey }),
    );
  }

  exportTrainingSkill(skillId: string, approvalRequestId?: string): Promise<TrainingExportOut> {
    const qs = approvalRequestId
      ? `?approval_request_id=${encodeURIComponent(approvalRequestId)}`
      : '';
    return this.get<TrainingExportOut>(`/training/skills/${encodeURIComponent(skillId)}/export${qs}`);
  }

  /* Admin / Assets / Audit（W3 admin_api） */

  listApiKeys(filters: { status?: string; agent?: string } = {}): Promise<ApiKeyOut[]> {
    const params = new URLSearchParams();
    if (filters.status) params.set('status', filters.status);
    if (filters.agent) params.set('agent', filters.agent);
    const qs = params.toString();
    return this.get<ApiKeyOut[]>(`/api-keys${qs ? `?${qs}` : ''}`);
  }

  createApiKey(body: ApiKeyCreateBody, idempotencyKey?: string): Promise<ApiKeyCreateResult> {
    // 後端刻意不把建立結果寫進 idempotency 表（避免存明文 key）；
    // 仍帶 Idempotency-Key header 以維持寫入請求一致，header 會被後端忽略。
    return this.post<ApiKeyCreateResult>('/api-keys', body, this.idem({ idempotencyKey }));
  }

  revokeApiKey(keyId: string, idempotencyKey?: string): Promise<ApiKeyOut> {
    return this.post<ApiKeyOut>(
      `/api-keys/${encodeURIComponent(keyId)}/revoke`,
      undefined,
      this.idem({ idempotencyKey }),
    );
  }

  deleteApiKey(keyId: string, idempotencyKey?: string): Promise<ApiKeyOut> {
    return this.delete<ApiKeyOut>(
      `/api-keys/${encodeURIComponent(keyId)}`,
      this.idem({ idempotencyKey }),
    );
  }

  listAgentConnections(): Promise<AgentConnectionOut[]> {
    return this.get<AgentConnectionOut[]>('/agents/connections');
  }

  listAuditEvents(filters: AuditEventFilters = {}): Promise<AuditEventsResponse> {
    const params = new URLSearchParams();
    if (filters.limit !== undefined) params.set('limit', String(filters.limit));
    if (filters.after !== undefined && filters.after !== null) params.set('after', String(filters.after));
    if (filters.type) params.set('type', filters.type);
    if (filters.actor) params.set('actor', filters.actor);
    if (filters.from) params.set('from', filters.from);
    if (filters.to) params.set('to', filters.to);
    if (filters.series) params.set('series', filters.series);
    const qs = params.toString();
    return this.get<AuditEventsResponse>(`/audit/events${qs ? `?${qs}` : ''}`);
  }

  async listAssets(filters: AssetListFilters = {}): Promise<AssetListPage> {
    const limit = filters.limit ?? 24;
    const offset = filters.offset ?? 0;
    const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (filters.kind && filters.kind.trim()) params.set('kind', filters.kind.trim());
    const { data, headers } = await this.requestWithHeaders<AssetOut[]>(
      `/assets?${params.toString()}`,
    );
    const items = Array.isArray(data) ? data : [];
    const totalHeader = headers.get('X-Total-Count');
    const nextHeader = headers.get('X-Next-Offset');
    const limitHeader = headers.get('X-Limit');
    const offsetHeader = headers.get('X-Offset');
    const parseHeaderNumber = (raw: string | null): number | null => {
      if (raw === null || raw.trim() === '') return null;
      const value = Number(raw);
      return Number.isFinite(value) && value >= 0 ? value : null;
    };
    const total = parseHeaderNumber(totalHeader);
    const nextOffsetHeader = parseHeaderNumber(nextHeader);
    const headersAvailable = total !== null || nextOffsetHeader !== null;
    return {
      items,
      total,
      limit: parseHeaderNumber(limitHeader) ?? limit,
      offset: parseHeaderNumber(offsetHeader) ?? offset,
      nextOffset: nextOffsetHeader ?? (items.length === limit ? offset + items.length : null),
      headersAvailable,
    };
  }

  getAsset(assetId: string): Promise<AssetOut> {
    return this.get<AssetOut>(`/assets/${encodeURIComponent(assetId)}`);
  }

  async fetchAssetBlob(assetId: string, variant: 'thumb' | 'content'): Promise<AssetBlobResult> {
    const controller = new AbortController();
    let timedOut = false;
    const timeout = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, this.timeoutMs);
    try {
      const token = currentToken();
      const res = await fetch(
        this.url(`/assets/${encodeURIComponent(assetId)}/${variant}`),
        {
          method: 'GET',
          headers: {
            Accept: '*/*',
            ...(token ? { Authorization: `Bearer ${token}` } : {}),
          },
          signal: controller.signal,
        },
      );
      if (!res.ok) {
        const text = await res.text();
        let parsed: unknown;
        try {
          parsed = text ? JSON.parse(text) : undefined;
        } catch {
          parsed = undefined;
        }
        const fields = extractErrorFields(res.status, parsed);
        throw new ApiError(res.status, fields.code, fields.message, {
          details: fields.details,
          requestId: fields.requestId ?? res.headers.get('X-Request-ID') ?? undefined,
        });
      }
      const blob = await res.blob();
      return {
        blob,
        contentType:
          res.headers.get('Content-Type') || blob.type || 'application/octet-stream',
      };
    } catch (err) {
      if (err instanceof ApiError) throw err;
      if (timedOut) {
        throw new ApiError(0, 'timeout', `請求逾時（${this.timeoutMs / 1000}s）`, { kind: 'timeout' });
      }
      throw new ApiError(0, 'network_error', '無法讀取 asset 內容或請求被瀏覽器 CORS 封鎖', {
        kind: 'network',
      });
    } finally {
      clearTimeout(timeout);
    }
  }

  /* Library（W4）：角色卡／場景卡／模型註冊／上傳／授權 */

  private query(params: Record<string, string | number | boolean | undefined | null>): string {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value === undefined || value === null || value === '') continue;
      search.set(key, String(value));
    }
    const qs = search.toString();
    return qs ? `?${qs}` : '';
  }

  private cardFilters(filters: LibraryCardFilters = {}): string {
    return this.query({
      status: filters.status,
      tag: filters.tag,
      limit: filters.limit,
      offset: filters.offset,
    });
  }

  private modelFilters(filters: LibraryModelFilters = {}): string {
    return this.query({
      kind: filters.kind,
      status: filters.status,
      license_status: filters.license_status,
      limit: filters.limit,
      offset: filters.offset,
    });
  }

  listLibraryCharacters(filters: LibraryCardFilters = {}): Promise<LibraryCharacterOut[]> {
    return this.get<LibraryCharacterOut[]>(`/library/characters${this.cardFilters(filters)}`);
  }

  createLibraryCharacter(
    body: LibraryCharacterCreateBody,
    idempotencyKey?: string,
  ): Promise<LibraryCharacterOut> {
    return this.post<LibraryCharacterOut>('/library/characters', body, this.idem({ idempotencyKey }));
  }

  getLibraryCharacter(characterId: string): Promise<LibraryCharacterOut> {
    return this.get<LibraryCharacterOut>(`/library/characters/${encodeURIComponent(characterId)}`);
  }

  patchLibraryCharacter(
    characterId: string,
    body: LibraryCharacterUpdateBody,
    idempotencyKey?: string,
  ): Promise<LibraryCharacterOut> {
    return this.patch<LibraryCharacterOut>(
      `/library/characters/${encodeURIComponent(characterId)}`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  deleteLibraryCharacter(characterId: string, idempotencyKey?: string): Promise<LibraryCardDeleteResult> {
    return this.delete<LibraryCardDeleteResult>(
      `/library/characters/${encodeURIComponent(characterId)}`,
      this.idem({ idempotencyKey }),
    );
  }

  listLibraryScenes(filters: LibraryCardFilters = {}): Promise<LibrarySceneOut[]> {
    return this.get<LibrarySceneOut[]>(`/library/scenes${this.cardFilters(filters)}`);
  }

  createLibraryScene(body: LibrarySceneCreateBody, idempotencyKey?: string): Promise<LibrarySceneOut> {
    return this.post<LibrarySceneOut>('/library/scenes', body, this.idem({ idempotencyKey }));
  }

  getLibraryScene(sceneId: string): Promise<LibrarySceneOut> {
    return this.get<LibrarySceneOut>(`/library/scenes/${encodeURIComponent(sceneId)}`);
  }

  patchLibraryScene(
    sceneId: string,
    body: LibrarySceneUpdateBody,
    idempotencyKey?: string,
  ): Promise<LibrarySceneOut> {
    return this.patch<LibrarySceneOut>(
      `/library/scenes/${encodeURIComponent(sceneId)}`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  deleteLibraryScene(sceneId: string, idempotencyKey?: string): Promise<LibraryCardDeleteResult> {
    return this.delete<LibraryCardDeleteResult>(
      `/library/scenes/${encodeURIComponent(sceneId)}`,
      this.idem({ idempotencyKey }),
    );
  }

  listLibraryModels(filters: LibraryModelFilters = {}): Promise<LibraryModelOut[]> {
    return this.get<LibraryModelOut[]>(`/library/models${this.modelFilters(filters)}`);
  }

  getLibraryModel(modelId: string): Promise<LibraryModelOut> {
    return this.get<LibraryModelOut>(`/library/models/${encodeURIComponent(modelId)}`);
  }

  listLibraryCheckpoints(filters: LibraryModelFilters = {}): Promise<LibraryModelOut[]> {
    const { kind: _kind, ...rest } = filters;
    void _kind;
    return this.get<LibraryModelOut[]>(`/library/checkpoints${this.modelFilters(rest)}`);
  }

  createLibraryCheckpoint(body: LibraryModelCreateBody, idempotencyKey?: string): Promise<LibraryModelOut> {
    return this.post<LibraryModelOut>(
      '/library/checkpoints',
      { ...body, kind: 'checkpoint' },
      this.idem({ idempotencyKey }),
    );
  }

  getLibraryCheckpoint(modelId: string): Promise<LibraryModelOut> {
    return this.get<LibraryModelOut>(`/library/checkpoints/${encodeURIComponent(modelId)}`);
  }

  patchLibraryCheckpoint(
    modelId: string,
    body: LibraryModelUpdateBody,
    idempotencyKey?: string,
  ): Promise<LibraryModelOut> {
    return this.patch<LibraryModelOut>(
      `/library/checkpoints/${encodeURIComponent(modelId)}`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  deleteLibraryCheckpoint(modelId: string, idempotencyKey?: string): Promise<LibraryCardDeleteResult> {
    return this.delete<LibraryCardDeleteResult>(
      `/library/checkpoints/${encodeURIComponent(modelId)}`,
      this.idem({ idempotencyKey }),
    );
  }

  listLibraryLoras(filters: LibraryModelFilters = {}): Promise<LibraryModelOut[]> {
    const { kind: _kind, ...rest } = filters;
    void _kind;
    return this.get<LibraryModelOut[]>(`/library/loras${this.modelFilters(rest)}`);
  }

  createLibraryLora(body: LibraryModelCreateBody, idempotencyKey?: string): Promise<LibraryModelOut> {
    return this.post<LibraryModelOut>(
      '/library/loras',
      { ...body, kind: 'lora' },
      this.idem({ idempotencyKey }),
    );
  }

  getLibraryLora(modelId: string): Promise<LibraryModelOut> {
    return this.get<LibraryModelOut>(`/library/loras/${encodeURIComponent(modelId)}`);
  }

  patchLibraryLora(
    modelId: string,
    body: LibraryModelUpdateBody,
    idempotencyKey?: string,
  ): Promise<LibraryModelOut> {
    return this.patch<LibraryModelOut>(
      `/library/loras/${encodeURIComponent(modelId)}`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  deleteLibraryLora(modelId: string, idempotencyKey?: string): Promise<LibraryCardDeleteResult> {
    return this.delete<LibraryCardDeleteResult>(
      `/library/loras/${encodeURIComponent(modelId)}`,
      this.idem({ idempotencyKey }),
    );
  }

  uploadLibraryAsset(body: LibraryUploadBody, idempotencyKey?: string): Promise<LibraryAssetOut> {
    // base64 上傳可能較大：給較長的 timeout（預設 15s 容易不足）。
    return this.post<LibraryAssetOut>('/library/uploads', body, {
      ...this.idem({ idempotencyKey }),
      timeoutMs: Math.max(this.timeoutMs, 60000),
    });
  }

  async listLibraryAssets(filters: LibraryAssetFilters = {}): Promise<LibraryAssetListPage> {
    const limit = filters.limit ?? 24;
    const offset = filters.offset ?? 0;
    const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (filters.kind && filters.kind.trim()) params.set('kind', filters.kind.trim());
    if (filters.episode_id && filters.episode_id.trim()) params.set('episode_id', filters.episode_id.trim());
    if (filters.license_status && filters.license_status.trim()) {
      params.set('license_status', filters.license_status.trim());
    }
    if (filters.status && filters.status.trim()) params.set('status', filters.status.trim());
    if (filters.source && filters.source.trim()) params.set('source', filters.source.trim());
    const { data, headers } = await this.requestWithHeaders<LibraryAssetOut[]>(
      `/library/assets?${params.toString()}`,
    );
    const items = Array.isArray(data) ? data : [];
    const parseNumber = (raw: string | null): number | null => {
      if (raw === null || raw.trim() === '') return null;
      const value = Number(raw);
      return Number.isFinite(value) && value >= 0 ? value : null;
    };
    const total = parseNumber(headers.get('X-Total-Count'));
    const nextHeader = parseNumber(headers.get('X-Next-Offset'));
    const headersAvailable = total !== null || nextHeader !== null;
    return {
      items,
      total,
      limit: parseNumber(headers.get('X-Limit')) ?? limit,
      offset: parseNumber(headers.get('X-Offset')) ?? offset,
      nextOffset: nextHeader ?? (items.length === limit ? offset + items.length : null),
      headersAvailable,
    };
  }

  getLibraryAsset(assetId: string): Promise<LibraryAssetOut> {
    return this.get<LibraryAssetOut>(`/library/assets/${encodeURIComponent(assetId)}`);
  }

  fetchLibraryAssetBlob(assetId: string, variant: 'thumb' | 'content'): Promise<AssetBlobResult> {
    // 與 fetchAssetBlob 相同：只帶 Authorization header，token 不進 URL。
    return this.fetchBlobPath(
      `/library/assets/${encodeURIComponent(assetId)}/${variant}`,
      '無法讀取 library asset 內容或請求被瀏覽器 CORS 封鎖',
    );
  }

  private async fetchBlobPath(path: string, networkMessage: string): Promise<AssetBlobResult> {
    const controller = new AbortController();
    let timedOut = false;
    const timeout = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, this.timeoutMs);
    try {
      const token = currentToken();
      const res = await fetch(this.url(path), {
        method: 'GET',
        headers: {
          Accept: '*/*',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        signal: controller.signal,
      });
      if (!res.ok) {
        const text = await res.text();
        let parsed: unknown;
        try {
          parsed = text ? JSON.parse(text) : undefined;
        } catch {
          parsed = undefined;
        }
        const fields = extractErrorFields(res.status, parsed);
        throw new ApiError(res.status, fields.code, fields.message, {
          details: fields.details,
          requestId: fields.requestId ?? res.headers.get('X-Request-ID') ?? undefined,
        });
      }
      const blob = await res.blob();
      return {
        blob,
        contentType: res.headers.get('Content-Type') || blob.type || 'application/octet-stream',
      };
    } catch (err) {
      if (err instanceof ApiError) throw err;
      if (timedOut) {
        throw new ApiError(0, 'timeout', `請求逾時（${this.timeoutMs / 1000}s）`, { kind: 'timeout' });
      }
      throw new ApiError(0, 'network_error', networkMessage, { kind: 'network' });
    } finally {
      clearTimeout(timeout);
    }
  }

  deleteLibraryAsset(
    assetId: string,
    options?: { purge?: boolean },
    idempotencyKey?: string,
  ): Promise<LibraryAssetDeleteResult> {
    const qs = options?.purge ? '?purge=true' : '';
    return this.delete<LibraryAssetDeleteResult>(
      `/library/assets/${encodeURIComponent(assetId)}${qs}`,
      this.idem({ idempotencyKey }),
    );
  }

  setLibraryAssetLicense(
    assetId: string,
    body: LibraryLicenseUpdateBody,
    idempotencyKey?: string,
  ): Promise<LibraryLicenseUpdateResult> {
    return this.post<LibraryLicenseUpdateResult>(
      `/library/assets/${encodeURIComponent(assetId)}/license`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  /* 聲音卡 PATCH／同意 metadata／Skill PATCH（W4） */

  patchVoice(voiceId: string, body: VoicePatchBody, idempotencyKey?: string): Promise<VoiceOut> {
    return this.patch<VoiceOut>(
      `/voices/${encodeURIComponent(voiceId)}`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  updateVoiceConsent(
    voiceId: string,
    body: VoiceConsentUpdateBody,
    idempotencyKey?: string,
  ): Promise<VoiceConsentUpdateOut> {
    return this.post<VoiceConsentUpdateOut>(
      `/voices/${encodeURIComponent(voiceId)}/consent`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  patchTrainingSkill(
    skillId: string,
    body: TrainingSkillPatchBody,
    idempotencyKey?: string,
  ): Promise<TrainingSkillOut> {
    return this.patch<TrainingSkillOut>(
      `/training/skills/${encodeURIComponent(skillId)}`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  /* Operations（W4 唯讀） */

  systemDisk(): Promise<SystemDiskOut> {
    return this.get<SystemDiskOut>('/system/disk');
  }

  systemCScan(): Promise<CScanStatusOut> {
    return this.get<CScanStatusOut>('/system/c-scan');
  }

  systemBackups(): Promise<BackupsStatusOut> {
    return this.get<BackupsStatusOut>('/system/backups');
  }

  systemGpu(): Promise<GpuMetricsOut> {
    return this.get<GpuMetricsOut>('/system/gpu');
  }

  systemStatus(options: { recent_limit?: number } = {}): Promise<SystemStatusOut> {
    return this.get<SystemStatusOut>(
      `/system/status${this.query({ recent_limit: options.recent_limit })}`,
    );
  }

  systemGpuHistory(filters: GpuHistoryFilters = {}): Promise<GpuHistoryOut> {
    return this.get<GpuHistoryOut>(
      `/system/gpu/history${this.query({
        hours: filters.hours,
        limit: filters.limit,
        gpu_index: filters.gpu_index,
      })}`,
    );
  }

  systemCScanHistory(filters: CScanHistoryFilters = {}): Promise<CScanHistoryOut> {
    return this.get<CScanHistoryOut>(
      `/system/c-scan/history${this.query({
        limit: filters.limit,
        include_findings: filters.include_findings,
        alerts_only: filters.alerts_only,
      })}`,
    );
  }

  systemOpenApiSummary(): Promise<OpenApiSummaryOut> {
    return this.get<OpenApiSummaryOut>('/system/openapi-summary');
  }

  listGpuLeases(filters: GpuLeaseFilters = {}): Promise<GpuLeasesResponse> {
    return this.get<GpuLeasesResponse>(
      `/gpu/leases${this.query({
        state: filters.state,
        job_type: filters.job_type,
        active: filters.active,
        limit: filters.limit,
      })}`,
    );
  }

  systemPrincipal(): Promise<SystemPrincipalOut> {
    return this.get<SystemPrincipalOut>('/system/principal');
  }

  runCScan(body: CScanRunBody = {}): Promise<OpsRunOut> {
    return this.post<OpsRunOut>('/system/c-scan:run', body);
  }

  runBackup(body: BackupRunBody = {}): Promise<OpsRunOut> {
    return this.post<OpsRunOut>('/system/backups:run', body);
  }

  listOpsRuns(filters: OpsRunFilters = {}): Promise<OpsRunsResponse> {
    return this.get<OpsRunsResponse>(
      `/system/ops/runs${this.query({
        kind: filters.kind,
        limit: filters.limit,
      })}`,
    );
  }

  getOpsRun(runId: string): Promise<OpsRunOut> {
    return this.get<OpsRunOut>(`/system/ops/runs/${encodeURIComponent(runId)}`);
  }

  /* Webhook 訂閱管理（admin） */

  listWebhooks(
    filters: { enabled?: boolean; event?: string; limit?: number } = {},
  ): Promise<WebhookSubscriptionListOut> {
    return this.get<WebhookSubscriptionListOut>(
      `/webhooks${this.query({
        enabled: filters.enabled,
        event: filters.event,
        limit: filters.limit,
      })}`,
    );
  }

  createWebhook(body: WebhookSubscriptionCreateBody): Promise<WebhookSubscriptionOut> {
    return this.post<WebhookSubscriptionOut>('/webhooks', body);
  }

  getWebhook(webhookId: string): Promise<WebhookSubscriptionOut> {
    return this.get<WebhookSubscriptionOut>(`/webhooks/${encodeURIComponent(webhookId)}`);
  }

  updateWebhook(
    webhookId: string,
    body: WebhookSubscriptionUpdateBody,
  ): Promise<WebhookSubscriptionOut> {
    return this.patch<WebhookSubscriptionOut>(
      `/webhooks/${encodeURIComponent(webhookId)}`,
      body,
    );
  }

  deleteWebhook(webhookId: string): Promise<WebhookDeleteResultOut> {
    return this.delete<WebhookDeleteResultOut>(`/webhooks/${encodeURIComponent(webhookId)}`);
  }

  testWebhook(webhookId: string): Promise<WebhookTestResultOut> {
    return this.post<WebhookTestResultOut>(`/webhooks/${encodeURIComponent(webhookId)}/test`);
  }

  listWebhookDeliveries(webhookId: string, limit?: number): Promise<WebhookDeliveryListOut> {
    return this.get<WebhookDeliveryListOut>(
      `/webhooks/${encodeURIComponent(webhookId)}/deliveries${this.query({ limit })}`,
    );
  }

  /* 每日報表 */

  getDailyReport(options: { day?: string; refresh?: boolean } = {}): Promise<DailyReportOut> {
    return this.get<DailyReportOut>(
      `/system/reports/daily${this.query({
        day: options.day?.trim() ? options.day.trim() : undefined,
        refresh: options.refresh || undefined,
      })}`,
    );
  }

  generateDailyReport(body: DailyReportGenerateBody = {}): Promise<DailyReportOut> {
    return this.post<DailyReportOut>('/system/reports:daily', body);
  }

  /* GPU 租約申請／釋放 */

  acquireGpuLease(body: GpuLeaseCreateBody): Promise<GpuLeaseOut> {
    return this.post<GpuLeaseOut>('/gpu/leases', body);
  }

  releaseGpuLease(leaseId: string): Promise<GpuLeaseReleaseResultOut> {
    return this.delete<GpuLeaseReleaseResultOut>(`/gpu/leases/${encodeURIComponent(leaseId)}`);
  }

  /* A/B 盲審 session */

  createBlindReview(
    body: BlindReviewCreateBody,
    idempotencyKey?: string,
  ): Promise<BlindReviewSessionOut> {
    return this.post<BlindReviewSessionOut>(
      '/training/blind-reviews',
      body,
      this.idem({ idempotencyKey }),
    );
  }

  getBlindReview(sessionId: string): Promise<BlindReviewSessionOut> {
    return this.get<BlindReviewSessionOut>(
      `/training/blind-reviews/${encodeURIComponent(sessionId)}`,
    );
  }

  nextBlindReviewItem(sessionId: string): Promise<BlindReviewNextOut> {
    return this.post<BlindReviewNextOut>(
      `/training/blind-reviews/${encodeURIComponent(sessionId)}/next`,
    );
  }

  submitBlindReviewVote(
    sessionId: string,
    body: BlindReviewVoteIn,
    idempotencyKey?: string,
  ): Promise<BlindReviewVoteResultOut> {
    return this.post<BlindReviewVoteResultOut>(
      `/training/blind-reviews/${encodeURIComponent(sessionId)}/votes`,
      body,
      this.idem({ idempotencyKey }),
    );
  }

  closeBlindReview(sessionId: string, idempotencyKey?: string): Promise<BlindReviewCloseOut> {
    return this.post<BlindReviewCloseOut>(
      `/training/blind-reviews/${encodeURIComponent(sessionId)}/close`,
      undefined,
      this.idem({ idempotencyKey }),
    );
  }

  aggregateBlindReview(
    sessionId: string,
    includeUnblinded = false,
  ): Promise<BlindReviewAggregateOut> {
    return this.get<BlindReviewAggregateOut>(
      `/training/blind-reviews/${encodeURIComponent(sessionId)}/aggregate${
        includeUnblinded ? '?include_unblinded=true' : ''
      }`,
    );
  }

  fetchBlindReviewImage(imagePath: string): Promise<AssetBlobResult> {
    // 只接受後端 next 回傳的相對路徑（/api/v1/training/blind-reviews/.../items/.../image/a|b），
    // 拒絕任何 scheme／protocol-relative／其他路徑，避免帶 Authorization 打到未預期的端點。
    const raw = typeof imagePath === 'string' ? imagePath.trim() : '';
    if (!raw || raw.startsWith('//') || /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(raw)) {
      return Promise.reject(
        new ApiError(422, 'invalid_image_path', '盲審圖片只接受 /api/v1/training/blind-reviews/ 相對路徑'),
      );
    }
    const stripped = raw.startsWith('/api/v1/') ? raw.slice('/api/v1'.length) : raw;
    const path = stripped.startsWith('/') ? stripped : `/${stripped}`;
    if (
      !path.startsWith('/training/blind-reviews/') ||
      !path.includes('/items/') ||
      !/\/image\/[ab]$/.test(path)
    ) {
      return Promise.reject(
        new ApiError(422, 'invalid_image_path', '盲審圖片路徑必須是 /training/blind-reviews/.../image/a|b'),
      );
    }
    return this.fetchBlobPath(
      path.startsWith('/') ? path : `/${path}`,
      '無法讀取盲審圖片或請求被瀏覽器 CORS 封鎖',
    );
  }

  /* 角色相似度 */

  characterSimilarity(
    characterId: string,
    body: CharacterSimilarityRequestBody = {},
  ): Promise<CharacterSimilarityOut> {
    return this.post<CharacterSimilarityOut>(
      `/library/characters/${encodeURIComponent(characterId)}/similarity`,
      body,
    );
  }

  /* artifact／render 刪除（admin） */

  deleteArtifact(
    artifactId: string,
    options: ArtifactDeleteOptions = {},
  ): Promise<ArtifactDeleteResultOut> {
    return this.delete<ArtifactDeleteResultOut>(
      `/artifacts/${encodeURIComponent(artifactId)}${this.query({
        cascade: options.cascade,
        force: options.force,
      })}`,
    );
  }

  deleteRender(
    renderId: string,
    options: RenderDeleteOptions = {},
  ): Promise<RenderDeleteResultOut> {
    return this.delete<RenderDeleteResultOut>(
      `/renders/${encodeURIComponent(renderId)}${this.query({
        cascade: options.cascade,
        force: options.force,
      })}`,
    );
  }
}

/* ── MockTelaApi（預設；不發網路請求） ───────────────────── */

const delay = (ms = 120) => new Promise<void>((resolve) => setTimeout(resolve, ms));

function mockAudioPolicy(policy: string): 'native' | 'native_music_off' | 'external_dub' {
  return policy === 'native_music_off' || policy === 'external_dub' ? policy : 'native';
}

function seriesToOut(series: Series): SeriesOut {
  return {
    id: series.id,
    name: series.title,
    width: series.aspect === '9:16' ? 768 : 1376,
    height: series.aspect === '9:16' ? 1376 : 768,
    aspect: series.aspect,
    frame_count: series.frames,
    fps: series.fps,
    duration_seconds: Number((series.frames / series.fps).toFixed(3)),
    audio_policy: mockAudioPolicy(series.audioPolicy),
    style_lora: series.styleSku,
    rule_set_version: series.ruleSet,
    sampling_preset: 'standard',
    segment_count: 9,
    characters: ['ollie', 'pinch', 'stella'],
    version: 1,
    created_at: '2026-12-19T00:00:00Z',
    updated_at: '2026-12-19T00:00:00Z',
  };
}

function episodeSummaries(seriesId: string): EpisodeSummaryOut[] {
  const series = SERIES_LIST.find((s) => s.id === seriesId);
  if (!series) return [];
  return series.episodes.map((ep) => ({
    id: ep.id,
    series_id: series.id,
    number: Number(ep.code.replace(/\D/g, '')) || null,
    title: ep.title,
    status: ep.stages.every((s) => s.state === 'done') ? 'delivered' : ep.status,
    priority: 0,
    target_sentences: ep.targetLines,
    current_script_version: 4,
    created_at: ep.updatedAt,
  }));
}

function allEpisodes(): EpisodeOut[] {
  const result: EpisodeOut[] = [];
  for (const series of SERIES_LIST) {
    for (const summary of episodeSummaries(series.id)) {
      const isEp07 = summary.id === 'EP07';
      result.push({
        ...summary,
        shots: isEp07
          ? EP07_SHOTS.map((shot, index) => ({
              id: shot.id,
              episode_id: summary.id,
              position: index + 1,
              mode: 'I2VA',
              status: shot.review,
              characters: shot.characters,
              storyboard: {
                shot_id: shot.id,
                order: index + 1,
                beats: EP07_BEATS.filter((b) => b.shotId === shot.id).map((b) => ({
                  order: b.index,
                  start_frame: b.startFrame,
                  end_frame: b.endFrame,
                  characters: b.characters,
                  action_camera_zh: `${b.actionZh}｜${b.cameraZh}`,
                  dialogue_en: b.lineEn,
                  speaker: b.speaker,
                  translation_zh: b.glossZh,
                })),
              },
            }))
          : [],
      });
    }
  }
  return result;
}

function mockStoryboardForEpisode(episodeId: string): ScriptVersionOut {
  const ep = allEpisodes().find((e) => e.id === episodeId);
  if (!ep) {
    throw new ApiError(404, 'not_found', `找不到集數 ${episodeId}`, { details: { episode_id: episodeId } });
  }
  const segments = ep.shots.map((shot, index) => {
    const beatList = EP07_BEATS.filter((b) => b.shotId === shot.id);
    const beats = (shot.storyboard?.beats ?? []).map((b, i) => ({
      ...b,
      order: beatList[i]?.index ?? b.order,
    }));
    return { shot_id: shot.id, order: index + 1, beats };
  });
  return {
    episode_id: episodeId,
    version: episodeId === 'EP07' ? 4 : 0,
    source: episodeId === 'EP07' ? 'manual' : 'skeleton',
    script: { target_sentences: ep.target_sentences, segments },
    validation: {
      valid: episodeId !== 'EP08',
      problems: episodeId === 'EP08'
        ? [{ code: 'banned_term', path: `segments[5].beats[1].action_camera_zh`, message: 'banned term 「鏡子」', severity: 'error' }]
        : [],
      rule_set_version: '2026-11',
      frame_count: 294,
      fps: 24,
      duration_seconds: 12.25,
      error_count: episodeId === 'EP08' ? 1 : 0,
      warning_count: 0,
    },
    generator: null,
    model: null,
    author_agent: 'mock',
    created_at: '2026-12-19T00:00:00Z',
  };
}

function promptTaskToOut(task: (typeof PROMPT_TASKS)[number]): PromptTaskOut {
  return {
    id: task.id,
    shot_id: task.shotId,
    episode_id: 'EP07',
    type: 'video',
    status: task.status === 'leased' ? 'claimed' : task.status === 'ready' ? 'submitted' : task.status,
    expected_version: task.expectedVersion,
    prompt: task.sections
      ? Object.entries(task.sections)
          .map(([k, v]) => `${k}:\n${v}`)
          .join('\n\n')
      : null,
    source: task.credential.source,
    skill_version: task.credential.skillVersion,
    nonce: task.credential.nonce,
    signature: task.credential.signature,
    author_agent: task.author,
    provider: 'ollama',
    model: task.model,
    request_id: null,
    validation: { problems: task.problems },
    payload: {
      mode: task.mode,
      characters: task.characters,
      frame_count: 294,
      fps: 24,
      seconds: 12.25,
      beats: EP07_BEATS.filter((b) => b.shotId === task.shotId).map((b) => ({
        order: b.index,
        start_frame: b.startFrame,
        end_frame: b.endFrame,
        characters: b.characters,
        action_camera_zh: b.actionZh,
        dialogue_en: b.lineEn,
        speaker: b.speaker,
        translation_zh: b.glossZh,
      })),
      rules: {
        required_source: 'h3-prompt-writing',
        required_skill_version: '2026-11',
        trigger: task.triggerWord,
        fields: ['integrated_multimodal_description', 'overall_soundscape', 'non_diegetic_music'],
        timeline_end_seconds: 12.25,
        audio_policy: 'native',
      },
    },
    lease_expires_at: task.leaseToken ? Date.now() / 1000 + (task.leaseExpiresInSec ?? 0) : null,
    created_at: '2026-12-19T00:00:00Z',
  };
}

function jobToRecord(job: (typeof JOBS)[number]): JobRecord {
  return {
    id: job.id,
    type: job.kind,
    kind: job.kind,
    target: job.target,
    priority: job.priority,
    status: job.status === 'done' ? 'succeeded' : job.status,
    error: job.error ?? null,
    created_at: '2026-12-19T00:00:00Z',
    started_at: job.status === 'running' ? '2026-12-19T00:00:05Z' : null,
    finished_at: job.status === 'done' ? '2026-12-19T00:00:30Z' : null,
    series_id: 'ollie',
    version: 1,
    attempts: job.attempts,
    max_attempts: 3,
    is_redo: job.kind === '重做',
    last_error: job.error ?? null,
    gpu: { vram_mb: 14336, mode: 'shared', preemptible: true },
    engine: job.engine,
    render_id: `r_${job.id}`,
    shot_id: job.kind === '首幀' || job.kind === '影片' || job.kind === '重做' ? job.target.split(' ')[0] : null,
    render_type: job.kind === '首幀' ? 'first_frame' : 'video',
    render_status: job.status === 'done' ? 'succeeded' : job.status,
    render_version: 1,
    render_stale: false,
  };
}

function reviewToRecord(item: (typeof REVIEW_QUEUE)[number]): ReviewRecordOut {
  const status: ReviewRecordOut['status'] =
    item.state === 'stale'
      ? 'superseded'
      : item.state === 'pending'
        ? 'pending'
        : 'decided';
  const verdict: ReviewRecordOut['verdict'] =
    item.state === 'approved'
      ? 'pass'
      : item.state === 'rejected'
        ? 'fail'
        : item.state === 'unsure'
          ? 'unsure'
          : null;
  return {
    id: item.id,
    subject_type: item.subjectType,
    subject_id: item.subjectId,
    expected_version: item.version,
    gate: item.gate,
    status,
    mode: item.vlm ? 'vlm_shadow' : 'manual',
    authoritative: !item.vlm,
    verdict,
    reason_code: null,
    tags: [],
    notes: item.sampleRateNote,
    confidence: item.vlm?.confidence ?? null,
    evidence: item.vlm
      ? {
          provider: item.vlm.provider,
          model: item.vlm.model,
          request_id: item.vlm.requestId,
          confidence: item.vlm.confidence,
          summary: item.vlm.note,
          suggested_verdict: item.vlm.verdict === 'pass' ? 'pass' : item.vlm.verdict === 'fail' ? 'fail' : 'unsure',
          shadow: true,
          checks: item.vlm.evidence.map((evidence, index) => ({
            name: `檢查 ${index + 1}`,
            verdict: 'unsure',
            reason: evidence,
            reason_code: null,
            timecode: item.vlm?.timecode ?? null,
            evidence: {},
            confidence: item.vlm?.confidence ?? null,
          })),
        }
      : {},
    reviewer: null,
    agent_name: item.authorAgent,
    model_name: item.model,
    series_id: 'ollie',
    contact_sheet_url: null,
    supersedes_id: null,
    created_at: '2026-12-19T00:00:00Z',
    updated_at: '2026-12-19T00:00:00Z',
  };
}

function mockRenderResponse(shotId: string, type: string, isRetake = false): RenderResponse {
  const stamp = Date.now().toString(36);
  return {
    id: `job_${stamp}`,
    job_id: `job_${stamp}`,
    status: 'queued',
    type: 'render',
    render_id: `r_${stamp}`,
    render_type: type === 'first_frame' ? 'first_frame' : 'video',
    render_version: 1,
    shot_id: shotId,
    series_id: 'ollie',
    seed: 12345,
    priority: 0,
    is_redo: isRetake,
    version: 1,
    gpu: { vram_mb: type === 'first_frame' ? 8192 : 14336, mode: 'shared', preemptible: true, admitted: true, reason: null },
    events: '/api/v1/events?since=0',
    superseded: isRetake ? [] : undefined,
  };
}

function mockRenderOut(renderId: string, shotId: string, type = 'video'): RenderOut {
  return {
    id: renderId,
    shot_id: shotId,
    series_id: 'ollie',
    type,
    version: 1,
    job_id: renderId.replace(/^r_/, 'job_'),
    prompt: '3dsrx, mock render preview prompt (12.25s timeline).',
    seed: 12345,
    frames: type === 'first_frame' ? 1 : 294,
    fps: 24,
    engine: 'mock',
    engine_version: 'mock-1',
    checkpoint: null,
    lora: [],
    sampling: {},
    refs: [],
    provider: null,
    model: null,
    audio_mode: 'generate',
    audio_path: null,
    status: 'queued',
    stale: false,
    stale_reason: null,
    superseded_by: null,
    output_path: null,
    engine_sidecar_path: null,
    sidecar_path: null,
    elapsed: null,
    error: null,
    created_at: '2026-12-19T00:00:00Z',
    updated_at: '2026-12-19T00:00:00Z',
    finished_at: null,
    sidecar_exists: false,
    output_exists: false,
  };
}

function routeToOut(route: (typeof MODEL_ROUTES)[number]): RouteOut {
  return {
    task: route.task,
    targets: [
      { provider: route.primary.split('/')[0].trim(), model: route.primary.split('/').slice(1).join('/').trim() || route.primary, snapshot: route.snapshot, price: null },
      ...(route.fallback && route.fallback !== '—' ? [{ provider: route.fallback.split('（')[0].trim(), model: route.fallback, snapshot: null, price: null }] : []),
    ],
    local_only: route.localOnly,
    budget: {
      per_episode: null,
      per_day: Math.round(route.dailyCapUsd * 1_000_000),
      per_call: null,
    },
    timeout: 30,
    version: 1,
    updated_by: 'mock',
    updated_at: '2026-12-19T00:00:00Z',
  };
}

const MOCK_TS = '2026-12-19T00:00:00Z';

function mockTracks(): TrackRefOut[] {
  return [
    {
      type: 'native',
      asset_id: 'native_ep07_v1',
      version: 1,
      path: 'D:/TelaStudio/projects/ollie/episodes/EP07/clips/clip03_v1.mp4',
      meta: { license_status: 'verified' },
    },
    {
      type: 'music',
      asset_id: 'music_colors_v2',
      version: 2,
      path: 'D:/TelaStudio/library/music/music_colors_v2.json',
      meta: { license_status: 'unverified', source: 'ACE-Step 1.5（MIT）' },
    },
  ];
}

function mockCut(episodeId: string, overrides: Partial<CutOut> = {}): CutOut {
  const clips: Record<string, ClipEditOut> = {
    r_ep07_01: { render_id: 'r_ep07_01', trim_head_frames: 0, trim_tail_frames: 0, fade_in_frames: 0, fade_out_frames: 0, volume_db: 0, total_frames: 294 },
    r_ep07_02: { render_id: 'r_ep07_02', trim_head_frames: 2, trim_tail_frames: 0, fade_in_frames: 0, fade_out_frames: 0, volume_db: 0, total_frames: 294 },
  };
  const timeline: CutTimelineOut = { clips };
  return {
    id: 'cut_mock_ep07_v1',
    episode_id: episodeId,
    series_id: 'ollie',
    render_ids: ['r_ep07_01', 'r_ep07_02', 'r_ep07_03'],
    tracks: mockTracks(),
    tracks_fingerprint: 'fp_mock_tracks',
    version: 1,
    status: 'draft',
    approved_by: null,
    approved_at: null,
    stale: false,
    stale_reason: null,
    timeline,
    note: null,
    created_by: 'mock',
    author_agent: 'mock',
    author_model: 'mock',
    created_at: MOCK_TS,
    updated_at: MOCK_TS,
    ...overrides,
  };
}

function mockAudioAsset(id = 'music_mock_1', type = 'music', overrides: Partial<AudioAssetOut> = {}): AudioAssetOut {
  return {
    id,
    type,
    version: 1,
    path: `D:/TelaStudio/library/music/${id}.json`,
    sha256: 'a'.repeat(64),
    license_status: 'unverified',
    status: 'ready',
    voice_id: null,
    voice_ids: [],
    series_id: 'ollie',
    episode_id: 'EP07',
    shot_id: null,
    provider: 'fake-ace-step',
    model: 'ace-step-1.5-fake',
    model_snapshot: 'ace-step-1.5-fake@mock',
    source_request_id: 'fake-ace-step-0001',
    prompt: 'light acoustic ukulele, glockenspiel, storybook, warm',
    lyrics: null,
    language: 'en',
    duration_sec: 12.25,
    lufs: -19.4,
    true_peak_db: -1.2,
    metadata: { placeholder: true, local: true, adapter_metadata: { fake: true } },
    created_by: 'mock',
    created_at: MOCK_TS,
    updated_at: MOCK_TS,
    stale_at: null,
    deliverable: false,
    delivery_reasons: ['license_unverified'],
    ...overrides,
  };
}

function mockAudioGeneration(id: string, kind: string, body: MusicGenerateBody): AudioGenerationOut {
  const prefix = kind === 'sfx' ? 'sfx' : 'music';
  const asset = mockAudioAsset(`${prefix}_mock_asset`, kind);
  return {
    id,
    kind,
    status: 'succeeded',
    episode_id: body.episode_id ?? null,
    series_id: body.episode_id ? 'ollie' : null,
    provider: 'fake-ace-step',
    model: 'ace-step-1.5-fake',
    model_snapshot: 'ace-step-1.5-fake@mock',
    request_id: 'fake-ace-step-0001',
    route: body.route ?? `${kind}.generate`,
    asset_id: asset.id,
    asset,
    license_status: 'unverified',
    deliverable: false,
    delivery_reasons: ['license_unverified'],
    request: { ...body },
    result: { asset_id: asset.id, duration_sec: asset.duration_sec, license_status: 'unverified' },
    error: null,
    created_by: 'mock',
    created_at: MOCK_TS,
    started_at: MOCK_TS,
    finished_at: MOCK_TS,
    updated_at: MOCK_TS,
  };
}

function mockVoice(id = 'voice_mock_1', overrides: Partial<VoiceOut> = {}): VoiceOut {
  return {
    id,
    name: 'Ollie 聲音卡',
    role: 'ollie',
    language: 'en',
    description: '明亮、慢速、清楚咬字的兒童英語教學旁白',
    style: 'warm, clear, slow',
    tags: ['ollie', 'narration'],
    ref_audio_path: 'D:/TelaStudio/library/voices/ollie_ref.wav',
    provider: 'fake-qwen3-tts',
    model: 'qwen3-tts-fake',
    model_snapshot: 'qwen3-tts-fake@mock',
    status: 'active',
    clone_status: null,
    consent: {
      hash: 'consent_mock_hash_12345678',
      scope: ['dubbing', 'clone'],
      signed_at: MOCK_TS,
      expires_at: '2027-12-31',
      revoked_at: null,
    },
    consent_valid: {
      dubbing: { valid: true, reasons: [] },
      clone: { valid: true, reasons: [] },
    },
    voice_design: {},
    metadata: {},
    version: 1,
    created_by: 'mock',
    created_at: MOCK_TS,
    updated_at: MOCK_TS,
    ...overrides,
  };
}

function mockApproval(id = 'apr_mock_1', overrides: Partial<ApprovalOut> = {}): ApprovalOut {
  return {
    id,
    type: 'voice_clone',
    target: 'voice_mock_1',
    requested_by: 'mock-agent',
    status: 'pending',
    decided_by: null,
    reason: null,
    payload: { voice_id: 'voice_mock_1', patch: {} },
    created_at: MOCK_TS,
    decided_at: null,
    updated_at: MOCK_TS,
    ...overrides,
  };
}

function mockDubbingJob(id: string, episodeId: string, overrides: Partial<DubbingJobOut> = {}): DubbingJobOut {
  const output = mockAudioAsset('dub_mock_asset', 'dubbing', {
    metadata: { placeholder: true, voice_ids: ['voice_mock_1'] },
    delivery_reasons: ['license_unverified'],
  });
  return {
    id,
    episode_id: episodeId,
    series_id: 'ollie',
    script_version: 1,
    target_language: 'en',
    language: 'en',
    voice_map: { ollie: 'voice_mock_1' },
    status: 'succeeded',
    lip_sync: false,
    version: 1,
    lines: [{ index: 0, text: "What color is it?", speaker: 'ollie', start_sec: 0.5, end_sec: 2.5, status: 'ok' }],
    results: [{ index: 0, text: "What color is it?", status: 'ok', duration_sec: 1.8, stretch_pct: 0 }],
    stems: [{ kind: 'dialogue', path: 'D:/TelaStudio/projects/ollie/episodes/EP07/audio/dub/stem_dialogue.wav', placeholder: true }],
    metrics: { lines: 1, needs_human: 0, total_duration_sec: 1.8 },
    provider: 'fake-qwen3-tts',
    model: 'qwen3-tts-fake',
    provider_request_id: 'fake-qwen3-tts-0001',
    output_asset_id: output.id,
    output,
    error: null,
    stale: false,
    stale_at: null,
    stale_reason: null,
    voice_consent: { voice_mock_1: { valid: true, reasons: [] } },
    created_by: 'mock',
    created_at: MOCK_TS,
    started_at: MOCK_TS,
    finished_at: MOCK_TS,
    updated_at: MOCK_TS,
    ...overrides,
  };
}

function mockDataset(id = 'ds_mock_1', overrides: Partial<TrainingDatasetOut> = {}): TrainingDatasetOut {
  return {
    id,
    dataset_id: id,
    name: 'Ollie 風格首幀資料集',
    series_id: 'ollie',
    kind: 'style',
    type: 'style',
    description: '只含 EP05–EP07 已核准首幀（排除 pass-flagged／重做過）',
    license: 'internal-approved',
    consent: null,
    status: 'draft',
    version: 1,
    item_count: 0,
    train_count: 0,
    val_count: 0,
    negative_count: 0,
    manifest_hash: null,
    manifest_path: null,
    frozen_at: null,
    manifest: null,
    created_by: 'mock',
    created_at: MOCK_TS,
    updated_at: MOCK_TS,
    ...overrides,
  };
}

function mockDatasetItem(datasetId: string, overrides: Partial<TrainingDatasetItemOut> = {}): TrainingDatasetItemOut {
  return {
    id: 'dsi_mock_1',
    dataset_id: datasetId,
    source_type: 'render',
    source_id: 'r_ep07_01',
    source_review_id: 'rv_mock_1',
    path: 'D:/TelaStudio/projects/ollie/episodes/EP07/ff/ff01_v1.png',
    sha256: 'b'.repeat(64),
    split: 'train',
    negative: false,
    status: 'accepted',
    caption: '3dsrx, Ollie yellow duck with teal scarf in a sunny garden',
    tags: ['ollie', 'first_frame'],
    license: 'internal-approved',
    consent: null,
    approved_by: 'mock',
    source_meta: {},
    created_by: 'mock',
    created_at: MOCK_TS,
    updated_at: MOCK_TS,
    ...overrides,
  };
}

function mockTrainingJob(id = 'trj_mock_1', overrides: Partial<TrainingJobOut> = {}): TrainingJobOut {
  const adapter = 'fake-trainer';
  return {
    id,
    job_id: id,
    dataset_id: 'ds_mock_1',
    manifest_hash: 'c'.repeat(64),
    series_id: 'ollie',
    skill_type: 'style',
    skill_name: 'skill-ollie-style',
    base_model: 'qwen-image-2.1',
    base_checkpoint: null,
    trainer_adapter: adapter,
    trainer_version: '0.1.0-fake',
    env_lock: { pip_freeze: [], commit: 'mock', cuda: 'mock' },
    config: { rank: 8, alpha: 16, steps: 20, lr: 0.0001, batch: 1, epochs: 1 },
    config_hash: 'd'.repeat(64),
    priority: 0,
    budget: null,
    status: 'succeeded',
    progress: 100,
    current_step: 20,
    total_steps: 20,
    loss: 0.0412,
    metrics: { final_loss: 0.0412, simulated: true },
    result: { status: 'succeeded', simulated: true },
    model_sha256: 'e'.repeat(64),
    artifact: { path: 'D:/TelaStudio/models/loras/mock.safetensors', placeholder: true },
    error: null,
    error_code: null,
    gpu: { mode: 'exclusive', vram_mb: 80000, lease_id: null, lease_token: null, leased: false },
    approval_id: null,
    approval_status: 'not_required',
    latest_checkpoint: 'D:/TelaStudio/training/runs/trj_mock_1/step-0020',
    checkpoint_count: 1,
    retry_count: 0,
    created_by: 'mock',
    created_at: MOCK_TS,
    started_at: MOCK_TS,
    finished_at: MOCK_TS,
    updated_at: MOCK_TS,
    version: 1,
    ...overrides,
  };
}

function mockCheckpoint(jobId: string): TrainingCheckpointOut {
  return {
    id: 'ckpt_mock_1',
    job_id: jobId,
    step: 20,
    epoch: 1,
    path: `D:/TelaStudio/training/runs/${jobId}/step-0020`,
    sha256: 'f'.repeat(64),
    metrics: { loss: 0.0412 },
    size_bytes: 4096,
    placeholder: true,
    meta_path: null,
    created_at: MOCK_TS,
  };
}

function mockEval(jobId: string, overrides: Partial<TrainingEvalOut> = {}): TrainingEvalOut {
  return {
    id: 'trev_mock_1',
    job_id: jobId,
    skill_id: 'skill_mock_1',
    eval_set: ['Ollie in a sunny garden', 'Pinch holding a shell'],
    eval_set_hash: '1234abcd',
    sample_count: 12,
    seed: 12345,
    metrics: { style_consistency: 0.82, character_consistency: 0.84, qa_pass_rate: 0.88 },
    thresholds: { style_consistency: 0.75, character_consistency: 0.75, qa_pass_rate: 0.8 },
    thresholds_met: true,
    verdict: 'pass',
    ab_blind_review: { required: true, blind: true, completed: false, flag: true, reviewer: 'mock-reviewer' },
    ab_blind_review_required: true,
    ab_blind_review_completed: false,
    evaluator: { name: 'fake-independent-evaluator', version: '0.1.0-fake', independent: true, self_evaluated: false },
    self_evaluated: false,
    baseline_metrics: { style_consistency: 0.74, character_consistency: 0.7, qa_pass_rate: 0.79 },
    baseline_comparison: null,
    sample_path: null,
    reviewer: 'mock-reviewer',
    status: 'completed',
    created_by: 'mock',
    created_at: MOCK_TS,
    ...overrides,
  };
}

function mockBake(skillId: string, quant = 'int4'): TrainingBakeOut {
  return {
    id: 'bake_mock_1',
    skill_id: skillId,
    kind: 'baked_checkpoint',
    quant,
    base_checkpoint: 'h3-int4-fast8',
    lora_sha256: 'e'.repeat(64),
    model_sha256: '9'.repeat(64),
    path: `D:/TelaStudio/models/loras/baked/${skillId}/${quant}.safetensors`,
    checkpoint_path: `D:/TelaStudio/models/loras/baked/${skillId}/${quant}.safetensors`,
    baked_checkpoint: `D:/TelaStudio/models/loras/baked/${skillId}/${quant}.safetensors`,
    command: ['tela', 'quantize', '--lora', `skill:${quant}`, '--base', 'h3-int4-fast8'],
    placeholder: true,
    metadata: { method: 'fake_tela_quantize_lora' },
    created_by: 'mock',
    created_at: MOCK_TS,
  };
}

function mockSkill(id = 'skill_mock_1', overrides: Partial<TrainingSkillOut> = {}): TrainingSkillOut {
  const status = overrides.status ?? 'evaluated';
  return {
    id,
    skill_id: id,
    name: 'skill-ollie-style',
    kind: 'lora',
    base_model: 'qwen-image-2.1',
    training_job_id: 'trj_mock_1',
    job_id: 'trj_mock_1',
    dataset_id: 'ds_mock_1',
    config_hash: 'd'.repeat(64),
    model_sha256: 'e'.repeat(64),
    semver: '0.3.0',
    trigger_word: '3dsrx_ollie',
    trigger_word_conflict: false,
    recommended_strength: 0.8,
    compatible_engine_versions: ['tela 0.5.20'],
    known_failures: ['雨天場景偶爾多餘雨滴'],
    prohibited_uses: [],
    tags: ['style', 'ollie'],
    license: 'internal-approved',
    status,
    series_id: 'ollie',
    last_eval_id: 'trev_mock_1',
    last_eval: { id: 'trev_mock_1', verdict: 'pass', metrics: { qa_pass_rate: 0.88 }, thresholds_met: true, seed: 12345 },
    approval_id: null,
    promoted_by: null,
    promoted_at: null,
    baked: null,
    retired_at: null,
    retire_reason: null,
    notes: null,
    model_card: { name: 'skill-ollie-style', semver: '0.3.0', trigger_word: '3dsrx_ollie' },
    created_by: 'mock',
    created_at: MOCK_TS,
    updated_at: MOCK_TS,
    version: 1,
    ...overrides,
  };
}

function mockArtifact(
  episodeId: string,
  id: string,
  kind: string,
  version = 1,
  overrides: Partial<ArtifactOut> = {},
): ArtifactOut {
  return {
    id,
    episode_id: episodeId,
    series_id: 'ollie',
    cut_id: null,
    cut_version: null,
    kind,
    version,
    path: `D:/TelaStudio/projects/ollie/episodes/${episodeId}/out/${kind}_v${version}`,
    sha256: '7'.repeat(64),
    size_bytes: 1024,
    metadata: {},
    created_by: 'mock',
    created_at: MOCK_TS,
    url: `/api/v1/episodes/${episodeId}/artifacts/${id}/content`,
    download_url: `/api/v1/episodes/${episodeId}/artifacts/${id}/content`,
    ...overrides,
  };
}

/* ── Admin / Assets / Audit mock helpers（不發 HTTP） ─────── */

const MOCK_SCOPES = ['read', 'produce', 'review', 'models', 'train', 'voice', 'admin'] as const;

function cloneApiKey(key: ApiKeyOut): ApiKeyOut {
  return {
    ...key,
    scopes: [...key.scopes],
    series_scope: key.series_scope === null ? null : [...key.series_scope],
  };
}

function initialMockApiKeys(): ApiKeyOut[] {
  const base = {
    last_used_at: null,
    key_prefix: null as string | null,
    key_hint: null as string | null,
    created_by: 'mock-admin',
    revoked_at: null,
    revoked_by: null,
  };
  return [
    {
      ...base,
      id: 'key_mock_agent_a',
      name: 'Agent A Key',
      agent: 'agent-a',
      agent_name: 'agent-a',
      scopes: ['read', 'produce', 'review'],
      series_scope: ['ollie'],
      rate_limit: 60,
      daily_write_limit: 500,
      last_used_at: '2026-12-19T09:55:00Z',
      status: 'active',
      key_prefix: 'tela_moc',
      key_hint: 'tela_moc…',
      created_at: '2026-12-19T08:00:00Z',
    },
    {
      ...base,
      id: 'key_mock_agent-b',
      name: 'Agent B Key',
      agent: 'agent-b',
      agent_name: 'agent-b',
      scopes: ['read', 'produce', 'models'],
      series_scope: null,
      rate_limit: 120,
      daily_write_limit: 1000,
      last_used_at: '2026-12-19T09:58:00Z',
      status: 'active',
      key_prefix: 'tela_moc',
      key_hint: 'tela_moc…',
      created_at: '2026-12-19T08:10:00Z',
    },
    {
      ...base,
      id: 'key_mock_old',
      name: 'Old Agent C Key',
      agent: 'agent-c',
      agent_name: 'agent-c',
      scopes: ['read'],
      series_scope: ['ollie'],
      rate_limit: 30,
      daily_write_limit: 200,
      status: 'revoked',
      key_prefix: 'tela_old',
      key_hint: 'tela_old…',
      created_at: '2026-12-18T08:00:00Z',
      revoked_at: '2026-12-18T12:00:00Z',
      revoked_by: 'mock-admin',
    },
  ];
}

function initialMockAuditEvents(): AuditEventOut[] {
  return [
    {
      cursor: 1,
      series_id: null,
      type: 'api_key.created',
      target: 'key_mock_agent_a',
      actor: 'mock-admin',
      payload: { api_key_id: 'key_mock_agent_a', agent: 'agent-a', key_prefix: 'tela_moc', actor: 'mock-admin' },
      created_at: '2026-12-19T08:00:00Z',
    },
    {
      cursor: 2,
      series_id: 'ollie',
      type: 'episode.produce_planned',
      target: 'EP07',
      actor: 'agent-a',
      payload: { episode_id: 'EP07', script_version: 4, status: 'planned', actor: 'agent-a' },
      created_at: '2026-12-19T09:00:00Z',
    },
    {
      cursor: 3,
      series_id: 'ollie',
      type: 'approval.requested',
      target: 'apr_mock_1',
      actor: 'agent-b',
      payload: { approval_id: 'apr_mock_1', type: 'voice_clone', requested_by: 'agent-b' },
      created_at: '2026-12-19T09:20:00Z',
    },
    {
      cursor: 4,
      series_id: 'ollie',
      type: 'job.queued',
      target: 'job_mock_1',
      actor: 'agent-a',
      payload: { job_id: 'job_mock_1', priority: 0, actor: 'agent-a' },
      created_at: '2026-12-19T09:30:00Z',
    },
    {
      cursor: 5,
      series_id: null,
      type: 'api_key.revoked',
      target: 'key_mock_old',
      actor: 'mock-admin',
      payload: { api_key_id: 'key_mock_old', agent: 'agent-c', status: 'revoked', actor: 'mock-admin' },
      created_at: '2026-12-19T09:40:00Z',
    },
    {
      cursor: 6,
      series_id: 'ollie',
      type: 'voice.consent_revoked',
      target: 'voice_mock_2',
      actor: 'mock-admin',
      payload: { voice_id: 'voice_mock_2', cascaded_audio_assets: ['dub_mock_asset'], actor: 'mock-admin' },
      created_at: '2026-12-19T09:50:00Z',
    },
  ];
}

function createMockAssets(): AssetOut[] {
  return [
    {
      id: 'audio_m1',
      kind: 'audio_asset',
      type: 'music',
      asset_type: 'music',
      version: 1,
      status: 'ready',
      license_status: 'unverified',
      series_id: 'ollie',
      episode_id: 'EP07',
      provider: 'fake-ace-step',
      model: 'ace-step-1.5-fake',
      prompt: 'light acoustic ukulele, glockenspiel, storybook, warm',
      language: 'en',
      duration_sec: 12.25,
      lufs: -19.4,
      true_peak_db: -1.2,
      sha256: 'a'.repeat(64),
      size_bytes: 204800,
      path: 'library/music/m1.wav',
      content_url: '/api/v1/assets/audio_m1/content',
      thumb_url: '/api/v1/assets/audio_m1/thumb',
      metadata: { placeholder: true, tags: ['jingle'] },
      created_by: 'mock',
      created_at: '2026-12-19T10:00:00Z',
      updated_at: '2026-12-19T10:00:00Z',
    },
    {
      id: 'sfx_garden_v1',
      kind: 'audio_asset',
      type: 'sfx',
      asset_type: 'sfx',
      version: 1,
      status: 'ready',
      license_status: 'verified',
      series_id: 'ollie',
      episode_id: 'EP07',
      provider: 'fake-sfx-step',
      model: 'sfx-fake',
      prompt: 'leaf rustle and small bird chirp',
      duration_sec: 2.5,
      sha256: 'b'.repeat(64),
      size_bytes: 40960,
      path: 'library/sfx/garden_v1.wav',
      content_url: '/api/v1/assets/sfx_garden_v1/content',
      thumb_url: '/api/v1/assets/sfx_garden_v1/thumb',
      metadata: { placeholder: true },
      created_by: 'mock',
      created_at: '2026-12-19T10:05:00Z',
      updated_at: '2026-12-19T10:05:00Z',
    },
    {
      id: 'art_ep07_srt',
      kind: 'delivery_artifact',
      type: 'srt',
      artifact_kind: 'srt',
      version: 1,
      status: 'ready',
      series_id: 'ollie',
      episode_id: 'EP07',
      cut_id: 'cut_mock_ep07_v1',
      cut_version: 1,
      sha256: 'c'.repeat(64),
      size_bytes: 512,
      path: 'projects/ollie/episodes/EP07/out/EP07.srt',
      content_url: '/api/v1/assets/art_ep07_srt/content',
      thumb_url: '/api/v1/assets/art_ep07_srt/thumb',
      metadata: { note: 'subs' },
      created_by: 'mock',
      created_at: '2026-12-19T10:10:00Z',
    },
    {
      id: 'r_ep07_frame',
      kind: 'render',
      type: 'first_frame',
      render_type: 'first_frame',
      version: 1,
      status: 'succeeded',
      stale: false,
      series_id: 'ollie',
      shot_id: 'EP07-03',
      path: 'projects/ollie/episodes/EP07/ff/ff03_v1.png',
      content_url: '/api/v1/assets/r_ep07_frame/content',
      thumb_url: '/api/v1/assets/r_ep07_frame/thumb',
      metadata: { seed: 7, frames: 1, fps: 24, engine: 'mock' },
      created_at: '2026-12-19T10:15:00Z',
      updated_at: '2026-12-19T10:15:00Z',
    },
    {
      id: 'r_ep07_clip',
      kind: 'render',
      type: 'video',
      render_type: 'video',
      version: 1,
      status: 'succeeded',
      stale: false,
      series_id: 'ollie',
      shot_id: 'EP07-03',
      path: 'projects/ollie/episodes/EP07/clips/clip03_v1.mp4',
      content_url: '/api/v1/assets/r_ep07_clip/content',
      thumb_url: '/api/v1/assets/r_ep07_clip/thumb',
      metadata: { seed: 7, frames: 294, fps: 24, engine: 'mock' },
      created_at: '2026-12-19T10:20:00Z',
      updated_at: '2026-12-19T10:20:00Z',
    },
    {
      id: 'voice_mock_1',
      kind: 'voice_profile',
      type: 'voice',
      name: 'Ollie 聲音卡',
      role: 'ollie',
      language: 'en',
      description: '明亮、慢速、清楚咬字的兒童英語教學旁白',
      status: 'active',
      provider: 'fake-qwen3-tts',
      model: 'qwen3-tts-fake',
      path: 'library/voices/ollie_ref.wav',
      content_url: '/api/v1/assets/voice_mock_1/content',
      thumb_url: '/api/v1/assets/voice_mock_1/thumb',
      consent_hash_present: true,
      consent_scope: ['dubbing', 'clone'],
      expires_at: '2027-12-31',
      metadata: {},
      created_by: 'mock',
      created_at: '2026-12-19T10:25:00Z',
      updated_at: '2026-12-19T10:25:00Z',
    },
  ];
}

function mockAssetBlob(asset: AssetOut | undefined, variant: 'thumb' | 'content', assetId: string): Blob {
  if (variant === 'thumb') {
    return new Blob(
      [
        `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180" viewBox="0 0 320 180"><rect width="320" height="180" fill="#111827"/><text x="160" y="96" font-family="sans-serif" font-size="12" fill="#9ca3af" text-anchor="middle">MOCK ${assetId}</text></svg>`,
      ],
      { type: 'image/svg+xml' },
    );
  }
  const path = asset?.path ?? '';
  const ext = path.includes('.') ? path.slice(path.lastIndexOf('.') + 1).toLowerCase() : '';
  if (['srt', 'ass', 'txt', 'json', 'edl', 'fcpxml'].includes(ext)) {
    return new Blob([`（mock）asset ${assetId} 內容預覽\n`], { type: 'text/plain; charset=utf-8' });
  }
  if (['mp4', 'mov', 'webm'].includes(ext) || asset?.type === 'video') {
    return new Blob(['mock-mp4-bytes'], { type: 'video/mp4' });
  }
  if (['wav', 'mp3', 'm4a', 'flac'].includes(ext) || asset?.kind === 'audio_asset' || asset?.kind === 'voice_profile') {
    return new Blob(['RIFFmockWAVE'], { type: 'audio/wav' });
  }
  if (['png', 'jpg', 'jpeg', 'webp', 'gif'].includes(ext) || asset?.type === 'first_frame') {
    return new Blob(['mock-png-bytes'], { type: 'image/png' });
  }
  return new Blob([`mock binary ${assetId}`], { type: 'application/octet-stream' });
}

function parseMockTimeBound(name: string, value: string, end: boolean): number {
  const text = value.trim();
  if (!text) {
    throw new ApiError(422, 'invalid_input', 'invalid_input', { details: { fields: [name] } });
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) {
    const start = Date.parse(`${text}T00:00:00.000Z`);
    if (!Number.isFinite(start)) {
      throw new ApiError(422, 'invalid_input', 'invalid_input', { details: { fields: [name] } });
    }
    return end ? start + 86_400_000 - 1 : start;
  }
  const normalized = /[zZ]$/.test(text) ? text.slice(0, -1) + 'Z' : text;
  const parsed = Date.parse(normalized);
  if (!Number.isFinite(parsed)) {
    throw new ApiError(422, 'invalid_input', 'invalid_input', { details: { fields: [name] } });
  }
  return end && parsed % 1000 === 0 ? parsed + 999 : parsed;
}

/* ── Library / Operations mock helpers（不發 HTTP） ───────── */

function mockHashHex(input: string): string {
  let h1 = 0x811c9dc5;
  let h2 = 0x01000193;
  for (let i = 0; i < input.length; i += 1) {
    const code = input.charCodeAt(i);
    h1 = Math.imul(h1 ^ code, 0x01000193) >>> 0;
    h2 = Math.imul(h2 ^ (code + i), 0x85ebca6b) >>> 0;
  }
  const part = (seed: number): string => {
    let value = seed >>> 0;
    let out = '';
    for (let i = 0; i < 16; i += 1) {
      value = (Math.imul(value, 1664525) + 1013904223) >>> 0;
      out += (value & 0xf).toString(16);
    }
    return out;
  };
  return `${part(h1)}${part(h2)}${part(h1 ^ h2)}${part((h1 + h2) >>> 0)}`;
}

function mockBase64ByteLength(raw: string): number {
  const compact = raw.replace(/\s+/g, '');
  const body = compact.includes(',') ? (compact.split(',').pop() ?? '') : compact;
  const padding = body.endsWith('==') ? 2 : body.endsWith('=') ? 1 : 0;
  return Math.max(0, Math.floor((body.length * 3) / 4) - padding);
}

function mockLicenseInfo(status = 'unverified'): LibraryLicenseInfo {
  return { status, evidence: null, notes: null, verified_by: null, verified_at: null };
}

function mockReferenceImages(entries: string[]): LibraryReferenceImage[] {
  return entries.map((path) => ({ path, caption: 'mock 參考圖 metadata（不讀外部檔案）' }));
}

function initialMockCharacters(): LibraryCharacterOut[] {
  return [
    {
      id: 'char_mock_ollie',
      kind: 'character',
      name: 'Ollie',
      role: 'ollie',
      description: '黃色小鴨，頭頂一撮毛，青綠色圍巾；好奇心強、動作慢。',
      appearance: 'yellow duckling, teal scarf, tuft of feathers on head',
      prompt_tokens: ['3dsrx', 'ollie', 'teal scarf'],
      reference_images: mockReferenceImages(['library/characters/ollie/ref_01.png', 'library/characters/ollie/ref_02.png']),
      voice_id: 'voice_mock_1',
      tags: ['主角', 'english-teaching'],
      status: 'active',
      notes: null,
      series_id: 'ollie',
      version: 1,
      created_by: 'mock',
      updated_by: 'mock',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
    },
    {
      id: 'char_mock_pinch',
      kind: 'character',
      name: 'Pinch',
      role: 'pinch',
      description: '藍白條紋螺殼；動作快、愛指東西。',
      appearance: 'blue-white striped shell, quick movements',
      prompt_tokens: ['3dsrx', 'pinch'],
      reference_images: mockReferenceImages(['library/characters/pinch/ref_01.png']),
      voice_id: 'voice_mock_2',
      tags: ['配角'],
      status: 'active',
      notes: null,
      series_id: 'ollie',
      version: 1,
      created_by: 'mock',
      updated_by: 'mock',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
    },
  ];
}

function initialMockScenes(): LibrarySceneOut[] {
  return [
    {
      id: 'scene_mock_garden',
      kind: 'scene',
      name: '海邊花園',
      location: 'seaside garden',
      time_of_day: 'day',
      lighting: 'bright sunny',
      description: '晴天海邊花園，黃色小花與木柵欄。',
      prompt_tokens: ['3dsrx', 'seaside garden'],
      reference_images: mockReferenceImages(['library/scenes/garden/ref_01.png']),
      tags: ['常設場景'],
      status: 'active',
      notes: null,
      series_id: 'ollie',
      version: 1,
      created_by: 'mock',
      updated_by: 'mock',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
    },
    {
      id: 'scene_mock_zoo',
      kind: 'scene',
      name: '動物園入口',
      location: 'zoo entrance',
      time_of_day: 'morning',
      lighting: 'soft warm',
      description: '動物園入口拱門與售票亭。',
      prompt_tokens: ['3dsrx', 'zoo entrance'],
      reference_images: [],
      tags: ['外出場景'],
      status: 'active',
      notes: null,
      series_id: 'ollie',
      version: 1,
      created_by: 'mock',
      updated_by: 'mock',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
    },
  ];
}

function initialMockModels(): LibraryModelOut[] {
  return [
    {
      id: 'mdl_mock_ckpt_int4',
      kind: 'checkpoint',
      name: 'h3-int4-fast8',
      path: 'models/checkpoints/h3-int4-fast8.safetensors',
      base_model: 'MiniMax H3',
      sha256: '1'.repeat(64),
      size_bytes: 12_884_901_888,
      trigger_word: null,
      recommended_strength: null,
      license_status: 'restricted',
      license: mockLicenseInfo('restricted'),
      status: 'registered',
      notes: 'MiniMax H3 Community License（含地區限制）',
      tags: ['h3', 'int4'],
      metadata: {},
      availability: true,
      version: 1,
      created_by: 'mock',
      updated_by: 'mock',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
    },
    {
      id: 'mdl_mock_lora_3dsrx',
      kind: 'lora',
      name: '3dsrx-v2',
      path: 'models/loras/missing/3dsrx-v2.safetensors',
      base_model: 'qwen-image-2.1',
      sha256: null,
      size_bytes: null,
      trigger_word: '3dsrx',
      recommended_strength: 0.8,
      license_status: 'verified',
      license: {
        status: 'verified',
        evidence: 'mock license record',
        notes: null,
        verified_by: 'mock-admin',
        verified_at: MOCK_TS,
      },
      status: 'registered',
      notes: 'mock：檔案不存在，availability=false',
      tags: ['3dsrx', 'style'],
      metadata: {},
      availability: false,
      version: 1,
      created_by: 'mock',
      updated_by: 'mock',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
    },
  ];
}

function initialMockLibraryAssets(): LibraryAssetOut[] {
  const sha = 'a'.repeat(64);
  return [
    {
      id: 'asset_mock_ref_ollie',
      kind: 'image',
      filename: 'ollie_ref.png',
      content_type: 'image/png',
      size_bytes: 20480,
      sha256: sha,
      path: `library/uploads/aa/${sha}/ollie_ref.png`,
      content_url: '/api/v1/library/assets/asset_mock_ref_ollie/content',
      thumb_url: '/api/v1/library/assets/asset_mock_ref_ollie/thumb',
      source: 'upload',
      license_status: 'unverified',
      license: mockLicenseInfo('unverified'),
      episode_id: 'EP07',
      series_id: 'ollie',
      tags: ['ollie', 'reference'],
      metadata: {},
      notes: null,
      status: 'active',
      version: 1,
      created_by: 'mock',
      updated_by: 'mock',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
      deleted_at: null,
    },
    {
      id: 'asset_mock_video_src',
      kind: 'video',
      filename: 'twoshot_demo.mp4',
      content_type: 'video/mp4',
      size_bytes: 1_330_000,
      sha256: 'c'.repeat(64),
      path: 'library/uploads/cc/mock/twoshot_demo.mp4',
      content_url: '/api/v1/library/assets/asset_mock_video_src/content',
      thumb_url: '/api/v1/library/assets/asset_mock_video_src/thumb',
      source: 'upload',
      license_status: 'unverified',
      license: mockLicenseInfo('unverified'),
      episode_id: null,
      series_id: null,
      tags: ['face-swap-source', 'mock'],
      metadata: { width: 1376, height: 768, fps: 24, frame_count: 105, has_audio: true },
      notes: null,
      status: 'active',
      version: 1,
      created_by: 'mock',
      updated_by: 'mock',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
      deleted_at: null,
    },
  ];
}

function mockLibraryAssetBlob(asset: LibraryAssetOut, variant: 'thumb' | 'content'): Blob {
  if (variant === 'thumb' || asset.kind === 'image') {
    return new Blob(
      [
        `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180" viewBox="0 0 320 180"><rect width="320" height="180" fill="#111827"/><text x="160" y="96" font-family="sans-serif" font-size="12" fill="#9ca3af" text-anchor="middle">MOCK LIBRARY ${asset.id}</text></svg>`,
      ],
      { type: 'image/svg+xml' },
    );
  }
  if (asset.kind === 'audio') return new Blob(['RIFFmockWAVE'], { type: 'audio/wav' });
  if (asset.kind === 'video') return new Blob(['mock-mp4-bytes'], { type: 'video/mp4' });
  if (asset.kind === 'text') return new Blob([`（mock）library asset ${asset.id} 文字內容\n`], { type: 'text/plain; charset=utf-8' });
  return new Blob([`mock library binary ${asset.id}`], { type: 'application/octet-stream' });
}

function mockFaceSwapStatus(): FaceSwapStatusOut {
  const nodeNames = [
    'vhs_load_video', 'vhs_video_combine', 'h3_face_track_crop', 'h3_face_stitch', 'h3_inject_video_latent',
    'minimax_h3_reference_to_video', 'load_image', 'image_from_batch', 'vae_loader', 'clip_loader',
    'unet_loader', 'lora_loader', 'basic_guider', 'basic_scheduler', 'sampler_select', 'random_noise',
    'sampler_custom_advanced', 'vae_decode', 'preview_any',
  ];
  const nodes: Record<string, boolean> = {};
  nodeNames.forEach((key) => { nodes[key] = true; });
  const defaults: Record<string, FaceSwapModelCheckOut> = {
    unet: { name: 'H3\\minimax_h3_ref2va_pruned_int8_convrot.safetensors', available: true },
    lora: { name: 'H3\\minimax_h3_ref2v_turbo_8step_v1.1_768p_comfyui_bf16.safetensors', available: true },
    clip: { name: 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors', available: true },
    video_vae: { name: 'minimax_h3_video_vae_fp16.safetensors', available: true },
    audio_vae: { name: 'minimax_h3_audio_vae_fp32.safetensors', available: true },
    detector: { name: 'face_yolov8m.pt', available: true },
  };
  return {
    available: true,
    ok: true,
    base_url: 'http://127.0.0.1:8188（mock）',
    checked_at: MOCK_TS,
    latency_ms: 18.2,
    server: { comfyui_version: '0.48.0-mock', python_version: '3.13', device_count: 1 },
    system: { os: 'nt', comfyui_version: '0.48.0-mock', python_version: '3.13', ram_free: 64 * 1024 ** 3, devices: [{ name: 'RTX 6000D (mock)', vram_total: 85651 }] },
    resources: {
      nodes,
      optional_nodes: { h3_per_frame_denoise: false, director: true, swap_studio_analyze_people: true, swap_studio_composite_person: true },
      models: {
        unets: [defaults.unet.name],
        loras: [defaults.lora.name],
        clips: [defaults.clip.name],
        vaes: [defaults.video_vae.name, defaults.audio_vae.name],
        detectors: ['face_yolov8m.pt'],
        defaults,
        missing_defaults: [],
      },
      missing_nodes: [],
    },
    modes: {
      refine: { available: true, reasons: [] },
      swap: { available: true, reasons: [] },
      character_swap: { available: true, reasons: [] },
      replace: { available: false, reserved: true, reason: '換人（person_replace）預留接口：本版回 501 mode_not_implemented' },
    },
    prerequisites: {
      ffmpeg: { available: true, path: 'ffmpeg' },
      ffprobe: { available: true, path: 'ffprobe' },
      helper_python: { configured: true, path: 'python', exists: true, env: 'TELA_FACE_SWAP_PYTHON' },
      face_qa_script: { available: true, path: 'worker/qa_video.py' },
      qa_identity_script: { available: true, path: 'worker/qa_identity.py' },
    },
    defaults: {
      denoise: { refine: 0.18, swap: 0.32 },
      steps: 8,
      canvas: 512,
      crop_factor: 2.5,
      feather: 24,
      mask_dilation: 24,
      models: {
        unet: defaults.unet.name,
        lora: defaults.lora.name,
        clip_name: defaults.clip.name,
        video_vae: defaults.video_vae.name,
        audio_vae: defaults.audio_vae.name,
        detector: defaults.detector.name,
      },
      character_swap: {
        denoise: 1.0,
        steps: 6,
        seed: 42,
        sampler: 'euler',
        turbo_lora_strength: 1.0,
        swap_lora_strength: 1.0,
      },
      modes: ['refine', 'swap', 'character_swap', 'replace'],
    },
    warnings: [],
    error: null,
  };
}

function mockFaceSwapAsset(
  assetId: string,
  job: FaceSwapJobOut,
  kind: 'video' | 'image',
  filename: string,
  role: string,
  frame?: number,
): LibraryAssetOut {
  const sha = (kind === 'video' ? 'd' : 'e').repeat(64);
  return {
    id: assetId,
    kind,
    filename,
    content_type: kind === 'video' ? 'video/mp4' : 'image/png',
    size_bytes: kind === 'video' ? 1_330_000 : 20_480,
    sha256: sha,
    path: kind === 'video' ? `library/videos/face_swap/${assetId}.mp4` : `library/images/face_swap/${assetId}.png`,
    content_url: `/api/v1/library/assets/${assetId}/content`,
    thumb_url: `/api/v1/library/assets/${assetId}/thumb`,
    source: kind === 'video' ? 'face_swap' : 'face_swap_compare',
    license_status: 'unverified',
    license: mockLicenseInfo('unverified'),
    episode_id: null,
    series_id: null,
    tags: ['face_swap', job.mode, role],
    metadata: {
      job_id: job.id,
      mode: job.mode,
      role,
      frame: frame ?? null,
      synthetic_face: kind === 'video' ? true : undefined,
      params: job.params,
    },
    notes: null,
    status: 'active',
    version: 1,
    created_by: 'mock',
    updated_by: 'mock',
    created_at: MOCK_TS,
    updated_at: MOCK_TS,
    deleted_at: null,
  };
}

function completeMockFaceSwapJob(job: FaceSwapJobOut, libraryAssets: LibraryAssetOut[]): void {
  const cuts = job.cuts.length ? [...job.cuts].sort((a, b) => a - b) : [];
  const bounds = [0, ...cuts, 105];
  const refSource = job.reference_source ?? (job.mode === 'refine' ? 'self' : 'uploaded');
  const denoise = Number(job.params.denoise ?? (job.mode === 'swap' ? 0.32 : 0.18));
  const shots: FaceSwapShotOut[] = [];
  for (let i = 0; i < bounds.length - 1; i += 1) {
    shots.push({
      index: i,
      name: `shot_${String(i + 1).padStart(2, '0')}`,
      start_frame: bounds[i],
      end_frame: bounds[i + 1],
      frame_count: bounds[i + 1] - bounds[i],
      status: 'completed',
      face_count: 1,
      faces_found_frames: bounds[i + 1] - bounds[i],
      lost_frames: 0,
      redrawn: true,
      duration_ms: 61200 + i * 4100,
      ref_source: refSource,
      comfy_prompt_id: `mock-face-pid-${job.id}-${i + 1}`,
      output_filename: `shot_${String(i + 1).padStart(2, '0')}_00001_.mp4`,
      params: {
        denoise,
        steps: Number(job.params.steps ?? 8),
        seed: Number(job.params.seed ?? 42) + i,
        canvas: Number(job.params.canvas ?? 512),
        crop_factor: Number(job.params.crop_factor ?? 2.5),
        face_select: String(job.params.face_select ?? 'largest_face'),
        face_select_index: Number(job.params.face_select_index ?? 0),
        ref_source: refSource,
      },
      report: 'faces: max 1 in one frame\nframes=64  face=64 (100%)  body-fallback=0  interpolated=0\n',
      report_parsed: { faces_max: 1, found_frames: bounds[i + 1] - bounds[i] },
      error: null,
    });
  }
  const videoAssetId = `vid_mock_${job.id}`;
  const output: FaceSwapOutputOut = {
    asset_id: videoAssetId,
    artifact_id: videoAssetId,
    filename: `face_swap_${job.id}_${job.mode}.mp4`,
    content_url: `/api/v1/library/assets/${videoAssetId}/content`,
    thumb_url: `/api/v1/library/assets/${videoAssetId}/thumb`,
    content_type: 'video/mp4',
    size_bytes: 1_330_000,
    sha256: 'd'.repeat(64),
    width: 1376,
    height: 768,
    fps: 24,
    frame_count: 105,
    duration_ms: 4375,
    has_audio: true,
    path: `library/videos/face_swap/${videoAssetId}.mp4`,
  };
  const comparisons: FaceSwapCompareOut[] = [0, 52, 104].map((frame) => {
    const srcId = `cmp_mock_${job.id}_${frame}_source`;
    const outId = `cmp_mock_${job.id}_${frame}_output`;
    const pairId = `cmp_mock_${job.id}_${frame}_pair`;
    for (const [id, role] of [[srcId, 'source'], [outId, 'output'], [pairId, 'pair']] as const) {
      if (!libraryAssets.some((item) => item.id === id)) {
        libraryAssets.unshift(mockFaceSwapAsset(id, job, 'image', `face_swap_${job.id}_f${String(frame).padStart(4, '0')}_${role}.png`, role, frame));
      }
    }
    return {
      frame,
      t: Math.round((frame / 24) * 1000) / 1000,
      source_asset_id: srcId,
      source_content_url: `/api/v1/library/assets/${srcId}/content`,
      output_asset_id: outId,
      output_content_url: `/api/v1/library/assets/${outId}/content`,
      pair_asset_id: pairId,
      pair_content_url: `/api/v1/library/assets/${pairId}/content`,
    };
  });
  if (!libraryAssets.some((item) => item.id === videoAssetId)) {
    libraryAssets.unshift(mockFaceSwapAsset(videoAssetId, job, 'video', output.filename, 'output_video'));
  }
  job.status = 'completed';
  job.shots = shots;
  job.output = output;
  job.comparisons = comparisons;
  job.artifacts = [
    { role: 'output_video', asset_id: videoAssetId, content_url: output.content_url, filename: output.filename },
    ...comparisons.flatMap((entry) => [
      { role: 'compare_source', frame: entry.frame, asset_id: entry.source_asset_id, content_url: entry.source_content_url },
      { role: 'compare_output', frame: entry.frame, asset_id: entry.output_asset_id, content_url: entry.output_content_url },
      { role: 'compare_pair', frame: entry.frame, asset_id: entry.pair_asset_id, content_url: entry.pair_content_url },
    ]),
  ];
  job.qa = {
    status: 'ok',
    verdict: 'pass',
    checks: {
      resolution_match: true,
      fps_match: true,
      frame_count_match: true,
      audio_preserved: true,
      inside_changed: true,
      outside_diff_ok: true,
      faces_detected_in_output: true,
    },
    metrics: {
      source: { width: 1376, height: 768, fps: 24, frame_count: 105, has_audio: true },
      output: { width: 1376, height: 768, fps: 24, frame_count: 105, has_audio: true },
      face: { abs_diff_inside_facebox: 12.5, abs_diff_outside_facebox: 1.2, faces_in_output: [{ frame: 0, faces: 1 }] },
      psnr_samples: [{ frame: 0, t: 0, psnr: 41.2 }],
      identity_similarity: { available: false, identity_model: 'clip_vision', identity_score: null, reason: 'mock' },
    },
    face_check: { available: true, reason: null },
    warnings: [],
  };
  job.progress = {
    stage: 'completed',
    percent: 100,
    shot_index: shots.length,
    shot_total: shots.length,
    current_shot: null,
    message: '完成',
    updated_at: MOCK_TS,
  };
  job.duration_ms = 104000;
  job.finished_at = MOCK_TS;
  job.updated_at = MOCK_TS;
  job.error = null;
}

function mockComfyPreset(): ImagePresetOut {
  return {
    id: 'krea2-white-marble-t2i',
    name: 'Krea2 白玉 AIO 文生图',
    description:
      'Krea2-turbo-White_Marble-AIO V1 文生图：KSampler 8 steps / cfg 1 / euler / simple，可选 LoRA、SeedVR2 放大与 LayerColor/LayerFilter 后期。',
    workflow: 'krea2-white-marble-t2i',
    source_workflow: 'krea2🌸白玉AIO🌸文生图.json',
    defaults: {
      checkpoint: 'Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors',
      lora_name: 'krea2\\breast_size_v2_krea2_loraholic.safetensors',
      lora_weight: 1.0,
      positive_prompt: '一位亚洲女性，雨夜修表铺门口，暖黄灯光，电影感人像，高清细节',
      negative_prompt: '',
      resolution: 'portrait_9_16',
      width: 1088,
      height: 1920,
      steps: 8,
      cfg: 1.0,
      sampler: 'euler',
      scheduler: 'simple',
      denoise: 1.0,
      batch_size: 1,
      sage_attention: 'auto',
      filename_prefix: 'Tela/krea2-white-marble',
      upscale: {
        enabled: false,
        resolution: 2160,
        scale: null,
        max_resolution: 6000,
        dit_model: 'seedvr2_ema_3b_fp8_e4m3fn.safetensors',
        vae_model: 'ema_vae_fp16.safetensors',
        device: 'cuda:0',
        blocks_to_swap: 32,
        swap_io_components: true,
        offload_device: 'cpu',
        attention_mode: 'sdpa',
        color_correction: 'lab',
        pre_scale_megapixels: 1.0,
        pre_scale_method: 'lanczos',
      },
      postprocess: {
        enabled: false,
        brightness: 1.1,
        contrast: 0.95,
        saturation: 1.0,
        grain_power: 0.2,
        grain_scale: 0.2,
        grain_sat: 0.0,
      },
    },
    resolutions: [
      { id: 'portrait_9_16', label: '1088×1920 (9:16) 竖屏', width: 1088, height: 1920 },
      { id: 'landscape_16_9', label: '1376×768 (16:9) 横屏', width: 1376, height: 768 },
      { id: 'portrait_2_3', label: '1024×1536 (2:3) 竖屏', width: 1024, height: 1536 },
      { id: 'landscape_3_2', label: '1536×1024 (3:2) 横屏', width: 1536, height: 1024 },
      { id: 'square_1_1', label: '1024×1024 (1:1) 方形', width: 1024, height: 1024 },
    ],
    upscale_resolutions: [1080, 1440, 2160, 2880, 3240, 4320],
    checkpoint_hints: [
      'Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors',
      'Krea2-turbo-White_Marble-AIO_V1_BF16.safetensors',
    ],
    notes: ['mock 模式：不連真 ComfyUI；切換 VITE_API_MODE=live 後改走 /api/v1/images/*。'],
  };
}

function mockComfyStatus(): ComfyUIStatusOut {
  return {
    available: true,
    ok: true,
    base_url: 'http://127.0.0.1:8188（mock）',
    checked_at: MOCK_TS,
    latency_ms: 12.5,
    server: { comfyui_version: '0.3.78-mock', python_version: '3.13', device_count: 1 },
    system: {
      os: 'nt',
      comfyui_version: '0.3.78-mock',
      python_version: '3.13',
      ram_free: 64 * 1024 ** 3,
      devices: [{ name: 'RTX 6000D (mock)', vram_total: 85651 }],
    },
    resources: {
      checkpoints: [
        'Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors',
        'Krea2-turbo-White_Marble-AIO_V1_BF16.safetensors',
        'qwen-image-2.1.safetensors',
      ],
      loras: [
        'krea2\\breast_size_v2_krea2_loraholic.safetensors',
        'KREA2-胸部滑块.safetensors',
        'krea2/breast_size_v2_krea2_loraholic.safetensors',
        'krea2/krea2_Enhancer.safetensors',
      ],
      samplers: ['euler', 'dpmpp_2m', 'euler_ancestral'],
      schedulers: ['simple', 'beta', 'normal'],
      upscale_models: [],
      seedvr2_dit_models: ['seedvr2_ema_3b_fp8_e4m3fn.safetensors'],
      seedvr2_vae_models: ['ema_vae_fp16.safetensors'],
      nodes: {
        layer_color: true,
        layer_filter: true,
        seedvr2_dit: true,
        seedvr2_vae: true,
        seedvr2_upscaler: true,
        sage_attention: true,
        rgthree_seed: true,
        tt_resolution: true,
      },
    },
    warnings: [],
    error: null,
  };
}

function mockComfyImageAsset(assetId: string, job: ImageJobOut): LibraryAssetOut {
  const sha = 'b'.repeat(64);
  return {
    id: assetId,
    kind: 'image',
    filename: `${job.id}_00001_.png`,
    content_type: 'image/png',
    size_bytes: 20480,
    sha256: sha,
    path: `library/images/comfyui/${assetId}.png`,
    content_url: `/api/v1/library/assets/${assetId}/content`,
    thumb_url: `/api/v1/library/assets/${assetId}/thumb`,
    source: 'comfyui',
    license_status: 'unverified',
    license: mockLicenseInfo('unverified'),
    episode_id: null,
    series_id: null,
    tags: ['comfyui', job.preset],
    metadata: {
      seed: job.seed,
      workflow: job.workflow,
      checkpoint: job.checkpoint,
      prompt: job.prompt,
      steps: job.steps,
      cfg: job.cfg,
      duration_ms: job.duration_ms,
      job_id: job.id,
    },
    notes: null,
    status: 'active',
    version: 1,
    created_by: 'mock',
    updated_by: 'mock',
    created_at: MOCK_TS,
    updated_at: MOCK_TS,
    deleted_at: null,
  };
}

const MOCK_COMFY_VIDEO_UNET = 'Sulphur3_10ErosMax_SingularityV2_TriPRISM_TurboFusion_realism_int8_convrot.safetensors';
const MOCK_COMFY_VIDEO_CLIP = 'qwen3vl_32b_minimax_h3_int8_convrot.safetensors';
const MOCK_COMFY_VIDEO_VEV = 'minimax_h3_video_vae_fp16.safetensors';
const MOCK_COMFY_VIDEO_AVAE = 'minimax_h3_audio_vae_fp32.safetensors';
const MOCK_COMFY_VIDEO_UPSCALER = 'minimax_h3_latent_upscaler_3d_bf16.safetensors';

function mockComfyVideoStatus(): ComfyVideoStatusOut {
  const defaults = {
    unet_name: MOCK_COMFY_VIDEO_UNET,
    clip_name: MOCK_COMFY_VIDEO_CLIP,
    video_vae: MOCK_COMFY_VIDEO_VEV,
    audio_vae: MOCK_COMFY_VIDEO_AVAE,
    second_pass_model: MOCK_COMFY_VIDEO_UPSCALER,
    steps: 8,
    denoise: 1.0,
    scheduler: 'simple',
    sampler: 'euler',
    fps: 24,
    width: 1920,
    height: 1088,
    segment_count: 2,
    segments: [
      { start_frame: 0, end_frame: 192 },
      { start_frame: 187, end_frame: 396 },
    ],
    overlap_frames: 5,
    second_pass: true,
    second_pass_high_steps: 2,
    filename_prefix: 'video/SingularityV3',
  };
  const nodes = {
    unet_loader: true,
    clip_loader: true,
    vae_loader: true,
    basic_scheduler: true,
    timeline_planner: true,
    sampler_select: true,
    finite_segment_sampler: true,
    save_video: true,
  };
  return {
    available: true,
    ok: true,
    base_url: 'http://127.0.0.1:8188（mock）',
    checked_at: MOCK_TS,
    latency_ms: 16.4,
    server: { comfyui_version: '0.48.0-mock', python_version: '3.13', device_count: 1 },
    system: { os: 'nt', comfyui_version: '0.48.0-mock', python_version: '3.13' },
    gpu: {
      devices: [{ name: 'RTX 6000D (mock)', type: 'cuda', index: 0, vram_total_mb: 85651, vram_free_mb: 85200 }],
      device_count: 1,
      name: 'RTX 6000D (mock)',
      total_vram_mb: 85651,
      free_vram_mb: 85200,
    },
    resources: {
      nodes,
      node_count: 9,
      models: {
        unets: [
          MOCK_COMFY_VIDEO_UNET,
          'Minimax-h3_Singularity_ref2va_v3_pruned_int8.safetensors',
          'Minimax-h3_SingularityV3_x_10ErosMaxRaw_ref2va_TurboFusion8s_pruned_int8_convrot.safetensors',
        ],
        clips: [MOCK_COMFY_VIDEO_CLIP],
        vaes: [MOCK_COMFY_VIDEO_VEV, MOCK_COMFY_VIDEO_AVAE],
        upscalers: [MOCK_COMFY_VIDEO_UPSCALER],
        defaults: {
          unet: { name: MOCK_COMFY_VIDEO_UNET, available: true },
          clip: { name: MOCK_COMFY_VIDEO_CLIP, available: true },
          video_vae: { name: MOCK_COMFY_VIDEO_VEV, available: true },
          audio_vae: { name: MOCK_COMFY_VIDEO_AVAE, available: true },
          second_pass_model: { name: MOCK_COMFY_VIDEO_UPSCALER, available: true },
        },
        missing_defaults: [],
      },
      missing_nodes: [],
    },
    template: 'singularityv3',
    defaults,
    resolutions: [
      { id: 'landscape_16_9', label: '1920×1088 (16:9 横屏，示例)', width: 1920, height: 1088 },
      { id: 'portrait_9_16', label: '1088×1920 (9:16 竖屏)', width: 1088, height: 1920 },
      { id: 'square_1_1', label: '1088×1088 (1:1 方形)', width: 1088, height: 1088 },
      { id: 'landscape_16_9_720', label: '1280×720 (16:9 720p)', width: 1280, height: 720 },
    ],
    models: [],
    lease_policy: {
      strategy: 'submit_only',
      auto_start_comfyui: false,
      auto_stop_comfyui: false,
      job_type: 'comfyui_video',
      vram_mb: 66092,
      min_free_vram_mb: 66092,
    },
    prerequisites: {
      ffmpeg: { available: true, path: 'ffmpeg' },
      ffprobe: { available: true, path: 'ffprobe' },
    },
    templates: [{ id: 'singularityv3', name: 'SingularityV3 (MiniMax H3 TimelineDirector)' }],
    warnings: [],
    error: null,
  };
}

function mockComfyVideoTemplates(): ComfyVideoTemplatesOut {
  const status = mockComfyVideoStatus();
  return {
    count: 1,
    templates: [
      {
        id: 'singularityv3',
        name: 'SingularityV3 (MiniMax H3 TimelineDirector)',
        description: 'SingularityV3 9-node video workflow (2-segment timeline + SelfLift second pass).',
        defaults: status.defaults,
        resolutions: status.resolutions ?? [],
        models: [],
        nodes: {
          '1': { class_type: 'UNETLoader', role: 'diffusion model' },
          '2': { class_type: 'CLIPLoader', role: 'Qwen3-VL encoder' },
          '3': { class_type: 'VAELoader', role: 'video VAE' },
          '8': { class_type: 'VAELoader', role: 'audio VAE' },
          '9': { class_type: 'BasicScheduler', role: 'scheduler' },
          '11': { class_type: 'MiniMaxH3TimelinePlanner', role: 'timeline planner' },
          '13': { class_type: 'KSamplerSelect', role: 'sampler' },
          '29': { class_type: 'SaveVideo', role: 'mp4 output' },
          '30': { class_type: 'MiniMaxH3FiniteSegmentVideoSampler', role: 'segment sampler' },
        },
        node_count: 9,
        nodes_present: ['1', '2', '3', '8', '9', '11', '13', '29', '30'],
        notes: ['mock 模式：不連真 ComfyUI；切換 VITE_API_MODE=live 後改走 /api/v1/comfyui-video/*。'],
      },
    ],
  };
}

function mockComfyVideoAsset(
  assetId: string,
  job: ComfyVideoJobOut,
  kind: 'video' | 'thumb',
): LibraryAssetOut {
  const isVideo = kind === 'video';
  const sha = (isVideo ? 'f' : '9').repeat(64);
  return {
    id: assetId,
    kind: isVideo ? 'video' : 'image',
    filename: isVideo ? `${job.id}.mp4` : `${assetId}.png`,
    content_type: isVideo ? 'video/mp4' : 'image/png',
    size_bytes: isVideo ? 25339625 : 20480,
    sha256: sha,
    path: isVideo ? `library/videos/comfyui_video/${assetId}.mp4` : `library/images/comfyui_video/${assetId}.png`,
    content_url: `/api/v1/library/assets/${assetId}/content`,
    thumb_url: `/api/v1/library/assets/${assetId}/thumb`,
    source: isVideo ? 'comfyui_video' : 'comfyui_video_thumb',
    license_status: 'unverified',
    license: mockLicenseInfo('unverified'),
    episode_id: null,
    series_id: null,
    tags: isVideo ? ['comfyui_video', 'singularityv3'] : ['comfyui_video', 'thumbnail'],
    metadata: {
      job_id: job.id,
      comfy_prompt_id: job.comfy_prompt_id,
      seed: job.seed,
      model: job.model,
      second_pass: job.second_pass,
      second_pass_high_steps: job.second_pass_high_steps,
      params: job.params,
    },
    notes: null,
    status: 'active',
    version: 1,
    created_by: 'mock',
    updated_by: 'mock',
    created_at: MOCK_TS,
    updated_at: MOCK_TS,
    deleted_at: null,
  };
}

function mockDiskUsage(): SystemDiskOut {
  const total = 2_000_000_000_000;
  const used = 1_480_000_000_000;
  const free = total - used;
  return {
    path: 'D:/TelaStudio',
    drive: 'D:\\',
    total_bytes: total,
    used_bytes: used,
    free_bytes: free,
    percent_used: 74,
    min_free_bytes: 5 * 1024 ** 3,
    low_space: false,
    read_only: true,
    checked_at: MOCK_TS,
  };
}

function mockCScanStatus(): CScanStatusOut {
  return {
    status: 'unknown',
    source: null,
    allowlist: [],
    latest: null,
    baseline: null,
    m0_final: { present: false, path: 'logs/m0-final', count: 0, files: [] },
    scan_executed: false,
    checked_at: MOCK_TS,
  };
}

function mockBackupsStatus(): BackupsStatusOut {
  return { status: 'none', backups: [], count: 0, checked_at: MOCK_TS };
}

function mockGpuMetrics(): GpuMetricsOut {
  return {
    status: 'available',
    source: 'nvidia-smi',
    read_only: true,
    gpus: [
      {
        index: 0,
        name: 'NVIDIA RTX 6000D',
        utilization_percent: 0,
        memory_used_mb: 0,
        memory_total_mb: 85651,
        memory_used_percent: 0,
        temperature_c: 34,
      },
      {
        index: 1,
        name: 'NVIDIA GeForce GTX 1660 Ti',
        utilization_percent: 3,
        memory_used_mb: 4061,
        memory_total_mb: 6144,
        memory_used_percent: 66.1,
        temperature_c: 51,
      },
    ],
    count: 2,
    reason: null,
    detail: null,
    checked_at: MOCK_TS,
  };
}

function mockGpuHistory(): GpuHistoryOut {
  const gpus = mockGpuMetrics().gpus;
  const samples = [0, 1].map((offset) => ({
    ts: offset === 0 ? MOCK_TS : '2026-12-19T10:01:00Z',
    epoch: 1790000000 + offset * 60,
    source: 'nvidia-smi',
    gpus: gpus.map((gpu) => ({
      ...gpu,
      utilization_percent: ((gpu.utilization_percent ?? 0) + offset * 4) % 100,
      memory_used_mb: (gpu.memory_used_mb ?? 0) + offset * 128,
      temperature_c: (gpu.temperature_c ?? 0) + offset,
    })),
    processes: [
      {
        pid: 1234,
        process_name: 'python.exe',
        used_memory_mb: 1024 + offset * 64,
      },
    ],
  }));
  const latest = samples[samples.length - 1];
  return {
    status: 'available',
    source: 'nvidia-smi',
    read_only: true,
    window_hours: 24,
    retention_hours: 24,
    max_samples: 5000,
    gpu_index: null,
    count: samples.length,
    total: samples.length,
    stored: samples.length,
    samples,
    latest,
    summary: {
      gpus: latest.gpus.map((gpu) => ({
        index: gpu.index,
        name: gpu.name,
        samples: samples.length,
        utilization_percent: { avg: gpu.utilization_percent, min: gpu.utilization_percent, max: gpu.utilization_percent, last: gpu.utilization_percent },
        memory_used_mb: { avg: gpu.memory_used_mb, min: gpu.memory_used_mb, max: gpu.memory_used_mb, last: gpu.memory_used_mb },
        memory_used_percent: { avg: gpu.memory_used_percent, min: gpu.memory_used_percent, max: gpu.memory_used_percent, last: gpu.memory_used_percent },
        temperature_c: { avg: gpu.temperature_c, min: gpu.temperature_c, max: gpu.temperature_c, last: gpu.temperature_c },
      })),
      processes: [
        {
          pid: 1234,
          process_name: 'python.exe',
          samples: samples.length,
          last_used_memory_mb: latest.processes[0].used_memory_mb,
          max_used_memory_mb: latest.processes[0].used_memory_mb,
        },
      ],
      processes_latest: latest.processes,
    },
    checked_at: MOCK_TS,
  };
}

function mockCScanHistory(): CScanHistoryOut {
  const thresholds = { findings_threshold: 0, alert_on_new_findings: true };
  return {
    status: 'empty',
    entries: [],
    count: 0,
    total: 0,
    alert_entries: 0,
    latest: null,
    latest_diff: null,
    latest_alerts: [],
    thresholds,
    include_findings: false,
    paths_included: false,
    alerts_only: false,
    checked_at: MOCK_TS,
  };
}

function mockOpenApiSummary(): OpenApiSummaryOut {
  return {
    title: 'Tela Studio',
    version: '0.1.0',
    openapi: '3.1.0',
    path_count: 182,
    operation_count: 222,
    method_path_count: 222,
    deprecated_operations: 0,
    groups: [
      { group: 'system', paths: 12, operations: 18, methods: { GET: 15, POST: 3 } },
      { group: 'series', paths: 3, operations: 4, methods: { GET: 2, POST: 1, PATCH: 1 } },
    ],
    tags: [
      { tag: 'system', operations: 18 },
      { tag: 'pipeline', operations: 28 },
    ],
    schema_count: 64,
    security_schemes: ['HTTPBearer'],
    schema_sha256: 'f'.repeat(64),
    generated_at: MOCK_TS,
  };
}

function mockSystemStatus(): SystemStatusOut {
  const disk = mockDiskUsage();
  const gpu = mockGpuMetrics();
  const gpuHistory = mockGpuHistory();
  const cscan = mockCScanStatus();
  const cScanHistory = mockCScanHistory();
  const backups = mockBackupsStatus();
  const jobs = JOBS;
  const byStatus: Record<string, number> = {};
  for (const job of jobs) {
    const status = String((job as { status?: string }).status ?? 'unknown');
    byStatus[status] = (byStatus[status] ?? 0) + 1;
  }
  const active = (byStatus.queued ?? 0) + (byStatus.running ?? 0);
  const renderJobs = jobs
    .filter((job) => String((job as { type?: string; kind?: string }).type ?? (job as { kind?: string }).kind ?? '').toLowerCase().includes('render'))
    .slice(0, 5)
    .map((job) => {
      const item = job as unknown as Record<string, unknown>;
      return {
        id: typeof item.id === 'string' ? item.id : null,
        type: typeof item.type === 'string' ? item.type : typeof item.kind === 'string' ? item.kind : null,
        target: typeof item.target === 'string' ? item.target : null,
        status: typeof item.status === 'string' ? item.status : null,
        priority: typeof item.priority === 'number' ? item.priority : null,
        retry_count: typeof item.retry_count === 'number' ? item.retry_count : null,
        series_id: typeof item.series_id === 'string' ? item.series_id : null,
        error: typeof item.error === 'string' ? item.error : typeof item.last_error === 'string' ? item.last_error : null,
        created_at: typeof item.created_at === 'string' ? item.created_at : null,
        started_at: typeof item.started_at === 'string' ? item.started_at : null,
        finished_at: typeof item.finished_at === 'string' ? item.finished_at : null,
      };
    });
  return {
    status: 'ok',
    read_only: true,
    checked_at: MOCK_TS,
    service: { status: 'ok' },
    disk,
    gpu,
    gpu_history: {
      status: gpuHistory.status,
      window_hours: gpuHistory.window_hours,
      retention_hours: gpuHistory.retention_hours,
      max_samples: gpuHistory.max_samples,
      count: gpuHistory.count,
      total: gpuHistory.total,
      latest: gpuHistory.latest,
      summary: gpuHistory.summary,
    },
    c_scan: {
      status: cscan.status,
      source: cscan.source,
      latest: cscan.latest,
      allowlist_count: cscan.allowlist.length,
      m0_final: cscan.m0_final,
      scan_executed: cscan.scan_executed,
    },
    c_scan_history: {
      status: cScanHistory.status,
      count: cScanHistory.count,
      total: cScanHistory.total,
      alert_entries: cScanHistory.alert_entries,
      latest: cScanHistory.latest,
      latest_diff: cScanHistory.latest_diff,
      latest_alerts: cScanHistory.latest_alerts,
      thresholds: cScanHistory.thresholds,
    },
    backups: {
      status: backups.status,
      count: backups.count,
      latest: backups.backups[0] ?? null,
      names: backups.backups.slice(0, 10).map((item) => item.name),
    },
    jobs: { total: jobs.length, by_status: byStatus, active, recent_renders: renderJobs, recent_failures: [] },
  };
}

function mockGpuLeases(): GpuLeasesResponse {
  const now = 1790000000;
  return {
    leases: [
      {
        id: 'gl_mock_1',
        job_type: 'render',
        target: 'EP07-03',
        vram_mb: 14336,
        mode: 'shared',
        preemptible: true,
        origin: 'http',
        owner: 'mock-admin',
        state: 'active',
        expired: false,
        lease_expires_at: now + 600,
        heartbeat_at: now,
        created_at: now - 60,
        lease_token_present: true,
      },
      {
        id: 'lease_mock_2',
        job_type: 'training',
        target: 'trj_mock_1',
        vram_mb: 80000,
        mode: 'exclusive',
        preemptible: false,
        origin: 'training',
        owner: 'mock-trainer',
        state: 'released',
        expired: false,
        lease_expires_at: now - 300,
        heartbeat_at: now - 360,
        created_at: now - 1200,
        lease_token_present: false,
      },
    ],
    count: 2,
    total: 2,
    counts: { active: 1, expired: 0, released: 1, other: 0 },
    active_count: 1,
    checked_at: MOCK_TS,
  };
}

class MockTelaApi implements TelaApiClient {
  mode = 'mock' as const;
  baseUrl = '/api/v1（mock，不發網路請求）';
  private apiKeys: ApiKeyOut[] = initialMockApiKeys();
  private auditEvents: AuditEventOut[] = initialMockAuditEvents();
  private auditCursor = this.auditEvents.reduce((max, event) => Math.max(max, event.cursor), 0);
  private assets: AssetOut[] = createMockAssets();
  private libraryCharacters: LibraryCharacterOut[] = initialMockCharacters();
  private libraryScenes: LibrarySceneOut[] = initialMockScenes();
  private libraryModels: LibraryModelOut[] = initialMockModels();
  private libraryAssets: LibraryAssetOut[] = initialMockLibraryAssets();
  private providerSetups: Array<{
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
  }> = [];
  private libraryDeleted = new Map<string, string>();
  private voiceOverrides = new Map<string, Partial<VoiceOut>>();
  private skillOverrides = new Map<string, Partial<TrainingSkillOut>>();
  private opsRuns: OpsRunOut[] = [];
  private webhooks: Array<Record<string, unknown>> = [
    {
      id: 'wh_mock_1',
      name: '交付通知',
      url: 'http://127.0.0.1:9911/hook',
      host: '127.0.0.1',
      events: ['episode.delivered'],
      description: 'mock 訂閱',
      enabled: true,
      signed: true,
      secret_present: true,
      secret_masked: 'whsec_…abcd',
      created_by: 'mock-admin',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
      last_delivery_at: null,
      last_status: null,
      last_status_code: null,
      last_error: null,
    },
  ];
  private webhookDeliveries: Record<string, Array<Record<string, unknown>>> = {
    wh_mock_1: [
      {
        id: 'whd_mock_1',
        subscription_id: 'wh_mock_1',
        event: 'episode.delivered',
        payload_id: 'evt_mock_1',
        status: 'delivered',
        delivered: true,
        status_code: 200,
        attempts: 1,
        duration_ms: 42,
        error: null,
        trigger: 'event',
        receipt: { status: 'delivered', delivered: true },
        created_at: MOCK_TS,
      },
    ],
  };
  private webhookCounter = 1;
  private deletedArtifacts = new Set<string>();
  private deletedRenders = new Set<string>();
  private blindSessions: Record<string, Record<string, unknown>> = this.seedBlindReviews();
  private blindCounter = 1;
  private imageJobs: ImageJobOut[] = [];
  private imageJobCounter = 0;
  private comfyVideoJobs: ComfyVideoJobOut[] = [];
  private comfyVideoJobCounter = 0;
  private faceSwapJobs: FaceSwapJobOut[] = [];
  private faceSwapJobCounter = 0;

  private appendMockAudit(
    type: string,
    target: string,
    payload: Record<string, unknown>,
    options: { seriesId?: string | null; actor?: string | null } = {},
  ): void {
    this.auditCursor += 1;
    this.auditEvents.push({
      cursor: this.auditCursor,
      series_id: options.seriesId ?? null,
      type,
      target,
      actor: options.actor ?? 'mock-admin',
      payload,
      created_at: new Date().toISOString(),
    });
  }

  private fail(status: number, code: string, message?: string): never {
    throw new ApiError(status, code, message);
  }

  async health(): Promise<HealthResponse> {
    await delay(24);
    return { status: 'ok' };
  }

  async projectHealth(options: { series_id?: string; episode_id?: string; probe_services?: boolean } = {}): Promise<ProjectHealthOut> {
    await delay(30);
    return {
      schema: 'tela.health.project/1',
      checked_at: new Date().toISOString(),
      status: 'warning',
      ok: true,
      ready: [
        { code: 'engine_available', area: 'service', message: '可用生成引擎：mock' },
        { code: 'model_provider_available', area: 'service', message: '可用模型 provider：fake' },
      ],
      blocking: [],
      warnings: [
        { code: 'mock_engine_only', area: 'service', message: '目前只有 mock 引擎可用（適合本機測試，不會產生真實影片）' },
        { code: 'no_model_routes', area: 'service', message: '尚未設定 model-routes（per-task 模型路由表為空）' },
      ],
      next_steps: [
        { code: 'mock_engine_only', priority: 'warning', area: 'service', message: '真實生成需要啟動 tela serve 或設定其他引擎' },
      ],
      summary: '沒有卡住項，有 2 項待處理',
      scope: {
        series_id: options.series_id ?? null,
        episode_id: options.episode_id ?? null,
        series: ['ollie'],
        episodes: ['EP07'],
        shot_count: 2,
      },
      counts: { series: 1, episodes: 1, shots: 2, characters: 2, scenes: 1 },
      last_failure: null,
      config_diagnosis: [],
      services: { tela_serve: { state: 'stopped', ready: false, last_error: null }, comfyui: { ok: false, status: 'unreachable' } },
    };
  }

  async systemHost(): Promise<HostResponse> {
    await delay(24);
    return { system: 'Windows', machine: 'AMD64', python: '3.12.8' };
  }

  async listEngines(): Promise<EngineInfo[]> {
    await delay(30);
    return [
      {
        id: 'mock',
        type: 'mock',
        enabled: true,
        provisional: false,
        note: 'deterministic mock engine (no GPU, no network)',
        health: { ok: true, status: 'healthy', error: null, detail: {}, latency: 0.12 },
        capability: {
          engine: 'mock',
          features: { http_render: 'yes', audio_path: 'yes', sidecar: 'yes' },
          verified: true,
          notes: ['mock mode'],
        },
        probe_status: 'verified',
        checked_at: Date.now() / 1000,
      },
      {
        id: 'tela',
        type: 'tela',
        enabled: false,
        provisional: true,
        note: 'provisional: tela 0.5.20 surface unverified until M0',
        health: { ok: false, status: 'disabled', error: 'engine disabled (provisional until M0 verification)', detail: {}, latency: null },
        capability: { engine: 'tela', features: {}, verified: false, notes: ['disabled; provisional'] },
        probe_status: 'provisional',
        checked_at: null,
      },
    ];
  }

  async probeEngine(engineId: string): Promise<EngineInfo> {
    await delay(150);
    const engines = await this.listEngines();
    return engines.find((e) => e.id === engineId) ?? this.fail(404, 'not_found', `找不到引擎 ${engineId}`);
  }

  async freeEngine(engineId: string): Promise<FreeEngineResult> {
    await delay(150);
    if (engineId === 'tela') this.fail(409, 'engine_disabled', 'tela 引擎目前停用（mock）');
    return { engine: engineId, ok: true, freed_mb: 1024, error: null, freed_at: Date.now() / 1000 };
  }

  async listSeries(): Promise<SeriesOut[]> {
    await delay(30);
    return SERIES_LIST.map(seriesToOut);
  }

  async createSeries(body: SeriesCreateBody): Promise<SeriesOut> {
    await delay(180);
    const series = SERIES_LIST[0];
    return {
      ...seriesToOut(series),
      id: body.id ?? `series_${Date.now().toString(36)}`,
      name: body.name,
      audio_policy: body.audio_policy ?? 'native',
      frame_count: body.frame_count ?? 294,
      fps: body.fps ?? 24,
      aspect: body.aspect ?? '16:9',
      style_lora: body.style_lora ?? null,
      rule_set_version: body.rule_set_version ?? '2026-11',
      characters: body.characters ?? [],
    };
  }

  async getSeries(seriesId: string): Promise<SeriesOut> {
    await delay(30);
    const found = SERIES_LIST.find((s) => s.id === seriesId);
    return found ? seriesToOut(found) : this.fail(404, 'not_found', `找不到系列 ${seriesId}`);
  }

  async updateSeries(seriesId: string, body: SeriesUpdateBody): Promise<SeriesOut> {
    await delay(160);
    const current = await this.getSeries(seriesId);
    if (body.expected_version !== current.version) this.fail(409, 'stale_version', '系列版本已更新');
    return {
      ...current,
      ...(body.name !== undefined ? { name: body.name } : {}),
      ...(body.audio_policy ? { audio_policy: body.audio_policy } : {}),
      version: current.version + 1,
    };
  }

  async updateAudioPolicy(seriesId: string, body: AudioPolicyUpdateBody): Promise<SeriesOut> {
    await delay(160);
    const current = await this.getSeries(seriesId);
    if (body.expected_version !== current.version) this.fail(409, 'stale_version', '系列版本已更新');
    return { ...current, audio_policy: body.audio_policy, version: current.version + 1 };
  }

  async listEpisodes(seriesId: string): Promise<EpisodeSummaryOut[]> {
    await delay(30);
    return episodeSummaries(seriesId);
  }

  async createEpisode(seriesId: string, body: EpisodeCreateBody): Promise<EpisodeOut> {
    await delay(180);
    if (!SERIES_LIST.some((s) => s.id === seriesId)) this.fail(404, 'not_found', `找不到系列 ${seriesId}`);
    const id = body.id ?? `EP_${Date.now().toString(36)}`;
    return {
      id,
      series_id: seriesId,
      number: body.number ?? null,
      title: body.title ?? null,
      status: 'planned',
      priority: body.priority ?? 0,
      target_sentences: body.target_sentences ?? [],
      current_script_version: 0,
      created_at: '2026-12-19T00:00:00Z',
      shots: [],
    };
  }

  async getEpisode(episodeId: string): Promise<EpisodeOut> {
    await delay(30);
    return allEpisodes().find((e) => e.id === episodeId) ?? this.fail(404, 'not_found', `找不到集數 ${episodeId}`);
  }

  async getScript(episodeId: string): Promise<ScriptVersionOut> {
    await delay(30);
    return mockStoryboardForEpisode(episodeId);
  }

  async putScript(episodeId: string, body: ScriptWriteBody): Promise<ScriptVersionOut> {
    await delay(180);
    return {
      ...mockStoryboardForEpisode(episodeId),
      version: body.expected_version + 1,
      source: body.source,
      script: body.script,
      validation: { valid: true, problems: [], rule_set_version: '2026-11', frame_count: 294, fps: 24, duration_seconds: 12.25, error_count: 0, warning_count: 0 },
      author_agent: 'mock',
      created_at: '2026-12-19T00:00:00Z',
    };
  }

  async validateScript(episodeId: string, _body: ScriptValidateBody): Promise<ValidationResultOut> {
    await delay(120);
    const episode = await this.getEpisode(episodeId);
    const problems = episode.id === 'EP08'
      ? [{ code: 'banned_term', path: 'segments[5].beats[1].action_camera_zh', message: '段 6 第 2 拍含禁用詞「鏡子」', severity: 'error' as const }]
      : [];
    return {
      valid: problems.length === 0,
      problems,
      rule_set_version: '2026-11',
      frame_count: 294,
      fps: 24,
      duration_seconds: 12.25,
      error_count: problems.length,
      warning_count: 0,
    };
  }

  async generateScript(episodeId: string, body: GenerateScriptBody): Promise<GenerateAcceptedOut> {
    await delay(320);
    const current = await this.getScript(episodeId);
    if (body.expected_version !== current.version) this.fail(409, 'stale_version', '劇本版本已更新');
    return {
      ...current,
      version: current.version + 1,
      source: 'generated',
      generator: 'mock-storyboard-generator',
      model: 'qwen3.8:27b（mock）',
      status: 'accepted',
      attempts: [{ attempt: 1, ok: true, problem_codes: [] }],
    };
  }

  async listScriptVersions(episodeId: string): Promise<ScriptVersionSummaryOut[]> {
    await delay(30);
    return EP07_SCRIPT_VERSIONS.map((v) => ({
      episode_id: episodeId,
      version: v.version,
      source: 'manual',
      valid: v.changes.length === 0,
      target_sentences: ['What color is it?', "It's yellow!", "It's blue!", "It's red!"],
      segment_count: 9,
      generator: null,
      model: null,
      author_agent: v.author,
      created_at: v.at,
    }));
  }

  async getScriptVersion(episodeId: string, version: number): Promise<ScriptVersionOut> {
    await delay(30);
    const current = await this.getScript(episodeId);
    return { ...current, version };
  }

  async diffScript(episodeId: string, fromVersion: number, toVersion: number): Promise<DiffResponseOut> {
    await delay(120);
    return {
      episode_id: episodeId,
      from_version: fromVersion,
      to_version: toVersion,
      identical: fromVersion === toVersion,
      changes: fromVersion === toVersion ? [] : [{ path: 'segments[3].beats[1].dialogue_en', op: 'replace', before: 'It is blue!', after: "It's blue!" }],
    };
  }

  async listPromptTasks(status = 'open'): Promise<PromptTaskOut[]> {
    await delay(30);
    const tasks = PROMPT_TASKS.map(promptTaskToOut);
    return status === 'all' ? tasks : tasks.filter((t) => t.status === status || (status === 'open' && t.status === 'claimed' && t.lease_expires_at === null));
  }

  async getPromptTask(taskId: string): Promise<PromptTaskOut> {
    await delay(30);
    const task = PROMPT_TASKS.find((t) => t.id === taskId);
    return task ? promptTaskToOut(task) : this.fail(404, 'not_found', `找不到工單 ${taskId}`);
  }

  async createPromptTasks(episodeId: string, body: PromptTaskCreateBody): Promise<PromptTaskCreateResponse> {
    await delay(180);
    if (!allEpisodes().some((e) => e.id === episodeId)) this.fail(404, 'not_found', `找不到集數 ${episodeId}`);
    const tasks = PROMPT_TASKS.map(promptTaskToOut).filter((t) => t.type === (body.type ?? 'video'));
    return { episode_id: episodeId, script_version: 4, type: body.type ?? 'video', count: tasks.length, tasks };
  }

  async listEpisodePromptTasks(episodeId: string): Promise<PromptTaskListResponse> {
    await delay(30);
    const tasks = PROMPT_TASKS.map(promptTaskToOut);
    return { episode_id: episodeId, count: tasks.length, tasks };
  }

  async claimPromptTask(taskId: string): Promise<ClaimResponse> {
    await delay(180);
    const task = PROMPT_TASKS.find((t) => t.id === taskId);
    if (!task) this.fail(404, 'not_found', `找不到工單 ${taskId}`);
    if (task.leaseToken) this.fail(409, 'already_claimed', '工單已被其他 agent 領取（lease 中）');
    const leaseToken = `lease_${Math.random().toString(16).slice(2, 6)}`;
    return {
      lease_token: leaseToken,
      expires_at: Math.round(Date.now() / 1000 + 300),
      expected_version: task.expectedVersion,
      nonce: `nonce_${Math.random().toString(16).slice(2, 10)}`,
      signature: `sig_${Math.random().toString(16).slice(2, 10)}`,
    };
  }

  async heartbeatPromptTask(taskId: string, leaseToken: string): Promise<LeaseResponse> {
    await delay(120);
    const task = PROMPT_TASKS.find((t) => t.id === taskId);
    if (!task) this.fail(404, 'not_found', `找不到工單 ${taskId}`);
    return { lease_token: leaseToken, expires_at: Math.round(Date.now() / 1000 + 300) };
  }

  async submitPrompt(taskId: string, payload: SubmitPromptPayload): Promise<SubmitPromptResult> {
    await delay(200);
    const task = PROMPT_TASKS.find((t) => t.id === taskId);
    if (!task) this.fail(404, 'not_found', `找不到工單 ${taskId}`);
    if (payload.expectedVersion !== task.expectedVersion) {
      return { status: 'conflict', error: 'stale_version_or_lease_expired', httpStatus: 409 };
    }
    if (payload.source !== 'h3-prompt-writing' || !payload.nonce || !payload.signature) {
      return { status: 'rejected', problems: ['來源憑證無效：需 source=h3-prompt-writing、nonce 與簽名'], httpStatus: 422 };
    }
    const problems = validatePromptText(payload.prompt, task.triggerWord);
    if (problems.length > 0) return { status: 'rejected', problems, httpStatus: 422 };
    const out = { ...promptTaskToOut(task), status: 'submitted', prompt: payload.prompt, expected_version: task.expectedVersion + 1 };
    return { status: 'ready', problems: [], task: out };
  }

  async getReviewQueue(filters: ReviewQueueFilters = {}): Promise<ReviewRecordOut[]> {
    await delay(30);
    return REVIEW_QUEUE.map(reviewToRecord).filter((r) => {
      if (filters.subject_type && r.subject_type !== filters.subject_type) return false;
      if (filters.gate && r.gate !== filters.gate) return false;
      if (filters.status && r.status !== filters.status) return false;
      return true;
    });
  }

  async getReviewQueueWithMeta(
    filters: ReviewQueueFilters = {},
  ): Promise<{ records: ReviewRecordOut[]; fromCache: boolean }> {
    return { records: await this.getReviewQueue(filters), fromCache: false };
  }

  async getReview(reviewId: string): Promise<ReviewRecordOut> {
    await delay(30);
    const record = REVIEW_QUEUE.map(reviewToRecord).find((r) => r.id === reviewId);
    return record ?? this.fail(404, 'not_found', `找不到審核 ${reviewId}`);
  }

  async submitVerdict(reviewId: string, body: VerdictBody): Promise<ReviewRecordOut> {
    await delay(180);
    const current = await this.getReview(reviewId);
    if (current.status !== 'pending') this.fail(409, 'already_decided', `審核 ${reviewId} 已判定`);
    if (body.expected_version !== current.expected_version) this.fail(409, 'stale_version', '版本已更新');
    return {
      ...current,
      status: 'decided',
      verdict: body.verdict,
      reason_code: body.reason_code ?? null,
      tags: body.tags ?? [],
      notes: body.notes ?? null,
      reviewer: body.reviewer,
      updated_at: '2026-12-19T00:00:00Z',
    };
  }

  async vlmReview(renderId: string, _body?: VlmReviewBody): Promise<VlmReviewResultOut> {
    await delay(240);
    void renderId;
    return {
      provider: 'ollama（本地）',
      model: 'qwen3-vl:8b',
      request_id: `vlmreq_${Math.random().toString(16).slice(2, 10)}`,
      checks: [
        { name: '角色數量與外觀', verdict: 'unsure', reason: 'mock 影子預審：黃色貝殼與角色色相接近', reason_code: 'color_confusion', timecode: '00:04–00:06', evidence: {}, confidence: 0.62 },
        { name: '首幀描述符合', verdict: 'pass', reason: 'mock', reason_code: null, timecode: '00:00', evidence: {}, confidence: 0.8 },
      ],
      confidence: 0.71,
      summary: '影子模式：僅記錄建議，不影響流程、不自動放行。',
      suggested_verdict: 'unsure',
      shadow: true,
      authoritative: false,
      review_id: `rv_shadow_${Math.random().toString(16).slice(2, 8)}`,
    };
  }

  async getEpisodeAuditReport(episodeId: string): Promise<AuditReportOut> {
    await delay(60);
    const reviews = REVIEW_QUEUE.map(reviewToRecord);
    const byStatus = { pending: 0, decided: 0, shadow: 0, superseded: 0 };
    const byVerdict = { pass: 0, fail: 0, unsure: 0, 'pass-flagged': 0 };
    for (const r of reviews) {
      byStatus[r.status] += 1;
      if (r.authoritative && r.verdict) byVerdict[r.verdict] += 1;
    }
    const gates = {} as AuditReportOut['gates'];
    for (const gate of ['Q0', 'Q1', 'Q1a', 'Q2', 'Q3'] as const) {
      gates[gate] = {
        total: reviews.filter((r) => r.gate === gate).length,
        by_status: { pending: 0, decided: 0, shadow: 0, superseded: 0 },
        verdicts: { pass: 0, fail: 0, unsure: 0, 'pass-flagged': 0 },
        shadow_suggestions: { pass: 0, fail: 0, unsure: 0, 'pass-flagged': 0 },
      };
    }
    return {
      episode_id: episodeId,
      series_id: 'ollie',
      episode_status: 'in_review',
      generated_at: new Date().toISOString(),
      total_reviews: reviews.length,
      pending_review_ids: reviews.filter((r) => r.status === 'pending').map((r) => r.id),
      by_status: byStatus,
      by_mode: { manual: reviews.filter((r) => r.mode === 'manual').length, auto: 0, vlm_shadow: reviews.filter((r) => r.mode === 'vlm_shadow').length },
      by_verdict: byVerdict,
      shadow_by_verdict: { pass: 0, fail: 0, unsure: 1, 'pass-flagged': 0 },
      gates,
      cuts: [],
      q3: { latest_cut_id: null, latest_cut_version: null, approved: false, delivery_blocked: true },
      reviews: reviews.map((r) => ({
        id: r.id,
        subject_type: r.subject_type,
        subject_id: r.subject_id,
        expected_version: r.expected_version,
        gate: r.gate,
        status: r.status,
        mode: r.mode,
        authoritative: r.authoritative,
        verdict: r.verdict,
        reason_code: r.reason_code,
        tags: r.tags,
        reviewer: r.reviewer,
        agent_name: r.agent_name,
        model_name: r.model_name,
        confidence: r.confidence,
        contact_sheet_url: r.contact_sheet_url,
        created_at: r.created_at,
        updated_at: r.updated_at,
      })),
    };
  }

  async renderShot(shotId: string, body: ShotRenderBody): Promise<RenderResponse> {
    await delay(200);
    if (shotId === 'EP08-01') this.fail(422, 'prompt_required', '此鏡頭尚無已提交提示詞');
    return mockRenderResponse(shotId, body.type ?? 'video');
  }

  async retakeShot(shotId: string, body: RetakeBody): Promise<RenderResponse> {
    await delay(200);
    void body;
    return mockRenderResponse(shotId, body.type ?? 'video', true);
  }

  async freeRender(body: FreeRenderBody): Promise<RenderResponse> {
    await delay(200);
    return mockRenderResponse('free', body.type ?? 'video');
  }

  async getRender(renderId: string): Promise<RenderOut> {
    await delay(30);
    return mockRenderOut(renderId, 'EP07-03');
  }

  async listShotRenders(shotId: string): Promise<RenderOut[]> {
    await delay(30);
    return [mockRenderOut(`r_${shotId.toLowerCase()}_v4`, shotId), { ...mockRenderOut(`r_${shotId.toLowerCase()}_v3`, shotId), status: 'stale', stale: true, stale_reason: 'superseded' }];
  }

  async listJobs(status?: string): Promise<JobRecord[]> {
    await delay(30);
    const jobs = JOBS.map(jobToRecord);
    return status ? jobs.filter((j) => j.status === status) : jobs;
  }

  async getJob(jobId: string): Promise<JobRecord> {
    await delay(30);
    const job = JOBS.map(jobToRecord).find((j) => j.id === jobId);
    if (!job) this.fail(404, 'not_found', `找不到任務 ${jobId}`);
    return {
      ...job,
      events: [
        { cursor: 1, type: 'job.queued', payload: { priority: job.priority, reason: 'submitted' }, created_at: job.created_at },
        { cursor: 2, type: 'job.started', payload: { engine: job.engine }, created_at: job.started_at },
      ],
    };
  }

  async cancelJob(jobId: string, expectedVersion?: number): Promise<JobRecord> {
    await delay(150);
    const job = await this.getJob(jobId);
    if (expectedVersion !== undefined && job.version !== expectedVersion) this.fail(409, 'stale_version', '任務版本已更新');
    if (job.status !== 'queued' && job.status !== 'running' && job.status !== 'parked') {
      this.fail(409, 'job_not_cancellable', `任務狀態 ${job.status} 不可取消`);
    }
    return { ...job, status: 'cancelled', cancel_requested: true, finished_at: new Date().toISOString() };
  }

  async patchJob(jobId: string, body: JobPatchBody): Promise<JobRecord> {
    await delay(150);
    const job = await this.getJob(jobId);
    if (body.expected_version !== undefined && job.version !== body.expected_version) {
      this.fail(409, 'stale_version', '任務版本已更新');
    }
    return { ...job, priority: body.priority ?? job.priority, version: (job.version ?? 1) + 1 };
  }

  async listProviders(): Promise<ProviderInfo[]> {
    await delay(30);
    return [
      { id: 'fake', kind: 'FakeProvider', local: true, enabled: true, models: ['fake-chat', 'fake-vl'], ok: true, error: null },
      ...ONLINE_PROVIDERS.map((p) => ({
        id: p.id,
        kind: p.kind,
        local: false,
        enabled: p.status === 'online',
        models: p.models,
        ok: p.status === 'online',
        error: p.status === 'online' ? null : 'disabled（mock）',
      })),
    ];
  }

  async listProviderModels(providerId: string): Promise<ProviderModelsResponse> {
    await delay(120);
    const provider = (await this.listProviders()).find((p) => p.id === providerId);
    if (!provider) this.fail(404, 'not_found', `找不到供應商 ${providerId}`);
    return { provider: providerId, ok: true, models: provider.models, count: provider.models.length, error: null };
  }

  async testProvider(providerId: string): Promise<ProviderTestResponse> {
    await delay(180);
    const provider = (await this.listProviders()).find((p) => p.id === providerId);
    if (!provider) this.fail(404, 'not_found', `找不到供應商 ${providerId}`);
    return { provider: providerId, ok: provider.ok, latency_ms: 12.3, error: provider.error, tested_at: Date.now() / 1000 };
  }

  async draftProviderSetup(body: ProviderSetupDraftBody): Promise<ProviderSetupDraftOut> {
    await delay(120);
    const docs = body.docs ?? '';
    if (!docs.trim()) this.fail(422, 'invalid_input', 'docs 必填');
    const urlMatch = docs.match(/https?:\/\/[^\s"'<>`]+/i);
    const baseUrl = urlMatch ? urlMatch[0].replace(/\/(?:chat\/completions|images\/generations|models)\/?$/i, '') : null;
    const isImage = /images\/generations|生圖|生图/i.test(docs);
    const isComfy = /comfyui|class_type/i.test(docs);
    const kind = body.kind ?? (isComfy ? 'comfyui' : isImage ? 'image' : 'llm');
    const providerId = body.provider_id ?? (kind === 'comfyui' ? 'comfyui-local' : 'demo-provider');
    const models = kind === 'llm' ? ['demo-chat'] : isImage ? ['demo-image'] : [];
    const adapterType = kind === 'comfyui' ? 'comfyui-prompt' : isImage ? 'openai-images' : 'openai-compatible';
    const adapter: ProviderSetupAdapterOut = {
      type: adapterType,
      path: kind === 'comfyui' ? '/prompt' : isImage ? '/images/generations' : '/chat/completions',
      poll_url: kind === 'comfyui' ? '/history/{id}' : null,
      result_json_path: isImage ? 'data.0.url' : kind === 'comfyui' ? 'outputs.*.images[0].filename' : 'choices.0.message.content',
      models_path: kind === 'comfyui' ? '/object_info' : '/models',
      auth_header: 'Authorization',
      auth_prefix: 'Bearer',
      field_placeholders: kind === 'comfyui' ? { prompt: '{{prompt}}', image: '{{image}}' } : { prompt: 'prompt', model: 'model' },
    };
    return {
      schema: 'tela.providers.setup/1',
      source: 'template',
      kind,
      provider_id: providerId,
      name: body.name ?? providerId,
      base_url: baseUrl,
      models,
      default_model: models[0] ?? null,
      local: Boolean(baseUrl && /127\.0\.0\.1|localhost/.test(baseUrl)),
      adapter,
      env: {
        api_key_env: `TELA_${providerId.toUpperCase().replace(/[^A-Z0-9]+/g, '_')}_API_KEY`,
        export_lines: [`export TELA_${providerId.toUpperCase().replace(/[^A-Z0-9]+/g, '_')}_API_KEY='<YOUR_API_KEY>'`],
      },
      route: { task: body.task ?? 'script.generate', target: models[0] ? { provider: providerId, model: models[0] } : null, local_only: false },
      notes: null,
      warnings: baseUrl ? [] : ['文件裡找不到可用的 API base URL，請手動填寫'],
      missing: baseUrl ? [] : ['base_url'],
      user_actions: ['fill_api_key', 'test_connection', 'save_setup'],
      llm: { used: false, reason: 'no_llm_provider', provider: null, model: null, error: null },
    };
  }

  async testProviderSetup(body: ProviderSetupTestBody): Promise<ProviderSetupTestOut> {
    await delay(140);
    if (!/^https?:\/\//i.test(body.base_url)) this.fail(422, 'invalid_input', 'base_url 必須是 http(s) URL');
    const hostMatch = body.base_url.match(/^https?:\/\/(?:\[([^\]]+)\]|([^/:]+))/i);
    const host = (hostMatch?.[1] ?? hostMatch?.[2] ?? '').toLowerCase();
    if (/^169\.254\.|^fd00:ec2::254$/i.test(host)) {
      throw new ApiError(422, 'ssrf_blocked', 'ssrf blocked', { details: { reason: 'link_local_or_metadata', host } });
    }
    const isPrivate =
      host === 'localhost' ||
      host === '::1' ||
      /^127\./.test(host) ||
      /^10\./.test(host) ||
      /^192\.168\./.test(host) ||
      /^fd[0-9a-f]{2}:/i.test(host) ||
      /^fe80:/i.test(host);
    if (isPrivate && body.allow_private !== true) {
      throw new ApiError(422, 'ssrf_blocked', 'ssrf blocked', { details: { reason: 'loopback_blocked', host } });
    }
    if (isPrivate && body.allow_private === true) {
      throw new ApiError(403, 'forbidden', 'forbidden', { details: { reason: 'allow_private_requires_admin' } });
    }
    const base = body.base_url.replace(/\/+$/, '');
    return {
      schema: 'tela.providers.setup.test/1',
      ok: true,
      status_code: 200,
      latency_ms: 12.3,
      url: `${base}${body.models_path ?? '/models'}`,
      models: ['demo-chat', 'demo-vision'],
      model_count: 2,
      warning: null,
      error: null,
      key_persisted: false,
      tested_at: new Date().toISOString(),
    };
  }

  async saveProviderSetup(body: ProviderSetupSaveBody): Promise<ProviderSetupSaveOut> {
    await delay(160);
    const existing = this.providerSetups.find((item) => item.provider_id === body.provider_id);
    if (existing) {
      if (body.expected_version === undefined || body.expected_version === null || body.expected_version !== existing.version) {
        throw new ApiError(409, 'stale_version', '接入草稿版本已更新', { details: { current_version: existing.version } });
      }
    } else if (body.expected_version !== undefined && body.expected_version !== null && body.expected_version !== 0) {
      throw new ApiError(409, 'stale_version', '接入草稿版本已更新', { details: { current_version: 0 } });
    }
    const now = new Date().toISOString();
    const version = existing ? existing.version + 1 : 1;
    const record = {
      provider_id: body.provider_id,
      name: body.name,
      kind: body.kind,
      base_url: body.base_url.replace(/\/+$/, ''),
      models: body.models ?? [],
      default_model: body.default_model ?? null,
      adapter: body.adapter ?? {},
      env: body.env ?? {},
      route: body.route ?? null,
      notes: body.notes ?? null,
      source: body.source ?? null,
      created_by: existing?.created_by ?? 'mock-admin',
      created_at: existing?.created_at ?? now,
      updated_at: now,
      version,
    };
    if (existing) Object.assign(existing, record);
    else this.providerSetups.push(record);
    const apiKeyEnv = (body.env?.api_key_env as string | undefined) ?? null;
    return {
      saved: true,
      setup: record,
      persisted_key: false,
      env_snippet: {
        api_key_env: apiKeyEnv,
        export_lines: (body.env?.export_lines as string[] | undefined) ?? (apiKeyEnv ? [`export ${apiKeyEnv}='<YOUR_API_KEY>'`] : []),
        env_vars: (body.env?.env_vars as Record<string, string> | undefined) ?? {},
        note: '尚未保存任何 API key；請在主機環境變數或 secrets 目錄設定 key，再重啟後端讓 provider 註冊',
      },
      next_steps: [
        `在主機環境變數或 secrets 目錄設定 ${apiKeyEnv ?? 'API key'}`,
        '重啟後端讓 provider auto-register（GET /api/v1/providers 確認）',
        '需要 per-task 路由時用 POST /api/v1/model-routes/{task} 指向這個 provider/model',
      ],
    };
  }

  async listProviderSetups(): Promise<ProviderSetupListOut> {
    await delay(30);
    return { setups: this.providerSetups.map((item) => ({ ...item })), count: this.providerSetups.length };
  }

  async listModelRoutes(): Promise<RouteOut[]> {
    await delay(30);
    return MODEL_ROUTES.map(routeToOut);
  }

  async getModelRoute(task: string): Promise<RouteOut> {
    await delay(30);
    const route = MODEL_ROUTES.map(routeToOut).find((r) => r.task === task);
    return route ?? this.fail(404, 'not_found', `找不到路由 ${task}`);
  }

  async saveModelRoute(task: string, body: RouteBodyIn): Promise<RouteOut> {
    await delay(180);
    return {
      task,
      targets: body.targets,
      local_only: body.local_only,
      budget: body.budget ?? { per_episode: null, per_day: null, per_call: null },
      timeout: body.timeout ?? null,
      version: (body.expected_version ?? 0) + 1,
      updated_by: 'mock',
      updated_at: new Date().toISOString(),
    };
  }

  async patchModelRoute(body: ModelRoutePatchBody): Promise<RouteOut> {
    await delay(180);
    const current = await this.getModelRoute(body.task);
    if (body.expected_version !== undefined && body.expected_version !== null && body.expected_version !== current.version) {
      this.fail(409, 'stale_version', '路由版本已更新');
    }
    return {
      ...current,
      targets: body.targets,
      local_only: body.local_only,
      budget: body.budget ?? current.budget,
      timeout: body.timeout ?? current.timeout,
      version: current.version + 1,
    };
  }

  async getUsage(filters: UsageFilters = {}): Promise<UsageResponse> {
    await delay(30);
    const items = USAGE_ENTRIES.filter((u) => {
      if (filters.provider && u.provider !== filters.provider) return false;
      if (filters.task && u.task !== filters.task) return false;
      if (filters.status && u.status !== filters.status) return false;
      return true;
    }).map((u) => ({
      call_id: u.id,
      task: u.task,
      provider: u.provider,
      model: u.model,
      model_snapshot: u.snapshot,
      request_id: null,
      episode: null,
      series_id: 'ollie',
      day: u.at.slice(0, 10),
      status: u.status,
      usage: { units: u.units },
      estimate: null,
      estimated_cost_microcredits: Math.round(u.costUsd * 1_000_000),
      actual_cost_microcredits: Math.round(u.costUsd * 1_000_000),
      cost_microcredits: Math.round(u.costUsd * 1_000_000),
      cost: u.costUsd,
      data_types: u.outbound === '無（本地）' ? [] : ['短片', '抽幀'],
      content_hash: null,
      latency_ms: null,
      created_at: u.at,
    }));
    const totalCost = items.reduce((sum, item) => sum + item.cost_microcredits, 0);
    return {
      source: 'provider_call_ledger（mock）',
      mirrored_table: 'provider_call',
      mirrored: 0,
      filters: {
        provider: filters.provider ?? null,
        task: filters.task ?? null,
        episode: filters.episode ?? null,
        status: filters.status ?? null,
      },
      count: items.length,
      totals: {
        records: items.length,
        input_tokens: 0,
        output_tokens: 0,
        seconds: 0,
        cost_microcredits: totalCost,
        settled_records: items.filter((i) => i.status === 'settled').length,
        pending_records: items.filter((i) => i.status === 'preauthorized').length,
      },
      items,
    };
  }

  /* 剪輯時間線 / tracks / 後期 / 交付 */

  async listCuts(episodeId: string): Promise<CutListOut> {
    await delay(20);
    const cut = mockCut(episodeId);
    return {
      episode_id: episodeId,
      series_id: 'ollie',
      count: 1,
      cuts: [cut],
      latest_cut_id: cut.id,
      latest_frozen_id: null,
    };
  }

  async createCut(episodeId: string, body: CutCreateBody): Promise<CutOut> {
    await delay(120);
    return mockCut(episodeId, {
      id: `cut_mock_${Date.now().toString(36)}`,
      version: 2,
      render_ids: body.render_ids ?? ['r_ep07_01'],
      tracks: body.tracks ? body.tracks.map((t) => ({ ...t })) : mockTracks(),
      note: body.note ?? null,
    });
  }

  async patchCut(cutId: string, body: CutPatchBody): Promise<CutOut> {
    await delay(120);
    const base = mockCut('EP07', { id: cutId, version: body.expected_version });
    return {
      ...base,
      version: body.expected_version + 1,
      render_ids: body.render_ids ?? base.render_ids,
      note: body.note ?? base.note,
    };
  }

  async approveCut(cutId: string, body: CutApproveBody): Promise<CutOut> {
    await delay(120);
    const base = mockCut('EP07', { id: cutId, version: body.expected_version });
    return {
      ...base,
      status: 'frozen',
      approved_by: 'mock-agent',
      approved_at: new Date().toISOString(),
      version: body.expected_version + 1,
      note: body.note ?? base.note,
    };
  }

  async impactCut(cutId: string, body: ImpactBody): Promise<ImpactOut> {
    await delay(80);
    const trackChange = body.change_type === 'track';
    const clipCount = trackChange ? 0 : 1;
    return {
      cut_id: cutId,
      episode_id: 'EP07',
      cut_version: 1,
      cut_status: 'draft',
      change_type: body.change_type,
      target_id: body.id ?? body.render_id ?? body.asset_id ?? null,
      track_type: body.track_type ?? null,
      version: body.version ?? null,
      clips: trackChange
        ? []
        : [{ render_id: body.id ?? 'r_ep07_01', index: 0, shot_id: 'EP07-01', path: null, action: 'replace_and_reassemble', trim: {} }],
      subtitles: [{ index: 0, action: trackChange ? 'realign' : 'retime' }],
      audio: trackChange
        ? [{ track_type: body.track_type ?? 'music', asset_id: body.asset_id ?? 'music_colors_v2', version: body.version ?? 2, action: 'replace_and_remix' }]
        : [],
      assemble: {
        required: true,
        cut_id: cutId,
        cut_version: 1,
        reason: 'mock impact preview (dry run)',
        actions: ['reassemble'],
      },
      final: { required: true, variants: ['full_subs.mp4', 'full_nosubs.mp4'], reason: 'mock impact preview (dry run)' },
      requires_cut_update: true,
      requires_new_cut_version: false,
      executed: false,
      dry_run: true,
      summary: {
        clips: clipCount,
        subtitles: 1,
        audio: trackChange ? 1 : 0,
        assemble_required: true,
        final_required: true,
        matched: 1,
      },
      reasons: ['mock impact preview（乾跑，不執行）'],
    };
  }

  async getEpisodeTracks(episodeId: string): Promise<EpisodeTracksOut> {
    await delay(20);
    return {
      episode_id: episodeId,
      series_id: 'ollie',
      audio_policy: 'native',
      tracks: mockTracks(),
      tracks_fingerprint: 'fp_mock_tracks',
      version: 1,
      source: 'default',
      updated_by: null,
      updated_at: null,
    };
  }

  async patchEpisodeTracks(episodeId: string, body: TracksPatchBody): Promise<EpisodeTracksOut> {
    await delay(120);
    if (body.expected_version !== 1) this.fail(409, 'stale_version', 'tracks 版本已更新');
    return {
      episode_id: episodeId,
      series_id: 'ollie',
      audio_policy: 'native',
      tracks: body.tracks.map((t) => ({ ...t })),
      tracks_fingerprint: 'fp_mock_tracks_next',
      version: body.expected_version + 1,
      source: 'episode',
      updated_by: 'mock-agent',
      updated_at: new Date().toISOString(),
      stale_cuts: [],
      updated_drafts: [],
    };
  }

  async assembleEpisode(episodeId: string, body: AssembleBody): Promise<AssembleOut> {
    await delay(160);
    const cutId = body.cut_id ?? 'cut_mock_ep07_v1';
    return {
      job_id: 'job_mock_assemble',
      job: { id: 'job_mock_assemble', type: 'assemble', status: body.execute ? 'succeeded' : 'planned' },
      status: body.execute ? 'succeeded' : 'planned',
      episode_id: episodeId,
      series_id: 'ollie',
      cut_id: cutId,
      cut_version: 1,
      audio_policy: 'native',
      required_tracks: [],
      tracks: [],
      tracks_fingerprint: 'fp_mock_tracks',
      empty_tracks: false,
      timeline: {},
      placements: [],
      clips: [],
      output: {
        path: `D:/TelaStudio/projects/ollie/episodes/${episodeId}/out/assemble/assembled.mp4`,
        video_cut_path: `D:/TelaStudio/projects/ollie/episodes/${episodeId}/out/assemble/video_cut.mp4`,
        mix_path: null,
        stems_dir: null,
        workspace: `D:/TelaStudio/projects/ollie/episodes/${episodeId}/out/assemble`,
        placeholder: !body.execute,
      },
      plan: { execute_requested: Boolean(body.execute), warnings: [] },
      artifact: {
        artifact_id: 'art_mock_assembled',
        url: `/api/v1/episodes/${episodeId}/artifacts/art_mock_assembled/content`,
        path: `D:/TelaStudio/projects/ollie/episodes/${episodeId}/out/assemble/assembled.mp4`,
        kind: 'assembled',
        version: 1,
        sha256: '4'.repeat(64),
        placeholder: !body.execute,
      },
      executed: Boolean(body.execute),
      retry_count: 0,
      warnings: [],
      events: [{ type: 'job.queued', cursor: 1 }],
      created_at: new Date().toISOString(),
    };
  }

  async generateSubtitles(episodeId: string, body: SubtitlesBody): Promise<SubtitlesOut> {
    await delay(140);
    const artifact = (kind: string): SubtitleArtifactOut => ({
      artifact_id: `art_mock_${kind}`,
      url: `/api/v1/episodes/${episodeId}/artifacts/art_mock_${kind}/content`,
      path: `D:/TelaStudio/projects/ollie/episodes/${episodeId}/out/${episodeId}.${kind}`,
      sha256: '5'.repeat(64),
      size_bytes: 512,
      version: 1,
    });
    return {
      episode_id: episodeId,
      series_id: 'ollie',
      cut_id: body.cut_id ?? 'cut_mock_ep07_v1',
      cut_version: 1,
      version: 1,
      cues: [
        { index: 0, start_sec: 0.4, end_sec: 2.2, text: 'What color is it?', segment_id: 'r_ep07_01', speaker: 'ollie', meta: { target: true } },
        { index: 1, start_sec: 2.4, end_sec: 4.6, text: "It's yellow!", segment_id: 'r_ep07_01', speaker: 'pinch', meta: { target: true } },
      ],
      count: 2,
      target_indices: [0, 1],
      retime: body.retime ?? true,
      snap_to_frame: body.snap_to_frame ?? false,
      fps: body.fps ?? 24,
      total_duration_sec: 12.25,
      timeline: null,
      srt: artifact('srt'),
      ass: artifact('ass'),
      burn_in: { enabled: true, note: 'mock burn-in metadata only' },
      whisper: { used: false, source: 'mock' },
      language: body.language ?? 'en',
      beats_origin: 'script',
      warnings: [],
    };
  }

  async dialogueCheck(episodeId: string, body: DialogueCheckBody): Promise<DialogueCheckOut> {
    await delay(140);
    return {
      episode_id: episodeId,
      series_id: 'ollie',
      cut_id: body.cut_id ?? 'cut_mock_ep07_v1',
      cut_version: 1,
      passed: true,
      verdict: 'clean',
      auto_reject: false,
      rejection_reason: null,
      flags: [],
      suggested_clips: [],
      summary: { script_lines: 2, transcript_segments: 2, matched: 2, missing: 0, extra: 0, repeat_mismatch: 0, flags: 0 },
      match_threshold: body.match_threshold ?? 0.6,
      script_lines: [{ index: 0, text: 'What color is it?', start_sec: 0.4, end_sec: 2.2, segment_id: 'r_ep07_01' }],
      transcript: [{ index: 0, text: 'What color is it?', start_sec: 0.4, end_sec: 2.2, segment_id: 'r_ep07_01' }],
      whisper: { used: false, matched: 2, source: 'mock' },
      note: 'Dialogue check only flags suspicions with suggested clip times; it never auto-rejects.',
      version: 1,
      artifact: {
        artifact_id: 'art_mock_dialogue',
        url: `/api/v1/episodes/${episodeId}/artifacts/art_mock_dialogue/content`,
        path: `D:/TelaStudio/projects/ollie/episodes/${episodeId}/out/dialogue_check_v1.json`,
        sha256: '6'.repeat(64),
        size_bytes: 768,
        version: 1,
      },
    };
  }

  async deliverEpisode(episodeId: string, body: DeliverBody): Promise<DeliverOut> {
    await delay(180);
    const file = (key: string, placeholder = false): DeliverableFileOut => ({
      path: `D:/TelaStudio/projects/ollie/episodes/${episodeId}/out/delivery/v1/${key}`,
      relative: key,
      sha256: '8'.repeat(64),
      size_bytes: 2048,
      placeholder,
      artifact_id: `art_mock_${key.replace(/\W+/g, '_')}`,
      url: `/api/v1/episodes/${episodeId}/artifacts/art_mock_${key.replace(/\W+/g, '_')}/content`,
    });
    return {
      delivery_id: 'dlv_mock_1',
      episode_id: episodeId,
      series_id: 'ollie',
      version: 1,
      idempotent_replay: false,
      created_at: new Date().toISOString(),
      created_by: 'mock-agent',
      audio_policy: 'native',
      cut: { id: body.cut_id ?? 'cut_mock_ep07_v1', version: 2, status: 'frozen' },
      gates: [
        { gate: 'cut_frozen', passed: true, detail: {} },
        { gate: 'tracks_fresh', passed: true, detail: {} },
        { gate: 'q3_review', passed: true, detail: {} },
        { gate: 'audio_license', passed: true, detail: {} },
      ],
      review: {},
      license: { passed: true, violations: [] },
      subtitles: { cues: 2 },
      deliverables: {
        full_subs: { ...file(`${episodeId}_full_subs.mp4`, true), artifact_id: 'art_mock_full_subs', url: `/api/v1/episodes/${episodeId}/artifacts/art_mock_full_subs/content` },
        full_nosubs: { ...file(`${episodeId}_full_nosubs.mp4`, true), artifact_id: 'art_mock_full_nosubs', url: `/api/v1/episodes/${episodeId}/artifacts/art_mock_full_nosubs/content` },
        srt: file(`${episodeId}.srt`),
        ass: file(`${episodeId}.ass`),
        audit_report: file(`${episodeId}_audit_report.json`),
        manifest: file(`${episodeId}_delivery_manifest.json`),
        checksums: file(`${episodeId}_checksums.json`),
        stems: [],
      },
      checksums: { algorithm: 'sha256', files: {} },
      manifest: { delivery_id: 'dlv_mock_1' },
      audit_report: { episode_id: episodeId },
      events: [{ type: 'episode.delivered', cursor: 1 }],
    };
  }

  async resolveExport(
    episodeId: string,
    format: 'fcpxml' | 'edl',
    options?: { force?: boolean; cutId?: string },
  ): Promise<ResolveExportOut> {
    await delay(140);
    const cutId = options?.cutId ?? 'cut_mock_ep07_v1';
    return {
      episode_id: episodeId,
      series_id: 'ollie',
      cut_id: cutId,
      cut_version: 1,
      format,
      version: 1,
      cached: false,
      path: `D:/TelaStudio/projects/ollie/episodes/${episodeId}/out/resolve/${episodeId}_${format}.${format === 'fcpxml' ? 'fcpxml' : 'edl'}`,
      url: `/api/v1/episodes/${episodeId}/artifacts/art_mock_${format}/content`,
      sha256: '3'.repeat(64),
      size_bytes: 4096,
      content: format === 'fcpxml' ? '<?xml version="1.0"?><fcpxml version="1.10"><!-- mock --></fcpxml>' : 'TITLE: EP07_CUT_MOCK\nFCM: NON-DROP FRAME\n',
      validation: { passed: true, format, checks: [{ name: 'mock_validation', passed: true }] },
      relink: { artifact_id: 'art_mock_relink', url: `/api/v1/episodes/${episodeId}/artifacts/art_mock_relink/content`, path: null, sha256: null, media: [], missing: 0 },
      checksum_manifest: { artifact_id: 'art_mock_checksums', url: `/api/v1/episodes/${episodeId}/artifacts/art_mock_checksums/content`, path: null, sha256: null, algorithm: 'sha256', files: {} },
      timeline: {
        fps: 24,
        total_frames: 294,
        total_duration_sec: 12.25,
        clips: [{ name: 'EP07-01', path: 'D:/TelaStudio/projects/ollie/episodes/EP07/clips/clip01_v1.mp4', offset_frames: 0, effective_frames: 294 }],
        tracks: [{ track_type: 'native', asset_id: 'native_ep07_v1', version: 1, path: '' }],
      },
      resolve_bridge: {
        status: 'available_needs_resolve',
        note: 'Resolve Bridge script is implemented; DaVinci Resolve is not installed/configured on this host.',
        script: 'scripts/resolve/resolve_bridge.py',
        script_exists: true,
        installed: false,
        install_dir: null,
        verified: false,
        last_receipt: null,
      },
      generated_at: new Date().toISOString(),
    };
  }

  async listArtifacts(episodeId: string, kind?: string): Promise<ArtifactListOut> {
    await delay(20);
    const all = [
      mockArtifact(episodeId, 'art_mock_srt', 'srt', 1),
      mockArtifact(episodeId, 'art_mock_fcpxml', 'fcpxml', 1),
    ];
    const artifacts = kind ? all.filter((item) => item.kind === kind) : all;
    return { episode_id: episodeId, count: artifacts.length, artifacts };
  }

  async getArtifact(episodeId: string, artifactId: string): Promise<ArtifactOut> {
    await delay(20);
    return mockArtifact(episodeId, artifactId, 'srt', 1);
  }

  async getArtifactContent(episodeId: string, artifactId: string): Promise<string> {
    await delay(20);
    return `（mock）artifact ${artifactId} @ ${episodeId} 無真實檔案內容`;
  }

  /* 音樂與音效 */

  async generateMusic(body: MusicGenerateBody): Promise<AudioGenerationOut> {
    await delay(160);
    return mockAudioGeneration('musicgen_mock_1', 'music', body);
  }

  async generateSfx(body: SfxGenerateBody): Promise<AudioGenerationOut> {
    await delay(160);
    return mockAudioGeneration('sfxgen_mock_1', 'sfx', body);
  }

  async getAudioGeneration(generationId: string): Promise<AudioGenerationOut> {
    await delay(20);
    return mockAudioGeneration(generationId, 'music', { prompt: 'mock generation lookup' });
  }

  async listAudioTracks(filters: { type?: string; episode?: string; license_status?: string } = {}): Promise<AudioAssetOut[]> {
    await delay(20);
    const assets = [
      mockAudioAsset('music_colors_v2', 'music', { version: 2, episode_id: filters.episode ?? 'EP07' }),
      mockAudioAsset('sfx_garden_v1', 'sfx', { license_status: 'verified', deliverable: true, delivery_reasons: [], episode_id: filters.episode ?? 'EP07' }),
    ];
    return assets.filter((asset) => {
      if (filters.type && asset.type !== filters.type) return false;
      if (filters.license_status && asset.license_status !== filters.license_status) return false;
      return true;
    });
  }

  async listMusicLibrary(filters: { episode?: string; license_status?: string } = {}): Promise<AudioAssetOut[]> {
    await delay(20);
    return [
      mockAudioAsset('music_colors_v2', 'music', { version: 2, episode_id: filters.episode ?? 'EP07' }),
      mockAudioAsset('music_jingle_v1', 'music', { license_status: 'verified', deliverable: true, delivery_reasons: [], episode_id: null, duration_sec: 8 }),
    ].filter((asset) => (filters.license_status ? asset.license_status === filters.license_status : true));
  }

  async selectEpisodeMusic(episodeId: string, body: MusicSelectBody): Promise<MusicSelectOut> {
    await delay(140);
    const asset = mockAudioAsset(body.asset_id, body.track_type ?? 'music');
    return {
      id: 'sel_mock_1',
      episode_id: episodeId,
      asset_id: body.asset_id,
      track_type: body.track_type ?? 'music',
      cut_id: 'cut_mock_ep07_v1',
      cut_version: 2,
      cut_status: 'draft',
      tracks: [...mockTracks().filter((t) => t.type !== (body.track_type ?? 'music')), { type: body.track_type ?? 'music', asset_id: asset.id, version: asset.version, path: asset.path, meta: { license_status: asset.license_status } }],
      previous_tracks: mockTracks(),
      license_status: asset.license_status,
      deliverable: asset.deliverable,
      delivery_reasons: asset.delivery_reasons,
      warnings: asset.deliverable ? [] : asset.delivery_reasons,
      created_by: 'mock-agent',
      created_at: new Date().toISOString(),
    };
  }

  async getAudioDeliveryGate(params: {
    episode_id?: string;
    asset_id?: string[];
    informative?: boolean;
  }): Promise<AudioDeliveryGateOut> {
    await delay(60);
    const report: AudioDeliveryGateOut = {
      ok: false,
      episode_id: params.episode_id ?? null,
      checked: 1,
      allowed: [],
      blocked: [{ asset_id: 'music_colors_v2', reasons: ['license_unverified'] }],
    };
    if (!report.ok && !params.informative) {
      throw new ApiError(409, 'delivery_blocked', 'delivery blocked', { details: { ...report } });
    }
    return report;
  }

  async getDialogueStrategy(body: DialogueStrategyBody): Promise<DialogueStrategyOut> {
    await delay(60);
    const retries = body.retries ?? 0;
    const replace = Boolean(body.whisper_issues) && retries >= 2;
    return {
      audio_policy: body.audio_policy ?? 'native',
      default_policy: 'native',
      retries,
      min_retries_before_replace: 2,
      should_replace: replace,
      recommended_action: replace ? 'replace_with_tts_or_external_dub' : 'keep_native_audio',
      tela_audio_args: ['--audio', 'generate'],
      reason: 'native audio preferred; replacement only after >=2 retries and a Whisper dialogue-check failure',
    };
  }

  /* 生圖（本地 ComfyUI：Krea2 白玉 AIO 文生圖） */

  async getComfyUIStatus(): Promise<ComfyUIStatusOut> {
    await delay(30);
    return mockComfyStatus();
  }

  async listImagePresets(): Promise<ImagePresetsOut> {
    await delay(20);
    return { count: 1, presets: [mockComfyPreset()] };
  }

  async generateImage(body: ImageGenerateBody): Promise<ImageJobOut> {
    await delay(120);
    this.imageJobCounter += 1;
    const preset = mockComfyPreset();
    const defaults = preset.defaults;
    const width = body.width ?? defaults.width ?? 1088;
    const height = body.height ?? defaults.height ?? 1920;
    const resolutionId = body.width && body.height ? 'custom' : (body.resolution ?? defaults.resolution ?? 'portrait_9_16');
    const resolution = preset.resolutions.find((item) => item.id === resolutionId);
    const effectiveWidth = body.width ?? resolution?.width ?? width;
    const effectiveHeight = body.height ?? resolution?.height ?? height;
    const upscaleDefaults = (defaults.upscale ?? {}) as Record<string, unknown>;
    const upscaleOverride = (body.upscale ?? {}) as Record<string, unknown>;
    const upscale: Record<string, unknown> = {
      ...upscaleDefaults,
      ...upscaleOverride,
      enabled: Boolean(upscaleOverride.enabled ?? upscaleDefaults.enabled ?? false),
    };
    if (upscale.enabled) {
      const explicitResolution = body.upscale?.resolution ?? null;
      const scale = body.upscale?.scale ?? null;
      const target =
        scale != null
          ? Math.round(Math.max(effectiveWidth, effectiveHeight) * scale)
          : (explicitResolution ?? Number(upscale.resolution ?? 2160));
      upscale.resolution = target;
      upscale.effective_scale = Math.round((target / Math.max(effectiveWidth, effectiveHeight)) * 1000) / 1000;
    }
    const postDefaults = (defaults.postprocess ?? {}) as Record<string, unknown>;
    const postOverride = (body.postprocess ?? {}) as Record<string, unknown>;
    const postprocess: Record<string, unknown> = {
      ...postDefaults,
      ...postOverride,
      enabled: Boolean(postOverride.enabled ?? postDefaults.enabled ?? false),
    };
    const seed = body.seed ?? Math.floor(Math.random() * 4_294_967_295);
    const loraName = body.lora_name === undefined ? (defaults.lora_name ?? null) : (body.lora_name || null);
    const loraWeight = body.lora_weight ?? defaults.lora_weight ?? 1.0;
    const job: ImageJobOut = {
      id: `imggen_mock_${this.imageJobCounter}`,
      kind: 'image',
      status: 'submitted',
      preset: body.preset ?? preset.id,
      workflow: preset.workflow ?? preset.id,
      comfy_prompt_id: `mock-pid-${this.imageJobCounter}`,
      model: body.checkpoint ?? defaults.checkpoint ?? null,
      checkpoint: body.checkpoint ?? defaults.checkpoint ?? null,
      lora: loraName ? { name: loraName, weight: loraWeight } : null,
      lora_name: loraName,
      lora_weight: loraName ? loraWeight : null,
      prompt: body.prompt,
      positive_prompt: body.prompt,
      negative_prompt: body.negative_prompt ?? defaults.negative_prompt ?? '',
      width: effectiveWidth,
      height: effectiveHeight,
      steps: body.steps ?? defaults.steps ?? 8,
      cfg: body.cfg ?? defaults.cfg ?? 1,
      sampler: body.sampler ?? defaults.sampler ?? 'euler',
      scheduler: body.scheduler ?? defaults.scheduler ?? 'simple',
      seed,
      batch_size: body.batch_size ?? defaults.batch_size ?? 1,
      resolution: resolutionId,
      upscale,
      postprocess,
      params: {
        resolution: resolutionId,
        upscale,
        postprocess,
      },
      request: body as unknown as Record<string, unknown>,
      workflow_api: {},
      workflow_node_count: 0,
      images: [],
      image_urls: [],
      duration_ms: null,
      submit_ms: 12,
      created_by: 'mock',
      created_at: MOCK_TS,
      started_at: MOCK_TS,
      updated_at: MOCK_TS,
      finished_at: null,
      error: null,
      result: {},
    };
    this.imageJobs.unshift(job);
    return { ...job };
  }

  async getImageJob(jobId: string): Promise<ImageJobOut> {
    await delay(50);
    const job = this.imageJobs.find((item) => item.id === jobId);
    if (!job) {
      throw new ApiError(404, 'not_found', `找不到生圖任務 ${jobId}`);
    }
    if (job.status !== 'completed' && job.status !== 'failed') {
      const assetId = `img_mock_${job.id}`;
      job.status = 'completed';
      job.duration_ms = 1234;
      job.finished_at = MOCK_TS;
      job.updated_at = MOCK_TS;
      const artifact: ImageArtifactOut = {
        index: 0,
        filename: `${job.id}_00001_.png`,
        comfy_filename: `${job.id}_00001_.png`,
        subfolder: 'Tela/mock',
        type: 'output',
        node_id: '85',
        asset_id: assetId,
        artifact_id: assetId,
        content_url: `/api/v1/library/assets/${assetId}/content`,
        thumb_url: `/api/v1/library/assets/${assetId}/thumb`,
        content_type: 'image/png',
        size_bytes: 20480,
        sha256: 'b'.repeat(64),
        width: job.width,
        height: job.height,
        path: `library/images/comfyui/${assetId}.png`,
      };
      job.images = [artifact];
      job.image_urls = [artifact.content_url];
      if (!this.libraryAssets.some((item) => item.id === assetId)) {
        this.libraryAssets.unshift(mockComfyImageAsset(assetId, job));
      }
    }
    return { ...job };
  }

  async cancelImageJob(jobId: string): Promise<ImageJobOut> {
    await delay(40);
    const job = this.imageJobs.find((item) => item.id === jobId);
    if (!job) {
      throw new ApiError(404, 'not_found', `找不到生圖任務 ${jobId}`);
    }
    if (job.status === 'cancelled') return { ...job };
    if (job.status === 'completed' || job.status === 'failed') {
      throw new ApiError(409, 'job_not_cancellable', `生圖任務已結束（${job.status}）`, {
        details: { job_id: jobId, status: job.status },
      });
    }
    job.status = 'cancelled';
    job.error = {
      code: 'cancelled',
      message: 'Cancelled by user',
      details: { method: 'queue_delete', prompt_id: job.comfy_prompt_id, cancelled_by: 'mock' },
    };
    job.finished_at = MOCK_TS;
    job.updated_at = MOCK_TS;
    job.duration_ms = 100;
    return { ...job };
  }

  async listImageHistory(filters: { limit?: number; status?: string } = {}): Promise<ImageHistoryOut> {
    await delay(20);
    let jobs = this.imageJobs.map((job) => ({ ...job }));
    if (filters.status) jobs = jobs.filter((job) => job.status === filters.status);
    if (filters.limit) jobs = jobs.slice(0, filters.limit);
    return { count: jobs.length, jobs };
  }

  /* ComfyUI 視頻生成（SingularityV3；mock） */

  async getComfyVideoStatus(): Promise<ComfyVideoStatusOut> {
    await delay(30);
    return mockComfyVideoStatus();
  }

  async listComfyVideoTemplates(): Promise<ComfyVideoTemplatesOut> {
    await delay(20);
    return mockComfyVideoTemplates();
  }

  async createComfyVideoJob(body: ComfyVideoJobBody): Promise<ComfyVideoJobOut> {
    await delay(100);
    const prompt = String(body.prompt ?? '').trim();
    const segmentPrompts = Array.isArray(body.segment_prompts)
      ? body.segment_prompts.map((item) => String(item ?? '').trim())
      : null;
    if (!prompt && !(segmentPrompts && segmentPrompts.length > 0)) {
      throw new ApiError(422, 'invalid_input', 'prompt 或 segment_prompts 必填', {
        details: { fields: ['prompt'] },
      });
    }
    if (!body.input_image && !body.input_image_name) {
      throw new ApiError(422, 'invalid_input', 'input_image 必填', {
        details: { fields: ['input_image'], reason: 'input_image_required' },
      });
    }
    const status = mockComfyVideoStatus();
    const defaults = status.defaults;
    const segmentCount = Number(body.segment_count ?? defaults.segment_count ?? 2);
    const resolutions = status.resolutions ?? [];
    const resolutionId = body.width && body.height ? 'custom' : String(body.resolution ?? defaults.resolution ?? 'landscape_16_9');
    const resolution = resolutions.find((item) => item.id === resolutionId);
    const width = Number(body.width ?? resolution?.width ?? defaults.width ?? 1920);
    const height = Number(body.height ?? resolution?.height ?? defaults.height ?? 1088);
    const prompts = segmentPrompts
      ? segmentPrompts
      : Array.from({ length: segmentCount }, () => prompt);
    this.comfyVideoJobCounter += 1;
    const id = `cvid_mock_${this.comfyVideoJobCounter}`;
    const segmentRanges =
      segmentCount === 2
        ? [
            { start_frame: 0, end_frame: 192 },
            { start_frame: 187, end_frame: 396 },
          ]
        : [{ start_frame: 0, end_frame: Math.max(1, Math.round(396 / Math.max(1, segmentCount)) * segmentCount) }];
    const params: Record<string, unknown> = {
      template: body.template ?? 'singularityv3',
      unet_name: body.unet_name ?? MOCK_COMFY_VIDEO_UNET,
      clip_name: body.clip_name ?? MOCK_COMFY_VIDEO_CLIP,
      video_vae: body.video_vae ?? MOCK_COMFY_VIDEO_VEV,
      audio_vae: body.audio_vae ?? MOCK_COMFY_VIDEO_AVAE,
      steps: Number(body.steps ?? defaults.steps ?? 8),
      denoise: Number(body.denoise ?? defaults.denoise ?? 1),
      scheduler: body.scheduler ?? defaults.scheduler ?? 'simple',
      sampler: body.sampler ?? defaults.sampler ?? 'euler',
      seed: body.seed == null ? 424242 : Number(body.seed),
      fps: Number(body.fps ?? defaults.fps ?? 24),
      width,
      height,
      resolution: resolutionId,
      segment_count: segmentCount,
      segments: segmentRanges,
      prompts,
      second_pass: body.second_pass ?? defaults.second_pass ?? true,
      second_pass_model: body.second_pass_model ?? defaults.second_pass_model ?? MOCK_COMFY_VIDEO_UPSCALER,
      second_pass_high_steps: Number(body.second_pass_high_steps ?? defaults.second_pass_high_steps ?? 2),
      filename_prefix: body.filename_prefix ?? defaults.filename_prefix ?? 'video/SingularityV3',
    };
    const job: ComfyVideoJobOut = {
      id,
      kind: 'comfyui_video',
      status: 'submitted',
      template: body.template ?? 'singularityv3',
      comfy_prompt_id: `mock-cvpid-${this.comfyVideoJobCounter}`,
      model: String(params.unet_name),
      unet_name: String(params.unet_name),
      seed: Number(params.seed),
      width,
      height,
      segments: segmentCount,
      fps: Number(params.fps),
      duration_seconds: 16.5,
      prompt: prompt || prompts[0] || '',
      prompts,
      segment_ranges: segmentRanges,
      steps: Number(params.steps),
      denoise: Number(params.denoise),
      scheduler: String(params.scheduler),
      sampler: String(params.sampler),
      second_pass: Boolean(params.second_pass),
      second_pass_model: String(params.second_pass_model),
      second_pass_high_steps: Number(params.second_pass_high_steps),
      input_image_asset_id: body.input_image ?? null,
      input_image_name: body.input_image_name ?? null,
      params,
      request: body as unknown as Record<string, unknown>,
      progress: { stage: 'submitted', percent: 0, message: '已提交 ComfyUI，等待执行', updated_at: MOCK_TS },
      output: null,
      workflow_node_count: 9,
      duration_ms: null,
      submit_ms: 12,
      gpu_lease_id: `gl_mock_${this.comfyVideoJobCounter}`,
      cancel_requested: false,
      created_by: 'mock',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
      submitted_at: MOCK_TS,
      finished_at: null,
      error: null,
      result: {},
    };
    this.comfyVideoJobs.unshift(job);
    return { ...job };
  }

  async getComfyVideoJob(jobId: string): Promise<ComfyVideoJobOut> {
    await delay(60);
    const job = this.comfyVideoJobs.find((item) => item.id === jobId);
    if (!job) {
      throw new ApiError(404, 'not_found', `找不到 ComfyUI 視頻任務 ${jobId}`);
    }
    if (job.status !== 'completed' && job.status !== 'failed' && job.status !== 'cancelled') {
      const videoId = `vid_mock_${job.id}`;
      const thumbId = `vthumb_mock_${job.id}`;
      const filename = `${job.id}_00001_.mp4`;
      job.status = 'completed';
      job.duration_ms = 1190000;
      job.finished_at = MOCK_TS;
      job.updated_at = MOCK_TS;
      job.progress = { stage: 'completed', percent: 100, message: '完成', updated_at: MOCK_TS };
      job.output = {
        asset_id: videoId,
        artifact_id: videoId,
        filename,
        content_url: `/api/v1/library/assets/${videoId}/content`,
        thumb_url: `/api/v1/library/assets/${videoId}/thumb`,
        content_type: 'video/mp4',
        size_bytes: 25339625,
        sha256: 'f'.repeat(64),
        path: `library/videos/comfyui_video/${videoId}.mp4`,
        mp4_path: `library/videos/comfyui_video/${videoId}.mp4`,
        video_url: `/api/v1/library/assets/${videoId}/content`,
        thumbnail_asset_id: thumbId,
        thumbnail_url: `/api/v1/library/assets/${thumbId}/content`,
        thumbnail_path: `library/images/comfyui_video/${thumbId}.png`,
        width: job.width,
        height: job.height,
        fps: job.fps,
        frame_count: 396,
        duration_ms: 16500,
        has_audio: true,
        comfy_filename: filename,
        subfolder: 'video',
        type: 'output',
        node_id: '29',
      };
      if (!this.libraryAssets.some((item) => item.id === videoId)) {
        this.libraryAssets.unshift(mockComfyVideoAsset(videoId, job, 'video'));
      }
      if (!this.libraryAssets.some((item) => item.id === thumbId)) {
        this.libraryAssets.unshift(mockComfyVideoAsset(thumbId, job, 'thumb'));
      }
    }
    return { ...job };
  }

  async cancelComfyVideoJob(jobId: string): Promise<ComfyVideoJobOut> {
    await delay(40);
    const job = this.comfyVideoJobs.find((item) => item.id === jobId);
    if (!job) {
      throw new ApiError(404, 'not_found', `找不到 ComfyUI 視頻任務 ${jobId}`);
    }
    if (job.status === 'cancelled') return { ...job };
    if (job.status === 'completed' || job.status === 'failed') {
      throw new ApiError(409, 'job_not_cancellable', `視頻任務已結束（${job.status}）`, {
        details: { job_id: jobId, job_status: job.status },
      });
    }
    job.status = 'cancelled';
    job.cancel_requested = true;
    job.error = {
      code: 'cancelled',
      message: 'Cancelled by user',
      details: { method: 'interrupt', prompt_id: job.comfy_prompt_id, cancelled_by: 'mock' },
    };
    job.progress = { ...job.progress, stage: 'cancelled', message: '已取消', updated_at: MOCK_TS };
    job.finished_at = MOCK_TS;
    job.updated_at = MOCK_TS;
    job.duration_ms = 100;
    return { ...job };
  }

  async listComfyVideoHistory(filters: { limit?: number; status?: string } = {}): Promise<ComfyVideoHistoryOut> {
    await delay(20);
    let jobs = this.comfyVideoJobs.map((job) => ({ ...job }));
    if (filters.status) jobs = jobs.filter((job) => job.status === filters.status);
    if (filters.limit) jobs = jobs.slice(0, filters.limit);
    return { count: jobs.length, jobs };
  }

  /* 影片換臉 / 換人（mock） */

  async getFaceSwapStatus(): Promise<FaceSwapStatusOut> {
    await delay(30);
    return mockFaceSwapStatus();
  }

  async createFaceSwapJob(body: FaceSwapJobBody): Promise<FaceSwapJobOut> {
    await delay(100);
    if (body.mode === 'replace') {
      throw new ApiError(501, 'mode_not_implemented', '換人（person_replace）為預留接口，本版請用修臉或換臉');
    }
    if (!body.source_video) {
      throw new ApiError(422, 'invalid_input', 'source_video 必填', { details: { fields: ['source_video'] } });
    }
    if ((body.mode === 'swap' || body.mode === 'character_swap') && !body.reference_image) {
      throw new ApiError(422, 'invalid_input', '換臉需要上傳參考臉圖', { details: { fields: ['reference_image'] } });
    }
    if (body.mode === 'character_swap' && !body.details?.trim() && !body.prompt?.trim() && !body.auto_details) {
      throw new ApiError(422, 'invalid_input', '角色替換需要 details（目標外觀描述）', { details: { fields: ['details'] } });
    }
    this.faceSwapJobCounter += 1;
    const source = this.libraryAssets.find((item) => item.id === body.source_video);
    const mode = body.mode;
    const denoise = body.denoise ?? (mode === 'character_swap' ? 1.0 : mode === 'swap' ? 0.32 : 0.18);
    const cuts = Array.isArray(body.cuts) ? body.cuts.filter((item) => Number.isFinite(item) && item > 0).sort((a, b) => a - b) : [];
    const job: FaceSwapJobOut = {
      id: `fswap_mock_${this.faceSwapJobCounter}`,
      kind: 'face_swap',
      status: 'queued',
      mode,
      source_asset_id: body.source_video,
      source_filename: source?.filename ?? 'source.mp4',
      reference_asset_id: body.reference_image ?? null,
      reference_source: body.reference_image ? 'uploaded' : mode === 'refine' ? 'self' : null,
      cuts,
      cuts_method: cuts.length ? 'manual' : body.auto_shot_split === false ? 'single_shot' : 'pyscenedetect',
      params: {
        mode,
        denoise,
        steps: body.steps ?? (mode === 'character_swap' ? 6 : 8),
        seed: body.seed ?? 42,
        canvas: body.canvas ?? 512,
        crop_factor: body.crop_factor ?? 2.5,
        feather: body.feather ?? 24,
        mask_dilation: body.mask_dilation ?? 24,
        face_select: body.face_select ?? 'largest_face',
        face_select_index: body.face_select_index ?? 0,
        shot_options: body.shot_options ?? [],
        consent_confirmed: Boolean(body.consent_confirmed),
        auto_shot_split: body.auto_shot_split !== false,
        cuts: cuts.length ? cuts : null,
      },
      request: body as unknown as Record<string, unknown>,
      video: { width: 1376, height: 768, fps: 24, frame_count: 105, duration_ms: 4375, has_audio: true },
      shots: [],
      progress: { stage: 'queued', percent: 0, shot_index: 0, shot_total: 0, current_shot: null, message: '排隊中', updated_at: MOCK_TS },
      output: null,
      comparisons: [],
      artifacts: [],
      qa: null,
      result: {},
      comfy_prompt_id: `mock-face-pid-${this.faceSwapJobCounter}`,
      cancel_requested: false,
      created_by: 'mock',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
      started_at: null,
      finished_at: null,
      duration_ms: null,
      error: null,
    };
    this.faceSwapJobs.unshift(job);
    return { ...job };
  }

  async getFaceSwapJob(jobId: string): Promise<FaceSwapJobOut> {
    await delay(50);
    const job = this.faceSwapJobs.find((item) => item.id === jobId);
    if (!job) throw new ApiError(404, 'not_found', `找不到換臉任務 ${jobId}`);
    if (['queued', 'analyzing', 'rendering', 'composing', 'qa'].includes(job.status)) {
      completeMockFaceSwapJob(job, this.libraryAssets);
    }
    return { ...job };
  }

  async cancelFaceSwapJob(jobId: string): Promise<FaceSwapJobOut> {
    await delay(40);
    const job = this.faceSwapJobs.find((item) => item.id === jobId);
    if (!job) throw new ApiError(404, 'not_found', `找不到換臉任務 ${jobId}`);
    if (job.status === 'cancelled') return { ...job };
    if (['completed', 'failed'].includes(job.status)) {
      throw new ApiError(409, 'job_not_cancellable', `換臉任務已結束（${job.status}）`, {
        details: { job_id: jobId, status: job.status },
      });
    }
    job.status = 'cancelled';
    job.cancel_requested = true;
    job.error = { code: 'cancelled', message: 'Cancelled by user', details: { cancelled_by: 'mock' } };
    job.finished_at = MOCK_TS;
    job.updated_at = MOCK_TS;
    return { ...job };
  }

  async listFaceSwapHistory(filters: { limit?: number; status?: string } = {}): Promise<FaceSwapHistoryOut> {
    await delay(20);
    let jobs = this.faceSwapJobs.map((job) => ({ ...job }));
    if (filters.status) jobs = jobs.filter((job) => job.status === filters.status);
    if (filters.limit) jobs = jobs.slice(0, filters.limit);
    return { count: jobs.length, jobs };
  }

  /* 配音與聲音 / 審批 */

  async listVoices(filters: { status?: string; language?: string; role?: string } = {}): Promise<VoiceOut[]> {
    await delay(20);
    const voices = [
      mockVoice('voice_mock_1'),
      mockVoice('voice_mock_2', {
        name: 'Pinch 聲音卡（缺同意）',
        role: 'pinch',
        status: 'draft',
        consent: { hash: null, scope: [], signed_at: null, expires_at: null, revoked_at: null },
        consent_valid: {
          dubbing: { valid: false, reasons: ['voice_consent_missing', 'voice_consent_expiry_required'] },
          clone: { valid: false, reasons: ['voice_consent_missing', 'voice_consent_expiry_required'] },
        },
      }),
    ].map((voice) => ({ ...voice, ...(this.voiceOverrides.get(voice.id) ?? {}) }));
    return voices.filter((voice) => {
      if (filters.status && voice.status !== filters.status) return false;
      if (filters.language && voice.language !== filters.language) return false;
      if (filters.role && voice.role !== filters.role) return false;
      return true;
    });
  }

  async getVoice(voiceId: string): Promise<VoiceOut> {
    await delay(20);
    if (voiceId === 'voice_missing') this.fail(404, 'not_found', `找不到聲音卡 ${voiceId}`);
    return mockVoice(voiceId, this.voiceOverrides.get(voiceId));
  }

  async createVoice(body: VoiceCreateBody): Promise<VoiceOut> {
    await delay(140);
    const hasConsent = Boolean(body.consent_hash);
    return mockVoice(`voice_mock_${Date.now().toString(36)}`, {
      name: body.name,
      role: body.role ?? null,
      language: body.language ?? 'en',
      description: body.description ?? null,
      style: body.style ?? null,
      ref_audio_path: body.ref_audio_path ?? null,
      status: hasConsent ? 'active' : 'draft',
      consent: {
        hash: body.consent_hash ?? null,
        scope: body.consent_scope ?? [],
        signed_at: hasConsent ? body.consent_signed_at ?? MOCK_TS : null,
        expires_at: body.expires_at ?? null,
        revoked_at: null,
      },
    });
  }

  async designVoice(body: VoiceDesignBody): Promise<VoiceDesignOut> {
    await delay(160);
    const voice = mockVoice('voice_mock_design', {
      name: body.name,
      role: body.role ?? null,
      language: body.language ?? 'en',
      description: body.description,
      style: body.style ?? null,
      status: 'designed',
      provider: 'fake-voice-design',
      model: 'voice-design-fake',
      consent: { hash: null, scope: [], signed_at: null, expires_at: null, revoked_at: null },
      consent_valid: {
        dubbing: { valid: false, reasons: ['voice_consent_missing', 'voice_consent_expiry_required'] },
        clone: { valid: false, reasons: ['voice_consent_missing', 'voice_consent_expiry_required'] },
      },
    });
    return { voice, design: { ...body, provider: 'fake-voice-design', model: 'voice-design-fake' } };
  }

  async cloneVoice(voiceId: string, body: VoiceCloneBody): Promise<VoiceCloneOut> {
    await delay(140);
    if (voiceId === 'voice_mock_2') {
      this.fail(409, 'voice_consent_missing', '聲音卡缺少有效 clone 同意');
    }
    const voice = mockVoice(voiceId);
    if (!voice.consent_valid.clone.valid) {
      this.fail(409, 'voice_consent_missing', '聲音卡缺少有效 clone 同意');
    }
    const approval = mockApproval('apr_mock_clone', { target: voiceId, payload: { voice_id: voiceId, patch: { ...body } } });
    return { status: 'pending_approval', approval_id: approval.id, approval, voice };
  }

  async revokeVoice(voiceId: string, body?: VoiceRevokeBody): Promise<VoiceRevokeOut> {
    await delay(140);
    const voice = mockVoice(voiceId, {
      status: 'revoked',
      consent: {
        hash: 'consent_mock_hash_12345678',
        scope: ['dubbing', 'clone'],
        signed_at: MOCK_TS,
        expires_at: '2027-12-31',
        revoked_at: new Date().toISOString(),
      },
      consent_valid: {
        dubbing: { valid: false, reasons: ['voice_consent_revoked'] },
        clone: { valid: false, reasons: ['voice_consent_revoked'] },
      },
    });
    void body;
    return {
      voice,
      revoked_at: new Date().toISOString(),
      cascade: { dubbing_jobs: ['dub_mock_1'], audio_assets: ['dub_mock_asset'], rejected_approvals: ['apr_mock_clone'] },
      event: 'voice.consent_revoked',
    };
  }

  async listApprovals(filters: { status?: string; type?: string } = {}): Promise<ApprovalOut[]> {
    await delay(20);
    const approvals = [
      mockApproval('apr_mock_1', { type: 'voice_clone', target: 'voice_mock_1' }),
      mockApproval('apr_mock_2', { type: 'external_export', target: 'skill_mock_1', status: 'approved', decided_by: 'admin', decided_at: MOCK_TS }),
    ];
    return approvals.filter((approval) => {
      if (filters.status && approval.status !== filters.status) return false;
      if (filters.type && approval.type !== filters.type) return false;
      return true;
    });
  }

  async getApproval(approvalId: string): Promise<ApprovalOut> {
    await delay(20);
    return mockApproval(approvalId);
  }

  async createApproval(body: ApprovalCreateBody): Promise<ApprovalOut> {
    await delay(100);
    return mockApproval(`apr_mock_${Date.now().toString(36)}`, {
      type: body.type,
      target: body.target,
      payload: body.payload ?? {},
    });
  }

  async approveApproval(approvalId: string): Promise<ApprovalDecisionOut> {
    await delay(120);
    const approval = mockApproval(approvalId, {
      status: 'approved',
      decided_by: 'mock-admin',
      decided_at: new Date().toISOString(),
    });
    const out: ApprovalDecisionOut = { approval };
    if (approval.type === 'voice_clone') out.voice = mockVoice(approval.target, { clone_status: 'cloned' });
    return out;
  }

  async rejectApproval(approvalId: string, body?: ApprovalDecisionBody): Promise<ApprovalDecisionOut> {
    await delay(120);
    return {
      approval: mockApproval(approvalId, {
        status: 'rejected',
        decided_by: 'mock-admin',
        reason: body?.reason ?? null,
        decided_at: new Date().toISOString(),
      }),
    };
  }

  async createDubbingJob(body: DubbingJobBody): Promise<DubbingJobOut> {
    await delay(180);
    return mockDubbingJob('dub_mock_created', body.episode_id, {
      script_version: body.script_version,
      target_language: body.target_language,
      language: body.target_language,
      voice_map: body.voice_map,
      lip_sync: Boolean(body.lip_sync),
    });
  }

  async dubEpisode(episodeId: string, body: DubbingEpisodeBody): Promise<DubbingJobOut> {
    await delay(180);
    return mockDubbingJob('dub_mock_episode', episodeId, {
      script_version: body.script_version,
      target_language: body.target_language,
      language: body.target_language,
      voice_map: body.voice_map,
      lip_sync: Boolean(body.lip_sync),
    });
  }

  async getDubbingJob(jobId: string): Promise<DubbingJobOut> {
    await delay(20);
    return mockDubbingJob(jobId, 'EP07');
  }

  async cancelDubbingJob(jobId: string, body?: DubbingCancelBody): Promise<DubbingJobOut> {
    await delay(100);
    void body;
    return mockDubbingJob(jobId, 'EP07', { status: 'cancelled' });
  }

  async requestLipsync(_body?: Record<string, unknown>): Promise<unknown> {
    await delay(40);
    throw new ApiError(501, 'lipsync_planned', 'lipsync_planned', {
      details: { planned: true, milestone: 'P1', route: 'POST /api/v1/audio/lipsync' },
    });
  }

  /* 訓練 Skill 工坊 */

  async listTrainingDatasets(): Promise<TrainingDatasetOut[]> {
    await delay(20);
    return [mockDataset('ds_mock_1'), mockDataset('ds_mock_2', { status: 'frozen', manifest_hash: 'c'.repeat(64), item_count: 2, train_count: 1, val_count: 1, frozen_at: MOCK_TS })];
  }

  async createTrainingDataset(body: TrainingDatasetCreateBody): Promise<TrainingDatasetOut> {
    await delay(140);
    return mockDataset(`ds_mock_${Date.now().toString(36)}`, {
      name: body.name,
      series_id: body.series_id ?? null,
      kind: body.kind,
      type: body.kind,
      description: body.description ?? '',
      license: body.license ?? null,
      consent: body.consent ?? null,
    });
  }

  async getTrainingDataset(datasetId: string): Promise<TrainingDatasetOut> {
    await delay(20);
    return mockDataset(datasetId, {
      status: 'frozen',
      manifest_hash: 'c'.repeat(64),
      item_count: 1,
      train_count: 1,
      items: [mockDatasetItem(datasetId)],
    });
  }

  async addTrainingDatasetItem(datasetId: string, body: TrainingDatasetItemBody): Promise<TrainingDatasetItemOut> {
    await delay(120);
    return mockDatasetItem(datasetId, {
      source_type: body.source_type,
      source_id: body.source_id,
      source_review_id: body.source_review_id ?? null,
      split: body.split ?? (body.negative ? 'val' : 'train'),
      negative: Boolean(body.negative),
      caption: body.caption ?? null,
      tags: body.tags ?? [],
      path: body.path ?? null,
    });
  }

  async snapshotTrainingDataset(datasetId: string, body?: TrainingSnapshotBody): Promise<TrainingDatasetOut> {
    await delay(140);
    const manifest = {
      dataset_id: datasetId,
      manifest_hash: 'c'.repeat(64),
      item_count: 1,
      train_count: 1,
      val_count: 0,
      negative_count: 0,
      note: body?.note ?? null,
    };
    return mockDataset(datasetId, {
      status: 'frozen',
      manifest_hash: 'c'.repeat(64),
      manifest,
      item_count: 1,
      train_count: 1,
      frozen_at: new Date().toISOString(),
    });
  }

  async getTrainingDatasetManifest(datasetId: string): Promise<Record<string, unknown>> {
    await delay(20);
    return { dataset_id: datasetId, manifest_hash: 'c'.repeat(64), item_count: 1, items: [] };
  }

  async listTrainingJobs(filters: TrainingJobFilters = {}): Promise<TrainingJobOut[]> {
    await delay(20);
    const jobs = [mockTrainingJob('trj_mock_1')];
    return filters.status ? jobs.filter((job) => job.status === filters.status) : jobs;
  }

  async createTrainingJob(body: TrainingJobCreateBody): Promise<TrainingJobOut> {
    await delay(180);
    return mockTrainingJob(`trj_mock_${Date.now().toString(36)}`, {
      dataset_id: body.dataset_id,
      skill_type: body.skill_type ?? null,
      skill_name: body.skill_name ?? null,
      base_model: body.base_model ?? null,
      base_checkpoint: body.base_checkpoint ?? null,
      trainer_adapter: body.trainer_adapter ?? 'fake-trainer',
      config: { ...(body.config ?? {}) },
      priority: body.priority ?? 0,
      approval_status: body.require_approval ? 'pending' : 'not_required',
      approval_id: body.require_approval ? 'apr_mock_training' : null,
      status: body.auto_start === false ? 'queued' : 'succeeded',
      progress: body.auto_start === false ? 0 : 100,
    });
  }

  async getTrainingJob(jobId: string): Promise<TrainingJobOut> {
    await delay(20);
    return mockTrainingJob(jobId, { checkpoints: [mockCheckpoint(jobId)] });
  }

  async cancelTrainingJob(jobId: string, body?: TrainingJobCancelBody): Promise<TrainingJobOut> {
    await delay(100);
    void body;
    return mockTrainingJob(jobId, { status: 'cancelled', progress: 40 });
  }

  async retryTrainingJob(jobId: string, body?: TrainingJobRetryBody): Promise<TrainingJobOut> {
    await delay(120);
    return mockTrainingJob(jobId, {
      status: body?.auto_start === false ? 'queued' : 'succeeded',
      retry_count: 1,
      error: null,
      error_code: null,
    });
  }

  async evaluateTrainingJob(jobId: string, body?: TrainingEvalBody): Promise<TrainingEvalOut> {
    await delay(160);
    return mockEval(jobId, {
      skill_id: body?.skill_id ?? null,
      seed: body?.seed ?? 12345,
      baseline_metrics: body?.baseline_metrics ?? null,
      reviewer: body?.reviewer ?? 'mock-reviewer',
    });
  }

  async listTrainingCheckpoints(jobId: string): Promise<TrainingCheckpointOut[]> {
    await delay(20);
    return [mockCheckpoint(jobId)];
  }

  async listTrainingSkills(filters: TrainingSkillFilters = {}): Promise<TrainingSkillOut[]> {
    await delay(20);
    const skills = [
      mockSkill('skill_mock_1'),
      mockSkill('skill_mock_2', { name: 'ollie-firstframe-qwen', semver: '1.0.0', trigger_word: '3dsrx', status: 'promoted', promoted_by: 'admin', promoted_at: MOCK_TS }),
    ].map((skill) => ({ ...skill, ...(this.skillOverrides.get(skill.id) ?? {}) }));
    return skills.filter((skill) => {
      if (filters.status && skill.status !== filters.status) return false;
      if (filters.kind && skill.kind !== filters.kind) return false;
      if (filters.trigger_word && skill.trigger_word !== filters.trigger_word) return false;
      return true;
    });
  }

  async createTrainingSkill(body: TrainingSkillCreateBody): Promise<TrainingSkillOut> {
    await delay(140);
    return mockSkill(`skill_mock_${Date.now().toString(36)}`, {
      name: body.name,
      kind: body.kind ?? 'lora',
      base_model: body.base_model ?? null,
      training_job_id: body.training_job_id ?? null,
      job_id: body.training_job_id ?? null,
      dataset_id: body.dataset_id ?? null,
      semver: body.semver,
      trigger_word: body.trigger_word,
      recommended_strength: body.recommended_strength ?? 0.8,
      known_failures: Array.isArray(body.known_failures) ? body.known_failures : [],
      status: body.status ?? 'draft',
    });
  }

  async getTrainingSkill(skillId: string): Promise<TrainingSkillOut> {
    await delay(20);
    return mockSkill(skillId, this.skillOverrides.get(skillId));
  }

  async promoteTrainingSkill(skillId: string, body?: TrainingPromoteBody): Promise<TrainingSkillOut> {
    await delay(140);
    void body;
    return mockSkill(skillId, { status: 'promoted', promoted_by: 'mock-admin', promoted_at: new Date().toISOString(), version: 2 });
  }

  async bakeTrainingSkill(skillId: string, body?: TrainingBakeBody): Promise<TrainingBakeOut> {
    await delay(140);
    return mockBake(skillId, body?.quant ?? 'int4');
  }

  async retireTrainingSkill(skillId: string, body?: TrainingRetireBody): Promise<TrainingSkillOut> {
    await delay(120);
    return mockSkill(skillId, { status: 'retired', retired_at: new Date().toISOString(), retire_reason: body?.reason ?? null });
  }

  async exportTrainingSkill(skillId: string, approvalRequestId?: string): Promise<TrainingExportOut> {
    await delay(140);
    return {
      export_version: 1,
      export_id: 'exp_mock_1',
      generated_at: new Date().toISOString(),
      generated_by: 'mock',
      skill: mockSkill(skillId),
      dataset: { id: 'ds_mock_1', manifest_hash: 'c'.repeat(64) },
      training_job: null,
      artifacts: [],
      approval: approvalRequestId ? { ...mockApproval(approvalRequestId, { status: 'approved' }) } : null,
      external_gpu: { required: true, owner_approval_required: true },
      redactions: { secrets_removed: true },
      contains_secrets: false,
      approved: true,
    };
  }

  /* Admin / Assets / Audit（W3 admin_api，mock；不發 HTTP） */

  async listApiKeys(filters: { status?: string; agent?: string } = {}): Promise<ApiKeyOut[]> {
    await delay(20);
    return this.apiKeys
      .filter((key) => {
        if (filters.status && key.status !== filters.status) return false;
        if (filters.agent && key.agent_name !== filters.agent) return false;
        return true;
      })
      .map(cloneApiKey);
  }

  async createApiKey(body: ApiKeyCreateBody): Promise<ApiKeyCreateResult> {
    await delay(120);
    const agent = (body.agent ?? '').trim();
    if (!agent || agent.length > 120) {
      throw new ApiError(422, 'invalid_input', 'invalid_input', {
        details: { fields: [['body', 'agent']] },
      });
    }
    const scopes: string[] = [];
    for (const raw of body.scopes ?? []) {
      const scope = String(raw).trim();
      if (!MOCK_SCOPES.includes(scope as (typeof MOCK_SCOPES)[number])) {
        throw new ApiError(422, 'invalid_input', 'invalid_input', {
          details: { fields: [['body', 'scopes']] },
        });
      }
      if (!scopes.includes(scope)) scopes.push(scope);
    }
    if (scopes.length === 0) {
      throw new ApiError(422, 'invalid_input', 'invalid_input', {
        details: { fields: [['body', 'scopes']] },
      });
    }
    const rateLimit = body.rate_limit ?? 60;
    const dailyLimit = body.daily_write_limit ?? 1000;
    if (!Number.isFinite(rateLimit) || rateLimit < 0 || rateLimit > 1_000_000) {
      throw new ApiError(422, 'invalid_input', 'invalid_input', {
        details: { fields: [['body', 'rate_limit']] },
      });
    }
    if (!Number.isFinite(dailyLimit) || dailyLimit < 0 || dailyLimit > 10_000_000) {
      throw new ApiError(422, 'invalid_input', 'invalid_input', {
        details: { fields: [['body', 'daily_write_limit']] },
      });
    }
    const seriesScope = body.series_scope ?? null;
    if (seriesScope !== null && (!Array.isArray(seriesScope) || seriesScope.some((item) => typeof item !== 'string' || !item.trim()))) {
      throw new ApiError(422, 'invalid_input', 'invalid_input', {
        details: { fields: [['body', 'series_scope']] },
      });
    }
    const token = `tela_mock_${Math.random().toString(36).slice(2)}${Date.now().toString(36)}${'x'.repeat(12)}`;
    const keyId = `key_mock_${Date.now().toString(36)}`;
    const prefix = token.slice(0, 8);
    const name = (body.name ?? '').trim() || agent;
    const now = new Date().toISOString();
    const stored: ApiKeyOut = {
      id: keyId,
      name,
      agent,
      agent_name: agent,
      scopes,
      series_scope: seriesScope ? [...seriesScope] : null,
      rate_limit: rateLimit,
      daily_write_limit: dailyLimit,
      last_used_at: null,
      status: 'active',
      key_prefix: prefix,
      key_hint: `${prefix}…`,
      created_at: now,
      created_by: 'mock-admin',
      revoked_at: null,
      revoked_by: null,
    };
    this.apiKeys = [stored, ...this.apiKeys];
    this.appendMockAudit('api_key.created', keyId, {
      api_key_id: keyId,
      name,
      agent,
      scopes,
      series_scope: seriesScope,
      key_prefix: prefix,
      actor: 'mock-admin',
      created_by: 'mock-admin',
    });
    // 只有這個建立回應帶明文 token；內部列表只存 prefix/hint。
    return { ...cloneApiKey(stored), key: token, token };
  }

  private revokeMockKey(keyId: string): ApiKeyOut {
    const key = this.apiKeys.find((item) => item.id === keyId);
    if (!key) {
      throw new ApiError(404, 'not_found', 'not_found', {
        details: { resource: 'api_key', id: keyId },
      });
    }
    if (key.status !== 'revoked') {
      key.status = 'revoked';
      key.revoked_at = new Date().toISOString();
      key.revoked_by = 'mock-admin';
      this.appendMockAudit('api_key.revoked', key.id, {
        api_key_id: key.id,
        agent: key.agent_name,
        name: key.name,
        status: 'revoked',
        actor: 'mock-admin',
        revoked_by: 'mock-admin',
        revoked_at: key.revoked_at,
      });
    }
    return cloneApiKey(key);
  }

  async revokeApiKey(keyId: string): Promise<ApiKeyOut> {
    await delay(100);
    return this.revokeMockKey(keyId);
  }

  async deleteApiKey(keyId: string): Promise<ApiKeyOut> {
    await delay(100);
    return this.revokeMockKey(keyId);
  }

  async listAgentConnections(): Promise<AgentConnectionOut[]> {
    await delay(20);
    return this.apiKeys.map((key) => ({
      id: key.id,
      agent: key.agent,
      agent_name: key.agent_name,
      name: key.name,
      scopes: [...key.scopes],
      series_scope: key.series_scope === null ? null : [...key.series_scope],
      rate_limit: key.rate_limit,
      daily_write_limit: key.daily_write_limit,
      status: key.status,
      last_used_at: key.last_used_at,
      key_prefix: key.key_prefix,
      key_hint: key.key_hint,
      created_at: key.created_at,
      revoked_at: key.revoked_at,
    }));
  }

  async listAuditEvents(filters: AuditEventFilters = {}): Promise<AuditEventsResponse> {
    await delay(20);
    const limit = filters.limit ?? 100;
    if (!Number.isInteger(limit) || limit < 1 || limit > 500) {
      throw new ApiError(422, 'invalid_input', 'invalid_input', {
        details: { fields: [['query', 'limit']] },
      });
    }
    if (filters.after !== undefined && filters.after !== null && (!Number.isInteger(filters.after) || filters.after < 0)) {
      throw new ApiError(422, 'invalid_input', 'invalid_input', {
        details: { fields: [['query', 'after']] },
      });
    }
    const validateText = (name: string, value: string | undefined): string | null => {
      if (value === undefined) return null;
      const text = value.trim();
      if (!text || text.length > 120 || /[\x00-\x1f\x7f]/.test(text)) {
        throw new ApiError(422, 'invalid_input', 'invalid_input', { details: { fields: [[name]] } });
      }
      return text;
    };
    const typeFilter = validateText('type', filters.type);
    const actorFilter = validateText('actor', filters.actor);
    const seriesFilter = validateText('series', filters.series);
    const fromMs = filters.from ? parseMockTimeBound('from', filters.from, false) : null;
    const toMs = filters.to ? parseMockTimeBound('to', filters.to, true) : null;
    if (fromMs !== null && toMs !== null && fromMs > toMs) {
      throw new ApiError(422, 'invalid_input', 'invalid_input', {
        details: { fields: ['from', 'to'] },
      });
    }
    const rows = this.auditEvents
      .filter((event) => {
        if (filters.after !== undefined && filters.after !== null && event.cursor <= filters.after) return false;
        if (typeFilter) {
          if (event.type !== typeFilter && !event.type.startsWith(`${typeFilter}.`)) return false;
        }
        if (actorFilter && event.actor !== actorFilter) return false;
        if (seriesFilter && event.series_id !== seriesFilter) return false;
        if (fromMs !== null || toMs !== null) {
          const created = event.created_at ? Date.parse(event.created_at) : NaN;
          if (!Number.isFinite(created)) return false;
          if (fromMs !== null && created < fromMs) return false;
          if (toMs !== null && created > toMs) return false;
        }
        return true;
      })
      .sort((a, b) => a.cursor - b.cursor);
    const hasMore = rows.length > limit;
    const page = rows.slice(0, limit);
    const lastCursor = page.length > 0 ? page[page.length - 1].cursor : filters.after ?? null;
    return {
      events: page,
      count: page.length,
      limit,
      cursor: lastCursor,
      next_cursor: lastCursor,
      after: filters.after ?? null,
      has_more: hasMore,
    };
  }

  async listAssets(filters: AssetListFilters = {}): Promise<AssetListPage> {
    await delay(20);
    const limit = filters.limit ?? 24;
    const offset = filters.offset ?? 0;
    if (!Number.isInteger(limit) || limit < 1 || limit > 500) {
      throw new ApiError(422, 'invalid_input', 'invalid_input', {
        details: { fields: [['query', 'limit']] },
      });
    }
    if (!Number.isInteger(offset) || offset < 0) {
      throw new ApiError(422, 'invalid_input', 'invalid_input', {
        details: { fields: [['query', 'offset']] },
      });
    }
    let rows = this.assets
      .filter((asset) => {
        if (!filters.kind || !filters.kind.trim()) return true;
        const wanted = filters.kind.trim().toLowerCase();
        return [asset.kind, asset.type, asset.artifact_kind]
          .filter((value): value is string => typeof value === 'string')
          .some((value) => value.toLowerCase() === wanted);
      })
      .slice()
      .sort((a, b) => {
        const aTime = a.updated_at ?? a.created_at ?? '';
        const bTime = b.updated_at ?? b.created_at ?? '';
        if (aTime !== bTime) return aTime < bTime ? 1 : -1;
        if (a.kind !== b.kind) return a.kind < b.kind ? 1 : -1;
        return a.id < b.id ? 1 : a.id > b.id ? -1 : 0;
      });
    const total = rows.length;
    const page = rows.slice(offset, offset + limit);
    rows = page;
    const nextOffset = offset + page.length < total ? offset + page.length : null;
    return {
      items: rows,
      total,
      limit,
      offset,
      nextOffset,
      headersAvailable: true,
    };
  }

  async getAsset(assetId: string): Promise<AssetOut> {
    await delay(20);
    const asset = this.assets.find((item) => item.id === assetId);
    if (!asset) {
      throw new ApiError(404, 'not_found', 'not_found', {
        details: { resource: 'asset', id: assetId },
      });
    }
    return asset;
  }

  async fetchAssetBlob(assetId: string, variant: 'thumb' | 'content'): Promise<AssetBlobResult> {
    await delay(20);
    const asset = this.assets.find((item) => item.id === assetId);
    if (!asset) {
      throw new ApiError(404, 'not_found', 'not_found', {
        details: { resource: variant === 'thumb' ? 'asset' : 'asset_content', id: assetId },
      });
    }
    const blob = mockAssetBlob(asset, variant, assetId);
    return { blob, contentType: blob.type || 'application/octet-stream' };
  }

  /* Library（W4）：角色卡／場景卡／模型註冊／上傳／授權（mock；不發 HTTP） */

  private mockLibraryId(prefix: string): string {
    return `${prefix}_mock_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
  }

  private mockLibraryFail(status: number, code: string, details: Record<string, unknown> = {}): never {
    throw new ApiError(status, code, code, { details });
  }

  private filterCards<T extends { name: string; status: string; tags: string[] }>(
    rows: T[],
    filters: LibraryCardFilters,
  ): T[] {
    return rows.filter((row) => {
      if (filters.status && row.status !== filters.status) return false;
      if (filters.tag) {
        const wanted = filters.tag.trim().toLowerCase();
        if (!row.tags.some((tag) => tag.toLowerCase() === wanted)) return false;
      }
      return true;
    });
  }

  async listLibraryCharacters(filters: LibraryCardFilters = {}): Promise<LibraryCharacterOut[]> {
    await delay(20);
    const rows = this.filterCards(this.libraryCharacters, filters);
    return rows.slice(filters.offset ?? 0, (filters.offset ?? 0) + (filters.limit ?? 100));
  }

  async createLibraryCharacter(body: LibraryCharacterCreateBody): Promise<LibraryCharacterOut> {
    await delay(120);
    const name = body.name?.trim() ?? '';
    if (!name) this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'name']] });
    if (this.libraryCharacters.some((row) => row.name.toLowerCase() === name.toLowerCase())) {
      const existing = this.libraryCharacters.find((row) => row.name.toLowerCase() === name.toLowerCase());
      this.mockLibraryFail(409, 'name_conflict', { resource: 'character', name, existing_id: existing?.id });
    }
    const now = new Date().toISOString();
    const created: LibraryCharacterOut = {
      id: this.mockLibraryId('char'),
      kind: 'character',
      name,
      role: body.role ?? null,
      description: body.description ?? null,
      appearance: body.appearance ?? null,
      prompt_tokens: body.prompt_tokens ?? [],
      reference_images: body.reference_images ?? [],
      voice_id: body.voice_id ?? null,
      tags: body.tags ?? [],
      status: body.status ?? 'active',
      notes: body.notes ?? null,
      series_id: body.series_id ?? null,
      version: 1,
      created_by: 'mock',
      updated_by: 'mock',
      created_at: now,
      updated_at: now,
    };
    this.libraryCharacters = [created, ...this.libraryCharacters];
    return created;
  }

  async getLibraryCharacter(characterId: string): Promise<LibraryCharacterOut> {
    await delay(20);
    const row = this.libraryCharacters.find((item) => item.id === characterId);
    if (!row) this.mockLibraryFail(404, 'not_found', { resource: 'character', id: characterId });
    return row;
  }

  async patchLibraryCharacter(
    characterId: string,
    body: LibraryCharacterUpdateBody,
  ): Promise<LibraryCharacterOut> {
    await delay(100);
    const row = this.libraryCharacters.find((item) => item.id === characterId);
    if (!row) this.mockLibraryFail(404, 'not_found', { resource: 'character', id: characterId });
    const current = row as LibraryCharacterOut;
    if (body.expected_version !== undefined && body.expected_version !== null && body.expected_version !== current.version) {
      this.mockLibraryFail(409, 'stale_version', { current_version: current.version });
    }
    const fields = Object.keys(body).filter((key) => key !== 'expected_version');
    if (fields.length === 0) this.mockLibraryFail(422, 'invalid_input', { fields: ['no fields to update'] });
    if (body.name !== undefined) {
      const name = body.name.trim();
      if (!name) this.mockLibraryFail(422, 'invalid_input', { fields: ['name'] });
      if (this.libraryCharacters.some((item) => item.id !== characterId && item.name.toLowerCase() === name.toLowerCase())) {
        this.mockLibraryFail(409, 'name_conflict', { resource: 'character', name });
      }
    }
    const updated: LibraryCharacterOut = {
      ...current,
      ...(body.name !== undefined ? { name: body.name.trim() } : {}),
      ...(body.role !== undefined ? { role: body.role } : {}),
      ...(body.description !== undefined ? { description: body.description } : {}),
      ...(body.appearance !== undefined ? { appearance: body.appearance } : {}),
      ...(body.prompt_tokens !== undefined ? { prompt_tokens: body.prompt_tokens } : {}),
      ...(body.reference_images !== undefined ? { reference_images: body.reference_images } : {}),
      ...(body.voice_id !== undefined ? { voice_id: body.voice_id } : {}),
      ...(body.tags !== undefined ? { tags: body.tags } : {}),
      ...(body.status !== undefined && body.status !== null ? { status: body.status } : {}),
      ...(body.notes !== undefined ? { notes: body.notes } : {}),
      version: current.version + 1,
      updated_by: 'mock',
      updated_at: new Date().toISOString(),
    };
    this.libraryCharacters = this.libraryCharacters.map((item) => (item.id === characterId ? updated : item));
    return updated;
  }

  async deleteLibraryCharacter(characterId: string): Promise<LibraryCardDeleteResult> {
    await delay(80);
    const key = `character:${characterId}`;
    if (this.libraryDeleted.has(key)) {
      return {
        id: characterId,
        deleted: true,
        already_deleted: true,
        deleted_at: this.libraryDeleted.get(key) ?? null,
        event: 'library.character.deleted',
      };
    }
    if (!this.libraryCharacters.some((item) => item.id === characterId)) {
      this.mockLibraryFail(404, 'not_found', { resource: 'character', id: characterId });
    }
    const now = new Date().toISOString();
    this.libraryDeleted.set(key, now);
    this.libraryCharacters = this.libraryCharacters.filter((item) => item.id !== characterId);
    return { id: characterId, deleted: true, already_deleted: false, deleted_at: now, event: 'library.character.deleted' };
  }

  async listLibraryScenes(filters: LibraryCardFilters = {}): Promise<LibrarySceneOut[]> {
    await delay(20);
    const rows = this.filterCards(this.libraryScenes, filters);
    return rows.slice(filters.offset ?? 0, (filters.offset ?? 0) + (filters.limit ?? 100));
  }

  async createLibraryScene(body: LibrarySceneCreateBody): Promise<LibrarySceneOut> {
    await delay(120);
    const name = body.name?.trim() ?? '';
    if (!name) this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'name']] });
    if (this.libraryScenes.some((row) => row.name.toLowerCase() === name.toLowerCase())) {
      this.mockLibraryFail(409, 'name_conflict', { resource: 'scene', name });
    }
    const now = new Date().toISOString();
    const created: LibrarySceneOut = {
      id: this.mockLibraryId('scene'),
      kind: 'scene',
      name,
      location: body.location ?? null,
      time_of_day: body.time_of_day ?? null,
      lighting: body.lighting ?? null,
      description: body.description ?? null,
      prompt_tokens: body.prompt_tokens ?? [],
      reference_images: body.reference_images ?? [],
      tags: body.tags ?? [],
      status: body.status ?? 'active',
      notes: body.notes ?? null,
      series_id: body.series_id ?? null,
      version: 1,
      created_by: 'mock',
      updated_by: 'mock',
      created_at: now,
      updated_at: now,
    };
    this.libraryScenes = [created, ...this.libraryScenes];
    return created;
  }

  async getLibraryScene(sceneId: string): Promise<LibrarySceneOut> {
    await delay(20);
    const row = this.libraryScenes.find((item) => item.id === sceneId);
    if (!row) this.mockLibraryFail(404, 'not_found', { resource: 'scene', id: sceneId });
    return row;
  }

  async patchLibraryScene(sceneId: string, body: LibrarySceneUpdateBody): Promise<LibrarySceneOut> {
    await delay(100);
    const row = this.libraryScenes.find((item) => item.id === sceneId);
    if (!row) this.mockLibraryFail(404, 'not_found', { resource: 'scene', id: sceneId });
    const current = row as LibrarySceneOut;
    if (body.expected_version !== undefined && body.expected_version !== null && body.expected_version !== current.version) {
      this.mockLibraryFail(409, 'stale_version', { current_version: current.version });
    }
    const fields = Object.keys(body).filter((key) => key !== 'expected_version');
    if (fields.length === 0) this.mockLibraryFail(422, 'invalid_input', { fields: ['no fields to update'] });
    if (body.name !== undefined) {
      const name = body.name.trim();
      if (!name) this.mockLibraryFail(422, 'invalid_input', { fields: ['name'] });
      if (this.libraryScenes.some((item) => item.id !== sceneId && item.name.toLowerCase() === name.toLowerCase())) {
        this.mockLibraryFail(409, 'name_conflict', { resource: 'scene', name });
      }
    }
    const updated: LibrarySceneOut = {
      ...current,
      ...(body.name !== undefined ? { name: body.name.trim() } : {}),
      ...(body.location !== undefined ? { location: body.location } : {}),
      ...(body.time_of_day !== undefined ? { time_of_day: body.time_of_day } : {}),
      ...(body.lighting !== undefined ? { lighting: body.lighting } : {}),
      ...(body.description !== undefined ? { description: body.description } : {}),
      ...(body.prompt_tokens !== undefined ? { prompt_tokens: body.prompt_tokens } : {}),
      ...(body.reference_images !== undefined ? { reference_images: body.reference_images } : {}),
      ...(body.tags !== undefined ? { tags: body.tags } : {}),
      ...(body.status !== undefined && body.status !== null ? { status: body.status } : {}),
      ...(body.notes !== undefined ? { notes: body.notes } : {}),
      version: current.version + 1,
      updated_by: 'mock',
      updated_at: new Date().toISOString(),
    };
    this.libraryScenes = this.libraryScenes.map((item) => (item.id === sceneId ? updated : item));
    return updated;
  }

  async deleteLibraryScene(sceneId: string): Promise<LibraryCardDeleteResult> {
    await delay(80);
    const key = `scene:${sceneId}`;
    if (this.libraryDeleted.has(key)) {
      return {
        id: sceneId,
        deleted: true,
        already_deleted: true,
        deleted_at: this.libraryDeleted.get(key) ?? null,
        event: 'library.scene.deleted',
      };
    }
    if (!this.libraryScenes.some((item) => item.id === sceneId)) {
      this.mockLibraryFail(404, 'not_found', { resource: 'scene', id: sceneId });
    }
    const now = new Date().toISOString();
    this.libraryDeleted.set(key, now);
    this.libraryScenes = this.libraryScenes.filter((item) => item.id !== sceneId);
    return { id: sceneId, deleted: true, already_deleted: false, deleted_at: now, event: 'library.scene.deleted' };
  }

  private mockModelAvailability(path: string): boolean {
    return !path.toLowerCase().includes('missing');
  }

  private validateMockModelPath(path: string): string {
    const text = (path ?? '').trim();
    if (!text) this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'path']] });
    if (text.startsWith('/') || text.startsWith('\\') || /^[A-Za-z]:/.test(text) || text.split(/[\\/]/).includes('..')) {
      this.mockLibraryFail(422, 'invalid_path', { field: 'path', reason: 'must_be_relative_inside_data_root' });
    }
    return text;
  }

  private filterModels(rows: LibraryModelOut[], filters: LibraryModelFilters): LibraryModelOut[] {
    return rows.filter((row) => {
      if (filters.kind && row.kind !== filters.kind) return false;
      if (filters.status && row.status !== filters.status) return false;
      if (filters.license_status && row.license_status !== filters.license_status) return false;
      return true;
    });
  }

  async listLibraryModels(filters: LibraryModelFilters = {}): Promise<LibraryModelOut[]> {
    await delay(20);
    const rows = this.filterModels(this.libraryModels, filters);
    return rows.slice(filters.offset ?? 0, (filters.offset ?? 0) + (filters.limit ?? 100));
  }

  async getLibraryModel(modelId: string): Promise<LibraryModelOut> {
    await delay(20);
    const row = this.libraryModels.find((item) => item.id === modelId);
    if (!row) this.mockLibraryFail(404, 'not_found', { resource: 'model', id: modelId });
    return row;
  }

  private async registerMockModel(body: LibraryModelCreateBody, kind: LibraryModelKind): Promise<LibraryModelOut> {
    await delay(120);
    const name = body.name?.trim() ?? '';
    if (!name) this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'name']] });
    if (body.kind && body.kind !== kind) {
      this.mockLibraryFail(422, 'invalid_input', { fields: ['kind'], detail: `this endpoint registers ${kind} models only` });
    }
    const path = this.validateMockModelPath(body.path);
    const conflict = this.libraryModels.find(
      (row) => row.kind === kind && (row.name.toLowerCase() === name.toLowerCase() || row.path.toLowerCase() === path.toLowerCase()),
    );
    if (conflict) {
      this.mockLibraryFail(409, 'model_conflict', {
        field: conflict.name.toLowerCase() === name.toLowerCase() ? 'name' : 'path',
        kind,
        existing_id: conflict.id,
        name,
      });
    }
    const now = new Date().toISOString();
    const created: LibraryModelOut = {
      id: this.mockLibraryId('mdl'),
      kind,
      name,
      path,
      base_model: body.base_model ?? null,
      sha256: body.sha256 ?? null,
      size_bytes: body.size_bytes ?? null,
      trigger_word: body.trigger_word ?? null,
      recommended_strength: body.recommended_strength ?? null,
      license_status: body.license_status ?? 'unverified',
      license: mockLicenseInfo(body.license_status ?? 'unverified'),
      status: body.status ?? 'registered',
      notes: body.notes ?? null,
      tags: body.tags ?? [],
      metadata: body.metadata ?? {},
      availability: this.mockModelAvailability(path),
      version: 1,
      created_by: 'mock',
      updated_by: 'mock',
      created_at: now,
      updated_at: now,
    };
    this.libraryModels = [created, ...this.libraryModels];
    return created;
  }

  async createLibraryCheckpoint(body: LibraryModelCreateBody): Promise<LibraryModelOut> {
    return this.registerMockModel({ ...body, kind: 'checkpoint' }, 'checkpoint');
  }

  async createLibraryLora(body: LibraryModelCreateBody): Promise<LibraryModelOut> {
    return this.registerMockModel({ ...body, kind: 'lora' }, 'lora');
  }

  async listLibraryCheckpoints(filters: LibraryModelFilters = {}): Promise<LibraryModelOut[]> {
    const { kind: _kind, ...rest } = filters;
    void _kind;
    return this.listLibraryModels({ ...rest, kind: 'checkpoint' });
  }

  async listLibraryLoras(filters: LibraryModelFilters = {}): Promise<LibraryModelOut[]> {
    const { kind: _kind, ...rest } = filters;
    void _kind;
    return this.listLibraryModels({ ...rest, kind: 'lora' });
  }

  async getLibraryCheckpoint(modelId: string): Promise<LibraryModelOut> {
    const row = await this.getLibraryModel(modelId);
    if (row.kind !== 'checkpoint') this.mockLibraryFail(404, 'not_found', { resource: 'model', id: modelId });
    return row;
  }

  async getLibraryLora(modelId: string): Promise<LibraryModelOut> {
    const row = await this.getLibraryModel(modelId);
    if (row.kind !== 'lora') this.mockLibraryFail(404, 'not_found', { resource: 'model', id: modelId });
    return row;
  }

  private async patchMockModel(
    modelId: string,
    expectedKind: LibraryModelKind,
    body: LibraryModelUpdateBody,
  ): Promise<LibraryModelOut> {
    await delay(100);
    const row = this.libraryModels.find((item) => item.id === modelId);
    if (!row || row.kind !== expectedKind) this.mockLibraryFail(404, 'not_found', { resource: 'model', id: modelId });
    const current = row as LibraryModelOut;
    if (body.expected_version !== undefined && body.expected_version !== null && body.expected_version !== current.version) {
      this.mockLibraryFail(409, 'stale_version', { current_version: current.version });
    }
    const fields = Object.keys(body).filter((key) => key !== 'expected_version');
    if (fields.length === 0) this.mockLibraryFail(422, 'invalid_input', { fields: ['no fields to update'] });
    const nextPath = body.path !== undefined ? this.validateMockModelPath(body.path) : current.path;
    const nextName = body.name !== undefined ? body.name.trim() : current.name;
    if (!nextName) this.mockLibraryFail(422, 'invalid_input', { fields: ['name'] });
    const conflict = this.libraryModels.find(
      (item) =>
        item.id !== modelId &&
        item.kind === expectedKind &&
        (item.name.toLowerCase() === nextName.toLowerCase() || item.path.toLowerCase() === nextPath.toLowerCase()),
    );
    if (conflict) {
      this.mockLibraryFail(409, 'model_conflict', {
        field: conflict.name.toLowerCase() === nextName.toLowerCase() ? 'name' : 'path',
        kind: expectedKind,
        existing_id: conflict.id,
        name: nextName,
      });
    }
    const updated: LibraryModelOut = {
      ...current,
      ...(body.name !== undefined ? { name: nextName } : {}),
      ...(body.path !== undefined ? { path: nextPath, availability: this.mockModelAvailability(nextPath) } : {}),
      ...(body.base_model !== undefined ? { base_model: body.base_model } : {}),
      ...(body.sha256 !== undefined ? { sha256: body.sha256 } : {}),
      ...(body.size_bytes !== undefined ? { size_bytes: body.size_bytes } : {}),
      ...(body.trigger_word !== undefined ? { trigger_word: body.trigger_word } : {}),
      ...(body.recommended_strength !== undefined ? { recommended_strength: body.recommended_strength } : {}),
      ...(body.status !== undefined && body.status !== null ? { status: body.status } : {}),
      ...(body.notes !== undefined ? { notes: body.notes } : {}),
      ...(body.tags !== undefined ? { tags: body.tags } : {}),
      ...(body.metadata !== undefined ? { metadata: body.metadata ?? {} } : {}),
      version: current.version + 1,
      updated_by: 'mock',
      updated_at: new Date().toISOString(),
    };
    this.libraryModels = this.libraryModels.map((item) => (item.id === modelId ? updated : item));
    return updated;
  }

  async patchLibraryCheckpoint(modelId: string, body: LibraryModelUpdateBody): Promise<LibraryModelOut> {
    return this.patchMockModel(modelId, 'checkpoint', body);
  }

  async patchLibraryLora(modelId: string, body: LibraryModelUpdateBody): Promise<LibraryModelOut> {
    return this.patchMockModel(modelId, 'lora', body);
  }

  private async deleteMockModel(
    modelId: string,
    expectedKind: LibraryModelKind,
  ): Promise<LibraryCardDeleteResult> {
    await delay(80);
    const key = `model:${modelId}`;
    if (this.libraryDeleted.has(key)) {
      return {
        id: modelId,
        deleted: true,
        already_deleted: true,
        deleted_at: this.libraryDeleted.get(key) ?? null,
        event: 'library.model.deleted',
      };
    }
    const row = this.libraryModels.find((item) => item.id === modelId);
    if (!row || row.kind !== expectedKind) this.mockLibraryFail(404, 'not_found', { resource: 'model', id: modelId });
    const now = new Date().toISOString();
    this.libraryDeleted.set(key, now);
    this.libraryModels = this.libraryModels.filter((item) => item.id !== modelId);
    return { id: modelId, deleted: true, already_deleted: false, deleted_at: now, event: 'library.model.deleted' };
  }

  async deleteLibraryCheckpoint(modelId: string): Promise<LibraryCardDeleteResult> {
    return this.deleteMockModel(modelId, 'checkpoint');
  }

  async deleteLibraryLora(modelId: string): Promise<LibraryCardDeleteResult> {
    return this.deleteMockModel(modelId, 'lora');
  }

  private mockDeriveLibraryKind(filename: string, contentType: string): string {
    const media = contentType.split(';')[0].trim().toLowerCase();
    if (media.startsWith('image/')) return 'image';
    if (media.startsWith('audio/')) return 'audio';
    if (media.startsWith('video/')) return 'video';
    if (media.startsWith('text/') || media === 'application/json' || media === 'application/xml') return 'text';
    const ext = filename.includes('.') ? filename.slice(filename.lastIndexOf('.') + 1).toLowerCase() : '';
    if (['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp', 'tif', 'tiff'].includes(ext)) return 'image';
    if (['wav', 'mp3', 'm4a', 'flac', 'ogg', 'aac', 'opus'].includes(ext)) return 'audio';
    if (['mp4', 'mov', 'webm', 'mkv', 'avi'].includes(ext)) return 'video';
    if (['txt', 'md', 'json', 'srt', 'ass', 'vtt', 'csv', 'edl', 'fcpxml', 'xml', 'yaml', 'yml'].includes(ext)) return 'text';
    return 'other';
  }

  async uploadLibraryAsset(body: LibraryUploadBody): Promise<LibraryAssetOut> {
    await delay(140);
    const raw = (body.data_base64 ?? '').trim();
    if (!raw) this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'data_base64']] });
    const filename = (body.filename ?? '').trim();
    if (!filename) this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'filename']] });
    const maxBytes = 25 * 1024 * 1024;
    const mediaHint = raw.startsWith('data:') ? raw.slice(5).split(';')[0] : '';
    const size = mockBase64ByteLength(raw);
    if (size > maxBytes) {
      this.mockLibraryFail(413, 'payload_too_large', { limit_bytes: maxBytes, size_bytes: size });
    }
    const contentType = (body.content_type ?? '').trim() || mediaHint || 'application/octet-stream';
    const kind = this.mockDeriveLibraryKind(filename, contentType);
    const sha256 = mockHashHex(`${filename}:${raw.length}:${raw.slice(0, 64)}:${raw.slice(-64)}`);
    const existing = this.libraryAssets.find(
      (item) => item.deleted_at === null && item.sha256 === sha256 && item.filename.toLowerCase() === filename.toLowerCase(),
    );
    if (existing) {
      return { ...existing, reused: true };
    }
    const now = new Date().toISOString();
    const id = this.mockLibraryId('asset');
    const created: LibraryAssetOut = {
      id,
      kind,
      filename,
      content_type: contentType,
      size_bytes: size,
      sha256,
      path: `library/uploads/${sha256.slice(0, 2)}/${sha256}/${filename}`,
      content_url: `/api/v1/library/assets/${encodeURIComponent(id)}/content`,
      thumb_url: `/api/v1/library/assets/${encodeURIComponent(id)}/thumb`,
      source: body.source ?? 'upload',
      license_status: 'unverified',
      license: mockLicenseInfo('unverified'),
      episode_id: body.episode_id ?? null,
      series_id: body.episode_id ? 'ollie' : null,
      tags: body.tags ?? [],
      metadata: body.metadata ?? {},
      notes: body.notes ?? null,
      status: 'active',
      version: 1,
      created_by: 'mock',
      updated_by: 'mock',
      created_at: now,
      updated_at: now,
      deleted_at: null,
      reused: false,
    };
    this.libraryAssets = [created, ...this.libraryAssets];
    return created;
  }

  async listLibraryAssets(filters: LibraryAssetFilters = {}): Promise<LibraryAssetListPage> {
    await delay(20);
    const limit = filters.limit ?? 24;
    const offset = filters.offset ?? 0;
    const rows = this.libraryAssets.filter((row) => {
      if (row.deleted_at !== null) return false;
      if (filters.kind && row.kind !== filters.kind) return false;
      if (filters.license_status && row.license_status !== filters.license_status) return false;
      if (filters.status && row.status !== filters.status) return false;
      if (filters.source && row.source !== filters.source) return false;
      if (filters.episode_id && row.episode_id !== filters.episode_id) return false;
      return true;
    });
    const total = rows.length;
    const items = rows.slice(offset, offset + limit);
    const nextOffset = offset + items.length < total ? offset + items.length : null;
    return { items, total, limit, offset, nextOffset, headersAvailable: true };
  }

  async getLibraryAsset(assetId: string): Promise<LibraryAssetOut> {
    await delay(20);
    const row = this.libraryAssets.find((item) => item.id === assetId && item.deleted_at === null);
    if (!row) this.mockLibraryFail(404, 'not_found', { resource: 'asset', id: assetId });
    return row;
  }

  async fetchLibraryAssetBlob(assetId: string, variant: 'thumb' | 'content'): Promise<AssetBlobResult> {
    await delay(20);
    const row = this.libraryAssets.find((item) => item.id === assetId && item.deleted_at === null);
    if (!row) {
      this.mockLibraryFail(404, variant === 'thumb' ? 'not_found' : 'asset_content_missing', {
        resource: variant === 'thumb' ? 'asset' : 'asset_content',
        id: assetId,
      });
    }
    const asset = row as LibraryAssetOut;
    const blob = mockLibraryAssetBlob(asset, variant);
    return { blob, contentType: blob.type || 'application/octet-stream' };
  }

  async deleteLibraryAsset(assetId: string, options?: { purge?: boolean }): Promise<LibraryAssetDeleteResult> {
    await delay(100);
    const row = this.libraryAssets.find(
      (item) => item.id === assetId,
    );
    if (!row) this.mockLibraryFail(404, 'not_found', { resource: 'asset', id: assetId });
    const asset = row as LibraryAssetOut;
    const purge = Boolean(options?.purge);
    if (asset.deleted_at !== null) {
      return {
        id: assetId,
        deleted: true,
        already_deleted: true,
        purged: purge,
        status: asset.status,
        deleted_at: asset.deleted_at,
        event: 'library.asset.deleted',
      };
    }
    const now = new Date().toISOString();
    const updated: LibraryAssetOut = { ...asset, status: 'deleted', deleted_at: now, updated_at: now, version: asset.version + 1 };
    this.libraryAssets = this.libraryAssets.map((item) => (item.id === assetId ? updated : item));
    return {
      id: assetId,
      deleted: true,
      already_deleted: false,
      purged: purge,
      status: 'deleted',
      deleted_at: now,
      event: 'library.asset.deleted',
    };
  }

  async setLibraryAssetLicense(
    assetId: string,
    body: LibraryLicenseUpdateBody,
  ): Promise<LibraryLicenseUpdateResult> {
    await delay(100);
    const allowed = ['unverified', 'verified', 'restricted', 'rejected'];
    if (!allowed.includes(body.license_status)) {
      this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'license_status']] });
    }
    const assetRow = this.libraryAssets.find((item) => item.id === assetId);
    const modelRow = this.libraryModels.find((item) => item.id === assetId);
    if (!assetRow && !modelRow) this.mockLibraryFail(404, 'not_found', { resource: 'asset', id: assetId });
    if (body.expected_version !== undefined && body.expected_version !== null) {
      const version = assetRow ? assetRow.version : modelRow?.version ?? 1;
      if (body.expected_version !== version) {
        this.mockLibraryFail(409, 'stale_version', { current_version: version });
      }
    }
    const now = new Date().toISOString();
    const synced: string[] = [];
    let updatedAsset: LibraryAssetOut | null = null;
    let updatedModel: LibraryModelOut | null = null;
    if (assetRow) {
      const license: LibraryLicenseInfo = {
        status: body.license_status,
        evidence: body.evidence ?? null,
        notes: body.notes ?? null,
        verified_by: 'mock-admin',
        verified_at: now,
      };
      updatedAsset = {
        ...assetRow,
        license_status: body.license_status,
        license,
        version: assetRow.version + 1,
        updated_by: 'mock-admin',
        updated_at: now,
      };
      this.libraryAssets = this.libraryAssets.map((item) => (item.id === assetId ? (updatedAsset as LibraryAssetOut) : item));
      synced.push('library_asset');
    }
    if (modelRow) {
      const license: LibraryLicenseInfo = {
        status: body.license_status,
        evidence: body.evidence ?? null,
        notes: body.notes ?? null,
        verified_by: 'mock-admin',
        verified_at: now,
      };
      updatedModel = {
        ...modelRow,
        license_status: body.license_status,
        license,
        version: modelRow.version + 1,
        updated_by: 'mock-admin',
        updated_at: now,
      };
      this.libraryModels = this.libraryModels.map((item) => (item.id === assetId ? (updatedModel as LibraryModelOut) : item));
      synced.push('library_model');
    }
    return {
      id: assetId,
      license_status: body.license_status,
      evidence: body.evidence ?? null,
      notes: body.notes ?? null,
      verified_by: 'mock-admin',
      verified_at: now,
      synced,
      skipped: [],
      asset: updatedAsset,
      model: updatedModel,
      event: 'library.license.updated',
    };
  }

  /* 聲音卡 PATCH／同意 metadata／Skill PATCH（W4）；mock 不發 HTTP、不記任何同意文件內容 */

  async patchVoice(voiceId: string, body: VoicePatchBody): Promise<VoiceOut> {
    await delay(100);
    if (voiceId === 'voice_missing') this.mockLibraryFail(404, 'not_found', { resource: 'voice', id: voiceId });
    const overrides = this.voiceOverrides.get(voiceId) ?? {};
    const current = mockVoice(voiceId, overrides);
    if (body.expected_version !== undefined && body.expected_version !== null && body.expected_version !== current.version) {
      this.mockLibraryFail(409, 'stale_version', { current_version: current.version });
    }
    const fields = Object.keys(body).filter((key) => key !== 'expected_version');
    if (fields.length === 0) this.mockLibraryFail(422, 'invalid_input', { fields: ['no fields to update'] });
    if (body.name !== undefined && !body.name.trim()) {
      this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'name']] });
    }
    if (body.language !== undefined && body.language.trim().length < 2) {
      this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'language']] });
    }
    const updated: VoiceOut = {
      ...current,
      ...(body.name !== undefined ? { name: body.name.trim() } : {}),
      ...(body.role !== undefined ? { role: body.role } : {}),
      ...(body.language !== undefined ? { language: body.language } : {}),
      ...(body.description !== undefined ? { description: body.description } : {}),
      ...(body.style !== undefined ? { style: body.style } : {}),
      ...(body.tags !== undefined && body.tags !== null ? { tags: body.tags } : {}),
      version: current.version + 1,
      updated_at: new Date().toISOString(),
    };
    this.voiceOverrides.set(voiceId, {
      ...overrides,
      name: updated.name,
      role: updated.role,
      language: updated.language,
      description: updated.description,
      style: updated.style,
      tags: updated.tags,
      version: updated.version,
      updated_at: updated.updated_at,
    });
    return updated;
  }

  async updateVoiceConsent(voiceId: string, body: VoiceConsentUpdateBody): Promise<VoiceConsentUpdateOut> {
    await delay(120);
    if (voiceId === 'voice_revoked' || voiceId === 'voice_mock_revoked') {
      this.mockLibraryFail(409, 'voice_consent_revoked', { voice_id: voiceId });
    }
    const overrides = this.voiceOverrides.get(voiceId) ?? {};
    const current = mockVoice(voiceId, voiceId === 'voice_mock_2' ? { status: 'draft', ...overrides } : overrides);
    if (body.expected_version !== undefined && body.expected_version !== null && body.expected_version !== current.version) {
      this.mockLibraryFail(409, 'stale_version', { current_version: current.version });
    }
    if (!/^[A-Za-z0-9+/=_-]{8,256}$/.test(body.consent_hash ?? '')) {
      this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'consent_hash']] });
    }
    const allowedScopes = ['dubbing', 'clone', 'training', 'marketing', 'all'];
    const scopes = Array.from(new Set((body.consent_scope ?? []).map((scope) => String(scope).trim().toLowerCase())));
    if (scopes.length === 0 || scopes.some((scope) => !allowedScopes.includes(scope))) {
      this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'consent_scope']] });
    }
    if (!body.expires_at || Number.isNaN(Date.parse(body.expires_at))) {
      this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'expires_at']] });
    }
    const attachment = body.attachment ?? null;
    if (attachment?.sha256 && !/^[0-9a-fA-F]{64}$/.test(attachment.sha256)) {
      this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'attachment', 'sha256']] });
    }
    const now = new Date().toISOString();
    const signedAt = body.consent_signed_at || now;
    const consentRecord: VoiceConsentRecordOut = {
      id: this.mockLibraryId('vc'),
      voice_id: voiceId,
      consent_hash: body.consent_hash,
      consent_scope: scopes,
      purpose: body.purpose ?? null,
      signed_at: signedAt,
      expires_at: body.expires_at,
      document_path: attachment?.path ?? null,
      attachment,
      granted_by: attachment?.signed_by ?? 'mock-agent',
      created_by: 'mock-agent',
      created_at: now,
      revoked_at: null,
    };
    const updatedVoice: VoiceOut = {
      ...current,
      status: ['draft', 'designed'].includes(current.status ?? '') ? 'active' : current.status,
      consent: {
        hash: body.consent_hash,
        scope: scopes,
        signed_at: signedAt,
        expires_at: body.expires_at,
        revoked_at: current.consent.revoked_at,
      },
      consent_valid: {
        dubbing: { valid: scopes.includes('dubbing') || scopes.includes('all'), reasons: scopes.includes('dubbing') || scopes.includes('all') ? [] : ['voice_consent_scope_denied'] },
        clone: { valid: scopes.includes('clone') || scopes.includes('all'), reasons: scopes.includes('clone') || scopes.includes('all') ? [] : ['voice_consent_scope_denied'] },
      },
      version: current.version + 1,
      updated_at: now,
    };
    this.voiceOverrides.set(voiceId, {
      ...overrides,
      status: updatedVoice.status,
      consent: updatedVoice.consent,
      consent_valid: updatedVoice.consent_valid,
      version: updatedVoice.version,
      updated_at: updatedVoice.updated_at,
    });
    return { voice: updatedVoice, consent: consentRecord, event: 'voice.consent_updated' };
  }

  async patchTrainingSkill(skillId: string, body: TrainingSkillPatchBody): Promise<TrainingSkillOut> {
    await delay(100);
    const base =
      skillId === 'skill_mock_2'
        ? mockSkill('skill_mock_2', { name: 'ollie-firstframe-qwen', semver: '1.0.0', trigger_word: '3dsrx', status: 'promoted' })
        : skillId === 'skill_mock_1'
          ? mockSkill('skill_mock_1')
          : null;
    if (!base) this.mockLibraryFail(404, 'not_found', { resource: 'skill', id: skillId });
    const overrides = this.skillOverrides.get(skillId) ?? {};
    const current = { ...(base as TrainingSkillOut), ...overrides } as TrainingSkillOut;
    if (body.expected_version !== undefined && body.expected_version !== null && body.expected_version !== current.version) {
      this.mockLibraryFail(409, 'stale_version', { current_version: current.version });
    }
    const fields = Object.keys(body).filter((key) => key !== 'expected_version');
    if (fields.length === 0) this.mockLibraryFail(422, 'invalid_input', { fields: ['no fields to update'] });
    if (body.trigger_word !== undefined) {
      const other = skillId === 'skill_mock_1' ? '3dsrx' : '3dsrx_ollie';
      if (body.trigger_word.toLowerCase() === other) {
        this.mockLibraryFail(409, 'trigger_word_conflict', {
          skill_id: skillId,
          trigger_word: body.trigger_word,
          conflict: { trigger_word: body.trigger_word, message: 'trigger_word already used by another active skill' },
        });
      }
      if (!/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(body.trigger_word)) {
        this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'trigger_word']] });
      }
    }
    if (body.recommended_strength !== undefined && (body.recommended_strength < 0 || body.recommended_strength > 2)) {
      this.mockLibraryFail(422, 'invalid_input', { fields: [['body', 'recommended_strength']] });
    }
    const toList = (value: string[] | string | null | undefined, fallback: string[]): string[] => {
      if (value === undefined || value === null) return fallback;
      if (Array.isArray(value)) return value.map((item) => String(item).trim()).filter(Boolean);
      return value.split(',').map((item) => item.trim()).filter(Boolean);
    };
    const updated = mockSkill(skillId, {
      ...current,
      ...(body.trigger_word !== undefined ? { trigger_word: body.trigger_word } : {}),
      ...(body.recommended_strength !== undefined ? { recommended_strength: body.recommended_strength } : {}),
      ...(body.compatible_engine_versions !== undefined
        ? { compatible_engine_versions: toList(body.compatible_engine_versions, current.compatible_engine_versions) }
        : {}),
      ...(body.known_failures !== undefined ? { known_failures: toList(body.known_failures, current.known_failures) } : {}),
      ...(body.prohibited_uses !== undefined ? { prohibited_uses: toList(body.prohibited_uses, current.prohibited_uses) } : {}),
      ...(body.notes !== undefined ? { notes: body.notes } : {}),
      ...(body.tags !== undefined ? { tags: toList(body.tags, current.tags) } : {}),
      ...(body.license !== undefined ? { license: body.license } : {}),
      version: current.version + 1,
      updated_at: new Date().toISOString(),
    });
    this.skillOverrides.set(skillId, {
      ...overrides,
      trigger_word: updated.trigger_word,
      recommended_strength: updated.recommended_strength,
      compatible_engine_versions: updated.compatible_engine_versions,
      known_failures: updated.known_failures,
      prohibited_uses: updated.prohibited_uses,
      notes: updated.notes,
      tags: updated.tags,
      license: updated.license,
      version: updated.version,
      updated_at: updated.updated_at,
    });
    return updated;
  }

  /* Operations（W4 唯讀；mock 回示意資料，C: 掃描刻意回 unknown／scan_executed=false） */

  async systemDisk(): Promise<SystemDiskOut> {
    await delay(20);
    return mockDiskUsage();
  }

  async systemCScan(): Promise<CScanStatusOut> {
    await delay(20);
    return mockCScanStatus();
  }

  async systemBackups(): Promise<BackupsStatusOut> {
    await delay(20);
    return mockBackupsStatus();
  }

  async systemGpu(): Promise<GpuMetricsOut> {
    await delay(20);
    return mockGpuMetrics();
  }

  async systemStatus(options: { recent_limit?: number } = {}): Promise<SystemStatusOut> {
    await delay(20);
    const status = mockSystemStatus();
    const limit = Math.max(0, Math.min(50, options.recent_limit ?? 5));
    status.jobs.recent_renders = status.jobs.recent_renders.slice(0, limit);
    status.jobs.recent_failures = status.jobs.recent_failures.slice(0, limit);
    return status;
  }

  async systemGpuHistory(filters: GpuHistoryFilters = {}): Promise<GpuHistoryOut> {
    await delay(20);
    const history = mockGpuHistory();
    const limit = Math.max(1, Math.min(5000, filters.limit ?? 200));
    const hours = Math.max(0.05, Math.min(720, filters.hours ?? history.window_hours));
    let samples = history.samples.slice(-limit);
    if (filters.gpu_index !== undefined) {
      samples = samples
        .map((sample) => ({ ...sample, gpus: sample.gpus.filter((gpu) => gpu.index === filters.gpu_index) }))
        .filter((sample) => sample.gpus.length > 0);
    }
    return {
      ...history,
      window_hours: hours,
      gpu_index: filters.gpu_index ?? null,
      samples,
      count: samples.length,
      total: samples.length,
      latest: samples[samples.length - 1] ?? null,
    };
  }

  async systemCScanHistory(filters: CScanHistoryFilters = {}): Promise<CScanHistoryOut> {
    await delay(20);
    const history = mockCScanHistory();
    return {
      ...history,
      include_findings: Boolean(filters.include_findings),
      paths_included: Boolean(filters.include_findings),
      alerts_only: Boolean(filters.alerts_only),
    };
  }

  async systemOpenApiSummary(): Promise<OpenApiSummaryOut> {
    await delay(20);
    return mockOpenApiSummary();
  }

  private gpuLeases: GpuLeasesResponse = mockGpuLeases();

  async listGpuLeases(filters: GpuLeaseFilters = {}): Promise<GpuLeasesResponse> {
    await delay(20);
    const response = this.gpuLeases;
    const leases = response.leases.filter((lease) => {
      if (filters.state && lease.state !== filters.state) return false;
      if (filters.job_type && lease.job_type !== filters.job_type) return false;
      if (filters.active !== undefined && (lease.state === 'active' && !lease.expired) !== filters.active) return false;
      return true;
    });
    const counts = { active: 0, expired: 0, released: 0, other: 0 };
    for (const lease of response.leases) {
      if (lease.state === 'active' && !lease.expired) counts.active += 1;
      else if (lease.expired) counts.expired += 1;
      else if (lease.state === 'released') counts.released += 1;
      else counts.other += 1;
    }
    const page = leases.slice(0, filters.limit ?? 200);
    return {
      ...response,
      leases: page,
      count: page.length,
      total: response.leases.length,
      counts,
      active_count: counts.active,
    };
  }

  async systemPrincipal(): Promise<SystemPrincipalOut> {
    await delay(10);
    return {
      agent: 'mock-admin',
      scopes: [...MOCK_SCOPES],
      admin: true,
      series_restricted: false,
    };
  }

  private recordMockOpsRun(
    kind: 'c_scan' | 'backup',
    action: string,
    params: Record<string, unknown>,
  ): OpsRunOut {
    const now = new Date().toISOString();
    const runId = `${kind.replace('_', '-')}-mock-${this.opsRuns.length + 1}`;
    const outcome = kind === 'c_scan' ? 'clean' : 'completed';
    const run: OpsRunOut = {
      run_id: runId,
      kind,
      action,
      status: 'completed',
      outcome,
      returncode: 0,
      timed_out: false,
      started_at: now,
      finished_at: now,
      duration_sec: 0.01,
      params,
      actor: 'mock-admin',
      script: kind === 'c_scan' ? 'zero-c-scan.ps1' : 'backup-tela-workbench.ps1',
      argv: [],
      timeout_sec: kind === 'c_scan' ? 900 : 1800,
      error: null,
      stdout_tail: 'mock run（不執行真實腳本）',
      stderr_tail: null,
      receipt_path: `logs/ops-runs/${runId}.json`,
    };
    this.opsRuns.unshift(run);
    return run;
  }

  async runCScan(body: CScanRunBody = {}): Promise<OpsRunOut> {
    await delay(60);
    const params = {
      hours: body.hours ?? 24,
      max_list: body.max_list ?? 100,
      update_baseline: body.update_baseline ?? false,
    };
    if (params.hours < 1 || params.hours > 720 || params.max_list < 1 || params.max_list > 1000) {
      this.fail(422, 'invalid_input', 'hours 1–720 / max_list 1–1000');
    }
    return this.recordMockOpsRun('c_scan', 'c_scan', params);
  }

  async runBackup(body: BackupRunBody = {}): Promise<OpsRunOut> {
    await delay(60);
    const params = {
      force: Boolean(body.force),
      verify_only: Boolean(body.verify_only),
    };
    return this.recordMockOpsRun(
      'backup',
      params.verify_only ? 'backup_verify' : 'backup',
      params,
    );
  }

  async listOpsRuns(filters: OpsRunFilters = {}): Promise<OpsRunsResponse> {
    await delay(20);
    const runs = this.opsRuns
      .filter((run) => (filters.kind ? run.kind === filters.kind : true))
      .slice(0, filters.limit ?? 20);
    return { runs, count: runs.length, checked_at: new Date().toISOString() };
  }

  async getOpsRun(runId: string): Promise<OpsRunOut> {
    await delay(20);
    const found = this.opsRuns.find((run) => run.run_id === runId);
    if (!found) this.fail(404, 'ops_run_not_found', `找不到 ops run ${runId}`);
    return found as OpsRunOut;
  }

  /* Webhook 訂閱管理（admin；mock 不發 HTTP） */

  async listWebhooks(
    filters: { enabled?: boolean; event?: string; limit?: number } = {},
  ): Promise<WebhookSubscriptionListOut> {
    await delay(20);
    const items = this.webhooks.filter((item) => {
      if (filters.enabled !== undefined && Boolean(item.enabled) !== filters.enabled) return false;
      const events = Array.isArray(item.events) ? (item.events as string[]) : [];
      if (filters.event && filters.event !== '*' && !events.includes(filters.event) && !events.includes('*')) {
        return false;
      }
      return true;
    });
    const limit = filters.limit ?? 100;
    return {
      count: Math.min(items.length, limit),
      items: items.slice(0, limit) as unknown as WebhookSubscriptionOut[],
      legacy: {
        configured: false,
        events: [],
        signed: false,
        host: null,
        allow_online: false,
        allowed_hosts: [],
      },
      checked_at: MOCK_TS,
    };
  }

  async createWebhook(body: WebhookSubscriptionCreateBody): Promise<WebhookSubscriptionOut> {
    await delay(60);
    if (!body.name.trim() || !body.url.trim()) {
      this.fail(422, 'invalid_input', 'name 與 url 必填');
    }
    if (!Array.isArray(body.events) || body.events.length === 0) {
      this.fail(422, 'invalid_input', '至少需要一個 event');
    }
    this.webhookCounter += 1;
    const id = `wh_mock_${this.webhookCounter}`;
    const secret = `whsec_mock_secret_${this.webhookCounter}`;
    const record: Record<string, unknown> = {
      id,
      name: body.name.trim(),
      url: body.url.trim(),
      host: '127.0.0.1',
      events: body.events,
      description: body.description ?? null,
      enabled: body.enabled !== false,
      signed: true,
      secret_present: true,
      secret_masked: `whsec_…${secret.slice(-4)}`,
      created_by: 'mock-admin',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
      last_delivery_at: null,
      last_status: null,
      last_status_code: null,
      last_error: null,
    };
    this.webhooks.unshift(record);
    return { ...record, secret, secret_returned_once: true } as unknown as WebhookSubscriptionOut;
  }

  async getWebhook(webhookId: string): Promise<WebhookSubscriptionOut> {
    await delay(20);
    const found = this.webhooks.find((item) => item.id === webhookId);
    if (!found) this.fail(404, 'webhook_not_found', `找不到 webhook ${webhookId}`);
    return found as unknown as WebhookSubscriptionOut;
  }

  async updateWebhook(
    webhookId: string,
    body: WebhookSubscriptionUpdateBody,
  ): Promise<WebhookSubscriptionOut> {
    await delay(60);
    const found = this.webhooks.find((item) => item.id === webhookId);
    if (!found) this.fail(404, 'webhook_not_found', `找不到 webhook ${webhookId}`);
    const record = found as Record<string, unknown>;
    for (const key of ['name', 'url', 'events', 'description', 'enabled'] as const) {
      if (body[key] !== undefined) record[key] = body[key];
    }
    record.updated_at = MOCK_TS;
    if (body.rotate_secret) {
      this.webhookCounter += 1;
      const secret = `whsec_mock_secret_${this.webhookCounter}`;
      record.secret_masked = `whsec_…${secret.slice(-4)}`;
      return { ...record, secret, secret_returned_once: true } as unknown as WebhookSubscriptionOut;
    }
    return record as unknown as WebhookSubscriptionOut;
  }

  async deleteWebhook(webhookId: string): Promise<WebhookDeleteResultOut> {
    await delay(60);
    const index = this.webhooks.findIndex((item) => item.id === webhookId);
    if (index < 0) this.fail(404, 'webhook_not_found', `找不到 webhook ${webhookId}`);
    this.webhooks.splice(index, 1);
    delete this.webhookDeliveries[webhookId];
    return { deleted: true, id: webhookId };
  }

  async testWebhook(webhookId: string): Promise<WebhookTestResultOut> {
    await delay(80);
    const found = this.webhooks.find((item) => item.id === webhookId);
    if (!found) this.fail(404, 'webhook_not_found', `找不到 webhook ${webhookId}`);
    const record = found as Record<string, unknown>;
    const deliveryId = `whd_mock_${Date.now()}`;
    const receipt = {
      configured: true,
      subscription_id: webhookId,
      event: 'webhook.test',
      status: 'delivered',
      delivered: true,
      status_code: 200,
      attempts: [{ attempt: 1, status_code: 200, error: null, retryable: false, duration_ms: 12 }],
      attempt_count: 1,
      duration_ms: 12,
      error: null,
      trigger: 'test',
    };
    const delivery = {
      id: deliveryId,
      subscription_id: webhookId,
      event: 'webhook.test',
      payload_id: 'evt_mock_test',
      status: 'delivered',
      delivered: true,
      status_code: 200,
      attempts: 1,
      duration_ms: 12,
      error: null,
      trigger: 'test',
      receipt,
      created_at: MOCK_TS,
    };
    (this.webhookDeliveries[webhookId] ??= []).unshift(delivery);
    record.last_delivery_at = MOCK_TS;
    record.last_status = 'delivered';
    record.last_status_code = 200;
    record.last_error = null;
    return {
      webhook_id: webhookId,
      event: 'webhook.test',
      webhook: receipt,
      delivery_id: deliveryId,
      subscription: record as unknown as WebhookSubscriptionOut,
    };
  }

  async listWebhookDeliveries(
    webhookId: string,
    limit = 50,
  ): Promise<WebhookDeliveryListOut> {
    await delay(20);
    if (!this.webhooks.some((item) => item.id === webhookId)) {
      this.fail(404, 'webhook_not_found', `找不到 webhook ${webhookId}`);
    }
    const items = (this.webhookDeliveries[webhookId] ?? []).slice(0, limit);
    return {
      subscription_id: webhookId,
      count: items.length,
      items: items as unknown as WebhookDeliveryListOut['items'],
    };
  }

  /* 每日報表 */

  private mockDailyReport(day: string, stored: boolean, push = false): DailyReportOut {
    const report: DailyReportOut = {
      schema: 'tela.ops.daily_report.v1',
      id: `dr_${day.replace(/-/g, '')}`,
      day,
      generated_at: MOCK_TS,
      trigger: stored ? 'api' : 'lazy',
      generated_by: 'mock-admin',
      timezone: 'UTC',
      window: { start: `${day}T00:00:00Z`, end: `${day}T23:59:59Z` },
      revision: stored ? 1 : 0,
      stored,
      cached: stored,
      snapshot: {
        captured_at: MOCK_TS,
        is_current_day: true,
        note: 'mock snapshot（不發 HTTP）',
      },
      renders: { total: 2, succeeded_today: 1, failed_today: 0 },
      jobs: { total: 3, backlog: 1 },
      qa: { total: 2, pending_current: 1 },
      deliveries: { total: 1 },
      failures: { items: [], by_kind: { jobs: 0, renders: 0, reviews: 0 } },
      disk: { available: true, free_bytes: 520_000_000_000, snapshot_at: MOCK_TS },
      gpu: { status: 'available', count: 2, snapshot_at: MOCK_TS },
      gpu_leases: { active_count: 1, total: 1, snapshot_at: MOCK_TS },
      backups: { status: 'none', count: 0, snapshot_at: MOCK_TS },
      webhook: null,
    };
    if (push) {
      report.webhook = {
        event: 'report.daily',
        schema: 'tela.webhook.daily_report.v1',
        payload_id: 'evt_report_mock',
        delivered: false,
        legacy: { status: 'not_configured', delivered: false },
        managed: { attempted: 0, delivered: 0 },
      };
    }
    return report;
  }

  async getDailyReport(options: { day?: string; refresh?: boolean } = {}): Promise<DailyReportOut> {
    await delay(20);
    const day = options.day?.trim() || '2026-12-19';
    if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) this.fail(422, 'invalid_day', `invalid day ${day}`);
    return this.mockDailyReport(day, false);
  }

  async generateDailyReport(body: DailyReportGenerateBody = {}): Promise<DailyReportOut> {
    await delay(80);
    const day = body.day?.trim() || '2026-12-19';
    if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) this.fail(422, 'invalid_day', `invalid day ${day}`);
    return this.mockDailyReport(day, true, body.push !== false);
  }

  /* GPU 租約申請／釋放 */

  async acquireGpuLease(body: GpuLeaseCreateBody): Promise<GpuLeaseOut> {
    await delay(60);
    if (!body.job_type?.trim() || !body.target?.trim() || !body.vram_mb || body.vram_mb <= 0) {
      this.fail(422, 'invalid_input', 'job_type／target／vram_mb 必填');
    }
    const now = Math.floor(Date.now() / 1000);
    this.gpuLeases.leases.unshift({
      id: `gl_mock_${now}`,
      job_type: body.job_type,
      target: body.target,
      vram_mb: body.vram_mb,
      mode: body.mode ?? 'shared',
      preemptible: Boolean(body.preemptible),
      origin: 'http',
      owner: 'mock-admin',
      ttl_sec: body.ttl_sec ?? 60,
      state: 'active',
      expired: false,
      lease_expires_at: now + (body.ttl_sec ?? 60),
      heartbeat_at: now,
      created_at: now,
      lease_token_present: true,
    });
    return this.gpuLeases.leases[0];
  }

  async releaseGpuLease(leaseId: string): Promise<GpuLeaseReleaseResultOut> {
    await delay(60);
    const lease = this.gpuLeases.leases.find((item) => item.id === leaseId);
    if (!lease) this.fail(404, 'gpu_lease_not_found', `找不到租約 ${leaseId}`);
    const target = lease as GpuLeaseOut;
    const already = target.state === 'released';
    target.state = 'released';
    return { ...target, released: true, already_released: already, was_active: !already };
  }

  /* A/B 盲審 session */

  private seedBlindReviews(): Record<string, Record<string, unknown>> {
    const session: Record<string, unknown> = {
      id: 'brs_mock_seed',
      title: 'Ollie 盲審（mock）',
      job_id: null,
      skill_id: null,
      series_id: 'ollie',
      status: 'open',
      item_count: 2,
      created_by: 'mock-admin',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
      closed_by: null,
      closed_at: null,
      salt_present: true,
      items: [
        {
          id: 'bri_mock_1',
          pair_id: 'pair_001',
          position: 0,
          prompt: 'Ollie 在沙灘',
          base_image: 'blind/base_1.png',
          candidate_image: 'blind/cand_1.png',
          base_sha256: 'a'.repeat(64),
          candidate_sha256: 'b'.repeat(64),
          a_is_candidate: true,
        },
        {
          id: 'bri_mock_2',
          pair_id: 'pair_002',
          position: 1,
          prompt: 'Pinch 在海邊',
          base_image: 'blind/base_2.png',
          candidate_image: 'blind/cand_2.png',
          base_sha256: 'c'.repeat(64),
          candidate_sha256: 'd'.repeat(64),
          a_is_candidate: false,
        },
      ],
      votes: [
        {
          item_id: 'bri_mock_1',
          reviewer_id: 'rev_mock_1',
          reviewer: 'reviewer-1',
          vote: 'a',
          created_at: MOCK_TS,
          updated_at: MOCK_TS,
        },
      ],
      reviewer_count: 1,
      warning: 'organizer view contains the secret A/B mapping; keep it away from reviewers',
    };
    return { brs_mock_seed: session };
  }

  private blindProgress(session: Record<string, unknown>, reviewerId: string): BlindReviewProgressOut {
    const items = (session.items as Array<Record<string, unknown>>) ?? [];
    const votes = (session.votes as Array<Record<string, unknown>>) ?? [];
    const answered = votes.filter((vote) => vote.reviewer_id === reviewerId).length;
    return { total: items.length, answered, remaining: Math.max(0, items.length - answered) };
  }

  async createBlindReview(body: BlindReviewCreateBody): Promise<BlindReviewSessionOut> {
    await delay(80);
    if (!Array.isArray(body.pairs) || body.pairs.length === 0) {
      this.fail(422, 'invalid_input', 'pairs 至少 1 對');
    }
    this.blindCounter += 1;
    const id = `brs_mock_${this.blindCounter}`;
    const items = body.pairs.map((pair, index) => ({
      id: `bri_mock_${this.blindCounter}_${index + 1}`,
      pair_id: pair.id || `pair_${String(index + 1).padStart(3, '0')}`,
      position: index,
      prompt: pair.prompt ?? '',
      base_image: pair.base_image,
      candidate_image: pair.candidate_image,
      base_sha256: 'a'.repeat(64),
      candidate_sha256: 'b'.repeat(64),
      a_is_candidate: index % 2 === 0,
    }));
    const session: Record<string, unknown> = {
      id,
      title: body.title?.trim() || 'Tela training A/B blind review',
      job_id: body.job_id ?? null,
      skill_id: body.skill_id ?? null,
      series_id: body.series_id ?? 'ollie',
      status: 'open',
      item_count: items.length,
      created_by: 'mock-admin',
      created_at: MOCK_TS,
      updated_at: MOCK_TS,
      closed_by: null,
      closed_at: null,
      salt_present: true,
      items,
      votes: [],
      reviewer_count: 0,
      warning: 'organizer view contains the secret A/B mapping; keep it away from reviewers',
    };
    this.blindSessions[id] = session;
    return session as unknown as BlindReviewSessionOut;
  }

  async getBlindReview(sessionId: string): Promise<BlindReviewSessionOut> {
    await delay(20);
    const session = this.blindSessions[sessionId];
    if (!session) this.fail(404, 'not_found', `找不到盲審 session ${sessionId}`);
    const votes = (session.votes as Array<Record<string, unknown>>) ?? [];
    session.reviewer_count = new Set(votes.map((vote) => vote.reviewer_id)).size;
    return session as unknown as BlindReviewSessionOut;
  }

  async nextBlindReviewItem(sessionId: string): Promise<BlindReviewNextOut> {
    await delay(40);
    const session = this.blindSessions[sessionId];
    if (!session) this.fail(404, 'not_found', `找不到盲審 session ${sessionId}`);
    if (session.status !== 'open') this.fail(409, 'blind_review_closed', 'session 已關閉');
    const reviewerId = 'mock-reviewer';
    const items = (session.items as Array<Record<string, unknown>>) ?? [];
    const votes = (session.votes as Array<Record<string, unknown>>) ?? [];
    const next = items.find(
      (item) => !votes.some((vote) => vote.item_id === item.id && vote.reviewer_id === reviewerId),
    );
    const progress = this.blindProgress(session, reviewerId);
    if (!next) {
      return {
        session_id: sessionId,
        title: String(session.title),
        done: true,
        item: null,
        progress,
      };
    }
    const base = `/api/v1/training/blind-reviews/${encodeURIComponent(sessionId)}/items/${encodeURIComponent(String(next.id))}/image`;
    return {
      session_id: sessionId,
      title: String(session.title),
      done: false,
      item: {
        id: String(next.id),
        number: Number(next.position) + 1,
        prompt: String(next.prompt ?? ''),
        a_url: `${base}/a`,
        b_url: `${base}/b`,
      },
      progress,
    };
  }

  async fetchBlindReviewImage(imagePath: string): Promise<AssetBlobResult> {
    await delay(10);
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="#1f2937"/><text x="160" y="96" fill="#e5e7eb" text-anchor="middle">${imagePath}</text></svg>`;
    return { blob: new Blob([svg], { type: 'image/svg+xml' }), contentType: 'image/svg+xml' };
  }

  async submitBlindReviewVote(
    sessionId: string,
    body: BlindReviewVoteIn,
  ): Promise<BlindReviewVoteResultOut> {
    await delay(40);
    const session = this.blindSessions[sessionId];
    if (!session) this.fail(404, 'not_found', `找不到盲審 session ${sessionId}`);
    if (session.status !== 'open') this.fail(409, 'blind_review_closed', 'session 已關閉');
    const items = (session.items as Array<Record<string, unknown>>) ?? [];
    if (!items.some((item) => item.id === body.item_id)) {
      this.fail(404, 'not_found', `找不到盲審 item ${body.item_id}`);
    }
    const reviewerId = 'mock-reviewer';
    const votes = (session.votes as Array<Record<string, unknown>>) ?? [];
    const existing = votes.find(
      (vote) => vote.item_id === body.item_id && vote.reviewer_id === reviewerId,
    );
    if (existing) {
      existing.vote = body.vote;
      existing.updated_at = MOCK_TS;
    } else {
      votes.push({
        item_id: body.item_id,
        reviewer_id: reviewerId,
        reviewer: 'mock-reviewer',
        vote: body.vote,
        created_at: MOCK_TS,
        updated_at: MOCK_TS,
      });
    }
    session.votes = votes;
    return {
      session_id: sessionId,
      item_id: body.item_id,
      vote: body.vote,
      recorded: true,
      updated: Boolean(existing),
      progress: this.blindProgress(session, reviewerId),
    };
  }

  async closeBlindReview(sessionId: string): Promise<BlindReviewCloseOut> {
    await delay(60);
    const session = this.blindSessions[sessionId];
    if (!session) this.fail(404, 'not_found', `找不到盲審 session ${sessionId}`);
    const already = session.status === 'closed';
    session.status = 'closed';
    session.closed_by = 'mock-admin';
    session.closed_at = MOCK_TS;
    return {
      session_id: sessionId,
      closed: true,
      already_closed: already,
      status: 'closed',
      closed_at: MOCK_TS,
    };
  }

  async aggregateBlindReview(
    sessionId: string,
    includeUnblinded = false,
  ): Promise<BlindReviewAggregateOut> {
    await delay(40);
    const session = this.blindSessions[sessionId];
    if (!session) this.fail(404, 'not_found', `找不到盲審 session ${sessionId}`);
    const items = (session.items as Array<Record<string, unknown>>) ?? [];
    const votes = (session.votes as Array<Record<string, unknown>>) ?? [];
    const counts: Record<BlindReviewVoteChoice, number> = {
      a: 0,
      b: 0,
      tie: 0,
      both_bad: 0,
      skip: 0,
    };
    let candidateWins = 0;
    let baseWins = 0;
    for (const vote of votes) {
      const choice = String(vote.vote) as BlindReviewVoteChoice;
      if (choice in counts) counts[choice] += 1;
      const item = items.find((entry) => entry.id === vote.item_id);
      if (!item) continue;
      if (choice === 'tie' || choice === 'both_bad' || choice === 'skip') continue;
      if ((choice === 'a') === Boolean(item.a_is_candidate)) candidateWins += 1;
      else baseWins += 1;
    }
    const scored = candidateWins + baseWins + counts.tie;
    const preference = scored ? (candidateWins + 0.5 * counts.tie) / scored : null;
    const conclusion =
      preference === null ? 'undecided' : preference > 0.5 ? 'candidate' : preference < 0.5 ? 'base' : 'tie';
    const perItem = items.map((item) => {
      const itemVotes = votes.filter((vote) => vote.item_id === item.id);
      const itemCounts: Record<BlindReviewVoteChoice, number> = { a: 0, b: 0, tie: 0, both_bad: 0, skip: 0 };
      for (const vote of itemVotes) {
        const choice = String(vote.vote) as BlindReviewVoteChoice;
        if (choice in itemCounts) itemCounts[choice] += 1;
      }
      const aIsCandidate = Boolean(item.a_is_candidate);
      return {
        item_id: String(item.id),
        pair_id: String(item.pair_id),
        a_is_candidate: aIsCandidate,
        votes: itemVotes.length,
        counts: itemCounts,
        candidate_wins: aIsCandidate ? itemCounts.a : itemCounts.b,
        base_wins: aIsCandidate ? itemCounts.b : itemCounts.a,
        ties: itemCounts.tie,
        both_bad: itemCounts.both_bad,
        skipped: itemCounts.skip,
      };
    });
    return {
      session_id: sessionId,
      title: String(session.title),
      status: String(session.status),
      mapping_source: 'server_salt',
      items_total: items.length,
      items_voted: perItem.filter((item) => item.votes > 0).length,
      votes_received: votes.length,
      votes_total: votes.length,
      unblinded_votes: [],
      unblinded_count: 0,
      unblinded_excluded: false,
      include_unblinded: includeUnblinded,
      total: votes.length,
      voted: votes.length,
      decided: votes.length - counts.skip,
      completed: items.length > 0 && perItem.every((item) => item.votes > 0),
      reviewers: Array.from(new Set(votes.map((vote) => String(vote.reviewer_id)))).map((reviewerId) => ({
        reviewer_id: reviewerId,
        reviewer: String(votes.find((vote) => vote.reviewer_id === reviewerId)?.reviewer ?? ''),
        votes: votes.filter((vote) => vote.reviewer_id === reviewerId).length,
      })),
      reviewer_count: new Set(votes.map((vote) => vote.reviewer_id)).size,
      counts,
      candidate_wins: candidateWins,
      base_wins: baseWins,
      ties: counts.tie,
      both_bad: counts.both_bad,
      skipped: counts.skip,
      scored,
      candidate_win_rate: scored ? Number((candidateWins / scored).toFixed(4)) : null,
      base_win_rate: scored ? Number((baseWins / scored).toFixed(4)) : null,
      tie_rate: scored ? Number((counts.tie / scored).toFixed(4)) : null,
      preference_score: preference !== null ? Number(preference.toFixed(4)) : null,
      conclusion,
      per_item: perItem,
      by_reviewer: [],
    };
  }

  /* 角色相似度 */

  async characterSimilarity(
    characterId: string,
    body: CharacterSimilarityRequestBody = {},
  ): Promise<CharacterSimilarityOut> {
    await delay(80);
    const target = this.libraryCharacters.find((item) => item.id === characterId);
    if (!target) this.fail(404, 'not_found', `找不到角色卡 ${characterId}`);
    const candidates = this.libraryCharacters.filter((item) => item.id !== characterId);
    const comparisons = candidates.slice(0, 5).map((candidate, index) => ({
      candidate: {
        id: candidate.id,
        name: candidate.name,
        role: candidate.role,
        status: candidate.status,
        series_id: candidate.series_id,
        reference_image_count: candidate.reference_images.length,
      },
      score: index === 0 ? 0.91 : 0.35,
      suggestion: index === 0 ? 'advisory_same_character_suspected' : 'distinct',
      within_threshold: index === 0,
      advisory: true,
      components: { text: index === 0 ? 0.9 : 0.3 },
    }));
    comparisons.sort((a, b) => b.score - a.score);
    return {
      character_id: target.id,
      name: target.name,
      mode: body.mode ?? 'auto',
      backend: 'local',
      provider: 'tela',
      model: 'local_feature_hash',
      model_version: 'v1',
      semantic: false,
      reliability: 'low',
      advisory: true,
      thresholds: { duplicate: 0.8, related: 0.65 },
      duplicate_threshold: 0.8,
      related_threshold: 0.65,
      compared_count: comparisons.length,
      truncated: false,
      comparisons,
      best_match: comparisons[0] ?? null,
      suggestions: comparisons
        .filter((item) => item.suggestion !== 'distinct')
        .map((item) => ({
          character_id: item.candidate.id,
          name: item.candidate.name,
          score: item.score,
          suggestion: item.suggestion,
        })),
      reference_images_considered: target.reference_images.length,
      missing_reference_images: [],
      computed_at: MOCK_TS,
      notes: [
        'no external similarity backend configured; using local deterministic text/image feature similarity',
      ],
    };
  }

  /* artifact／render 刪除（admin） */

  async deleteArtifact(
    artifactId: string,
    options: ArtifactDeleteOptions = {},
  ): Promise<ArtifactDeleteResultOut> {
    await delay(60);
    const already = this.deletedArtifacts.has(artifactId);
    this.deletedArtifacts.add(artifactId);
    return {
      id: artifactId,
      episode_id: 'EP07',
      kind: 'srt',
      deleted: true,
      already_deleted: already,
      soft_deleted: true,
      deleted_at: MOCK_TS,
      deleted_by: 'mock-admin',
      file_deleted: !already,
      file_deleted_reason: already ? 'already_deleted' : null,
      reclaimed_bytes: already ? 0 : 512,
      cascaded: options.cascade ? [{ id: 'art_mock_child' }] : [],
      forced: Boolean(options.force),
      references_at_force: [],
      event: 'delivery.artifact.deleted',
    };
  }

  async deleteRender(
    renderId: string,
    options: RenderDeleteOptions = {},
  ): Promise<RenderDeleteResultOut> {
    await delay(60);
    const already = this.deletedRenders.has(renderId);
    this.deletedRenders.add(renderId);
    return {
      id: renderId,
      deleted: true,
      already_deleted: already,
      soft_deleted: true,
      series_id: 'ollie',
      file_deleted: !already,
      reclaimed_bytes: already ? 0 : 1024,
      files_deleted: already ? [] : [{ path: `clips/${renderId}.mp4`, reclaimed_bytes: 1024 }],
      references: [],
      forced: Boolean(options.force || options.cascade),
      warnings: options.force ? ['forced deletion left references in place'] : [],
      event: 'render.deleted',
    };
  }
}

/* ── SSE helper（fetch stream；帶 Bearer，避免 EventSource 不能帶 Authorization 的限制） ── */

export interface StreamEventsOptions {
  since?: number;
  signal?: AbortSignal;
  onOpen?: () => void;
  onEvent?: (event: EventItemOut) => void;
  onError?: (error: ApiError) => void;
  onCursor?: (cursor: number) => void;
  retryDelayMs?: number;
  maxBatches?: number;
}

export interface ParsedSseBlock {
  id?: string;
  event?: string;
  data?: string;
  retry?: number;
}

export function parseSseBlock(block: string): ParsedSseBlock | null {
  const parsed: ParsedSseBlock = {};
  const data: string[] = [];
  for (const rawLine of block.split(/\r?\n/)) {
    const line = rawLine.trimEnd();
    if (!line || line.startsWith(':')) continue;
    const idx = line.indexOf(':');
    const field = idx >= 0 ? line.slice(0, idx) : line;
    const value = idx >= 0 ? line.slice(idx + 1).replace(/^ /, '') : '';
    if (field === 'id') parsed.id = value;
    else if (field === 'event') parsed.event = value;
    else if (field === 'retry') {
      const n = Number(value);
      if (Number.isFinite(n)) parsed.retry = n;
    } else if (field === 'data') data.push(value);
  }
  if (data.length > 0) parsed.data = data.join('\n');
  if (parsed.id === undefined && parsed.data === undefined && parsed.retry === undefined) return null;
  return parsed;
}

export function parseSseText(text: string): ParsedSseBlock[] {
  return text
    .split(/\r?\n\r?\n/)
    .map(parseSseBlock)
    .filter((block): block is ParsedSseBlock => block !== null);
}

function sleepWithSignal(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted) {
      resolve();
      return;
    }
    const timer = setTimeout(resolve, ms);
    if (signal) {
      signal.addEventListener(
        'abort',
        () => {
          clearTimeout(timer);
          resolve();
        },
        { once: true },
      );
    }
  });
}

export async function streamTelaEvents(options: StreamEventsOptions = {}): Promise<void> {
  const baseUrl = getApiBaseUrl();
  let since = Math.max(0, options.since ?? 0);
  let lastCursor = since;
  let batches = 0;
  let retryDelay = options.retryDelayMs ?? 2000;
  const signal = options.signal;

  const handleBlock = (block: ParsedSseBlock): void => {
    if (block.retry !== undefined) retryDelay = Math.max(500, block.retry);
    if (!block.data) return;
    try {
      const event = JSON.parse(block.data) as EventItemOut;
      const cursor = typeof event.cursor === 'number' ? event.cursor : Number(block.id ?? NaN);
      if (Number.isFinite(cursor) && cursor > lastCursor) {
        lastCursor = cursor;
        since = cursor;
        options.onCursor?.(cursor);
      }
      options.onEvent?.(event);
    } catch {
      /* 忽略非 JSON data frame */
    }
  };

  while (!signal?.aborted) {
    const token = currentToken();
    const url = `${baseUrl}/events?since=${since}&timeout=${SSE_TIMEOUT_SECONDS}`;
    const batchStartCursor = since;
    let response: Response;
    try {
      response = await fetch(url, {
        method: 'GET',
        headers: {
          Accept: 'text/event-stream',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        signal,
      });
    } catch {
      if (signal?.aborted) return;
      options.onError?.(
        new ApiError(0, 'network_error', 'SSE 連線失敗（後端未啟動或 CORS 未允許 text/event-stream）', {
          kind: 'network',
        }),
      );
      return;
    }

    if (!response.ok) {
      let text = '';
      try {
        text = await response.text();
      } catch {
        /* ignore */
      }
      let parsed: unknown;
      try {
        parsed = text ? JSON.parse(text) : undefined;
      } catch {
        parsed = undefined;
      }
      const fields = extractErrorFields(response.status, parsed);
      options.onError?.(
        new ApiError(response.status, fields.code, fields.message, {
          details: fields.details,
          requestId: fields.requestId ?? response.headers.get('X-Request-ID') ?? undefined,
        }),
      );
      return;
    }

    options.onOpen?.();
    try {
      if (response.body && typeof response.body.getReader === 'function') {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let boundary = buffer.indexOf('\n\n');
          while (boundary >= 0) {
            const blockText = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            const block = parseSseBlock(blockText);
            if (block) handleBlock(block);
            boundary = buffer.indexOf('\n\n');
          }
        }
        if (buffer.trim()) {
          const block = parseSseBlock(buffer);
          if (block) handleBlock(block);
        }
      } else {
        const text = await response.text();
        for (const block of parseSseText(text)) handleBlock(block);
      }
    } catch {
      if (signal?.aborted) return;
      options.onError?.(
        new ApiError(0, 'network_error', 'SSE 串流中斷（將由後端 Last-Event-ID／since 續接）', {
          kind: 'network',
        }),
      );
      return;
    }

    batches += 1;
    if (options.maxBatches !== undefined && batches >= options.maxBatches) return;
    if (since === batchStartCursor) {
      await sleepWithSignal(retryDelay, signal);
    }
    if (signal?.aborted) return;
  }
}

/** EventSource 版 URL（注意：瀏覽器 EventSource 無法自訂 Authorization header；需同源 proxy 或另走 token 方案） */
export function eventsUrl(since = 0): string {
  return `${getApiBaseUrl()}/events?since=${Math.max(0, since)}&timeout=${SSE_TIMEOUT_SECONDS}`;
}

/** Artifact 內容 URL（GET /episodes/{ep}/artifacts/{id}/content；下載連結需自行帶 Bearer token 或走同源 proxy）。 */
export function artifactContentUrl(episodeId: string, artifactId: string): string {
  return `${getApiBaseUrl()}/episodes/${encodeURIComponent(episodeId)}/artifacts/${encodeURIComponent(artifactId)}/content`;
}

/**
 * Asset 縮圖／內容端點路徑（不含 token，也不含 query token）。
 * 端點需要 Authorization: Bearer，瀏覽器不能直接把 token 放 URL；實際讀取一律透過
 * api.fetchAssetBlob()（fetch + Authorization）取得 Blob 後再建立 blob: URL。
 */
export function assetBlobPath(
  assetId: string,
  variant: 'thumb' | 'content' = 'thumb',
  baseUrl: string = getApiBaseUrl(),
): string {
  return `${normalizeBaseUrl(baseUrl)}/assets/${encodeURIComponent(assetId)}/${variant}`;
}

/**
 * Library asset 縮圖／內容端點路徑（GET /library/assets/{id}/thumb|content）。
 * 同樣需要 Authorization: Bearer；token 不可放 URL，實際讀取一律走 api.fetchLibraryAssetBlob()。
 */
export function libraryAssetBlobPath(
  assetId: string,
  variant: 'thumb' | 'content' = 'thumb',
  baseUrl: string = getApiBaseUrl(),
): string {
  return `${normalizeBaseUrl(baseUrl)}/library/assets/${encodeURIComponent(assetId)}/${variant}`;
}

/* ── 工廠與全域單例 ─────────────────────────────────────── */

export function createApiClient(): TelaApiClient {
  if (getApiMode() === 'live') {
    return new HttpTelaApi(getApiBaseUrl());
  }
  return new MockTelaApi();
}

export const api: TelaApiClient = createApiClient();

export function sessionSeries(): Series {
  return findSeries('ollie');
}

/** 同步校驗：三段式欄位、3dsrx 觸發詞、時間軸 12.25 秒、音樂 low volume under the dialogue（native_music_off 時允許 no music）。 */
export function validatePromptText(
  prompt: string,
  triggerWord: string,
  options?: { musicInstruction?: string },
): string[] {
  const problems: string[] = [];
  const required = ['integrated_multimodal_description', 'overall_soundscape', 'non_diegetic_music'];
  for (const field of required) {
    if (!prompt.includes(field)) problems.push(`缺少三段式欄位：${field}`);
  }
  if (!prompt.includes(triggerWord)) problems.push(`缺少觸發詞：${triggerWord}`);
  if (!prompt.includes('12.25')) problems.push('時間軸需連續覆蓋 0 到 12.25 秒');
  const musicInstruction = options?.musicInstruction;
  if (musicInstruction === 'no music') {
    if (!prompt.toLowerCase().includes('no music')) {
      problems.push('non_diegetic_music 需寫明「no music」（audio_policy=native_music_off）');
    }
  } else if (!prompt.toLowerCase().includes('low volume under the dialogue')) {
    problems.push('non_diegetic_music 需寫明「low volume under the dialogue」');
  }
  return problems;
}
