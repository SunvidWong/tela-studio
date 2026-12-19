import {
  APPROVALS,
  ENGINE_STATUS,
  GPU_LEASES,
  GPU_LIST,
  JOBS,
  MODEL_ROUTES,
  PROMPT_TASKS,
  REVIEW_QUEUE,
  SERIES_LIST,
  findSeries,
} from './mock';
import type {
  ApprovalRequest,
  EngineStatus,
  GenerationJob,
  GpuInfo,
  GpuLease,
  ModelRoute,
  PromptTask,
  ReviewItem,
  Series,
} from './types';

/**
 * 前端與後端的介面契約（對應 docs/tela-h3-development-plan.md 第七節 REST /api/v1）。
 * 目前預設走 MockTelaApi；設定 VITE_API_MODE=live 即切換 HttpTelaApi（base URL /api/v1）。
 * 切換方式與端點對照見 frontend/README.md。
 */

export interface OverviewSnapshot {
  gpus: GpuInfo[];
  leases: GpuLease[];
  engine: EngineStatus;
  queue: GenerationJob[];
  reviews: ReviewItem[];
  approvals: ApprovalRequest[];
  routes: ModelRoute[];
}

export interface ClaimPromptResult {
  leaseToken: string;
  expiresAt: string;
  expectedVersion: number;
}

export interface SubmitPromptPayload {
  leaseToken: string;
  expectedVersion: number;
  idempotencyKey: string;
  source: string;
  skillVersion: string;
  nonce: string;
  signature: string;
  prompt: string;
}

export type SubmitPromptResult =
  | { status: 'ready'; problems: string[] }
  | { status: 'rejected'; problems: string[]; httpStatus: 422 }
  | { status: 'conflict'; error: 'stale_version_or_lease_expired'; httpStatus: 409 };

export class ApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string, message?: string) {
    super(message ?? code);
    this.status = status;
    this.code = code;
  }
}

export interface TelaApiClient {
  mode: 'mock' | 'live';
  baseUrl: string;
  getOverview(): Promise<OverviewSnapshot>;
  listSeries(): Promise<Series[]>;
  listPromptTasks(): Promise<PromptTask[]>;
  listJobs(): Promise<GenerationJob[]>;
  getReviewQueue(): Promise<ReviewItem[]>;
  listApprovals(): Promise<ApprovalRequest[]>;
  listModelRoutes(): Promise<ModelRoute[]>;
  claimPromptTask(taskId: string): Promise<ClaimPromptResult>;
  submitPrompt(taskId: string, payload: SubmitPromptPayload): Promise<SubmitPromptResult>;
  cancelJob(jobId: string): Promise<{ jobId: string; status: 'cancelled' }>;
  decideApproval(id: string, decision: 'approve' | 'reject'): Promise<ApprovalRequest>;
}

const delay = (ms = 120) => new Promise<void>((resolve) => window.setTimeout(resolve, ms));

class MockTelaApi implements TelaApiClient {
  mode = 'mock' as const;
  baseUrl = '/api/v1（mock，不發網路請求）';

  async getOverview(): Promise<OverviewSnapshot> {
    await delay(40);
    return {
      gpus: GPU_LIST,
      leases: GPU_LEASES,
      engine: ENGINE_STATUS,
      queue: JOBS.filter((j) => j.status === 'running' || j.status === 'queued'),
      reviews: REVIEW_QUEUE.filter((r) => r.state === 'pending'),
      approvals: APPROVALS,
      routes: MODEL_ROUTES,
    };
  }

  async listSeries(): Promise<Series[]> {
    await delay(30);
    return SERIES_LIST;
  }

  async listPromptTasks(): Promise<PromptTask[]> {
    await delay(30);
    return PROMPT_TASKS;
  }

  async listJobs(): Promise<GenerationJob[]> {
    await delay(30);
    return JOBS;
  }

  async getReviewQueue(): Promise<ReviewItem[]> {
    await delay(30);
    return REVIEW_QUEUE;
  }

  async listApprovals(): Promise<ApprovalRequest[]> {
    await delay(30);
    return APPROVALS;
  }

  async listModelRoutes(): Promise<ModelRoute[]> {
    await delay(30);
    return MODEL_ROUTES;
  }

  async claimPromptTask(taskId: string): Promise<ClaimPromptResult> {
    await delay(180);
    const task = PROMPT_TASKS.find((t) => t.id === taskId);
    if (!task) throw new ApiError(404, 'not_found', `找不到工單 ${taskId}`);
    if (task.leaseToken) throw new ApiError(409, 'already_leased', '工單已被其他 agent 領取（lease 中）');
    return {
      leaseToken: `lease_${Math.random().toString(16).slice(2, 6)}`,
      expiresAt: new Date(Date.now() + 300_000).toISOString(),
      expectedVersion: task.expectedVersion,
    };
  }

  async submitPrompt(taskId: string, payload: SubmitPromptPayload): Promise<SubmitPromptResult> {
    await delay(220);
    const task = PROMPT_TASKS.find((t) => t.id === taskId);
    if (!task) throw new ApiError(404, 'not_found', `找不到工單 ${taskId}`);
    if (payload.expectedVersion !== task.expectedVersion) {
      return { status: 'conflict', error: 'stale_version_or_lease_expired', httpStatus: 409 };
    }
    if (payload.source !== 'h3-prompt-writing' || !payload.nonce || !payload.signature) {
      return { status: 'rejected', problems: ['來源憑證無效：需 source=h3-prompt-writing、nonce 與簽名'], httpStatus: 422 };
    }
    const problems = validatePromptText(payload.prompt, task.triggerWord);
    if (problems.length > 0) return { status: 'rejected', problems, httpStatus: 422 };
    return { status: 'ready', problems: [] };
  }

  async cancelJob(jobId: string): Promise<{ jobId: string; status: 'cancelled' }> {
    await delay(150);
    return { jobId, status: 'cancelled' };
  }

  async decideApproval(id: string, decision: 'approve' | 'reject'): Promise<ApprovalRequest> {
    await delay(150);
    const found = APPROVALS.find((a) => a.id === id);
    if (!found) throw new ApiError(404, 'not_found', `找不到審批 ${id}`);
    return { ...found, status: decision === 'approve' ? 'approved' : 'rejected' };
  }
}

class HttpTelaApi implements TelaApiClient {
  mode = 'live' as const;
  baseUrl: string;
  private token: string;

  constructor(baseUrl = '/api/v1', token?: string) {
    this.baseUrl = baseUrl;
    this.token = token ?? (import.meta.env.VITE_API_TOKEN as string | undefined) ?? '';
  }

  private async request<T>(path: string, init?: RequestInit): Promise<T> {
    const headers: Record<string, string> = {
      Accept: 'application/json',
      ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
      ...(this.token ? { Authorization: `Bearer ${this.token}` } : {}),
      ...((init?.headers as Record<string, string> | undefined) ?? {}),
    };
    const res = await fetch(`${this.baseUrl}${path}`, { ...init, headers });
    if (!res.ok) {
      let code = `http_${res.status}`;
      try {
        const body = (await res.json()) as { error?: string };
        if (body.error) code = body.error;
      } catch {
        /* 回應非 JSON 時沿用 http_<status> */
      }
      throw new ApiError(res.status, code);
    }
    return (await res.json()) as T;
  }

  async getOverview(): Promise<OverviewSnapshot> {
    const [system, jobs, reviews, approvals] = await Promise.all([
      this.request<{ gpus: GpuInfo[]; leases: GpuLease[]; engine: EngineStatus }>('/system/host'),
      this.request<GenerationJob[]>('/jobs?status=active'),
      this.request<ReviewItem[]>('/reviews/queue'),
      this.request<ApprovalRequest[]>('/approvals?status=pending'),
    ]);
    return {
      gpus: system.gpus,
      leases: system.leases,
      engine: system.engine,
      queue: jobs,
      reviews,
      approvals,
      routes: await this.request<ModelRoute[]>('/model-routes'),
    };
  }

  listSeries(): Promise<Series[]> {
    return this.request<Series[]>('/series');
  }

  listPromptTasks(): Promise<PromptTask[]> {
    return this.request<PromptTask[]>('/prompt-tasks?status=open');
  }

  listJobs(): Promise<GenerationJob[]> {
    return this.request<GenerationJob[]>('/jobs');
  }

  getReviewQueue(): Promise<ReviewItem[]> {
    return this.request<ReviewItem[]>('/reviews/queue');
  }

  listApprovals(): Promise<ApprovalRequest[]> {
    return this.request<ApprovalRequest[]>('/approvals');
  }

  listModelRoutes(): Promise<ModelRoute[]> {
    return this.request<ModelRoute[]>('/model-routes');
  }

  claimPromptTask(taskId: string): Promise<ClaimPromptResult> {
    return this.request<ClaimPromptResult>(`/prompt-tasks/${encodeURIComponent(taskId)}/claim`, { method: 'POST' });
  }

  async submitPrompt(taskId: string, payload: SubmitPromptPayload): Promise<SubmitPromptResult> {
    const res = await fetch(`${this.baseUrl}/prompt-tasks/${encodeURIComponent(taskId)}`, {
      method: 'PUT',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        'Idempotency-Key': payload.idempotencyKey,
        ...(this.token ? { Authorization: `Bearer ${this.token}` } : {}),
      },
      body: JSON.stringify(payload),
    });
    if (res.status === 409) return { status: 'conflict', error: 'stale_version_or_lease_expired', httpStatus: 409 };
    const body = (await res.json()) as { status: 'ready' | 'rejected'; problems?: string[] };
    if (res.status === 422 || body.status === 'rejected') {
      return { status: 'rejected', problems: body.problems ?? [], httpStatus: 422 };
    }
    return { status: 'ready', problems: body.problems ?? [] };
  }

  cancelJob(jobId: string): Promise<{ jobId: string; status: 'cancelled' }> {
    return this.request<{ jobId: string; status: 'cancelled' }>(`/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' });
  }

  decideApproval(id: string, decision: 'approve' | 'reject'): Promise<ApprovalRequest> {
    return this.request<ApprovalRequest>(`/approvals/${encodeURIComponent(id)}/${decision}`, { method: 'POST' });
  }
}

/** 同步校驗：三段式欄位、3dsrx 觸發詞、時間軸 12.25 秒、音樂 low volume under the dialogue。 */
export function validatePromptText(prompt: string, triggerWord: string): string[] {
  const problems: string[] = [];
  const required = ['integrated_multimodal_description', 'overall_soundscape', 'non_diegetic_music'];
  for (const field of required) {
    if (!prompt.includes(field)) problems.push(`缺少三段式欄位：${field}`);
  }
  if (!prompt.includes(triggerWord)) problems.push(`缺少觸發詞：${triggerWord}`);
  if (!prompt.includes('12.25')) problems.push('時間軸需連續覆蓋 0 到 12.25 秒');
  if (!prompt.toLowerCase().includes('low volume under the dialogue')) {
    problems.push('non_diegetic_music 需寫明「low volume under the dialogue」');
  }
  return problems;
}

export function createApiClient(): TelaApiClient {
  const mode = (import.meta.env.VITE_API_MODE as string | undefined) ?? 'mock';
  if (mode === 'live') {
    const baseUrl = (import.meta.env.VITE_API_BASE as string | undefined) ?? '/api/v1';
    return new HttpTelaApi(baseUrl);
  }
  return new MockTelaApi();
}

/** 全域單例：頁面目前以 mock.ts 同步渲染，切換真 API 時改用 api.* 的 Promise 介面。 */
export const api: TelaApiClient = createApiClient();

export function sessionSeries(): Series {
  return findSeries('ollie');
}
