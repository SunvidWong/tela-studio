import type { Page, Request, Route } from '@playwright/test';

/**
 * Deterministic in-test API fixtures for Tela Studio E2E.
 *
 * Every `page.route('**\/api/v1/**')` request is fulfilled here, so the real
 * browser never talks to a backend. The fixtures mirror the snake_case shapes
 * from `src/lib/backendTypes.ts` and keep mutable state for write endpoints
 * (verdicts, cuts, jobs, api keys, ...) so UI reloads see the change.
 */

const T = '2026-12-19T10:00:00Z';
const T2 = '2026-12-19T11:00:00Z';

type Json = Record<string, any>;

export interface RecordedRequest {
  method: string;
  path: string;
  query: Record<string, string>;
  body: any;
  headers: Record<string, string>;
}

interface Failure {
  method: string;
  path: string | RegExp;
  status: number;
  body?: unknown;
  headers?: Record<string, string>;
}

interface ApiResult {
  status?: number;
  body?: unknown;
  text?: string;
  contentType?: string;
  headers?: Record<string, string>;
}

function json(body: unknown, status = 200, headers: Record<string, string> = {}): ApiResult {
  return { status, body, headers };
}

function text(value: string, status = 200, contentType = 'text/plain; charset=utf-8'): ApiResult {
  return { status, text: value, contentType };
}

function apiError(
  status: number,
  code: string,
  message?: string,
  details?: Record<string, unknown>,
  requestId?: string,
): ApiResult {
  return json(
    {
      code,
      message: message ?? code,
      ...(details ? { details } : {}),
      ...(requestId ? { request_id: requestId } : {}),
    },
    status,
    requestId ? { 'X-Request-ID': requestId } : {},
  );
}

function engine(id: string, over: Json = {}): Json {
  const enabled = id === 'mock';
  return {
    id,
    type: id,
    enabled,
    provisional: !enabled,
    note: enabled ? 'deterministic mock engine (e2e fixture)' : 'provisional engine (disabled in fixture)',
    health: enabled
      ? { ok: true, status: 'healthy', error: null, detail: {}, latency: 0.12 }
      : { ok: false, status: 'disabled', error: 'engine disabled', detail: {}, latency: null },
    capability: {
      engine: id,
      features: enabled ? { http_render: 'yes', audio_path: 'yes', sidecar: 'yes' } : {},
      verified: enabled,
      notes: [enabled ? 'e2e fixture' : 'disabled'],
    },
    probe_status: enabled ? 'verified' : 'provisional',
    checked_at: enabled ? 1790000000 : null,
    ...over,
  };
}

function job(over: Json): Json {
  return {
    id: 'job',
    type: 'render',
    kind: '影片',
    target: 'EP07-01',
    priority: 0,
    status: 'queued',
    created_at: T,
    started_at: null,
    finished_at: null,
    series_id: 'ollie',
    version: 1,
    attempts: 0,
    max_attempts: 3,
    is_redo: false,
    consecutive_failures: 0,
    cancel_requested: false,
    last_error: null,
    gpu: { vram_mb: 14336, mode: 'shared', preemptible: true },
    engine: 'mock',
    render_id: 'r_ep07_01',
    shot_id: 'EP07-01',
    render_type: 'video',
    render_status: 'queued',
    render_version: 1,
    render_stale: false,
    ...over,
  };
}

function issue(over: Json = {}): Json {
  return {
    id: 'rv_1',
    subject_type: 'render',
    subject_id: 'EP07-01',
    expected_version: 1,
    gate: 'Q2',
    status: 'pending',
    mode: 'manual',
    authoritative: true,
    verdict: null,
    reason_code: null,
    tags: [],
    notes: null,
    confidence: null,
    evidence: {},
    reviewer: null,
    agent_name: 'fixture-agent',
    model_name: 'fixture-model',
    series_id: 'ollie',
    contact_sheet_url: null,
    supersedes_id: null,
    created_at: T,
    updated_at: T,
    ...over,
  };
}

function beat(order: number, start: number, end: number, characters: string[], action: string, dialogue: string, speaker: string, zh: string, shotId = 'EP07-01'): Json {
  return {
    order,
    start_frame: start,
    end_frame: end,
    characters,
    action_camera_zh: action,
    dialogue_en: dialogue,
    speaker,
    translation_zh: zh,
    shot_id: shotId,
  };
}

function segment(shotId: string, order: number, beats: Json[]): Json {
  return { shot_id: shotId, order, beats };
}

function scriptVersion(over: Json = {}): Json {
  return {
    episode_id: 'EP07',
    version: 4,
    source: 'manual',
    script: {
      target_sentences: ['What color is it?', "It's yellow!"],
      segments: [
        segment('EP07-01', 1, [
          beat(1, 0, 120, ['ollie'], 'Ollie 指著黃色貝殼，鏡頭緩慢推近', 'What color is it?', 'ollie', '這是什麼顏色？'),
          beat(2, 120, 294, ['pinch'], 'Pinch 舉起黃色貝殼', "It's yellow!", 'pinch', '是黃色的！'),
        ]),
        segment('EP07-02', 2, [
          beat(1, 0, 147, ['ollie', 'pinch'], 'Ollie 與 Pinch 看向藍色貝殼', "It's blue!", 'ollie', '是藍色的！', 'EP07-02'),
          beat(2, 147, 294, ['stella'], 'Stella 轉圈展示紅色貝殼', "It's red!", 'stella', '是紅色的！', 'EP07-02'),
        ]),
      ],
    },
    validation: {
      valid: true,
      problems: [],
      rule_set_version: '2026-11',
      frame_count: 294,
      fps: 24,
      duration_seconds: 12.25,
      error_count: 0,
      warning_count: 0,
    },
    generator: null,
    model: null,
    author_agent: 'fixture-author',
    created_at: T,
    ...over,
  };
}

function buildAuditReport(episodeId: string, reviews: Json[]): Json {
  const gates = ['Q0', 'Q1', 'Q1a', 'Q2', 'Q3'] as const;
  const gateSummaries: Record<string, unknown> = {};
  for (const gate of gates) {
    const rows = reviews.filter((r) => r.gate === gate);
    gateSummaries[gate] = {
      total: rows.length,
      by_status: {
        pending: rows.filter((r) => r.status === 'pending').length,
        decided: rows.filter((r) => r.status === 'decided').length,
        shadow: rows.filter((r) => r.status === 'shadow').length,
        superseded: rows.filter((r) => r.status === 'superseded').length,
      },
      verdicts: {
        pass: rows.filter((r) => r.status === 'decided' && r.verdict === 'pass').length,
        fail: rows.filter((r) => r.status === 'decided' && r.verdict === 'fail').length,
        unsure: rows.filter((r) => r.status === 'decided' && r.verdict === 'unsure').length,
        'pass-flagged': rows.filter((r) => r.status === 'decided' && r.verdict === 'pass-flagged').length,
      },
      shadow_suggestions: { pass: 0, fail: 0, unsure: 1, 'pass-flagged': 0 },
    };
  }
  return {
    episode_id: episodeId,
    series_id: 'ollie',
    episode_status: 'in_review',
    generated_at: T,
    total_reviews: reviews.length,
    pending_review_ids: reviews.filter((r) => r.status === 'pending').map((r) => r.id),
    by_status: {
      pending: reviews.filter((r) => r.status === 'pending').length,
      decided: reviews.filter((r) => r.status === 'decided').length,
      shadow: reviews.filter((r) => r.status === 'shadow').length,
      superseded: reviews.filter((r) => r.status === 'superseded').length,
    },
    by_mode: {
      manual: reviews.filter((r) => r.mode === 'manual').length,
      auto: 0,
      vlm_shadow: reviews.filter((r) => r.mode === 'vlm_shadow').length,
    },
    by_verdict: {
      pass: reviews.filter((r) => r.status === 'decided' && r.verdict === 'pass').length,
      fail: reviews.filter((r) => r.status === 'decided' && r.verdict === 'fail').length,
      unsure: 0,
      'pass-flagged': 0,
    },
    shadow_by_verdict: { pass: 0, fail: 0, unsure: 1, 'pass-flagged': 0 },
    gates: gateSummaries,
    cuts: [{ id: 'cut_ep07_v1', version: 1, status: 'draft', approved_by: null, created_at: T }],
    q3: {
      latest_cut_id: 'cut_ep07_v1',
      latest_cut_version: 1,
      approved: false,
      delivery_blocked: true,
    },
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

function makeCut(over: Json = {}): Json {
  const renderIds: string[] = over.render_ids ?? ['r_ep07_01', 'r_ep07_02'];
  const clips: Record<string, unknown> = {};
  for (const id of renderIds) {
    clips[id] = {
      render_id: id,
      trim_head_frames: id === 'r_ep07_02' ? 2 : 0,
      trim_tail_frames: 0,
      fade_in_frames: 0,
      fade_out_frames: 0,
      volume_db: 0,
      total_frames: 294,
    };
  }
  return {
    id: 'cut_ep07_v1',
    episode_id: 'EP07',
    series_id: 'ollie',
    render_ids: renderIds,
    tracks: [
      {
        type: 'music',
        asset_id: 'music_colors_v2',
        version: 2,
        path: 'library/music/music_colors_v2.wav',
        meta: { license_status: 'unverified' },
      },
    ],
    tracks_fingerprint: 'fp_e2e_tracks',
    version: 1,
    status: 'draft',
    approved_by: null,
    approved_at: null,
    stale: false,
    stale_reason: null,
    timeline: { clips },
    note: null,
    created_by: 'fixture',
    author_agent: 'fixture',
    author_model: 'fixture',
    created_at: T,
    updated_at: T,
    ...over,
  };
}

function artifact(over: Json = {}): Json {
  return {
    id: 'art_ep07_srt',
    episode_id: 'EP07',
    series_id: 'ollie',
    cut_id: 'cut_ep07_v1',
    cut_version: 1,
    kind: 'srt',
    version: 1,
    path: 'projects/ollie/episodes/EP07/out/EP07.srt',
    sha256: '7'.repeat(64),
    size_bytes: 512,
    metadata: { note: 'subtitle artifact' },
    created_by: 'fixture',
    created_at: T,
    url: '/api/v1/episodes/EP07/artifacts/art_ep07_srt/content',
    download_url: '/api/v1/episodes/EP07/artifacts/art_ep07_srt/content',
    ...over,
  };
}

export class MockTelaApi {
  requests: RecordedRequest[] = [];
  unhandled: string[] = [];
  failures: Failure[] = [];
  persistentFailures: Failure[] = [];

  engines: Json[] = [
    engine('mock'),
    engine('tela'),
  ];

  series: Json[] = [
    {
      id: 'ollie',
      name: 'Ollie 兒童英語系列',
      width: 1376,
      height: 768,
      aspect: '16:9',
      frame_count: 294,
      fps: 24,
      duration_seconds: 12.25,
      audio_policy: 'native',
      style_lora: '3dsrx',
      rule_set_version: '2026-11',
      sampling_preset: 'standard',
      segment_count: 9,
      characters: ['ollie', 'pinch', 'stella'],
      version: 2,
      created_at: T,
      updated_at: T,
    },
    {
      id: 'kiko',
      name: 'Kiko 冒險系列',
      width: 768,
      height: 1376,
      aspect: '9:16',
      frame_count: 294,
      fps: 24,
      duration_seconds: 12.25,
      audio_policy: 'native_music_off',
      style_lora: null,
      rule_set_version: '2026-11',
      sampling_preset: 'standard',
      segment_count: 6,
      characters: ['kiko'],
      version: 1,
      created_at: T,
      updated_at: T,
    },
  ];

  episodes: Record<string, Json[]> = {
    ollie: [
      {
        id: 'EP07',
        series_id: 'ollie',
        number: 7,
        title: 'Colors All Around',
        status: 'in_review',
        priority: 1,
        target_sentences: ['What color is it?', "It's yellow!"],
        current_script_version: 4,
        created_at: T,
      },
      {
        id: 'EP08',
        series_id: 'ollie',
        number: 8,
        title: 'My Family',
        status: 'planned',
        priority: 0,
        target_sentences: ['This is my mom.'],
        current_script_version: 0,
        created_at: T,
      },
    ],
    kiko: [
      {
        id: 'K01',
        series_id: 'kiko',
        number: 1,
        title: 'Kiko 的冒險',
        status: 'planned',
        priority: 0,
        target_sentences: ["Let's go!"],
        current_script_version: 1,
        created_at: T,
      },
    ],
  };

  shotsByEpisode: Record<string, Json[]> = {
    EP07: [
      {
        id: 'EP07-01',
        episode_id: 'EP07',
        position: 1,
        mode: 'I2VA',
        status: 'approved',
        characters: ['ollie', 'pinch'],
        storyboard: segment('EP07-01', 1, [
          beat(1, 0, 120, ['ollie'], 'Ollie 指著黃色貝殼，鏡頭緩慢推近', 'What color is it?', 'ollie', '這是什麼顏色？'),
          beat(2, 120, 294, ['pinch'], 'Pinch 舉起黃色貝殼', "It's yellow!", 'pinch', '是黃色的！'),
        ]),
      },
      {
        id: 'EP07-02',
        episode_id: 'EP07',
        position: 2,
        mode: 'I2VA',
        status: 'pending',
        characters: ['ollie', 'pinch', 'stella'],
        storyboard: segment('EP07-02', 2, [
          beat(1, 0, 147, ['ollie', 'pinch'], 'Ollie 與 Pinch 看向藍色貝殼', "It's blue!", 'ollie', '是藍色的！', 'EP07-02'),
          beat(2, 147, 294, ['stella'], 'Stella 轉圈展示紅色貝殼', "It's red!", 'stella', '是紅色的！', 'EP07-02'),
        ]),
      },
    ],
  };

  scripts: Record<string, Json> = {
    EP07: scriptVersion(),
    EP08: scriptVersion({ episode_id: 'EP08', version: 0, source: 'skeleton', author_agent: 'skeleton' }),
  };

  scriptVersions: Record<string, Json[]> = {
    EP07: [
      {
        episode_id: 'EP07',
        version: 4,
        source: 'manual',
        valid: true,
        target_sentences: ['What color is it?', "It's yellow!"],
        segment_count: 2,
        generator: null,
        model: null,
        author_agent: 'fixture-author',
        created_at: T,
      },
      {
        episode_id: 'EP07',
        version: 3,
        source: 'generated',
        valid: false,
        target_sentences: ['What color is it?', "It's yellow!"],
        segment_count: 2,
        generator: 'fixture-generator',
        model: 'qwen3:14b',
        author_agent: 'fixture-model',
        created_at: T2,
      },
    ],
  };

  promptTasks: Json[] = [
    {
      id: 'pt_1',
      shot_id: 'EP07-01',
      episode_id: 'EP07',
      type: 'video',
      status: 'submitted',
      expected_version: 1,
      prompt: 'integrated_multimodal_description: ...',
      source: 'h3-prompt-writing',
      skill_version: '2026-11',
      nonce: 'nonce_1',
      signature: 'sig_1',
      author_agent: 'fixture-agent',
      provider: 'ollama',
      model: 'qwen3:14b',
      request_id: 'req_1',
      validation: { problems: [] },
      payload: { mode: 'I2VA', frame_count: 294, fps: 24, seconds: 12.25 },
      lease_expires_at: null,
      created_at: T,
    },
  ];

  reviews: Json[] = [
    issue({
      id: 'rv_pending_1',
      subject_type: 'render',
      subject_id: 'EP07-01',
      expected_version: 2,
      gate: 'Q2',
      status: 'pending',
      mode: 'manual',
      authoritative: true,
      tags: ['q2', 'pending'],
      notes: '請檢查角色外觀',
    }),
    issue({
      id: 'rv_pending_2',
      subject_type: 'prompt',
      subject_id: 'pt_1',
      expected_version: 1,
      gate: 'Q0',
      status: 'pending',
      mode: 'manual',
      authoritative: true,
      tags: ['q0'],
    }),
    issue({
      id: 'rv_decided_1',
      subject_type: 'cut',
      subject_id: 'cut_ep07_v1',
      expected_version: 1,
      gate: 'Q3',
      status: 'decided',
      mode: 'manual',
      authoritative: true,
      verdict: 'pass',
      reviewer: 'reviewer-a',
    }),
    issue({
      id: 'rv_shadow_1',
      subject_type: 'render',
      subject_id: 'EP07-02',
      expected_version: 1,
      gate: 'Q2',
      status: 'shadow',
      mode: 'vlm_shadow',
      authoritative: false,
      confidence: 0.71,
      evidence: {
        provider: 'ollama',
        model: 'qwen3-vl:8b',
        request_id: 'vlmreq_1',
        confidence: 0.71,
        summary: '影子模式：僅記錄建議，不自動放行。',
        suggested_verdict: 'unsure',
        shadow: true,
        checks: [
          {
            name: '角色數量與外觀',
            verdict: 'unsure',
            reason: '黃色貝殼與角色色相接近',
            reason_code: 'color_confusion',
            timecode: '00:04–00:06',
            evidence: {},
            confidence: 0.62,
          },
        ],
      },
    }),
  ];

  jobs: Json[] = [
    job({
      id: 'job_running',
      status: 'running',
      target: 'EP07-01',
      started_at: T,
      attempts: 1,
      render_id: 'r_ep07_01',
      shot_id: 'EP07-01',
      render_status: 'running',
    }),
    job({
      id: 'job_queued',
      status: 'queued',
      priority: 5,
      target: 'EP07-02',
      render_id: 'r_ep07_02',
      shot_id: 'EP07-02',
    }),
    job({
      id: 'job_done',
      status: 'succeeded',
      target: 'EP07-03',
      started_at: T,
      finished_at: T2,
      attempts: 1,
      render_id: 'r_ep07_03',
      shot_id: 'EP07-03',
      render_status: 'succeeded',
    }),
    job({
      id: 'job_parked',
      status: 'parked',
      priority: 1,
      target: 'EP07-04',
      attempts: 3,
      last_error: 'engine crashed twice',
      error: 'engine crashed twice',
      render_id: 'r_ep07_04',
      shot_id: 'EP07-04',
      render_status: 'failed',
    }),
  ];

  approvals: Json[] = [
    {
      id: 'apr_pending_1',
      type: 'voice_clone',
      target: 'voice_1',
      requested_by: 'agent-a',
      status: 'pending',
      decided_by: null,
      reason: null,
      payload: { voice_id: 'voice_1' },
      created_at: T,
      decided_at: null,
      updated_at: T,
    },
    {
      id: 'apr_done_1',
      type: 'external_export',
      target: 'skill_1',
      requested_by: 'agent-b',
      status: 'approved',
      decided_by: 'admin',
      reason: 'ok',
      payload: { skill_id: 'skill_1' },
      created_at: T,
      decided_at: T2,
      updated_at: T2,
    },
  ];

  apiKeys: Json[] = [
    {
      id: 'key_agent-a',
      name: 'Agent A Key',
      agent: 'agent-a',
      agent_name: 'agent-a',
      scopes: ['read', 'produce', 'review'],
      series_scope: ['ollie'],
      rate_limit: 60,
      daily_write_limit: 500,
      last_used_at: 1790000000,
      status: 'active',
      key_prefix: 'tela_act',
      key_hint: 'tela_act…',
      created_at: T,
      created_by: 'admin',
      revoked_at: null,
      revoked_by: null,
    },
    {
      id: 'key_old',
      name: 'Old Agent C Key',
      agent: 'agent-c',
      agent_name: 'agent-c',
      scopes: ['read'],
      series_scope: null,
      rate_limit: 30,
      daily_write_limit: 200,
      last_used_at: null,
      status: 'revoked',
      key_prefix: 'tela_old',
      key_hint: 'tela_old…',
      created_at: T,
      created_by: 'admin',
      revoked_at: T2,
      revoked_by: 'admin',
    },
  ];

  auditEvents: Json[] = [
    {
      cursor: 1,
      series_id: null,
      type: 'api_key.created',
      target: 'key_agent-a',
      actor: 'admin',
      payload: { api_key_id: 'key_agent-a', agent: 'agent-a' },
      created_at: '2026-12-19T08:00:00Z',
    },
    {
      cursor: 2,
      series_id: 'ollie',
      type: 'episode.produce_planned',
      target: 'EP07',
      actor: 'agent-a',
      payload: { episode_id: 'EP07', script_version: 4 },
      created_at: '2026-12-19T09:00:00Z',
    },
    {
      cursor: 3,
      series_id: 'ollie',
      type: 'approval.requested',
      target: 'apr_pending_1',
      actor: 'agent-a',
      payload: { approval_id: 'apr_pending_1', type: 'voice_clone' },
      created_at: '2026-12-19T09:20:00Z',
    },
    {
      cursor: 4,
      series_id: 'ollie',
      type: 'job.queued',
      target: 'job_queued',
      actor: 'agent-a',
      payload: { job_id: 'job_queued', priority: 5 },
      created_at: '2026-12-19T09:30:00Z',
    },
    {
      cursor: 5,
      series_id: null,
      type: 'api_key.revoked',
      target: 'key_old',
      actor: 'admin',
      payload: { api_key_id: 'key_old', status: 'revoked' },
      created_at: '2026-12-19T09:40:00Z',
    },
    {
      cursor: 6,
      series_id: 'ollie',
      type: 'voice.consent_revoked',
      target: 'voice_2',
      actor: 'admin',
      payload: { voice_id: 'voice_2' },
      created_at: '2026-12-19T09:50:00Z',
    },
  ];

  assets: Json[] = [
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
      prompt: 'light acoustic ukulele',
      duration_sec: 12.25,
      sha256: 'a'.repeat(64),
      size_bytes: 204800,
      path: 'library/music/m1.wav',
      content_url: '/api/v1/assets/audio_m1/content',
      thumb_url: '/api/v1/assets/audio_m1/thumb',
      metadata: { placeholder: true },
      created_by: 'fixture',
      created_at: T,
      updated_at: T,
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
      episode_id: 'EP07',
      shot_id: 'EP07-01',
      path: 'projects/ollie/episodes/EP07/ff/ff01_v1.png',
      content_url: '/api/v1/assets/r_ep07_frame/content',
      thumb_url: '/api/v1/assets/r_ep07_frame/thumb',
      metadata: {},
      created_at: T,
      updated_at: T,
    },
  ];

  routes: Json[] = [
    {
      task: 'prompt.write',
      targets: [{ provider: 'ollama', model: 'qwen3:14b', snapshot: null, price: null }],
      local_only: true,
      budget: { per_episode: null, per_day: 1_000_000, per_call: null },
      timeout: 30,
      version: 1,
      updated_by: 'admin',
      updated_at: T,
    },
  ];

  usage: Json = {
    source: 'provider_call_ledger',
    mirrored_table: 'provider_call',
    mirrored: 0,
    filters: { provider: null, task: null, episode: null, status: null },
    count: 2,
    totals: {
      records: 2,
      input_tokens: 1200,
      output_tokens: 300,
      seconds: 12.25,
      cost_microcredits: 250000,
      settled_records: 2,
      pending_records: 0,
    },
    items: [],
  };

  tracks: Record<string, Json> = {
    EP07: {
      episode_id: 'EP07',
      series_id: 'ollie',
      audio_policy: 'native',
      tracks: [
        {
          type: 'music',
          asset_id: 'music_colors_v2',
          version: 2,
          path: 'library/music/music_colors_v2.wav',
          meta: { license_status: 'unverified' },
        },
      ],
      tracks_fingerprint: 'fp_e2e_tracks',
      version: 1,
      source: 'episode',
      updated_by: 'fixture',
      updated_at: T,
      stale_cuts: [],
      updated_drafts: [],
    },
  };

  cuts: Record<string, Json[]> = {
    EP07: [makeCut()],
  };

  artifacts: Record<string, Json[]> = {
    EP07: [artifact()],
  };

  cscan: Json = {
    status: 'unknown',
    source: null,
    allowlist: ['pagefile.sys'],
    latest: null,
    baseline: null,
    m0_final: { present: false, path: 'logs/m0-final', count: 0, files: [] },
    scan_executed: false,
    checked_at: T,
  };

  disk: Json = {
    path: '<tela-root>',
    drive: 'D:\\',
    total_bytes: 2_000_000_000_000,
    used_bytes: 1_480_000_000_000,
    free_bytes: 520_000_000_000,
    percent_used: 74,
    min_free_bytes: 5 * 1024 ** 3,
    low_space: false,
    read_only: true,
    checked_at: T,
  };

  backups: Json = { status: 'none', backups: [], count: 0, checked_at: T };

  leases: Json = {
    leases: [
      {
        id: 'lease_mock_1',
        job_type: 'render',
        target: 'EP07-01',
        vram_mb: 14336,
        mode: 'shared',
        preemptible: true,
        state: 'active',
        expired: false,
        lease_expires_at: 1790000600,
        heartbeat_at: 1790000000,
        created_at: 1790000000,
        lease_token_present: true,
      },
    ],
    count: 1,
    total: 1,
    counts: { active: 1, expired: 0, released: 0, other: 0 },
    active_count: 1,
    checked_at: T,
  };

  /** Queue a one-shot failure (e.g. 409/500) consumed by the next matching request. */
  failNext(method: string, path: string | RegExp, status: number, body?: unknown, headers?: Record<string, string>): void {
    this.failures.push({ method: method.toUpperCase(), path, status, body, headers });
  }

  /** Keep failing matching requests until `clearFailures()` (independent of React StrictMode fetch counts). */
  failUntilCleared(
    method: string,
    path: string | RegExp,
    status: number,
    body?: unknown,
    headers?: Record<string, string>,
  ): void {
    this.persistentFailures.push({ method: method.toUpperCase(), path, status, body, headers });
  }

  clearFailures(): void {
    this.failures = [];
    this.persistentFailures = [];
  }

  install(page: Page): Promise<void> {
    return page.route('**/api/v1/**', async (route: Route, request: Request) => {
      await this.handle(route, request);
    });
  }

  private async handle(route: Route, request: Request): Promise<void> {
    const method = request.method().toUpperCase();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api\/v1/, '') || '/';
    let body: any = undefined;
    try {
      body = request.postDataJSON();
    } catch {
      body = undefined;
    }
    const query: Record<string, string> = {};
    url.searchParams.forEach((value, key) => {
      query[key] = value;
    });
    this.requests.push({
      method,
      path,
      query,
      body,
      headers: request.headers(),
    });

    const matches = (f: Failure) =>
      f.method === method && (typeof f.path === 'string' ? f.path === path : f.path.test(path));
    const persistent = this.persistentFailures.find(matches);
    if (persistent) {
      await this.fulfill(route, {
        status: persistent.status,
        body: persistent.body ?? { code: 'injected_error', message: 'injected failure' },
        headers: persistent.headers,
      });
      return;
    }
    const failureIndex = this.failures.findIndex(matches);
    if (failureIndex >= 0) {
      const failure = this.failures.splice(failureIndex, 1)[0];
      await this.fulfill(route, {
        status: failure.status,
        body: failure.body ?? { code: 'injected_error', message: 'injected failure' },
        headers: failure.headers,
      });
      return;
    }

    const result = this.dispatch(method, path, query, body);
    if (!result) {
      this.unhandled.push(`${method} ${path}`);
      await this.fulfill(route, {
        status: 404,
        body: { code: 'not_found', message: `No E2E fixture for ${method} ${path}` },
      });
      return;
    }
    await this.fulfill(route, result);
  }

  private async fulfill(route: Route, result: ApiResult): Promise<void> {
    const headers: Record<string, string> = { ...(result.headers ?? {}) };
    let payload: string;
    if (result.text !== undefined) {
      payload = result.text;
      headers['Content-Type'] = result.contentType ?? 'text/plain; charset=utf-8';
    } else {
      payload = JSON.stringify(result.body ?? null);
      headers['Content-Type'] = 'application/json; charset=utf-8';
    }
    await route.fulfill({
      status: result.status ?? 200,
      headers,
      body: payload,
    });
  }

  private dispatch(method: string, path: string, query: Record<string, string>, body: any): ApiResult | null {
    const seg = path.split('/').filter(Boolean).map((part) => {
      try {
        return decodeURIComponent(part);
      } catch {
        return part;
      }
    });

    switch (seg[0]) {
      case 'health':
        return json({ status: 'ok' });
      case 'system': {
        if (seg[1] === 'host') return json({ system: 'Linux', machine: 'x86_64', python: '3.12.8' });
        if (seg[1] === 'disk') return json(this.disk);
        if (seg[1] === 'c-scan') return json(this.cscan);
        if (seg[1] === 'backups') return json(this.backups);
        return null;
      }
      case 'engines': {
        if (seg.length === 1 && method === 'GET') return json(this.engines);
        const id = seg[1];
        const found = this.engines.find((e) => e.id === id);
        if (!found) return apiError(404, 'not_found', `找不到引擎 ${id}`);
        if (seg[2] === 'probe' && method === 'POST') {
          found.probe_status = 'verified';
          found.checked_at = 1790000001;
          return json(found);
        }
        if (seg[2] === 'free' && method === 'POST') {
          if (!found.enabled) return apiError(409, 'engine_disabled', '引擎目前停用');
          return json({ engine: id, ok: true, freed_mb: 1024, error: null, freed_at: 1790000001 });
        }
        return null;
      }
      case 'series': {
        if (seg.length === 1 && method === 'GET') return json(this.series);
        if (seg.length === 1 && method === 'POST') {
          if (!body?.name) return apiError(422, 'invalid_input', 'invalid_input', { fields: [['body', 'name']] });
          const created = {
            id: body.id ?? 'series_new',
            name: body.name,
            width: body.width ?? (body.aspect === '9:16' ? 768 : 1376),
            height: body.height ?? (body.aspect === '9:16' ? 1376 : 768),
            aspect: body.aspect ?? '16:9',
            frame_count: body.frame_count ?? 294,
            fps: body.fps ?? 24,
            duration_seconds: 12.25,
            audio_policy: body.audio_policy ?? 'native',
            style_lora: body.style_lora ?? null,
            rule_set_version: body.rule_set_version ?? '2026-11',
            sampling_preset: 'standard',
            segment_count: 9,
            characters: body.characters ?? [],
            version: 1,
            created_at: T,
            updated_at: T,
          };
          this.series.push(created);
          this.episodes[created.id] = [];
          return json(created, 201);
        }
        const series = this.series.find((s) => s.id === seg[1]);
        if (!series) return apiError(404, 'not_found', `找不到系列 ${seg[1]}`);
        if (seg[2] === 'episodes' && method === 'GET') return json(this.episodes[series.id] ?? []);
        if (seg[2] === 'episodes' && method === 'POST') {
          const list = this.episodes[series.id] ?? (this.episodes[series.id] = []);
          const id = body?.id ?? `EP0${list.length + 7}`;
          const created = {
            id,
            series_id: series.id,
            number: body?.number ?? null,
            title: body?.title ?? null,
            status: 'planned',
            priority: body?.priority ?? 0,
            target_sentences: body?.target_sentences ?? [],
            current_script_version: 0,
            created_at: T,
            shots: [],
          };
          list.push({ ...created });
          return json(created, 201);
        }
        if (seg[2] === 'audio-policy' && method === 'PUT') {
          if (body?.expected_version !== series.version) {
            return apiError(409, 'stale_version', '系列版本已更新', { current_version: series.version });
          }
          series.audio_policy = body.audio_policy;
          series.version += 1;
          series.updated_at = T2;
          return json(series);
        }
        if (seg.length === 2 && method === 'GET') return json(series);
        if (seg.length === 2 && method === 'PATCH') {
          if (body?.expected_version !== series.version) {
            return apiError(409, 'stale_version', '系列版本已更新', { current_version: series.version });
          }
          Object.assign(series, body, { expected_version: undefined, version: series.version + 1, updated_at: T2 });
          return json(series);
        }
        return null;
      }
      case 'episodes': {
        const epId = seg[1];
        if (seg.length === 2 && method === 'GET') {
          const summary = this.findEpisode(epId);
          if (!summary) return apiError(404, 'not_found', `找不到集數 ${epId}`);
          return json({ ...summary, shots: this.shotsByEpisode[epId] ?? [] });
        }
        if (seg[2] === 'script' && seg.length === 3) {
          if (method === 'GET') {
            const script = this.scripts[epId];
            if (!script) return apiError(404, 'not_found', `找不到劇本 ${epId}`);
            return json(script);
          }
          if (method === 'PUT') {
            const script = this.scripts[epId];
            if (!script) return apiError(404, 'not_found', `找不到劇本 ${epId}`);
            if (body?.expected_version !== script.version) {
              return apiError(409, 'stale_version', '劇本版本已更新', { current_version: script.version });
            }
            this.scripts[epId] = {
              ...script,
              version: script.version + 1,
              source: body.source,
              script: body.script,
              validation: {
                valid: true,
                problems: [],
                rule_set_version: '2026-11',
                frame_count: 294,
                fps: 24,
                duration_seconds: 12.25,
                error_count: 0,
                warning_count: 0,
              },
              author_agent: 'web-ui',
              created_at: T2,
            };
            const list = this.scriptVersions[epId] ?? (this.scriptVersions[epId] = []);
            list.unshift({
              episode_id: epId,
              version: this.scripts[epId].version,
              source: body.source,
              valid: true,
              target_sentences: body.script?.target_sentences ?? [],
              segment_count: body.script?.segments?.length ?? 0,
              generator: null,
              model: null,
              author_agent: 'web-ui',
              created_at: T2,
            });
            return json(this.scripts[epId]);
          }
        }
        if (seg[2] === 'script:validate' && method === 'POST') {
          return json({
            valid: false,
            problems: [
              {
                code: 'banned_term',
                path: 'segments[0].beats[0].action_camera_zh',
                message: '禁用詞「鏡子」',
                severity: 'error',
              },
            ],
            rule_set_version: '2026-11',
            frame_count: 294,
            fps: 24,
            duration_seconds: 12.25,
            error_count: 1,
            warning_count: 0,
          });
        }
        if (seg[2] === 'script:generate' && method === 'POST') {
          const script = this.scripts[epId];
          if (!script) return apiError(404, 'not_found', `找不到劇本 ${epId}`);
          if (body?.expected_version !== script.version) {
            return apiError(409, 'stale_version', '劇本版本已更新');
          }
          const next = {
            ...script,
            version: script.version + 1,
            source: 'generated',
            generator: 'fixture-generator',
            model: 'qwen3:14b',
            author_agent: 'fixture-model',
            created_at: T2,
            status: 'accepted',
            attempts: [{ attempt: 1, ok: true, problem_codes: [] }],
          };
          this.scripts[epId] = next;
          return json(next);
        }
        if (seg[2] === 'script' && seg[3] === 'versions' && method === 'GET') {
          return json(this.scriptVersions[epId] ?? []);
        }
        if (seg[2] === 'script' && seg[3] === 'versions' && seg[4]) {
          const script = this.scripts[epId];
          if (!script) return apiError(404, 'not_found', `找不到劇本 ${epId}`);
          return json({ ...script, version: Number(seg[4]) });
        }
        if (seg[2] === 'script' && seg[3] === 'diff' && method === 'GET') {
          return json({
            episode_id: epId,
            from_version: Number(query.from_version ?? 0),
            to_version: Number(query.to_version ?? 0),
            identical: query.from_version === query.to_version,
            changes: [
              {
                path: 'segments[0].beats[1].dialogue_en',
                op: 'replace',
                before: 'It is yellow!',
                after: "It's yellow!",
              },
            ],
          });
        }
        if (seg[2] === 'prompt-tasks' && method === 'GET') {
          const tasks = this.promptTasks.filter((t) => t.episode_id === epId);
          return json({ episode_id: epId, count: tasks.length, tasks });
        }
        if (seg[2] === 'audit-report' && method === 'GET') {
          return json(buildAuditReport(epId, this.reviews));
        }
        if (seg[2] === 'cuts') {
          const list = this.cuts[epId] ?? (this.cuts[epId] = []);
          if (method === 'GET') {
            return json({
              episode_id: epId,
              series_id: 'ollie',
              count: list.length,
              cuts: list,
              latest_cut_id: list.length ? list[list.length - 1].id : null,
              latest_frozen_id: [...list].reverse().find((c) => c.status === 'frozen')?.id ?? null,
            });
          }
          if (method === 'POST') {
            const nextNumber = list.reduce((max, c) => Math.max(max, c.version), 0) + 1;
            const created = makeCut({
              id: `cut_ep07_v${nextNumber}`,
              episode_id: epId,
              version: nextNumber,
              render_ids: body?.render_ids ?? ['r_ep07_01'],
              note: body?.note ?? null,
              created_at: T2,
              updated_at: T2,
            });
            list.push(created);
            return json(created, 201);
          }
        }
        if (seg[2] === 'tracks') {
          const current = this.tracks[epId] ?? (this.tracks[epId] = {
            episode_id: epId,
            series_id: 'ollie',
            audio_policy: 'native',
            tracks: [],
            tracks_fingerprint: 'fp_empty',
            version: 1,
            source: 'default',
            updated_by: null,
            updated_at: null,
          });
          if (method === 'GET') return json(current);
          if (method === 'PATCH') {
            if (body?.expected_version !== current.version) {
              return apiError(409, 'stale_version', 'tracks 版本已更新', { current_version: current.version });
            }
            this.tracks[epId] = {
              ...current,
              tracks: body.tracks ?? [],
              version: current.version + 1,
              tracks_fingerprint: `fp_e2e_tracks_v${current.version + 1}`,
              source: 'episode',
              updated_by: 'web-ui',
              updated_at: T2,
              stale_cuts: [],
              updated_drafts: [],
            };
            return json(this.tracks[epId]);
          }
        }
        if (seg[2] === 'assemble' && method === 'POST') {
          const cut = this.findCut(body?.cut_id ?? 'cut_ep07_v1');
          const execute = Boolean(body?.execute);
          return json({
            job_id: 'job_asm_1',
            job: { id: 'job_asm_1', type: 'assemble', status: execute ? 'succeeded' : 'planned' },
            status: execute ? 'succeeded' : 'planned',
            episode_id: epId,
            series_id: 'ollie',
            cut_id: cut?.id ?? 'cut_ep07_v1',
            cut_version: cut?.version ?? 1,
            audio_policy: 'native',
            required_tracks: ['music'],
            tracks: [{ type: 'music', asset_id: 'music_colors_v2', version: 2 }],
            tracks_fingerprint: 'fp_e2e_tracks',
            empty_tracks: false,
            timeline: {},
            placements: [],
            clips: [],
            output: {
              path: `<tela-root>/projects/ollie/episodes/${epId}/out/assemble/assembled.mp4`,
              video_cut_path: `<tela-root>/projects/ollie/episodes/${epId}/out/assemble/video_cut.mp4`,
              mix_path: null,
              stems_dir: null,
              workspace: `<tela-root>/projects/ollie/episodes/${epId}/out/assemble`,
              placeholder: !execute,
            },
            plan: { execute_requested: execute, warnings: [] },
            artifact: {
              artifact_id: 'art_asm_1',
              url: `/api/v1/episodes/${epId}/artifacts/art_asm_1/content`,
              path: `<tela-root>/projects/ollie/episodes/${epId}/out/assemble/assembled.mp4`,
              kind: 'assembled',
              version: 1,
              sha256: '4'.repeat(64),
              placeholder: !execute,
            },
            executed: execute,
            retry_count: 0,
            warnings: [],
            events: [{ type: 'job.queued', cursor: 1 }],
            created_at: T2,
          });
        }
        if (seg[2] === 'subtitles' && method === 'POST') {
          const subArtifact = (kind: string) => ({
            artifact_id: `art_ep07_${kind}`,
            url: `/api/v1/episodes/${epId}/artifacts/art_ep07_${kind}/content`,
            path: `projects/ollie/episodes/${epId}/out/EP07.${kind}`,
            sha256: '5'.repeat(64),
            size_bytes: 512,
            version: 1,
          });
          return json({
            episode_id: epId,
            series_id: 'ollie',
            cut_id: body?.cut_id ?? 'cut_ep07_v1',
            cut_version: 1,
            version: 1,
            cues: [
              { index: 0, start_sec: 0.4, end_sec: 2.2, text: 'What color is it?', segment_id: 'r_ep07_01', speaker: 'ollie', meta: { target: true } },
              { index: 1, start_sec: 2.4, end_sec: 4.6, text: "It's yellow!", segment_id: 'r_ep07_01', speaker: 'pinch', meta: { target: true } },
            ],
            count: 2,
            target_indices: [0, 1],
            retime: body?.retime ?? true,
            snap_to_frame: body?.snap_to_frame ?? false,
            fps: 24,
            total_duration_sec: 12.25,
            timeline: null,
            srt: subArtifact('srt'),
            ass: subArtifact('ass'),
            burn_in: { enabled: true },
            whisper: { used: false, source: 'fixture' },
            language: body?.language ?? 'en',
            beats_origin: 'script',
            warnings: [],
          });
        }
        if (seg[2] === 'dialogue-check' && method === 'POST') {
          return json({
            episode_id: epId,
            series_id: 'ollie',
            cut_id: body?.cut_id ?? 'cut_ep07_v1',
            cut_version: 1,
            passed: true,
            verdict: 'clean',
            auto_reject: false,
            rejection_reason: null,
            flags: [],
            suggested_clips: [],
            summary: { script_lines: 2, transcript_segments: 2, matched: 2, missing: 0, extra: 0, flags: 0 },
            match_threshold: 0.6,
            script_lines: [{ index: 0, text: 'What color is it?', start_sec: 0.4, end_sec: 2.2, segment_id: 'r_ep07_01' }],
            transcript: [{ index: 0, text: 'What color is it?', start_sec: 0.4, end_sec: 2.2, segment_id: 'r_ep07_01' }],
            whisper: { used: false, source: 'fixture' },
            note: 'Dialogue check only flags suspicions; it never auto-rejects.',
            version: 1,
            artifact: {
              artifact_id: 'art_ep07_dialogue',
              url: `/api/v1/episodes/${epId}/artifacts/art_ep07_dialogue/content`,
              path: `projects/ollie/episodes/${epId}/out/dialogue_check_v1.json`,
              sha256: '6'.repeat(64),
              size_bytes: 768,
              version: 1,
            },
          });
        }
        if (seg[2] === 'deliver' && method === 'POST') {
          const file = (name: string, placeholder = false) => ({
            path: `<tela-root>/projects/ollie/episodes/${epId}/out/delivery/v1/${name}`,
            relative: name,
            sha256: '8'.repeat(64),
            size_bytes: 2048,
            placeholder,
            artifact_id: `art_${name.replace(/\W+/g, '_')}`,
            url: `/api/v1/episodes/${epId}/artifacts/art_${name.replace(/\W+/g, '_')}/content`,
          });
          return json({
            delivery_id: 'dlv_e2e_1',
            episode_id: epId,
            series_id: 'ollie',
            version: 1,
            idempotent_replay: false,
            created_at: T2,
            created_by: 'web-ui',
            audio_policy: 'native',
            cut: { id: body?.cut_id ?? 'cut_ep07_v1', version: 2, status: 'frozen' },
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
              full_subs: file(`${epId}_full_subs.mp4`, true),
              full_nosubs: file(`${epId}_full_nosubs.mp4`, true),
              srt: file(`${epId}.srt`),
              ass: file(`${epId}.ass`),
              audit_report: file(`${epId}_audit_report.json`),
              manifest: file(`${epId}_delivery_manifest.json`),
              checksums: file(`${epId}_checksums.json`),
              stems: [],
            },
            checksums: { algorithm: 'sha256', files: {} },
            manifest: { delivery_id: 'dlv_e2e_1' },
            audit_report: { episode_id: epId },
            events: [{ type: 'episode.delivered', cursor: 1 }],
          });
        }
        if (seg[2] === 'resolve-export' && method === 'GET') {
          const format = query.format === 'edl' ? 'edl' : 'fcpxml';
          return json({
            episode_id: epId,
            series_id: 'ollie',
            cut_id: 'cut_ep07_v1',
            cut_version: 1,
            format,
            version: 1,
            cached: false,
            path: `<tela-root>/projects/ollie/episodes/${epId}/out/resolve/${epId}_${format}.${format}`,
            url: `/api/v1/episodes/${epId}/artifacts/art_${format}/content`,
            sha256: '3'.repeat(64),
            size_bytes: 4096,
            content: format === 'fcpxml' ? '<?xml version="1.0"?><fcpxml version="1.10"><!-- fixture --></fcpxml>' : 'TITLE: EP07_FIXTURE\nFCM: NON-DROP FRAME\n',
            validation: { passed: true, format, checks: [{ name: 'fixture_validation', passed: true }] },
            relink: {
              artifact_id: 'art_relink',
              url: `/api/v1/episodes/${epId}/artifacts/art_relink/content`,
              path: null,
              sha256: null,
              media: [],
              missing: 0,
            },
            checksum_manifest: {
              artifact_id: 'art_checksums',
              url: `/api/v1/episodes/${epId}/artifacts/art_checksums/content`,
              path: null,
              sha256: null,
              algorithm: 'sha256',
              files: {},
            },
            timeline: {
              fps: 24,
              total_frames: 588,
              total_duration_sec: 24.5,
              clips: [{ name: 'EP07-01', path: 'clips/clip01.mp4', offset_frames: 0, effective_frames: 294 }],
              tracks: [{ track_type: 'music', asset_id: 'music_colors_v2', version: 2, path: '' }],
            },
            resolve_bridge: { status: 'planned', note: 'Resolve Bridge is planned.' },
            generated_at: T2,
          });
        }
        if (seg[2] === 'artifacts' && method === 'GET' && seg.length === 3) {
          const list = (this.artifacts[epId] ?? []).filter((a) => !query.kind || a.kind === query.kind);
          return json({ episode_id: epId, count: list.length, artifacts: list });
        }
        if (seg[2] === 'artifacts' && seg[3] && method === 'GET' && seg.length === 4) {
          const found = (this.artifacts[epId] ?? []).find((a) => a.id === seg[3]) ?? artifact({ id: seg[3], episode_id: epId });
          return json(found);
        }
        if (seg[2] === 'artifacts' && seg[3] && seg[4] === 'content' && method === 'GET') {
          return text('1\n00:00:00,400 --> 00:00:02,200\nWhat color is it?\n');
        }
        return null;
      }
      case 'reviews': {
        if (seg[1] === 'queue' && method === 'GET') {
          let rows = [...this.reviews];
          if (query.status) rows = rows.filter((r) => r.status === query.status);
          if (query.gate) rows = rows.filter((r) => r.gate === query.gate);
          if (query.subject_type) rows = rows.filter((r) => r.subject_type === query.subject_type);
          return json(rows);
        }
        const found = this.reviews.find((r) => r.id === seg[1]);
        if (!found) return apiError(404, 'not_found', `找不到審核 ${seg[1]}`);
        if (seg.length === 2 && method === 'GET') return json(found);
        if (seg[2] === 'verdict' && method === 'POST') {
          if (found.status !== 'pending') return apiError(409, 'already_decided', `審核 ${found.id} 已判定`);
          if (body?.expected_version !== found.expected_version) {
            return apiError(409, 'stale_version', '版本已更新', { current_version: found.expected_version });
          }
          found.status = 'decided';
          found.verdict = body.verdict;
          found.reason_code = body.reason_code ?? null;
          found.tags = body.tags ?? [];
          found.notes = body.notes ?? null;
          found.reviewer = body.reviewer;
          found.updated_at = T2;
          return json(found);
        }
        return null;
      }
      case 'renders': {
        if (seg.length === 1 && method === 'POST') {
          if (!body?.prompt) return apiError(422, 'invalid_input', 'invalid_input', { fields: [['body', 'prompt']] });
          return json(renderResponse('job_free_1', 'r_free_1', body.type ?? 'video', body.priority ?? 0, body.gpu?.mode ?? 'shared'), 202);
        }
        if (seg[2] === 'vlm-review' && method === 'POST') {
          const renderId = seg[1];
          return json({
            provider: 'ollama',
            model: 'qwen3-vl:8b',
            request_id: 'vlmreq_e2e_1',
            checks: [
              {
                name: '角色數量與外觀',
                verdict: 'unsure',
                reason: '黃色貝殼與角色色相接近',
                reason_code: 'color_confusion',
                timecode: '00:04–00:06',
                evidence: {},
                confidence: 0.62,
              },
              {
                name: '首幀描述符合',
                verdict: 'pass',
                reason: '符合分鏡描述',
                reason_code: null,
                timecode: '00:00',
                evidence: {},
                confidence: 0.8,
              },
            ],
            confidence: 0.71,
            summary: `VLM shadow result for ${renderId}`,
            suggested_verdict: 'unsure',
            shadow: true,
            authoritative: false,
            review_id: 'rv_shadow_e2e',
          });
        }
        if (seg.length === 2 && method === 'GET') {
          return json(renderOut(seg[1], 'EP07-01'));
        }
        return null;
      }
      case 'shots': {
        const shotId = seg[1];
        if (seg[2] === 'renders' && method === 'GET') {
          return json([renderOut('r_ep07_01', shotId), { ...renderOut('r_ep07_00', shotId), status: 'stale', stale: true, stale_reason: 'superseded' }]);
        }
        if (seg[2] === 'render' && method === 'POST') {
          return json(renderResponse('job_shot_render', 'r_shot_new', body?.type ?? 'video', body?.priority ?? 0, body?.gpu?.mode ?? 'shared'), 202);
        }
        if (seg[2] === 'retake' && method === 'POST') {
          return json(renderResponse('job_shot_retake', 'r_shot_retake', body?.type ?? 'video', body?.priority ?? 0, body?.gpu?.mode ?? 'shared', true), 202);
        }
        return null;
      }
      case 'jobs': {
        if (seg.length === 1 && method === 'GET') {
          const rows = query.status ? this.jobs.filter((j) => j.status === query.status) : this.jobs;
          return json(rows);
        }
        const found = this.jobs.find((j) => j.id === seg[1]);
        if (!found) return apiError(404, 'not_found', `找不到任務 ${seg[1]}`);
        if (seg.length === 2 && method === 'GET') {
          return json({
            ...found,
            events: [
              { cursor: 1, type: 'job.queued', payload: { priority: found.priority }, created_at: found.created_at },
              { cursor: 2, type: 'job.started', payload: { engine: found.engine }, created_at: found.started_at ?? T },
            ],
          });
        }
        if (seg.length === 2 && method === 'PATCH') {
          if (body?.expected_version !== undefined && body.expected_version !== found.version) {
            return apiError(409, 'stale_version', '任務版本已更新', { current_version: found.version });
          }
          if (body?.priority !== undefined) found.priority = body.priority;
          found.version = (found.version ?? 1) + 1;
          return json(found);
        }
        if (seg[2] === 'cancel' && method === 'POST') {
          if (!['queued', 'running', 'parked'].includes(found.status)) {
            return apiError(409, 'job_not_cancellable', `任務狀態 ${found.status} 不可取消`);
          }
          if (body?.expected_version !== undefined && body.expected_version !== found.version) {
            return apiError(409, 'stale_version', '任務版本已更新', { current_version: found.version });
          }
          found.status = 'cancelled';
          found.cancel_requested = true;
          found.finished_at = T2;
          found.version = (found.version ?? 1) + 1;
          return json(found);
        }
        return null;
      }
      case 'prompt-tasks': {
        if (seg.length === 1 && method === 'GET') {
          const status = query.status ?? 'open';
          const rows = status === 'all' ? this.promptTasks : this.promptTasks.filter((t) => t.status === status);
          return json(rows);
        }
        const found = this.promptTasks.find((t) => t.id === seg[1]);
        if (!found) return apiError(404, 'not_found', `找不到工單 ${seg[1]}`);
        if (seg.length === 2 && method === 'GET') return json(found);
        if (seg[2] === 'claim' && method === 'POST') {
          return json({ lease_token: 'lease_e2e', expires_at: 1790000300, expected_version: found.expected_version, nonce: 'nonce_e2e', signature: 'sig_e2e' });
        }
        if (seg[2] === 'heartbeat' && method === 'POST') {
          return json({ lease_token: body?.lease_token ?? 'lease_e2e', expires_at: 1790000300 });
        }
        if (seg.length === 2 && method === 'PUT') {
          found.prompt = body?.prompt ?? found.prompt;
          found.status = 'submitted';
          found.expected_version += 1;
          return json(found);
        }
        return null;
      }
      case 'providers': {
        if (seg.length === 1 && method === 'GET') {
          return json({
            providers: [
              { id: 'fake', kind: 'FakeProvider', local: true, enabled: true, models: ['fake-chat', 'fake-vl'], ok: true, error: null },
              { id: 'ollama', kind: 'OllamaProvider', local: true, enabled: true, models: ['qwen3:14b'], ok: true, error: null },
            ],
          });
        }
        const id = seg[1];
        if (seg[2] === 'models' && method === 'GET') {
          return json({ provider: id, ok: true, models: ['qwen3:14b'], count: 1, error: null });
        }
        if (seg[2] === 'test' && method === 'POST') {
          return json({ provider: id, ok: true, latency_ms: 12.3, error: null, tested_at: 1790000000 });
        }
        return null;
      }
      case 'model-routes': {
        if (seg.length === 1 && method === 'GET') return json({ routes: this.routes, count: this.routes.length });
        if (seg.length === 1 && method === 'PATCH') {
          const found = this.routes.find((r) => r.task === body?.task);
          if (!found) return apiError(404, 'not_found', `找不到路由 ${body?.task}`);
          if (body?.expected_version !== undefined && body.expected_version !== found.version) {
            return apiError(409, 'stale_version', '路由版本已更新');
          }
          if (body.targets) found.targets = body.targets;
          if (body.local_only !== undefined) found.local_only = body.local_only;
          if (body.budget) found.budget = body.budget;
          if (body.timeout !== undefined) found.timeout = body.timeout;
          found.version += 1;
          found.updated_at = T2;
          return json(found);
        }
        if (seg.length === 2 && method === 'GET') {
          const found = this.routes.find((r) => r.task === seg[1]);
          return found ? json(found) : apiError(404, 'not_found', `找不到路由 ${seg[1]}`);
        }
        if (seg.length === 2 && method === 'POST') {
          const created = {
            task: seg[1],
            targets: body?.targets ?? [],
            local_only: body?.local_only ?? true,
            budget: body?.budget ?? { per_episode: null, per_day: null, per_call: null },
            timeout: body?.timeout ?? null,
            version: (body?.expected_version ?? 0) + 1,
            updated_by: 'web-ui',
            updated_at: T2,
          };
          const idx = this.routes.findIndex((r) => r.task === seg[1]);
          if (idx >= 0) this.routes[idx] = created;
          else this.routes.push(created);
          return json(created);
        }
        return null;
      }
      case 'usage':
        return json(this.usage);
      case 'cuts': {
        const cut = this.findCut(seg[1]);
        if (!cut) return apiError(404, 'not_found', `找不到 cut ${seg[1]}`);
        if (seg.length === 2 && method === 'PATCH') {
          if (body?.expected_version !== cut.version) {
            return apiError(409, 'stale_version', 'cut 版本已更新', { current_version: cut.version });
          }
          if (cut.status === 'frozen' && body?.render_ids) {
            return apiError(409, 'cut_frozen', '此 cut 已凍結');
          }
          if (body?.render_ids) {
            cut.render_ids = body.render_ids;
            for (const id of body.render_ids) {
              if (!cut.timeline.clips[id]) {
                cut.timeline.clips[id] = {
                  render_id: id,
                  trim_head_frames: 0,
                  trim_tail_frames: 0,
                  fade_in_frames: 0,
                  fade_out_frames: 0,
                  volume_db: 0,
                  total_frames: 294,
                };
              }
            }
          }
          if (Array.isArray(body?.clips)) {
            for (const clip of body.clips) {
              if (!clip?.render_id) continue;
              cut.timeline.clips[clip.render_id] = {
                ...(cut.timeline.clips[clip.render_id] ?? { render_id: clip.render_id }),
                ...clip,
              };
            }
          }
          if (body?.note !== undefined) cut.note = body.note;
          cut.version += 1;
          cut.updated_at = T2;
          return json(cut);
        }
        if (seg[2] === 'approve' && method === 'POST') {
          if (body?.expected_version !== cut.version) {
            return apiError(409, 'stale_version', 'cut 版本已更新', { current_version: cut.version });
          }
          if (cut.status === 'frozen') return apiError(409, 'cut_frozen', '此 cut 已凍結');
          if (!cut.render_ids || cut.render_ids.length === 0) return apiError(422, 'empty_cut', 'cut 沒有任何 render_ids');
          cut.status = 'frozen';
          cut.approved_by = 'e2e-reviewer';
          cut.approved_at = T2;
          cut.version += 1;
          if (body?.note) cut.note = body.note;
          cut.updated_at = T2;
          return json(cut);
        }
        if (seg[2] === 'impact' && method === 'POST') {
          const trackChange = body?.change_type === 'track';
          return json({
            cut_id: cut.id,
            episode_id: cut.episode_id,
            cut_version: cut.version,
            cut_status: cut.status,
            change_type: body?.change_type,
            target_id: body?.id ?? body?.render_id ?? body?.asset_id ?? null,
            track_type: body?.track_type ?? null,
            version: body?.version ?? null,
            clips: trackChange
              ? []
              : [{ render_id: body?.id ?? 'r_ep07_01', index: 0, shot_id: 'EP07-01', path: null, action: 'replace_and_reassemble', trim: {} }],
            subtitles: [{ index: 0, action: trackChange ? 'realign' : 'retime' }],
            audio: trackChange
              ? [{ track_type: body?.track_type ?? 'music', asset_id: body?.asset_id ?? 'music_colors_v2', version: body?.version ?? 2, action: 'replace_and_remix' }]
              : [],
            assemble: {
              required: true,
              cut_id: cut.id,
              cut_version: cut.version,
              reason: 'fixture impact preview (dry run)',
              actions: ['reassemble'],
            },
            final: { required: true, variants: ['full_subs.mp4', 'full_nosubs.mp4'], reason: 'fixture impact preview (dry run)' },
            requires_cut_update: true,
            requires_new_cut_version: false,
            executed: false,
            dry_run: true,
            summary: {
              clips: trackChange ? 0 : 1,
              subtitles: 1,
              audio: trackChange ? 1 : 0,
              assemble_required: true,
              final_required: true,
              matched: 1,
            },
            reasons: ['fixture impact preview'],
          });
        }
        return null;
      }
      case 'api-keys': {
        if (seg.length === 1 && method === 'GET') {
          let rows = [...this.apiKeys];
          if (query.status) rows = rows.filter((k) => k.status === query.status);
          if (query.agent) rows = rows.filter((k) => k.agent === query.agent);
          return json(rows);
        }
        if (seg.length === 1 && method === 'POST') {
          if (!body?.agent || !String(body.agent).trim()) {
            return apiError(422, 'invalid_input', 'invalid_input', { fields: [['body', 'agent']] });
          }
          if (!Array.isArray(body.scopes) || body.scopes.length === 0) {
            return apiError(422, 'invalid_input', 'invalid_input', { fields: [['body', 'scopes']] });
          }
          const secret = 'tela_e2e_secret_abcdef1234567890';
          const created = {
            id: 'key_new_1',
            name: body.name ?? body.agent,
            agent: body.agent,
            agent_name: body.agent,
            scopes: body.scopes,
            series_scope: body.series_scope ?? null,
            rate_limit: body.rate_limit ?? 60,
            daily_write_limit: body.daily_write_limit ?? 1000,
            last_used_at: null,
            status: 'active',
            key_prefix: secret.slice(0, 8),
            key_hint: `${secret.slice(0, 8)}…`,
            created_at: T2,
            created_by: 'admin',
            revoked_at: null,
            revoked_by: null,
          };
          this.apiKeys.unshift(created);
          this.appendAudit('api_key.created', created.id, { api_key_id: created.id, agent: created.agent }, null);
          return json({ ...created, key: secret, token: secret }, 201);
        }
        const found = this.apiKeys.find((k) => k.id === seg[1]);
        if (!found) return apiError(404, 'not_found', `找不到 API key ${seg[1]}`);
        if ((seg[2] === 'revoke' && method === 'POST') || (seg.length === 2 && method === 'DELETE')) {
          if (found.status !== 'revoked') {
            found.status = 'revoked';
            found.revoked_at = T2;
            found.revoked_by = 'admin';
            this.appendAudit('api_key.revoked', found.id, { api_key_id: found.id, status: 'revoked' }, null);
          }
          return json(found);
        }
        return null;
      }
      case 'agents': {
        if (seg[1] === 'connections' && method === 'GET') {
          return json(
            this.apiKeys.map((key) => ({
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
            })),
          );
        }
        return null;
      }
      case 'audit': {
        if (seg[1] === 'events' && method === 'GET') {
          const limit = Number(query.limit ?? 100);
          const after = query.after !== undefined && query.after !== '' ? Number(query.after) : null;
          let rows = [...this.auditEvents].sort((a, b) => a.cursor - b.cursor);
          if (after !== null) rows = rows.filter((e) => e.cursor > after);
          if (query.type) rows = rows.filter((e) => e.type === query.type || e.type.startsWith(`${query.type}.`));
          if (query.actor) rows = rows.filter((e) => e.actor === query.actor);
          if (query.series) rows = rows.filter((e) => e.series_id === query.series);
          const hasMore = rows.length > limit;
          const page = rows.slice(0, limit);
          const lastCursor = page.length > 0 ? page[page.length - 1].cursor : after;
          return json({
            events: page,
            count: page.length,
            limit,
            cursor: lastCursor,
            next_cursor: lastCursor,
            after,
            has_more: hasMore,
          });
        }
        return null;
      }
      case 'assets': {
        if (seg.length === 1 && method === 'GET') {
          const limit = Number(query.limit ?? 24);
          const offset = Number(query.offset ?? 0);
          const list = query.kind ? this.assets.filter((a) => a.kind === query.kind) : this.assets;
          const page = list.slice(offset, offset + limit);
          const next = offset + page.length < list.length ? offset + page.length : '';
          return json(page, 200, {
            'X-Total-Count': String(list.length),
            'X-Limit': String(limit),
            'X-Offset': String(offset),
            ...(next !== '' ? { 'X-Next-Offset': String(next) } : {}),
          });
        }
        const found = this.assets.find((a) => a.id === seg[1]);
        if (!found) return apiError(404, 'not_found', `找不到 asset ${seg[1]}`);
        if (seg[2] === 'thumb' && method === 'GET') {
          return {
            status: 200,
            text: `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="#111827"/><text x="160" y="96" fill="#9ca3af">${found.id}</text></svg>`,
            contentType: 'image/svg+xml',
          };
        }
        if (seg[2] === 'content' && method === 'GET') {
          return text(`fixture content ${found.id}`);
        }
        return json(found);
      }
      case 'approvals': {
        if (seg.length === 1 && method === 'GET') {
          let rows = [...this.approvals];
          if (query.status) rows = rows.filter((a) => a.status === query.status);
          if (query.type) rows = rows.filter((a) => a.type === query.type);
          return json(rows);
        }
        if (seg.length === 1 && method === 'POST') {
          const created = {
            id: 'apr_new_1',
            type: body?.type ?? 'external_export',
            target: body?.target ?? 'unknown',
            requested_by: 'web-ui',
            status: 'pending',
            decided_by: null,
            reason: null,
            payload: body?.payload ?? {},
            created_at: T2,
            decided_at: null,
            updated_at: T2,
          };
          this.approvals.unshift(created);
          return json(created, 201);
        }
        const found = this.approvals.find((a) => a.id === seg[1]);
        if (!found) return apiError(404, 'not_found', `找不到審批 ${seg[1]}`);
        if (seg.length === 2 && method === 'GET') return json(found);
        if ((seg[2] === 'approve' || seg[2] === 'reject') && method === 'POST') {
          if (found.status !== 'pending') return apiError(409, 'already_decided', '此審批已判定');
          found.status = seg[2] === 'approve' ? 'approved' : 'rejected';
          found.decided_by = 'e2e-admin';
          found.reason = body?.reason ?? null;
          found.decided_at = T2;
          found.updated_at = T2;
          return json({ approval: found });
        }
        return null;
      }
      case 'gpu': {
        if (seg[1] === 'leases' && method === 'GET') return json(this.leases);
        return null;
      }
      default:
        return null;
    }
  }

  private appendAudit(type: string, target: string, payload: Record<string, unknown>, seriesId: string | null): void {
    const cursor = this.auditEvents.reduce((max, e) => Math.max(max, e.cursor), 0) + 1;
    this.auditEvents.push({
      cursor,
      series_id: seriesId,
      type,
      target,
      actor: 'admin',
      payload,
      created_at: T2,
    });
  }

  private findEpisode(episodeId: string): Json | undefined {
    for (const list of Object.values(this.episodes)) {
      const found = list.find((ep) => ep.id === episodeId);
      if (found) return found;
    }
    return undefined;
  }

  private findCut(cutId: string): Json | undefined {
    for (const list of Object.values(this.cuts)) {
      const found = list.find((cut) => cut.id === cutId);
      if (found) return found;
    }
    return undefined;
  }
}

function renderResponse(jobId: string, renderId: string, type: string, priority: number, gpuMode: string, isRedo = false): Json {
  return {
    id: jobId,
    job_id: jobId,
    status: 'queued',
    type: 'render',
    render_id: renderId,
    render_type: type,
    render_version: 1,
    shot_id: null,
    series_id: 'ollie',
    seed: 12345,
    priority,
    is_redo: isRedo,
    version: 1,
    gpu: {
      vram_mb: type === 'first_frame' ? 8192 : 14336,
      mode: gpuMode,
      preemptible: true,
      admitted: true,
      reason: null,
    },
    events: '/api/v1/events?since=0',
    ...(isRedo ? { superseded: [] } : {}),
  };
}

function renderOut(renderId: string, shotId: string, type = 'video'): Json {
  return {
    id: renderId,
    shot_id: shotId,
    series_id: 'ollie',
    type,
    version: 1,
    job_id: renderId.replace(/^r_/, 'job_'),
    prompt: 'fixture render preview prompt',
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
    status: 'succeeded',
    stale: false,
    stale_reason: null,
    superseded_by: null,
    output_path: `projects/ollie/episodes/EP07/clips/${renderId}.mp4`,
    engine_sidecar_path: null,
    sidecar_path: null,
    elapsed: 1.5,
    error: null,
    created_at: T,
    updated_at: T,
    finished_at: T2,
    sidecar_exists: true,
    output_exists: true,
  };
}
