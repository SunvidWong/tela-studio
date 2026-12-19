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
import type {
  ApiErrorBody,
  AuditReportOut,
  ClaimResponse,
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
} from './backendTypes';

/**
 * Tela Studio typed API client（對齊 integration branch 實際 /api/v1 路由）。
 *
 * 模式：
 *  - `VITE_API_MODE=mock`（預設）：MockTelaApi，不發任何網路請求，頁面使用既有 mock.ts 展示。
 *  - `VITE_API_MODE=live`：HttpTelaApi，fetch + AbortController/timeout + Bearer token。
 *
 * Base URL：`VITE_API_BASE_URL`（預設 `/api/v1`；vite dev server 已把 `/api` proxy 到 127.0.0.1:7860）。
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
  if (storageAvailable()) {
    try {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, value);
    } catch {
      /* localStorage 不可用時忽略（仍有 env token 可用） */
    }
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
  emitTokenChange();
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
  return problems;
}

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
      hint: '請確認後端已在 127.0.0.1:7860 啟動、API base URL 正確，且瀏覽器 CORS 設定允許此來源（或改用 Vite dev proxy 的 /api/v1）。',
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
      hint: '請確認 token 具備所需 scope（read／produce／review／models／train／voice／admin）與系列限制；審核／路由設定需對應 scope。',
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
      hint: staleCodes.has(err.code)
        ? '資料可能已被更新或 lease 已過期；請重新整理取得最新 expected_version 後再送出（不沿用舊通過結果）。'
        : '請重新整理資料後再試。',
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
      hint: '請修正下列問題後重送；422 不會建立任務。',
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
  listModelRoutes(): Promise<RouteOut[]>;
  getModelRoute(task: string): Promise<RouteOut>;
  saveModelRoute(task: string, body: RouteBodyIn): Promise<RouteOut>;
  patchModelRoute(body: ModelRoutePatchBody): Promise<RouteOut>;
  getUsage(filters?: UsageFilters): Promise<UsageResponse>;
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

  async request<T>(path: string, init: RequestOptions = {}): Promise<T> {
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
      return parsed as T;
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

  private idem(options?: RequestOptions): RequestOptions {
    return { ...options, idempotencyKey: options?.idempotencyKey ?? newIdempotencyKey() };
  }

  /* 系統 */

  health(): Promise<HealthResponse> {
    return this.get<HealthResponse>('/health', { auth: false });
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
    const params = new URLSearchParams();
    if (filters.subject_type) params.set('subject_type', filters.subject_type);
    if (filters.gate) params.set('gate', filters.gate);
    if (filters.status) params.set('status', filters.status);
    const qs = params.toString();
    return this.get<ReviewRecordOut[]>(`/reviews/queue${qs ? `?${qs}` : ''}`);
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

class MockTelaApi implements TelaApiClient {
  mode = 'mock' as const;
  baseUrl = '/api/v1（mock，不發網路請求）';

  private fail(status: number, code: string, message?: string): never {
    throw new ApiError(status, code, message);
  }

  async health(): Promise<HealthResponse> {
    await delay(24);
    return { status: 'ok' };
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
