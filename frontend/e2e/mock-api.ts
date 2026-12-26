import type { Page, Request, Route } from '@playwright/test';
import { readFileSync } from 'node:fs';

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

const fixtureSamples = JSON.parse(
  readFileSync(new URL('./fixture-samples.json', import.meta.url), 'utf8'),
) as Record<string, any>;
const tinyWebm = readFileSync(new URL('./fixtures/tiny.webm', import.meta.url));

function cloneFixture<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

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
  buffer?: Buffer;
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

function audioAsset(id: string, type: string, over: Json = {}): Json {
  const provider = type === 'sfx' ? 'fake-sfx-step' : type === 'music' ? 'fake-ace-step' : 'fake-qwen3-tts';
  const model =
    type === 'sfx' ? 'sfx-step-fake' : type === 'music' ? 'ace-step-1.5-fake' : 'qwen3-tts-fake';
  return {
    id,
    type,
    version: 1,
    path: `D:/TelaStudio/library/${type}/${id}.wav`,
    sha256: 'a'.repeat(64),
    license_status: 'unverified',
    status: 'ready',
    voice_id: null,
    voice_ids: [],
    series_id: 'ollie',
    episode_id: 'EP07',
    shot_id: null,
    provider,
    model,
    model_snapshot: null,
    source_request_id: 'fixture-audio-req-1',
    prompt: 'light acoustic ukulele, glockenspiel, storybook, warm',
    lyrics: null,
    language: 'en',
    duration_sec: 12.25,
    lufs: -19.4,
    true_peak_db: -1.2,
    metadata: { placeholder: true, local: true },
    created_by: 'fixture',
    created_at: T,
    updated_at: T,
    stale_at: null,
    deliverable: false,
    delivery_reasons: ['license_unverified'],
    ...over,
  };
}

function audioGeneration(id: string, kind: string, asset: Json, over: Json = {}): Json {
  return {
    id,
    kind,
    status: 'succeeded',
    episode_id: asset.episode_id ?? 'EP07',
    series_id: 'ollie',
    provider: asset.provider,
    model: asset.model,
    model_snapshot: asset.model_snapshot,
    request_id: 'fake-audio-req-1',
    route: `${kind}.generate`,
    asset_id: asset.id,
    asset,
    license_status: asset.license_status,
    deliverable: asset.deliverable,
    delivery_reasons: asset.delivery_reasons,
    request: { prompt: asset.prompt, episode_id: asset.episode_id },
    result: { asset_id: asset.id, placeholder: true },
    error: null,
    created_by: 'fixture',
    created_at: T,
    started_at: T,
    finished_at: T,
    updated_at: T,
    ...over,
  };
}

function voiceProfile(id: string, over: Json = {}): Json {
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
    model_snapshot: null,
    status: 'active',
    clone_status: null,
    consent: {
      hash: 'consent_hash_12345678',
      scope: ['dubbing', 'clone'],
      signed_at: T,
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
    created_by: 'fixture',
    created_at: T,
    updated_at: T,
    ...over,
  };
}

function approvalRecord(id: string, over: Json = {}): Json {
  return {
    id,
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
    ...over,
  };
}

function dubbingJob(id: string, episodeId: string, over: Json = {}): Json {
  const output = audioAsset('dub_e2e_asset', 'dubbing', {
    episode_id: episodeId,
    metadata: { placeholder: true, voice_ids: ['voice_1'] },
  });
  return {
    id,
    episode_id: episodeId,
    series_id: 'ollie',
    script_version: 1,
    target_language: 'en',
    language: 'en',
    voice_map: { ollie: 'voice_1' },
    status: 'succeeded',
    lip_sync: false,
    version: 1,
    lines: [
      { index: 0, text: 'What color is it?', speaker: 'ollie', start_sec: 0.5, end_sec: 2.5, status: 'ok' },
      { index: 1, text: "It's yellow!", speaker: 'pinch', start_sec: 2.8, end_sec: 4.8, status: 'ok' },
    ],
    results: [
      { index: 0, text: 'What color is it?', status: 'ok', duration_sec: 1.8, stretch_pct: 0, fit_status: 'ok' },
      { index: 1, text: "It's yellow!", status: 'ok', duration_sec: 1.6, stretch_pct: 0, fit_status: 'ok' },
    ],
    stems: [
      {
        kind: 'dialogue',
        path: `projects/ollie/episodes/${episodeId}/audio/dub/stem_dialogue.wav`,
        placeholder: true,
      },
    ],
    metrics: { lines: 2, needs_human: 0, total_duration_sec: 3.4 },
    provider: 'fake-qwen3-tts',
    model: 'qwen3-tts-fake',
    provider_request_id: 'fake-dub-req-1',
    output_asset_id: output.id,
    output,
    error: null,
    stale: false,
    stale_at: null,
    stale_reason: null,
    voice_consent: { voice_1: { valid: true, reasons: [] } },
    created_by: 'fixture',
    created_at: T,
    started_at: T,
    finished_at: T,
    updated_at: T,
    ...over,
  };
}

function trainingDataset(id: string, over: Json = {}): Json {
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
    created_by: 'fixture',
    created_at: T,
    updated_at: T,
    ...over,
  };
}

function datasetItem(datasetId: string, over: Json = {}): Json {
  return {
    id: `dsi_${datasetId}_1`,
    dataset_id: datasetId,
    source_type: 'render',
    source_id: 'r_ep07_01',
    source_review_id: 'rv_pending_1',
    path: 'D:/TelaStudio/projects/ollie/episodes/EP07/ff/ff01_v1.png',
    sha256: 'b'.repeat(64),
    split: 'train',
    negative: false,
    status: 'accepted',
    caption: '3dsrx, Ollie yellow duck with teal scarf in a sunny garden',
    tags: ['ollie', 'first_frame'],
    license: 'internal-approved',
    consent: null,
    approved_by: 'fixture',
    source_meta: {},
    created_by: 'fixture',
    created_at: T,
    updated_at: T,
    ...over,
  };
}

function trainingJob(id: string, over: Json = {}): Json {
  return {
    id,
    job_id: id,
    dataset_id: 'ds_e2e_frozen',
    manifest_hash: 'c'.repeat(64),
    series_id: 'ollie',
    skill_type: 'style',
    skill_name: 'skill-ollie-style',
    base_model: 'qwen-image-2.1',
    base_checkpoint: null,
    trainer_adapter: 'fake-trainer',
    trainer_version: '0.1.0-fake',
    env_lock: { pip_freeze: [], commit: 'fixture', cuda: 'fake-cuda' },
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
    artifact: { path: 'D:/TelaStudio/models/loras/e2e.safetensors', placeholder: true },
    error: null,
    error_code: null,
    gpu: { mode: 'exclusive', vram_mb: 80000, lease_id: null, lease_token: null, leased: false },
    approval_id: null,
    approval_status: 'not_required',
    latest_checkpoint: `D:/TelaStudio/training/runs/${id}/step-0020`,
    checkpoint_count: 1,
    retry_count: 0,
    created_by: 'fixture',
    created_at: T,
    started_at: T,
    finished_at: T2,
    updated_at: T2,
    version: 1,
    ...over,
  };
}

function trainingCheckpoint(jobId: string, over: Json = {}): Json {
  return {
    id: `ckpt_${jobId}_1`,
    job_id: jobId,
    step: 20,
    epoch: 1,
    path: `D:/TelaStudio/training/runs/${jobId}/step-0020`,
    sha256: 'f'.repeat(64),
    metrics: { loss: 0.0412 },
    size_bytes: 4096,
    placeholder: true,
    meta_path: null,
    created_at: T,
    ...over,
  };
}

function trainingEval(jobId: string, over: Json = {}): Json {
  return {
    id: 'trev_e2e_1',
    job_id: jobId,
    skill_id: 'skill_e2e_evaluated',
    eval_set: ['Ollie in a sunny garden', 'Pinch holding a shell'],
    eval_set_hash: '1234abcd',
    sample_count: 12,
    seed: 12345,
    metrics: { style_consistency: 0.82, character_consistency: 0.84, qa_pass_rate: 0.88 },
    thresholds: { style_consistency: 0.75, character_consistency: 0.75, qa_pass_rate: 0.8 },
    thresholds_met: true,
    verdict: 'pass',
    ab_blind_review: { required: true, blind: true, completed: false, flag: true, reviewer: 'owner（盲審）' },
    ab_blind_review_required: true,
    ab_blind_review_completed: false,
    evaluator: {
      name: 'fake-independent-evaluator',
      version: '0.1.0-fake',
      independent: true,
      self_evaluated: false,
    },
    self_evaluated: false,
    baseline_metrics: { style_consistency: 0.74, character_consistency: 0.7, qa_pass_rate: 0.79 },
    baseline_comparison: null,
    sample_path: null,
    reviewer: 'owner（盲審）',
    status: 'completed',
    created_by: 'fixture',
    created_at: T2,
    ...over,
  };
}

function trainingSkill(id: string, over: Json = {}): Json {
  const status = over.status ?? 'evaluated';
  return {
    id,
    skill_id: id,
    name: 'skill-ollie-style',
    kind: 'lora',
    base_model: 'qwen-image-2.1',
    training_job_id: 'trj_e2e_done',
    job_id: 'trj_e2e_done',
    dataset_id: 'ds_e2e_frozen',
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
    last_eval_id: 'trev_e2e_1',
    last_eval: {
      id: 'trev_e2e_1',
      verdict: 'pass',
      metrics: { qa_pass_rate: 0.88 },
      thresholds_met: true,
      seed: 12345,
      ab_blind_review: { required: true, blind: true, completed: false, flag: true, reviewer: null },
    },
    approval_id: null,
    promoted_by: null,
    promoted_at: null,
    baked: null,
    retired_at: null,
    retire_reason: null,
    notes: null,
    model_card: {
      name: 'skill-ollie-style',
      semver: '0.3.0',
      kind: 'lora',
      base_model: 'qwen-image-2.1',
      trigger_word: '3dsrx_ollie',
      recommended_strength: 0.8,
      compatible_engine_versions: ['tela 0.5.20'],
      known_failures: ['雨天場景偶爾多餘雨滴'],
      prohibited_uses: [],
      tags: ['style', 'ollie'],
      license: 'internal-approved',
      dataset_id: 'ds_e2e_frozen',
      dataset_manifest_hash: null,
      training_job_id: 'trj_e2e_done',
      config_hash: 'd'.repeat(64),
      model_sha256: 'e'.repeat(64),
      eval_summary: null,
      approval_id: null,
      promoted_by: null,
      promoted_at: null,
      status,
    },
    created_by: 'fixture',
    created_at: T,
    updated_at: T,
    version: 1,
    ...over,
  };
}

function trainingBake(skillId: string, quant = 'int4', over: Json = {}): Json {
  const path = `D:/TelaStudio/models/loras/baked/${skillId}/${quant}.safetensors`;
  return {
    id: 'bake_e2e_1',
    skill_id: skillId,
    kind: 'baked_checkpoint',
    quant,
    base_checkpoint: 'h3-int4-fast8',
    lora_sha256: 'e'.repeat(64),
    model_sha256: '9'.repeat(64),
    path,
    checkpoint_path: path,
    baked_checkpoint: path,
    command: ['tela', 'quantize', '--lora', `skill:${quant}`, '--base', 'h3-int4-fast8'],
    placeholder: true,
    metadata: { method: 'fake_tela_quantize_lora' },
    created_by: 'fixture',
    created_at: T2,
    ...over,
  };
}

function licenseInfo(status = 'unverified'): Json {
  return { status, evidence: null, notes: null, verified_by: null, verified_at: null };
}

function libraryCharacter(id: string, over: Json = {}): Json {
  return {
    id,
    kind: 'character',
    name: 'Ollie',
    role: 'ollie',
    description: '黃色小鴨，頭頂一撮毛，青綠色圍巾。',
    appearance: 'yellow duckling, teal scarf, tuft of feathers on head',
    prompt_tokens: ['3dsrx', 'ollie', 'teal scarf'],
    reference_images: [
      { path: 'library/characters/ollie/ref_01.png', caption: '正面全身' },
      { path: 'library/characters/ollie/ref_02.png', caption: '側面' },
    ],
    voice_id: 'voice_1',
    tags: ['主角', 'english-teaching'],
    status: 'active',
    notes: null,
    series_id: 'ollie',
    version: 1,
    created_by: 'fixture',
    updated_by: 'fixture',
    created_at: T,
    updated_at: T,
    ...over,
  };
}

function libraryScene(id: string, over: Json = {}): Json {
  return {
    id,
    kind: 'scene',
    name: '海邊花園',
    location: 'seaside garden',
    time_of_day: 'day',
    lighting: 'bright sunny',
    description: '晴天海邊花園，黃色小花與木柵欄。',
    prompt_tokens: ['3dsrx', 'seaside garden'],
    reference_images: [{ path: 'library/scenes/garden/ref_01.png', caption: '晴天全景' }],
    tags: ['常設場景'],
    status: 'active',
    notes: null,
    series_id: 'ollie',
    version: 1,
    created_by: 'fixture',
    updated_by: 'fixture',
    created_at: T,
    updated_at: T,
    ...over,
  };
}

function libraryModel(id: string, kind: string, over: Json = {}): Json {
  const isLora = kind === 'lora';
  const licenseStatus = over.license_status ?? (isLora ? 'verified' : 'restricted');
  return {
    id,
    kind,
    name: isLora ? '3dsrx-v2' : 'h3-int4-fast8',
    path: isLora ? 'models/loras/missing/3dsrx-v2.safetensors' : 'models/checkpoints/h3-int4-fast8.safetensors',
    base_model: isLora ? 'qwen-image-2.1' : 'MiniMax H3',
    sha256: isLora ? null : '1'.repeat(64),
    size_bytes: isLora ? null : 12_884_901_888,
    trigger_word: isLora ? '3dsrx' : null,
    recommended_strength: isLora ? 0.8 : null,
    license_status: licenseStatus,
    license: { ...licenseInfo(licenseStatus), verified_by: licenseStatus === 'verified' ? 'fixture-admin' : null, verified_at: licenseStatus === 'verified' ? T : null },
    status: 'registered',
    notes: isLora ? 'fixture：檔案不存在，availability=false' : 'H3 檢查點',
    tags: isLora ? ['3dsrx', 'style'] : ['h3', 'int4'],
    metadata: {},
    availability: !String(over.path ?? '').includes('missing'),
    version: 1,
    created_by: 'fixture',
    updated_by: 'fixture',
    created_at: T,
    updated_at: T,
    ...over,
  };
}

function libraryAsset(id: string, over: Json = {}): Json {
  const kind = over.kind ?? 'text';
  const filename = over.filename ?? `${id}.txt`;
  const sha256 = over.sha256 ?? 'a'.repeat(64);
  return {
    id,
    kind,
    filename,
    content_type: over.content_type ?? 'text/plain',
    size_bytes: over.size_bytes ?? 32,
    sha256,
    path: over.path ?? `library/uploads/aa/${sha256}/${filename}`,
    content_url: `/api/v1/library/assets/${encodeURIComponent(id)}/content`,
    thumb_url: `/api/v1/library/assets/${encodeURIComponent(id)}/thumb`,
    source: 'upload',
    license_status: 'unverified',
    license: licenseInfo('unverified'),
    episode_id: 'EP07',
    series_id: 'ollie',
    tags: ['ollie', 'reference'],
    metadata: {},
    notes: null,
    status: 'active',
    version: 1,
    created_by: 'fixture',
    updated_by: 'fixture',
    created_at: T,
    updated_at: T,
    deleted_at: null,
    ...over,
  };
}


function faceSwapStatusFixture(): Json {
  const nodeKeys = [
    'vhs_load_video', 'vhs_video_combine', 'h3_face_track_crop', 'h3_face_stitch', 'h3_inject_video_latent',
    'minimax_h3_reference_to_video', 'load_image', 'image_from_batch', 'vae_loader', 'clip_loader',
    'unet_loader', 'lora_loader', 'basic_guider', 'basic_scheduler', 'sampler_select', 'random_noise',
    'sampler_custom_advanced', 'vae_decode', 'preview_any',
  ];
  const nodes: Json = {};
  for (const key of nodeKeys) nodes[key] = true;
  const defaults: Json = {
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
    base_url: 'http://127.0.0.1:8188',
    checked_at: T,
    latency_ms: 18.4,
    server: { comfyui_version: '0.48.0', python_version: '3.13.12', device_count: 1 },
    system: { os: 'nt', comfyui_version: '0.48.0', python_version: '3.13.12', ram_free: 64 * 1024 ** 3, devices: [{ name: 'RTX 6000D', vram_total: 85651 }] },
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
      modes: ['refine', 'swap', 'replace'],
    },
    warnings: [],
    error: null,
  };
}

const COMFY_VIDEO_UNET =
  'Sulphur3_10ErosMax_SingularityV2_TriPRISM_TurboFusion_realism_int8_convrot.safetensors';
const COMFY_VIDEO_CLIP = 'qwen3vl_32b_minimax_h3_int8_convrot.safetensors';
const COMFY_VIDEO_VEV = 'minimax_h3_video_vae_fp16.safetensors';
const COMFY_VIDEO_AVAE = 'minimax_h3_audio_vae_fp32.safetensors';
const COMFY_VIDEO_UPSCALER = 'minimax_h3_latent_upscaler_3d_bf16.safetensors';

function comfyVideoStatusFixture(): Json {
  return {
    available: true,
    ok: true,
    base_url: 'http://127.0.0.1:8188',
    checked_at: T,
    latency_ms: 14.2,
    server: { comfyui_version: '0.48.0', python_version: '3.13.12', device_count: 1 },
    system: { os: 'nt', comfyui_version: '0.48.0', python_version: '3.13.12', ram_free: 64 * 1024 ** 3 },
    gpu: {
      devices: [{ name: 'RTX 6000D', type: 'cuda', index: 0, vram_total_mb: 85651, vram_free_mb: 85000 }],
      device_count: 1,
      name: 'RTX 6000D',
      total_vram_mb: 85651,
      free_vram_mb: 85000,
    },
    resources: {
      nodes: {
        unet_loader: true,
        clip_loader: true,
        vae_loader: true,
        basic_scheduler: true,
        timeline_planner: true,
        sampler_select: true,
        finite_segment_sampler: true,
        save_video: true,
      },
      node_count: 9,
      models: {
        unets: [
          COMFY_VIDEO_UNET,
          'Minimax-h3_Singularity_ref2va_v3_pruned_int8.safetensors',
          'Minimax-h3_SingularityV3_x_10ErosMaxRaw_ref2va_TurboFusion8s_pruned_int8_convrot.safetensors',
        ],
        clips: [COMFY_VIDEO_CLIP],
        vaes: [COMFY_VIDEO_VEV, COMFY_VIDEO_AVAE],
        upscalers: [COMFY_VIDEO_UPSCALER],
        defaults: {
          unet: { name: COMFY_VIDEO_UNET, available: true },
          clip: { name: COMFY_VIDEO_CLIP, available: true },
          video_vae: { name: COMFY_VIDEO_VEV, available: true },
          audio_vae: { name: COMFY_VIDEO_AVAE, available: true },
          second_pass_model: { name: COMFY_VIDEO_UPSCALER, available: true },
        },
        missing_defaults: [],
      },
      missing_nodes: [],
    },
    template: 'singularityv3',
    defaults: {
      unet_name: COMFY_VIDEO_UNET,
      clip_name: COMFY_VIDEO_CLIP,
      video_vae: COMFY_VIDEO_VEV,
      audio_vae: COMFY_VIDEO_AVAE,
      second_pass_model: COMFY_VIDEO_UPSCALER,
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
    },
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
      lease_ttl_sec: 3600,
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

function comfyVideoTemplatesFixture(): Json {
  const status = comfyVideoStatusFixture();
  return {
    count: 1,
    templates: [
      {
        id: 'singularityv3',
        name: 'SingularityV3 (MiniMax H3 TimelineDirector)',
        description:
          'SingularityV3 9 节点头像/参考图视频工作流：MiniMaxH3TimelinePlanner 2 段（[0-192]/[187-396] 重叠 5 帧）+ SelfLift 2 步。',
        defaults: status.defaults,
        resolutions: status.resolutions,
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
        notes: [
          '工作流为 ComfyUI API 格式（POST /prompt 的 prompt 字段），9 个节点。',
          'MiniMaxH3TimelinePlanner 默认 2 段 [0-192]/[187-396]（重叠 5 帧）；SelfLift secondPassHighSteps=2。',
        ],
      },
    ],
  };
}

function completeComfyVideoJobFixture(job: Json, libraryAssets: Json[]): void {
  const videoId = `vid_e2e_${job.id}`;
  const thumbId = `vthumb_e2e_${job.id}`;
  const filename = `SingularityV3_${job.id}_00001_.mp4`;
  const mp4Path = `library/videos/comfyui_video/${videoId}.mp4`;
  const thumbPath = `library/images/comfyui_video/${thumbId}.png`;
  if (!libraryAssets.some((item) => item.id === videoId)) {
    libraryAssets.unshift(
      libraryAsset(videoId, {
        kind: 'video',
        filename,
        content_type: 'video/mp4',
        size_bytes: 25339625,
        sha256: 'f'.repeat(64),
        path: mp4Path,
        source: 'comfyui_video',
        episode_id: null,
        series_id: null,
        tags: ['comfyui_video', 'singularityv3'],
        metadata: {
          job_id: job.id,
          comfy_prompt_id: job.comfy_prompt_id,
          seed: job.seed,
          model: job.model,
          params: job.params,
        },
        created_at: T,
        updated_at: T,
      }),
    );
  }
  if (!libraryAssets.some((item) => item.id === thumbId)) {
    libraryAssets.unshift(
      libraryAsset(thumbId, {
        kind: 'image',
        filename: `${videoId}_thumb.png`,
        content_type: 'image/png',
        size_bytes: 20480,
        sha256: '9'.repeat(64),
        path: thumbPath,
        source: 'comfyui_video_thumb',
        episode_id: null,
        series_id: null,
        tags: ['comfyui_video', 'thumbnail'],
        metadata: { job_id: job.id, video_asset_id: videoId, role: 'thumbnail' },
        created_at: T,
        updated_at: T,
      }),
    );
  }
  job.status = 'completed';
  job.duration_ms = 1190000;
  job.finished_at = T;
  job.updated_at = T;
  job.progress = { stage: 'completed', percent: 100, message: '完成', updated_at: T };
  job.output = {
    asset_id: videoId,
    artifact_id: videoId,
    filename,
    content_url: `/api/v1/library/assets/${videoId}/content`,
    thumb_url: `/api/v1/library/assets/${videoId}/thumb`,
    content_type: 'video/mp4',
    size_bytes: 25339625,
    sha256: 'f'.repeat(64),
    path: mp4Path,
    mp4_path: mp4Path,
    video_url: `/api/v1/library/assets/${videoId}/content`,
    thumbnail_asset_id: thumbId,
    thumbnail_url: `/api/v1/library/assets/${thumbId}/content`,
    thumbnail_path: thumbPath,
    width: job.width,
    height: job.height,
    fps: job.fps,
    frame_count: 396,
    duration_ms: 16500,
    has_audio: true,
    video_codec: 'h264',
    audio_codec: 'aac',
    comfy_filename: filename,
    subfolder: 'video',
    type: 'output',
    node_id: '29',
  };
  job.result = {
    params: job.params,
    outputs: [{ filename, subfolder: 'video', type: 'output', node_id: '29' }],
    video_count: 1,
    duration_ms: 1190000,
    warnings: [],
  };
}

function faceSwapBounds(job: Json): number[] {
  const cuts = Array.isArray(job.cuts) ? (job.cuts as number[]).filter((n) => n > 0).sort((a, b) => a - b) : [];
  if (cuts.length > 0) return [0, ...cuts, 105];
  const auto = (job.params as Json | undefined)?.auto_shot_split !== false;
  return auto ? [0, 64, 105] : [0, 105];
}

function faceSwapShots(job: Json, statusOf: (index: number) => string): Json[] {
  const bounds = faceSwapBounds(job);
  const refSource = job.reference_source ?? (job.mode === 'refine' ? 'self' : 'uploaded');
  const params = (job.params ?? {}) as Json;
  const denoise = Number(params.denoise ?? (job.mode === 'swap' ? 0.32 : 0.18));
  const shots: Json[] = [];
  for (let i = 0; i < bounds.length - 1; i += 1) {
    const status = statusOf(i);
    const done = status === 'completed';
    shots.push({
      index: i,
      name: `shot_${String(i + 1).padStart(2, '0')}`,
      start_frame: bounds[i],
      end_frame: bounds[i + 1],
      frame_count: bounds[i + 1] - bounds[i],
      status,
      face_count: done ? 1 : null,
      faces_found_frames: done ? bounds[i + 1] - bounds[i] : null,
      lost_frames: done ? 0 : null,
      redrawn: done ? true : null,
      duration_ms: done ? 61200 + i * 4100 : null,
      ref_source: refSource,
      comfy_prompt_id: done ? `e2e-face-pid-${job.id}-${i + 1}` : null,
      output_filename: done ? `shot_${String(i + 1).padStart(2, '0')}_00001_.mp4` : null,
      params: {
        denoise,
        steps: Number(params.steps ?? 8),
        seed: Number(params.seed ?? 42) + i,
        canvas: Number(params.canvas ?? 512),
        crop_factor: Number(params.crop_factor ?? 2.5),
        face_select: String(params.face_select ?? 'largest_face'),
        face_select_index: Number(params.face_select_index ?? 0),
        ref_source: refSource,
      },
      report: done ? 'faces: max 1 in one frame\nframes=64  face=64 (100%)  body-fallback=0  interpolated=0\n' : null,
      report_parsed: done ? { faces_max: 1, found_frames: bounds[i + 1] - bounds[i] } : null,
      error: null,
    });
  }
  return shots;
}

function completeFaceSwapJobFixture(job: Json, libraryAssets: Json[]): void {
  const shots = faceSwapShots(job, () => 'completed');
  const videoId = `vid_e2e_${job.id}`;
  const filename = `face_swap_${job.id}_${job.mode}.mp4`;
  const output = {
    asset_id: videoId,
    artifact_id: videoId,
    filename,
    content_url: `/api/v1/library/assets/${videoId}/content`,
    thumb_url: `/api/v1/library/assets/${videoId}/thumb`,
    content_type: 'video/mp4',
    size_bytes: 1330000,
    sha256: 'd'.repeat(64),
    width: 1376,
    height: 768,
    fps: 24,
    frame_count: 105,
    duration_ms: 4375,
    has_audio: true,
    path: `library/videos/face_swap/${videoId}.mp4`,
  };
  if (!libraryAssets.some((item) => item.id === videoId)) {
    libraryAssets.unshift(libraryAsset(videoId, {
      kind: 'video',
      filename,
      content_type: 'video/mp4',
      size_bytes: 1330000,
      sha256: 'd'.repeat(64),
      path: `library/videos/face_swap/${videoId}.mp4`,
      source: 'face_swap',
      episode_id: null,
      series_id: null,
      tags: ['face_swap', job.mode],
      metadata: { synthetic_face: true, job_id: job.id, mode: job.mode, params: job.params },
      created_at: T,
      updated_at: T,
    }));
  }
  const comparisons = [0, 52, 104].map((frame) => {
    const ids: Record<string, string> = {
      source: `cmp_e2e_${job.id}_${frame}_source`,
      output: `cmp_e2e_${job.id}_${frame}_output`,
      pair: `cmp_e2e_${job.id}_${frame}_pair`,
    };
    for (const role of ['source', 'output', 'pair']) {
      const assetId = ids[role];
      if (!libraryAssets.some((item) => item.id === assetId)) {
        libraryAssets.unshift(libraryAsset(assetId, {
          kind: 'image',
          filename: `face_swap_${job.id}_f${String(frame).padStart(4, '0')}_${role}.png`,
          content_type: 'image/png',
          size_bytes: 20480,
          sha256: 'e'.repeat(64),
          path: `library/images/face_swap/${assetId}.png`,
          source: 'face_swap_compare',
          episode_id: null,
          series_id: null,
          tags: ['face_swap', 'compare', role],
          metadata: { job_id: job.id, role, frame },
          created_at: T,
          updated_at: T,
        }));
      }
    }
    return {
      frame,
      t: Math.round((frame / 24) * 1000) / 1000,
      source_asset_id: ids.source,
      source_content_url: `/api/v1/library/assets/${ids.source}/content`,
      source_filename: `face_swap_${job.id}_f${String(frame).padStart(4, '0')}_source.png`,
      output_asset_id: ids.output,
      output_content_url: `/api/v1/library/assets/${ids.output}/content`,
      output_filename: `face_swap_${job.id}_f${String(frame).padStart(4, '0')}_output.png`,
      pair_asset_id: ids.pair,
      pair_content_url: `/api/v1/library/assets/${ids.pair}/content`,
      pair_filename: `face_swap_${job.id}_f${String(frame).padStart(4, '0')}_pair.png`,
    };
  });
  job.status = 'completed';
  job.shots = shots;
  job.output = output;
  job.comparisons = comparisons;
  job.artifacts = [
    { role: 'output_video', asset_id: videoId, content_url: output.content_url, filename },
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
      frame_count_delta: 0,
      audio_preserved: true,
      inside_changed: true,
      outside_diff_ok: true,
      faces_detected_in_output: true,
    },
    metrics: {
      source: { width: 1376, height: 768, fps: 24, frame_count: 105, has_audio: true },
      output: { width: 1376, height: 768, fps: 24, frame_count: 105, has_audio: true },
      face: {
        faces_in_output: [{ frame: 0, faces: 1, box: [10, 10, 60, 60] }],
        abs_diff_inside_facebox: 12.5,
        abs_diff_outside_facebox: 1.2,
        mean_abs_diff_per_frame_avg: 3.1,
      },
      psnr_samples: [{ frame: 0, t: 0, psnr: 41.2 }],
      outside_diff_limit: 8,
      identity_similarity: { available: false, identity_model: 'clip_vision', identity_score: null, reason: 'e2e fixture' },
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
    updated_at: T,
  };
  job.duration_ms = 104000;
  job.finished_at = T;
  job.updated_at = T;
  job.error = null;
}

function comfyImagePreset(): Json {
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
    checkpoint_hints: ['Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors'],
    notes: ['E2E fixture：不連真 ComfyUI。'],
  };
}

function comfyImageStatus(): Json {
  return {
    available: true,
    ok: true,
    base_url: 'http://127.0.0.1:8188',
    checked_at: T,
    latency_ms: 12.3,
    server: { comfyui_version: '0.3.78', python_version: '3.13.12', device_count: 1 },
    system: {
      os: 'nt',
      comfyui_version: '0.3.78',
      python_version: '3.13.12',
      ram_free: 64 * 1024 ** 3,
      devices: [{ name: 'cuda:0 NVIDIA RTX 6000D', vram_total: 85651 }],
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

export class MockTelaApi {
  requests: RecordedRequest[] = [];
  unhandled: string[] = [];
  failures: Failure[] = [];
  persistentFailures: Failure[] = [];
  /** When true, GET /health/project returns a blocked report (tests may set before goto). */
  projectHealthBlocked = false;

  /** Current token principal returned by GET /system/principal (tests may override). */
  principal: Json = {
    agent: 'e2e-admin',
    scopes: ['read', 'produce', 'review', 'models', 'train', 'voice', 'admin'],
    admin: true,
    series_restricted: false,
  };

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
      id: 'pt_open_1',
      shot_id: 'EP07-01',
      episode_id: 'EP07',
      type: 'video',
      status: 'open',
      expected_version: 1,
      prompt: null,
      source: 'h3-prompt-writing',
      skill_version: '2026-11',
      nonce: null,
      signature: null,
      author_agent: null,
      provider: null,
      model: null,
      request_id: null,
      validation: null,
      payload: {
        mode: 'I2VA',
        frame_count: 294,
        fps: 24,
        seconds: 12.25,
        characters: ['ollie', 'pinch'],
        rules: {
          required_source: 'h3-prompt-writing',
          required_skill_version: '2026-11',
          trigger: '3dsrx',
          fields: [
            'integrated_multimodal_description',
            'overall_soundscape',
            'non_diegetic_music',
          ],
          music_instruction: 'low volume under the dialogue',
        },
        beats: [
          {
            order: 1,
            start_frame: 0,
            end_frame: 147,
            characters: ['ollie'],
            action_camera_zh: 'Ollie 指著黃色貝殼，鏡頭緩慢推近',
            dialogue_en: 'What color is it?',
            speaker: 'ollie',
            translation_zh: '這是什麼顏色？',
          },
          {
            order: 2,
            start_frame: 147,
            end_frame: 294,
            characters: ['pinch'],
            action_camera_zh: 'Pinch 舉起黃色貝殼',
            dialogue_en: "It's yellow!",
            speaker: 'pinch',
            translation_zh: '是黃色的！',
          },
        ],
      },
      lease_expires_at: null,
      created_at: T,
    },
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
      id: 'key_agent_a',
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
      target: 'key_agent_a',
      actor: 'admin',
      payload: { api_key_id: 'key_agent_a', agent: 'agent-a' },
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

  providerSetups: Json[] = [];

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
    items: [
      {
        call_id: 'pc_e2e_1',
        task: 'review.vlm',
        provider: 'ollama',
        model: 'qwen3-vl:8b',
        model_snapshot: 'qwen3-vl:8b@2026-12',
        request_id: 'req_vlm_1',
        episode: 'EP07',
        series_id: 'ollie',
        day: '2026-12-19',
        status: 'settled',
        usage: { input_tokens: 800, output_tokens: 200 },
        estimate: null,
        estimated_cost_microcredits: 250000,
        actual_cost_microcredits: 250000,
        cost_microcredits: 250000,
        cost: 0.25,
        data_types: ['review_image'],
        content_hash: null,
        latency_ms: 1500,
        created_at: T,
      },
      {
        call_id: 'pc_e2e_2',
        task: 'prompt.write',
        provider: 'fake',
        model: 'fake-chat',
        model_snapshot: 'fake-chat@1',
        request_id: 'req_prompt_1',
        episode: 'EP07',
        series_id: 'ollie',
        day: '2026-12-19',
        status: 'settled',
        usage: { input_tokens: 400, output_tokens: 100 },
        estimate: null,
        estimated_cost_microcredits: 0,
        actual_cost_microcredits: 0,
        cost_microcredits: 0,
        cost: 0,
        data_types: [],
        content_hash: null,
        latency_ms: 50,
        created_at: T2,
      },
    ],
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
    path: 'D:/TelaStudio',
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

  gpuMetrics: Json = {
    status: 'available',
    source: 'nvidia-smi',
    read_only: true,
    gpus: [
      {
        index: 0,
        name: 'NVIDIA RTX 6000D',
        utilization_percent: 12,
        memory_used_mb: 1234,
        memory_total_mb: 85651,
        memory_used_percent: 1.44,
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
    checked_at: T,
  };

  gpuHistory: Json = {
    status: 'available',
    source: 'nvidia-smi',
    read_only: true,
    window_hours: 24,
    retention_hours: 24,
    max_samples: 5000,
    gpu_index: null,
    count: 2,
    total: 2,
    stored: 2,
    samples: [
      {
        ts: T,
        epoch: 1790000000,
        source: 'nvidia-smi',
        gpus: [
          { index: 0, name: 'NVIDIA RTX 6000D', utilization_percent: 12, memory_used_mb: 1234, memory_total_mb: 85651, memory_used_percent: 1.44, temperature_c: 34 },
        ],
        processes: [{ pid: 1234, process_name: 'python.exe', used_memory_mb: 1024 }],
      },
      {
        ts: T2,
        epoch: 1790000060,
        source: 'nvidia-smi',
        gpus: [
          { index: 0, name: 'NVIDIA RTX 6000D', utilization_percent: 26, memory_used_mb: 2048, memory_total_mb: 85651, memory_used_percent: 2.39, temperature_c: 36 },
        ],
        processes: [{ pid: 1234, process_name: 'python.exe', used_memory_mb: 1536 }],
      },
    ],
    latest: {
      ts: T2,
      epoch: 1790000060,
      source: 'nvidia-smi',
      gpus: [
        { index: 0, name: 'NVIDIA RTX 6000D', utilization_percent: 26, memory_used_mb: 2048, memory_total_mb: 85651, memory_used_percent: 2.39, temperature_c: 36 },
      ],
      processes: [{ pid: 1234, process_name: 'python.exe', used_memory_mb: 1536 }],
    },
    summary: {
      gpus: [
        {
          index: 0,
          name: 'NVIDIA RTX 6000D',
          samples: 2,
          utilization_percent: { avg: 19, min: 12, max: 26, last: 26 },
          memory_used_mb: { avg: 1641, min: 1234, max: 2048, last: 2048 },
          memory_used_percent: { avg: 1.92, min: 1.44, max: 2.39, last: 2.39 },
          temperature_c: { avg: 35, min: 34, max: 36, last: 36 },
        },
      ],
      processes: [
        { pid: 1234, process_name: 'python.exe', samples: 2, last_used_memory_mb: 1536, max_used_memory_mb: 1536 },
      ],
      processes_latest: [{ pid: 1234, process_name: 'python.exe', used_memory_mb: 1536 }],
    },
    checked_at: T2,
  };

  cscanHistory: Json = {
    status: 'available',
    entries: [
      {
        id: 'csh_2',
        run_id: 'c-scan-e2e-2',
        status: 'completed',
        outcome: 'findings',
        verdict: 'FOUND',
        verdict_line: 'VERDICT: FOUND (3)',
        mode: 'since',
        since: '24h',
        scanned_at: T2,
        baseline_updated: false,
        stats: { dirs_scanned: 120, files_scanned: 480, errors: 0, elapsed_sec: 2.5 },
        findings_count: 3,
        findings_truncated: false,
        diff: {
          new_findings: [],
          resolved_findings: [],
          retained_findings_count: 3,
          findings_delta: 3,
          complete: true,
          paths_omitted: true,
        },
        alerts: [
          {
            code: 'findings_threshold_exceeded',
            severity: 'warning',
            message: 'findings 3 exceeds threshold 0',
            details: { sample_omitted: true },
          },
        ],
        alert: true,
        alert_policy: { findings_threshold: 0, alert_on_new_findings: true },
      },
      {
        id: 'csh_1',
        run_id: 'c-scan-e2e-1',
        status: 'completed',
        outcome: 'clean',
        verdict: 'CLEAN',
        verdict_line: 'VERDICT: CLEAN',
        mode: 'since',
        since: '24h',
        scanned_at: T,
        baseline_updated: false,
        stats: { dirs_scanned: 120, files_scanned: 480, errors: 0, elapsed_sec: 2.1 },
        findings_count: 0,
        findings_truncated: false,
        diff: {
          new_findings: [],
          resolved_findings: [],
          retained_findings_count: 0,
          findings_delta: 0,
          complete: true,
          paths_omitted: true,
        },
        alerts: [],
        alert: false,
        alert_policy: { findings_threshold: 0, alert_on_new_findings: true },
      },
    ],
    count: 2,
    total: 2,
    alert_entries: 1,
    latest: null,
    latest_diff: null,
    latest_alerts: [],
    thresholds: { findings_threshold: 0, alert_on_new_findings: true },
    include_findings: false,
    paths_included: false,
    alerts_only: false,
    checked_at: T2,
  };

  openApiSummary: Json = {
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
    generated_at: T2,
  };

  leases: Json = {
    leases: [
      {
        id: 'gl_e2e_1',
        job_type: 'render',
        target: 'EP07-01',
        vram_mb: 14336,
        mode: 'shared',
        preemptible: true,
        origin: 'http',
        owner: 'e2e-admin',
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

  webhooks: Json[] = [
    {
      id: 'wh_e2e_1',
      name: '交付通知',
      url: 'http://127.0.0.1:9911/hook',
      host: '127.0.0.1',
      events: ['episode.delivered'],
      description: 'e2e fixture 訂閱',
      enabled: true,
      signed: true,
      secret_present: true,
      secret_masked: 'whsec_…abcd',
      created_by: 'e2e-admin',
      created_at: T,
      updated_at: T,
      last_delivery_at: T2,
      last_status: 'delivered',
      last_status_code: 200,
      last_error: null,
    },
  ];

  webhookDeliveries: Record<string, Json[]> = {
    wh_e2e_1: [
      {
        id: 'whd_e2e_1',
        subscription_id: 'wh_e2e_1',
        event: 'episode.delivered',
        payload_id: 'evt_e2e_1',
        status: 'delivered',
        delivered: true,
        status_code: 200,
        attempts: 1,
        duration_ms: 42,
        error: null,
        trigger: 'event',
        receipt: { configured: true, status: 'delivered', delivered: true, status_code: 200 },
        created_at: T,
      },
    ],
  };
  private webhookCounter = 1;
  private leaseCounter = 1;

  storedReports: Record<string, Json> = {};

  blindReviews: Record<string, Json> = {
    brs_e2e_seed: {
      id: 'brs_e2e_seed',
      title: 'Ollie 盲審 e2e',
      job_id: 'trj_e2e_done',
      skill_id: null,
      series_id: 'ollie',
      status: 'open',
      item_count: 2,
      created_by: 'e2e-admin',
      created_at: T,
      updated_at: T,
      closed_by: null,
      closed_at: null,
      salt_present: true,
      items: [
        {
          id: 'bri_e2e_1',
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
          id: 'bri_e2e_2',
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
          item_id: 'bri_e2e_1',
          reviewer_id: 'reviewer-1',
          reviewer: 'reviewer-1',
          vote: 'a',
          created_at: T,
          updated_at: T,
        },
      ],
      reviewer_count: 1,
      warning: 'organizer view contains the secret A/B mapping; keep it away from reviewers',
    },
  };
  private blindCounter = 1;

  imageJobs: Json[] = [];
  holdImageJobs = false;
  comfyLorasOverride: string[] | null = null;
  private imageJobCounter = 0;
  faceSwapJobs: Json[] = [];
  holdFaceSwapJobs = false;
  private faceSwapJobCounter = 0;
  comfyVideoJobs: Json[] = [];
  holdComfyVideoJobs = false;
  private comfyVideoJobCounter = 0;

  opsRuns: Json[] = [];
  private opsRunCounter = 0;

  audioAssets: Json[] = cloneFixture(fixtureSamples.audio_tracks);

  generations: Record<string, Json> = {};

  audioGate: Json = cloneFixture(fixtureSamples.delivery_gate);

  voices: Json[] = cloneFixture(fixtureSamples.voices);

  dubbingJobs: Record<string, Json> = {
    dub_e2e_running: dubbingJob('dub_e2e_running', 'EP07', { status: 'running', progress: 40 }),
  };

  trainingDatasets: Json[] = cloneFixture(fixtureSamples.training_datasets);

  datasetItems: Record<string, Json[]> = {
    ds_e2e_draft: [datasetItem('ds_e2e_draft')],
    ds_e2e_frozen: [
      datasetItem('ds_e2e_frozen', { source_id: 'r_ep07_01', source_review_id: 'rv_pending_1' }),
      datasetItem('ds_e2e_frozen', {
        id: 'dsi_ds_e2e_frozen_2',
        source_id: 'r_ep07_02',
        source_review_id: 'rv_decided_1',
        split: 'val',
        caption: '3dsrx, Pinch blue shell on the beach',
      }),
    ],
  };

  trainingJobs: Json[] = cloneFixture(fixtureSamples.training_jobs);

  trainingSkills: Json[] = cloneFixture(fixtureSamples.training_skills);

  libraryCharacters: Json[] = cloneFixture(fixtureSamples.library_characters);

  libraryScenes: Json[] = cloneFixture(fixtureSamples.library_scenes);

  libraryModels: Json[] = cloneFixture(fixtureSamples.library_models);

  libraryAssets: Json[] = cloneFixture(fixtureSamples.library_assets);

  deletedCharacters: Set<string> = new Set();
  deletedScenes: Set<string> = new Set();
  deletedModels: Set<string> = new Set();
  deletedLibraryAssets: Set<string> = new Set();
  deletedArtifacts: Set<string> = new Set();
  deletedRenders: Set<string> = new Set();
  uploadCounter = 0;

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
    if (result.buffer !== undefined) {
      headers['Content-Type'] = result.contentType ?? 'application/octet-stream';
      await route.fulfill({
        status: result.status ?? 200,
        headers,
        body: result.buffer,
      });
      return;
    }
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

  private buildSystemStatus(limit = 5): Json {
    const byStatus: Record<string, number> = {};
    for (const row of this.jobs) {
      const status = String(row.status ?? 'unknown');
      byStatus[status] = (byStatus[status] ?? 0) + 1;
    }
    const active = (byStatus.queued ?? 0) + (byStatus.running ?? 0);
    const mapJob = (row: Json): Json => ({
      id: row.id ?? null,
      type: row.type ?? row.kind ?? null,
      target: row.target ?? null,
      status: row.status ?? null,
      priority: row.priority ?? null,
      retry_count: row.attempts ?? null,
      series_id: row.series_id ?? 'ollie',
      error: row.error ?? row.last_error ?? null,
      created_at: row.created_at ?? null,
      started_at: row.started_at ?? null,
      finished_at: row.finished_at ?? null,
    });
    const recentRenders = this.jobs
      .filter((row) => String(row.type ?? row.kind ?? '').toLowerCase().includes('render'))
      .slice(0, limit)
      .map(mapJob);
    const recentFailures = this.jobs
      .filter((row) => ['failed', 'cancelled', 'parked'].includes(String(row.status)))
      .slice(0, limit)
      .map(mapJob);
    const latestEntry = this.cscanHistory.entries[0] ?? null;
    return {
      status: 'ok',
      read_only: true,
      checked_at: T2,
      service: { status: 'ok' },
      disk: this.disk,
      gpu: this.gpuMetrics,
      gpu_history: {
        status: this.gpuHistory.status,
        window_hours: this.gpuHistory.window_hours,
        retention_hours: this.gpuHistory.retention_hours,
        max_samples: this.gpuHistory.max_samples,
        count: this.gpuHistory.count,
        total: this.gpuHistory.total,
        latest: this.gpuHistory.latest,
        summary: this.gpuHistory.summary,
      },
      c_scan: {
        status: this.cscan.status,
        source: this.cscan.source,
        latest: this.cscan.latest,
        allowlist_count: (this.cscan.allowlist ?? []).length,
        m0_final: this.cscan.m0_final,
        scan_executed: this.cscan.scan_executed,
      },
      c_scan_history: {
        status: this.cscanHistory.status,
        count: this.cscanHistory.count,
        total: this.cscanHistory.total,
        alert_entries: this.cscanHistory.alert_entries,
        latest: latestEntry,
        latest_diff: latestEntry?.diff ?? null,
        latest_alerts: latestEntry?.alerts ?? [],
        thresholds: this.cscanHistory.thresholds,
      },
      backups: {
        status: this.backups.status,
        count: this.backups.count,
        latest: this.backups.backups[0] ?? null,
        names: (this.backups.backups ?? []).slice(0, 10).map((item: Json) => item.name),
      },
      jobs: {
        total: this.jobs.length,
        by_status: byStatus,
        active,
        recent_renders: recentRenders,
        recent_failures: recentFailures,
      },
    };
  }

  private buildCScanHistory(query: Record<string, string>): Json {
    const limit = Math.max(1, Math.min(100, Number(query.limit ?? 20) || 20));
    const includeFindings = query.include_findings === 'true';
    const alertsOnly = query.alerts_only === 'true';
    const entries = (this.cscanHistory.entries as Json[])
      .filter((entry) => (alertsOnly ? Boolean(entry.alert) : true))
      .slice(0, limit)
      .map((entry) => {
        if (includeFindings) return entry;
        return {
          ...entry,
          diff: entry.diff ? { ...entry.diff, new_findings: [], resolved_findings: [], paths_omitted: true } : entry.diff,
          alerts: (entry.alerts ?? []).map((alert: Json) => ({
            ...alert,
            details: alert.details ? { ...alert.details, sample_omitted: true } : alert.details,
          })),
        };
      });
    const latest = this.cscanHistory.entries[0] ?? null;
    return {
      ...this.cscanHistory,
      entries,
      count: entries.length,
      include_findings: includeFindings,
      paths_included: includeFindings,
      alerts_only: alertsOnly,
      latest,
      latest_diff: latest?.diff ?? null,
      latest_alerts: latest?.alerts ?? [],
    };
  }

  private buildGpuHistory(query: Record<string, string>): Json {
    const limit = Math.max(1, Math.min(5000, Number(query.limit ?? 200) || 200));
    const hours = Math.max(0.05, Math.min(720, Number(query.hours ?? this.gpuHistory.window_hours) || this.gpuHistory.window_hours));
    const gpuIndex = query.gpu_index !== undefined && query.gpu_index !== '' ? Number(query.gpu_index) : null;
    let samples = [...(this.gpuHistory.samples as Json[])].slice(-limit);
    if (gpuIndex !== null) {
      samples = samples
        .map((sample) => ({ ...sample, gpus: (sample.gpus ?? []).filter((gpu: Json) => gpu.index === gpuIndex) }))
        .filter((sample) => (sample.gpus ?? []).length > 0);
    }
    return {
      ...this.gpuHistory,
      window_hours: hours,
      gpu_index: gpuIndex,
      samples,
      count: samples.length,
      total: samples.length,
      latest: samples[samples.length - 1] ?? null,
    };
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
        if (seg[1] === 'project' && method === 'GET') {
          const seriesId = query.series_id ?? 'ollie';
          const episodeId = query.episode_id ?? 'EP07';
          if (this.projectHealthBlocked) {
            return json({
              schema: 'tela.health.project/1',
              checked_at: T,
              status: 'blocked',
              ok: false,
              ready: [],
              blocking: [
                {
                  code: 'no_engine_available',
                  area: 'service',
                  message: '沒有可用的生成引擎（tela serve 未啟動或健康檢查失敗）',
                  suggestion: '先啟動 tela serve（POST /engines/tela/serve/start）或檢查引擎設定',
                  details: { enabled: [], disabled: ['mock', 'tela'] },
                },
              ],
              warnings: [],
              next_steps: [
                {
                  code: 'no_engine_available',
                  priority: 'blocking',
                  area: 'service',
                  message: '先啟動 tela serve（POST /engines/tela/serve/start）或檢查引擎設定',
                  reason: '沒有可用的生成引擎（tela serve 未啟動或健康檢查失敗）',
                },
              ],
              summary: '有 1 項卡住、0 項待處理',
              scope: { series_id: seriesId, episode_id: episodeId, series: [seriesId], episodes: [episodeId], shot_count: 2 },
              counts: { series: 1, episodes: 1, shots: 2, characters: 2, scenes: 1 },
              last_failure: null,
              config_diagnosis: [],
              services: {
                engines: [
                  { id: 'mock', enabled: false, health: { ok: false, status: 'disabled' } },
                  { id: 'tela', enabled: false, health: { ok: false, status: 'disabled' } },
                ],
                tela_serve: { state: 'stopped', ready: false, last_error: 'engine start failed' },
              },
            });
          }
          return json({
            schema: 'tela.health.project/1',
            checked_at: T,
            status: 'warning',
            ok: true,
            ready: [
              { code: 'engine_available', area: 'service', message: '可用生成引擎：mock' },
              { code: 'model_provider_available', area: 'service', message: '可用模型 provider：fake' },
              { code: 'characters_have_images', area: 'asset', message: '2 個角色卡都有參考圖' },
            ],
            blocking: [],
            warnings: [
              { code: 'mock_engine_only', area: 'service', message: '目前只有 mock 引擎可用（適合本機測試，不會產生真實影片）', suggestion: '真實生成需要啟動 tela serve 或設定其他引擎' },
              { code: 'no_model_routes', area: 'service', message: '尚未設定 model-routes（per-task 模型路由表為空）', suggestion: '用 POST /model-routes/{task} 建立路由' },
              { code: 'comfyui_unreachable', area: 'service', message: 'ComfyUI 不可達（http://127.0.0.1:8188）', suggestion: '啟動本機 ComfyUI 並確認 TELA_COMFYUI_BASE_URL' },
            ],
            next_steps: [
              { code: 'mock_engine_only', priority: 'warning', area: 'service', message: '真實生成需要啟動 tela serve 或設定其他引擎', reason: '目前只有 mock 引擎可用（適合本機測試，不會產生真實影片）' },
              { code: 'no_model_routes', priority: 'warning', area: 'service', message: '用 POST /model-routes/{task} 建立路由', reason: '尚未設定 model-routes（per-task 模型路由表為空）' },
            ],
            summary: '沒有卡住項，有 3 項待處理',
            scope: { series_id: seriesId, episode_id: episodeId, series: [seriesId], episodes: [episodeId], shot_count: 2 },
            counts: { series: 1, episodes: 1, shots: 2, characters: 2, scenes: 1 },
            last_failure: null,
            config_diagnosis: [],
            services: {
              tela_serve: { state: 'stopped', ready: false, last_error: null },
              comfyui: { ok: false, status: 'unreachable', base_url: 'http://127.0.0.1:8188' },
            },
          });
        }
        return json({ status: 'ok' });
      case 'system': {
        if (seg[1] === 'host') return json({ system: 'Linux', machine: 'x86_64', python: '3.12.8' });
        if (seg[1] === 'principal' && method === 'GET') {
          const scopes = (this.principal.scopes as string[]) ?? [];
          if (!this.principal.admin && !scopes.includes('read')) {
            return apiError(403, 'forbidden', 'read or admin scope required');
          }
          return json(this.principal);
        }
        if (seg[1] === 'status' && seg.length === 2 && method === 'GET') {
          const limit = Math.max(0, Math.min(50, Number(query.recent_limit ?? 5) || 5));
          return json(this.buildSystemStatus(limit));
        }
        if (seg[1] === 'disk' && seg.length === 2 && method === 'GET') return json(this.disk);
        if (seg[1] === 'c-scan' && seg.length === 2 && method === 'GET') return json(this.cscan);
        if (seg[1] === 'c-scan' && seg[2] === 'history' && method === 'GET') {
          return json(this.buildCScanHistory(query));
        }
        if (seg[1] === 'backups' && seg.length === 2 && method === 'GET') return json(this.backups);
        if (seg[1] === 'gpu' && seg.length === 2 && method === 'GET') return json(this.gpuMetrics);
        if (seg[1] === 'gpu' && seg[2] === 'history' && method === 'GET') {
          return json(this.buildGpuHistory(query));
        }
        if (seg[1] === 'openapi-summary' && method === 'GET') return json(this.openApiSummary);
        if ((seg[1] === 'c-scan:run' || (seg[1] === 'disk' && seg[2] === 'scan')) && method === 'POST') {
          if (!this.principal.admin) return apiError(403, 'forbidden', 'admin scope required');
          const params = {
            hours: body?.hours ?? 24,
            max_list: body?.max_list ?? 100,
            update_baseline: body?.update_baseline ?? false,
          };
          return json(this.createOpsRun('c_scan', 'c_scan', params), 202);
        }
        if (seg[1] === 'backups:run' && method === 'POST') {
          if (!this.principal.admin) return apiError(403, 'forbidden', 'admin scope required');
          const params = {
            force: Boolean(body?.force),
            verify_only: Boolean(body?.verify_only),
          };
          return json(
            this.createOpsRun(
              'backup',
              params.verify_only ? 'backup_verify' : 'backup',
              params,
            ),
            202,
          );
        }
        if (seg[1] === 'reports' && seg[2] === 'daily' && method === 'GET') {
          const day = query.day || '2026-12-19';
          if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) {
            return apiError(422, 'invalid_day', `invalid day ${day}`);
          }
          const stored = this.storedReports[day];
          if (stored && query.refresh !== 'true') {
            return json({ ...stored, cached: true, stored: true });
          }
          const revision = stored ? Number(stored.revision ?? 0) : 0;
          return json(
            this.buildDailyReport(day, {
              stored: false,
              trigger: query.refresh === 'true' ? 'refresh' : 'lazy',
              push: false,
              revision,
            }),
          );
        }
        if (seg[1] === 'reports:daily' && method === 'POST') {
          if (!this.principal.admin) return apiError(403, 'forbidden', 'admin scope required');
          const day = body?.day || '2026-12-19';
          if (!/^\d{4}-\d{2}-\d{2}$/.test(String(day))) {
            return apiError(422, 'invalid_day', `invalid day ${day}`);
          }
          const previous = this.storedReports[day];
          const report = this.buildDailyReport(day, {
            stored: true,
            trigger: 'api',
            push: body?.push !== false,
            revision: previous ? Number(previous.revision ?? 0) + 1 : 1,
          });
          this.storedReports[day] = report;
          return json(report);
        }
        if (seg[1] === 'ops' && seg[2] === 'runs') {
          if (!this.principal.admin) return apiError(403, 'forbidden', 'admin scope required');
          if (seg.length === 3 && method === 'GET') {
            const kind = query.kind;
            const limit = Math.max(1, Math.min(100, Number(query.limit ?? 20) || 20));
            const runs = this.opsRuns
              .filter((run) => (kind ? run.kind === kind : true))
              .slice(0, limit);
            return json({ runs, count: runs.length, checked_at: T });
          }
          if (seg.length === 4 && method === 'GET') {
            const found = this.opsRuns.find((run) => run.run_id === seg[3]);
            if (!found) return apiError(404, 'ops_run_not_found', '找不到 ops run');
            return json(found);
          }
        }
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
        if (seg[2] === 'prompt-tasks' && method === 'POST') {
          if (body?.expected_script_version !== undefined && body.expected_script_version !== 4) {
            return apiError(409, 'stale_version', '劇本版本已更新', { current_version: 4 });
          }
          const shotIds: string[] = Array.isArray(body?.shot_ids) && body.shot_ids.length > 0 ? body.shot_ids : ['EP07-01'];
          const created = shotIds.map((shotId, index) => ({
            id: `pt_new_${index + 1}`,
            shot_id: shotId,
            episode_id: epId,
            type: body?.type ?? 'video',
            status: 'open',
            expected_version: 1,
            prompt: null,
            source: 'h3-prompt-writing',
            skill_version: '2026-11',
            nonce: null,
            signature: null,
            author_agent: null,
            provider: null,
            model: null,
            request_id: null,
            validation: null,
            payload: this.promptTasks.find((t) => t.id === 'pt_open_1')?.payload ?? {},
            lease_expires_at: null,
            created_at: T2,
          }));
          this.promptTasks.unshift(...created);
          return json(
            {
              episode_id: epId,
              script_version: 4,
              type: body?.type ?? 'video',
              count: created.length,
              tasks: created,
            },
            201,
          );
        }
        if (seg[2] === 'music:select' && method === 'POST') {
          const asset = this.audioAssets.find((item) => item.id === body?.asset_id);
          if (!asset) return apiError(404, 'not_found', `找不到音訊資產 ${body?.asset_id}`);
          const trackType = body?.track_type ?? 'music';
          if (asset.type !== 'music' && asset.type !== 'sfx') {
            return apiError(422, 'invalid_asset_type', `asset type ${asset.type} 不可選用為音軌`);
          }
          if (trackType !== asset.type) {
            return apiError(422, 'invalid_asset_type', `track_type ${trackType} 與 asset type ${asset.type} 不符`);
          }
          const current = this.tracks[epId] ?? {
            episode_id: epId,
            series_id: 'ollie',
            audio_policy: 'native',
            tracks: [],
            tracks_fingerprint: 'fp_e2e_tracks',
            version: 1,
            source: 'default',
            updated_by: null,
            updated_at: null,
          };
          const previousTracks = current.tracks ?? [];
          const nextTrack = {
            type: trackType,
            asset_id: asset.id,
            version: asset.version,
            path: asset.path,
            meta: { license_status: asset.license_status },
          };
          const tracks = [
            ...(previousTracks as Json[]).filter((track) => track.type !== trackType),
            nextTrack,
          ];
          this.tracks[epId] = {
            ...current,
            tracks,
            version: (current.version ?? 1) + 1,
            tracks_fingerprint: `fp_e2e_tracks_v${(current.version ?? 1) + 1}`,
            source: 'episode',
            updated_by: 'web-ui',
            updated_at: T2,
            stale_cuts: [],
            updated_drafts: [],
          };
          return json({
            id: 'sel_e2e_1',
            episode_id: epId,
            asset_id: asset.id,
            track_type: trackType,
            cut_id: 'cut_ep07_v1',
            cut_version: 2,
            cut_status: 'draft',
            tracks,
            previous_tracks: previousTracks,
            license_status: asset.license_status,
            deliverable: asset.deliverable,
            delivery_reasons: asset.delivery_reasons,
            warnings: asset.deliverable ? [] : asset.delivery_reasons,
            created_by: 'web-ui',
            created_at: T2,
          });
        }
        if (seg[2] === 'dub' && method === 'POST') {
          const jobId = `dub_e2e_${Object.keys(this.dubbingJobs).length + 1}`;
          const job = this.buildDubbingJob(jobId, epId, body ?? {});
          this.dubbingJobs[jobId] = job;
          return json(job, 201);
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
              path: `D:/TelaStudio/projects/ollie/episodes/${epId}/out/assemble/assembled.mp4`,
              video_cut_path: `D:/TelaStudio/projects/ollie/episodes/${epId}/out/assemble/video_cut.mp4`,
              mix_path: null,
              stems_dir: null,
              workspace: `D:/TelaStudio/projects/ollie/episodes/${epId}/out/assemble`,
              placeholder: !execute,
            },
            plan: { execute_requested: execute, warnings: [] },
            artifact: {
              artifact_id: 'art_asm_1',
              url: `/api/v1/episodes/${epId}/artifacts/art_asm_1/content`,
              path: `D:/TelaStudio/projects/ollie/episodes/${epId}/out/assemble/assembled.mp4`,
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
            path: `D:/TelaStudio/projects/ollie/episodes/${epId}/out/delivery/v1/${name}`,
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
            path: `D:/TelaStudio/projects/ollie/episodes/${epId}/out/resolve/${epId}_${format}.${format}`,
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
            resolve_bridge: { status: 'available_needs_resolve', note: 'Resolve Bridge script is implemented; DaVinci Resolve is not installed/configured on this host.', verified: false, last_receipt: null },
            generated_at: T2,
          });
        }
        if (seg[2] === 'artifacts' && method === 'GET' && seg.length === 3) {
          const list = (this.artifacts[epId] ?? []).filter(
            (a) =>
              !this.deletedArtifacts.has(String(a.id)) &&
              (!query.kind || a.kind === query.kind),
          );
          return json({ episode_id: epId, count: list.length, artifacts: list });
        }
        if (seg[2] === 'artifacts' && seg[3] && method === 'GET' && seg.length === 4) {
          if (this.deletedArtifacts.has(String(seg[3]))) {
            return apiError(404, 'not_found', `找不到 artifact ${seg[3]}`);
          }
          const found = (this.artifacts[epId] ?? []).find((a) => a.id === seg[3]) ?? artifact({ id: seg[3], episode_id: epId });
          return json(found);
        }
        if (seg[2] === 'artifacts' && seg[3] && seg[4] === 'content' && method === 'GET') {
          return text('1\n00:00:00,400 --> 00:00:02,200\nWhat color is it?\n');
        }
        return null;
      }
      case 'artifacts': {
        if (seg.length === 2 && method === 'DELETE') {
          const scopes = (this.principal.scopes as string[]) ?? [];
          if (!this.principal.admin && !scopes.includes('produce')) {
            return apiError(403, 'forbidden', 'produce or admin scope required');
          }
          if (query.force === 'true' && !this.principal.admin) {
            return apiError(403, 'forbidden', 'force_requires_admin', {
              reason: 'force_requires_admin',
              hint: 'artifact force delete requires an admin token',
            });
          }
          const artifactId = seg[1];
          const source = Object.values(this.artifacts)
            .flat()
            .find((item) => item.id === artifactId);
          if (!source && !this.deletedArtifacts.has(artifactId)) {
            return apiError(404, 'not_found', `找不到 artifact ${artifactId}`);
          }
          const already = this.deletedArtifacts.has(artifactId);
          this.deletedArtifacts.add(artifactId);
          const cascade = query.cascade === 'true';
          const force = query.force === 'true';
          return json({
            id: artifactId,
            episode_id: source?.episode_id ?? 'EP07',
            kind: source?.kind ?? 'srt',
            deleted: true,
            already_deleted: already,
            soft_deleted: true,
            deleted_at: T2,
            deleted_by: this.principal.agent,
            file_deleted: !already,
            file_deleted_reason: already ? 'already_deleted' : null,
            reclaimed_bytes: already ? 0 : Number(source?.size_bytes ?? 512),
            cascaded: cascade ? [{ id: `${artifactId}_child` }] : [],
            forced: force,
            references_at_force: [],
            ...(force
              ? {
                  warning:
                    'forced deletion left delivery receipts/webhooks/reviews referencing this artifact; receipts are immutable and were not rewritten',
                }
              : {}),
            event: 'delivery.artifact.deleted',
          });
        }
        return null;
      }
      case 'face-swap': {
        if (seg[1] === 'status' && method === 'GET') {
          return json(faceSwapStatusFixture());
        }
        if (seg[1] === 'history' && method === 'GET') {
          let rows = [...this.faceSwapJobs];
          if (query.status) rows = rows.filter((item) => item.status === query.status);
          const limit = Math.max(1, Math.min(100, Number(query.limit ?? 20) || 20));
          rows = rows.slice(0, limit);
          return json({ count: rows.length, jobs: rows });
        }
        if (seg[1] === 'jobs' && seg.length === 2 && method === 'POST') {
          const sourceVideo = String(body?.source_video ?? '').trim();
          const mode = String(body?.mode ?? 'refine');
          if (!sourceVideo) {
            return apiError(422, 'invalid_input', 'source_video 必填', { fields: ['source_video'] });
          }
          if (mode === 'replace') {
            return apiError(501, 'mode_not_implemented', '換人（person_replace）為預留接口，本版請用修臉或換臉', {
              available_modes: ['refine', 'swap'],
            });
          }
          if (mode === 'swap' && !body?.reference_image) {
            return apiError(422, 'invalid_input', '換臉需要參考臉圖', { fields: ['reference_image'] });
          }
          const source = this.libraryAssets.find((item) => item.id === sourceVideo);
          this.faceSwapJobCounter += 1;
          const id = `fswap_e2e_${this.faceSwapJobCounter}`;
          const cuts = Array.isArray(body?.cuts)
            ? (body.cuts as unknown[]).map(Number).filter((n) => Number.isFinite(n) && n > 0).sort((a, b) => a - b)
            : [];
          const denoise = body?.denoise == null ? (mode === 'swap' ? 0.32 : 0.18) : Number(body.denoise);
          const job: Json = {
            id,
            kind: 'face_swap',
            status: 'queued',
            mode,
            source_asset_id: sourceVideo,
            source_filename: source?.filename ?? 'source.mp4',
            reference_asset_id: body?.reference_image ?? null,
            reference_source: body?.reference_image ? 'uploaded' : mode === 'refine' ? 'self' : null,
            cuts,
            cuts_method: cuts.length > 0 ? 'manual' : body?.auto_shot_split === false ? 'single_shot' : 'pyscenedetect',
            params: {
              mode,
              denoise,
              steps: Number(body?.steps ?? 8),
              seed: Number(body?.seed ?? 42),
              canvas: Number(body?.canvas ?? 512),
              crop_factor: Number(body?.crop_factor ?? 2.5),
              feather: Number(body?.feather ?? 24),
              mask_dilation: Number(body?.mask_dilation ?? 24),
              face_select: body?.face_select ?? 'largest_face',
              face_select_index: Number(body?.face_select_index ?? 0),
              shot_options: body?.shot_options ?? [],
              consent_confirmed: Boolean(body?.consent_confirmed),
              auto_shot_split: body?.auto_shot_split !== false,
              cuts: cuts.length > 0 ? cuts : null,
            },
            request: body ?? {},
            video: { width: 1376, height: 768, fps: 24, frame_count: 105, duration_ms: 4375, has_audio: true },
            shots: [],
            progress: { stage: 'queued', percent: 0, shot_index: 0, shot_total: 0, current_shot: null, message: '排隊中', updated_at: T },
            output: null,
            comparisons: [],
            artifacts: [],
            qa: null,
            result: {},
            comfy_prompt_id: `e2e-face-pid-${this.faceSwapJobCounter}`,
            cancel_requested: false,
            created_by: 'e2e',
            created_at: T,
            updated_at: T,
            started_at: null,
            finished_at: null,
            duration_ms: null,
            error: null,
          };
          this.faceSwapJobs.unshift(job);
          return json(job, 202);
        }
        if (seg[1] === 'jobs' && seg[2] && seg[3] === 'cancel' && method === 'POST') {
          const job = this.faceSwapJobs.find((item) => item.id === seg[2]);
          if (!job) return apiError(404, 'not_found', `找不到換臉任務 ${seg[2]}`);
          if (job.status === 'cancelled') return json(job);
          if (job.status === 'completed' || job.status === 'failed') {
            return apiError(409, 'job_not_cancellable', `換臉任務已結束（${job.status}）`, {
              job_id: job.id,
              status: job.status,
            });
          }
          job.status = 'cancelled';
          job.cancel_requested = true;
          job.error = {
            code: 'cancelled',
            message: 'Cancelled by user',
            details: { method: 'interrupt', prompt_id: job.comfy_prompt_id, cancelled_by: 'e2e' },
          };
          job.finished_at = T;
          job.updated_at = T;
          job.duration_ms = 100;
          return json(job);
        }
        if (seg[1] === 'jobs' && seg[2] && method === 'GET') {
          const job = this.faceSwapJobs.find((item) => item.id === seg[2]);
          if (!job) return apiError(404, 'not_found', `找不到換臉任務 ${seg[2]}`);
          if (job.status !== 'completed' && job.status !== 'failed' && job.status !== 'cancelled') {
            if (this.holdFaceSwapJobs) {
              const bounds = faceSwapBounds(job);
              const total = bounds.length - 1;
              job.status = 'rendering';
              job.started_at = T;
              job.shots = faceSwapShots(job, (index) => (index === 0 ? 'running' : 'pending'));
              job.progress = {
                stage: 'rendering',
                percent: Math.round((30 + 60 / Math.max(total, 1)) * 10) / 10,
                shot_index: 1,
                shot_total: total,
                current_shot: 'shot_01',
                current_shot_index: 0,
                current_shot_range: `${bounds[0]}-${bounds[1]}`,
                current_shot_frames: bounds[1] - bounds[0],
                message: 'shot_01 渲染中（ComfyUI prompt e2e）',
                updated_at: T,
              };
              return json(job);
            }
            completeFaceSwapJobFixture(job, this.libraryAssets);
          }
          return json(job);
        }
        return null;
      }
      case 'comfyui-video': {
        if (seg[1] === 'status' && method === 'GET') {
          return json(comfyVideoStatusFixture());
        }
        if (seg[1] === 'templates' && method === 'GET') {
          return json(comfyVideoTemplatesFixture());
        }
        if (seg[1] === 'history' && method === 'GET') {
          let rows = [...this.comfyVideoJobs];
          if (query.status) rows = rows.filter((item) => item.status === query.status);
          const limit = Math.max(1, Math.min(100, Number(query.limit ?? 20) || 20));
          rows = rows.slice(0, limit);
          return json({ count: rows.length, jobs: rows });
        }
        if (seg[1] === 'jobs' && seg.length === 2 && method === 'POST') {
          const prompt = String(body?.prompt ?? '').trim();
          const segmentPrompts = Array.isArray(body?.segment_prompts)
            ? (body.segment_prompts as unknown[]).map((item) => String(item ?? '').trim())
            : null;
          if (!prompt && !(segmentPrompts && segmentPrompts.length > 0)) {
            return apiError(422, 'invalid_input', 'prompt 或 segment_prompts 必填', {
              fields: [['body', 'prompt']],
            });
          }
          if (!body?.input_image && !body?.input_image_name) {
            return apiError(422, 'invalid_input', 'input_image 必填', {
              fields: [['body', 'input_image']],
              reason: 'input_image_required',
            });
          }
          const status = comfyVideoStatusFixture();
          const defaults = status.defaults as Json;
          const segmentCount = Number(body?.segment_count ?? defaults.segment_count ?? 2);
          const resolutionId =
            body?.width && body?.height ? 'custom' : String(body?.resolution ?? defaults.resolution ?? 'landscape_16_9');
          const resolution = (status.resolutions as Json[]).find((item) => item.id === resolutionId);
          const width = Number(body?.width ?? resolution?.width ?? defaults.width ?? 1920);
          const height = Number(body?.height ?? resolution?.height ?? defaults.height ?? 1088);
          const prompts = segmentPrompts
            ? segmentPrompts
            : Array.from({ length: segmentCount }, () => prompt);
          const ranges =
            segmentCount === 2
              ? [
                  { start_frame: 0, end_frame: 192 },
                  { start_frame: 187, end_frame: 396 },
                ]
              : [{ start_frame: 0, end_frame: 396 }];
          this.comfyVideoJobCounter += 1;
          const id = `cvid_e2e_${this.comfyVideoJobCounter}`;
          const params: Json = {
            template: body?.template ?? 'singularityv3',
            unet_name: body?.unet_name ?? defaults.unet_name,
            clip_name: body?.clip_name ?? defaults.clip_name,
            video_vae: body?.video_vae ?? defaults.video_vae,
            audio_vae: body?.audio_vae ?? defaults.audio_vae,
            steps: Number(body?.steps ?? defaults.steps ?? 8),
            denoise: Number(body?.denoise ?? defaults.denoise ?? 1),
            scheduler: body?.scheduler ?? defaults.scheduler ?? 'simple',
            sampler: body?.sampler ?? defaults.sampler ?? 'euler',
            seed: body?.seed == null ? 424242 : Number(body.seed),
            fps: Number(body?.fps ?? defaults.fps ?? 24),
            width,
            height,
            resolution: resolutionId,
            segment_count: segmentCount,
            segments: ranges,
            prompts,
            second_pass: body?.second_pass ?? defaults.second_pass ?? true,
            second_pass_model: body?.second_pass_model ?? defaults.second_pass_model,
            second_pass_high_steps: Number(body?.second_pass_high_steps ?? defaults.second_pass_high_steps ?? 2),
            filename_prefix: body?.filename_prefix ?? defaults.filename_prefix,
          };
          const job: Json = {
            id,
            kind: 'comfyui_video',
            status: 'submitted',
            template: params.template,
            comfy_prompt_id: `e2e-cvpid-${this.comfyVideoJobCounter}`,
            model: params.unet_name,
            unet_name: params.unet_name,
            seed: params.seed,
            width,
            height,
            segments: segmentCount,
            fps: params.fps,
            duration_seconds: 16.5,
            prompt: prompt || (prompts[0] ?? ''),
            prompts,
            global_prompt: '',
            segment_ranges: ranges,
            steps: params.steps,
            denoise: params.denoise,
            scheduler: params.scheduler,
            sampler: params.sampler,
            second_pass: params.second_pass,
            second_pass_model: params.second_pass_model,
            second_pass_high_steps: params.second_pass_high_steps,
            input_image_asset_id: body?.input_image ?? null,
            input_image_name: body?.input_image_name ?? null,
            params,
            request: body ?? {},
            progress: { stage: 'submitted', percent: 0, message: '已提交 ComfyUI，等待执行', updated_at: T },
            output: null,
            workflow_api: { '1': { class_type: 'UNETLoader' } },
            workflow_node_count: 9,
            duration_ms: null,
            submit_ms: 12,
            gpu_lease_id: `gl_e2e_${this.comfyVideoJobCounter}`,
            cancel_requested: false,
            created_by: 'e2e',
            created_at: T,
            updated_at: T,
            submitted_at: T,
            finished_at: null,
            error: null,
            result: {},
          };
          this.comfyVideoJobs.unshift(job);
          return json(job, 202);
        }
        if (seg[1] === 'jobs' && seg[2] && seg[3] === 'cancel' && method === 'POST') {
          const job = this.comfyVideoJobs.find((item) => item.id === seg[2]);
          if (!job) return apiError(404, 'not_found', `找不到 ComfyUI 視頻任務 ${seg[2]}`);
          if (job.status === 'cancelled') return json(job);
          if (job.status === 'completed' || job.status === 'failed') {
            return apiError(409, 'job_not_cancellable', `視頻任務已結束（${job.status}）`, {
              job_id: job.id,
              job_status: job.status,
            });
          }
          job.status = 'cancelled';
          job.cancel_requested = true;
          job.error = {
            code: 'cancelled',
            message: 'Cancelled by user',
            details: { method: 'interrupt', prompt_id: job.comfy_prompt_id, cancelled_by: 'e2e' },
          };
          job.progress = { ...(job.progress ?? {}), stage: 'cancelled', message: '已取消', updated_at: T };
          job.finished_at = T;
          job.updated_at = T;
          job.duration_ms = 100;
          return json(job);
        }
        if (
          seg[1] === 'jobs' &&
          seg[2] &&
          (seg[3] === 'progress' || seg.length === 3) &&
          method === 'GET'
        ) {
          const job = this.comfyVideoJobs.find((item) => item.id === seg[2]);
          if (!job) return apiError(404, 'not_found', `找不到 ComfyUI 視頻任務 ${seg[2]}`);
          if (job.status !== 'completed' && job.status !== 'failed' && job.status !== 'cancelled') {
            if (this.holdComfyVideoJobs) {
              job.status = 'running';
              job.updated_at = T;
              job.progress = {
                stage: 'running',
                percent: 25,
                value: 2,
                max: 8,
                node: '30',
                queue_state: 'running',
                position: 0,
                queue_length: 1,
                message: 'ComfyUI 运行中',
                elapsed_ms: 1234,
                updated_at: T,
              };
              return json(job);
            }
            completeComfyVideoJobFixture(job, this.libraryAssets);
          }
          return json(job);
        }
        return null;
      }
      case 'images': {
        if (seg[1] === 'comfyui' && seg[2] === 'status' && method === 'GET') {
          const status = comfyImageStatus();
          if (this.comfyLorasOverride) status.resources.loras = [...this.comfyLorasOverride];
          return json(status);
        }
        if (seg[1] === 'presets' && method === 'GET') {
          return json({ count: 1, presets: [comfyImagePreset()] });
        }
        if (seg[1] === 'history' && method === 'GET') {
          let rows = [...this.imageJobs];
          if (query.status) rows = rows.filter((item) => item.status === query.status);
          const limit = Math.max(1, Math.min(100, Number(query.limit ?? 20) || 20));
          rows = rows.slice(0, limit);
          return json({ count: rows.length, jobs: rows });
        }
        if (seg[1] === 'generate' && method === 'POST') {
          const prompt = String(body?.prompt ?? '').trim();
          if (!prompt) {
            return apiError(422, 'invalid_input', 'prompt 必填', {
              fields: [['body', 'prompt']],
            });
          }
          const preset = comfyImagePreset();
          const defaults = preset.defaults;
          this.imageJobCounter += 1;
          const id = `imggen_e2e_${this.imageJobCounter}`;
          const resolutionId = body?.width && body?.height ? 'custom' : (body?.resolution ?? defaults.resolution);
          const resolution = (preset.resolutions as Json[]).find((item) => item.id === resolutionId);
          const width = Number(body?.width ?? resolution?.width ?? defaults.width);
          const height = Number(body?.height ?? resolution?.height ?? defaults.height);
          const seed = body?.seed == null ? 987654321 : Number(body.seed);
          const loraName = body?.lora_name === undefined ? defaults.lora_name : body.lora_name;
          const loraWeight = Number(body?.lora_weight ?? defaults.lora_weight ?? 1);
          const upscaleIn = (body?.upscale ?? {}) as Json;
          const upscaleDefaults = (defaults.upscale ?? {}) as Json;
          const upscale: Json = { ...upscaleDefaults, ...upscaleIn, enabled: Boolean(upscaleIn.enabled ?? upscaleDefaults.enabled) };
          if (upscale.enabled) {
            const explicit = upscaleIn.resolution ?? null;
            const scale = upscaleIn.scale ?? null;
            upscale.resolution = scale != null ? Math.round(Math.max(width, height) * Number(scale)) : Number(explicit ?? upscale.resolution ?? 2160);
            upscale.effective_scale = Math.round((Number(upscale.resolution) / Math.max(width, height)) * 1000) / 1000;
          }
          const postIn = (body?.postprocess ?? {}) as Json;
          const postDefaults = (defaults.postprocess ?? {}) as Json;
          const postprocess: Json = { ...postDefaults, ...postIn, enabled: Boolean(postIn.enabled ?? postDefaults.enabled) };
          const job: Json = {
            id,
            kind: 'image',
            status: 'submitted',
            preset: body?.preset ?? preset.id,
            workflow: preset.workflow,
            comfy_prompt_id: `e2e-pid-${this.imageJobCounter}`,
            model: body?.checkpoint ?? defaults.checkpoint,
            checkpoint: body?.checkpoint ?? defaults.checkpoint,
            lora: loraName ? { name: loraName, weight: loraWeight } : null,
            lora_name: loraName || null,
            lora_weight: loraName ? loraWeight : null,
            prompt,
            positive_prompt: prompt,
            negative_prompt: body?.negative_prompt ?? defaults.negative_prompt ?? '',
            width,
            height,
            steps: Number(body?.steps ?? defaults.steps),
            cfg: Number(body?.cfg ?? defaults.cfg),
            sampler: body?.sampler ?? defaults.sampler,
            scheduler: body?.scheduler ?? defaults.scheduler,
            seed,
            batch_size: Number(body?.batch_size ?? defaults.batch_size),
            resolution: resolutionId,
            upscale,
            postprocess,
            params: { resolution: resolutionId, upscale, postprocess },
            request: body ?? {},
            workflow_api: { '73': { class_type: 'CheckpointLoaderSimple' }, '70': { class_type: 'KSampler' }, '85': { class_type: 'SaveImage' } },
            workflow_node_count: 3,
            images: [],
            image_urls: [],
            duration_ms: null,
            submit_ms: 12,
            created_by: 'e2e',
            created_at: T,
            started_at: T,
            updated_at: T,
            finished_at: null,
            error: null,
            result: {},
          };
          this.imageJobs.unshift(job);
          return json(job, 202);
        }
        if (seg[1] === 'jobs' && seg[2] && seg[3] === 'cancel' && method === 'POST') {
          const job = this.imageJobs.find((item) => item.id === seg[2]);
          if (!job) return apiError(404, 'not_found', `找不到生圖任務 ${seg[2]}`);
          if (job.status === 'cancelled') return json(job);
          if (job.status === 'completed' || job.status === 'failed') {
            return apiError(409, 'job_not_cancellable', `生圖任務已結束（${job.status}）`, {
              job_id: job.id,
              status: job.status,
            });
          }
          job.status = 'cancelled';
          job.error = {
            code: 'cancelled',
            message: 'Cancelled by user',
            details: { method: 'queue_delete', prompt_id: job.comfy_prompt_id, cancelled_by: 'e2e' },
          };
          job.finished_at = T;
          job.updated_at = T;
          job.duration_ms = 100;
          return json(job);
        }
        if (seg[1] === 'jobs' && seg[2] && method === 'GET') {
          const job = this.imageJobs.find((item) => item.id === seg[2]);
          if (!job) return apiError(404, 'not_found', `找不到生圖任務 ${seg[2]}`);
          if (job.status !== 'completed' && job.status !== 'failed' && job.status !== 'cancelled') {
            if (this.holdImageJobs) {
              job.status = 'running';
              job.updated_at = T;
              return json(job);
            }
            const assetId = `img_e2e_${job.id}`;
            const artifact = {
              index: 0,
              filename: `${job.id}_00001_.png`,
              comfy_filename: `${job.id}_00001_.png`,
              subfolder: 'Tela/e2e',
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
            job.status = 'completed';
            job.duration_ms = 1234;
            job.elapsed_ms = 1234;
            job.finished_at = T;
            job.updated_at = T;
            job.images = [artifact];
            job.image_urls = [artifact.content_url];
            const asset = libraryAsset(assetId, {
              kind: 'image',
              filename: `${job.id}_00001_.png`,
              content_type: 'image/png',
              size_bytes: 20480,
              sha256: 'b'.repeat(64),
              path: `library/images/comfyui/${assetId}.png`,
              source: 'comfyui',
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
                comfy_prompt_id: job.comfy_prompt_id,
              },
              created_by: 'e2e',
              updated_by: 'e2e',
              created_at: T,
              updated_at: T,
            });
            if (!this.libraryAssets.some((item) => item.id === assetId)) {
              this.libraryAssets.unshift(asset);
            }
          }
          return json(job);
        }
        return null;
      }
      case 'audio': {
        if (seg[1] === 'music:generate' && method === 'POST') {
          return this.handleAudioGenerate('music', body);
        }
        if (seg[1] === 'sfx:generate' && method === 'POST') {
          return this.handleAudioGenerate('sfx', body);
        }
        if (seg[1] === 'generations' && seg[2] && method === 'GET') {
          const found = this.generations[seg[2]];
          if (!found) return apiError(404, 'not_found', `找不到 generation ${seg[2]}`);
          return json(found);
        }
        if (seg[1] === 'tracks' && method === 'GET') {
          let rows = [...this.audioAssets];
          if (query.type) rows = rows.filter((asset) => asset.type === query.type);
          if (query.episode) rows = rows.filter((asset) => asset.episode_id === query.episode);
          if (query.license_status) {
            rows = rows.filter((asset) => asset.license_status === query.license_status);
          }
          return json(rows);
        }
        if (seg[1] === 'delivery-gate' && method === 'GET') {
          const gate = {
            ...this.audioGate,
            episode_id: query.episode_id ?? this.audioGate.episode_id,
          };
          if (query.informative !== 'true' && !gate.ok) {
            return apiError(409, 'delivery_blocked', '音訊交付 gate 阻擋', gate);
          }
          return json(gate);
        }
        if (seg[1] === 'dialogue-strategy' && method === 'POST') {
          const retries = Number(body?.retries ?? 0);
          const hasWhisperIssues = Array.isArray(body?.whisper_issues)
            ? body.whisper_issues.length > 0
            : Boolean(body?.whisper_issues);
          const replace = hasWhisperIssues && retries >= 2;
          const policy = body?.audio_policy ?? 'native';
          return json({
            audio_policy: policy,
            default_policy: 'native',
            retries,
            min_retries_before_replace: 2,
            should_replace: replace,
            recommended_action: replace ? 'replace_with_tts_or_external_dub' : 'keep_native_audio',
            tela_audio_args: ['--audio', 'generate'],
            reason: replace
              ? 'dialogue check failed after >=2 retries; replace with TTS or external dub'
              : 'native audio preferred; replacement only after >=2 retries and a Whisper dialogue-check failure',
          });
        }
        if (seg[1] === 'lipsync' && method === 'POST') {
          return apiError(501, 'lipsync_planned', 'lipsync is planned for P1', {
            planned: true,
            milestone: 'P1',
            route: 'POST /api/v1/audio/lipsync',
          });
        }
        return null;
      }
      case 'voices': {
        if (seg.length === 1 && method === 'GET') {
          return json(
            this.voices.filter((voice) => {
              if (query.status && voice.status !== query.status) return false;
              if (query.language && voice.language !== query.language) return false;
              if (query.role && voice.role !== query.role) return false;
              return true;
            }),
          );
        }
        if (seg.length === 1 && method === 'POST') {
          if (!body?.name || !String(body.name).trim()) {
            return apiError(422, 'invalid_input', 'invalid_input', { fields: [['body', 'name']] });
          }
          const consentHash = body.consent_hash ? String(body.consent_hash).trim() : null;
          if (
            consentHash &&
            (!Array.isArray(body.consent_scope) || body.consent_scope.length === 0 || !body.expires_at)
          ) {
            return apiError(422, 'invalid_input', 'consent_hash 需 consent_scope 與 expires_at', {
              fields: [['body', 'consent_scope']],
            });
          }
          const created = voiceProfile(`voice_new_${this.voices.length + 1}`, {
            name: String(body.name).trim(),
            role: body.role ?? null,
            language: body.language ?? 'en',
            description: body.description ?? null,
            style: body.style ?? null,
            tags: Array.isArray(body.tags) ? body.tags : [],
            ref_audio_path: body.ref_audio_path ?? null,
            provider: body.provider ?? 'fake-qwen3-tts',
            model: body.provider ? 'provider-voice' : 'qwen3-tts-fake',
            status: consentHash ? 'active' : 'draft',
            consent: consentHash
              ? {
                  hash: consentHash,
                  scope: body.consent_scope ?? [],
                  signed_at: body.consent_signed_at ?? T,
                  expires_at: body.expires_at ?? null,
                  revoked_at: null,
                }
              : { hash: null, scope: [], signed_at: null, expires_at: null, revoked_at: null },
            consent_valid: consentHash
              ? {
                  dubbing: { valid: true, reasons: [] },
                  clone: { valid: true, reasons: [] },
                }
              : {
                  dubbing: { valid: false, reasons: ['voice_consent_missing'] },
                  clone: { valid: false, reasons: ['voice_consent_missing'] },
                },
          });
          this.voices.unshift(created);
          return json(created, 201);
        }
        const voice = this.voices.find((item) => item.id === seg[1]);
        if (!voice) return apiError(404, 'not_found', `找不到聲音卡 ${seg[1]}`);
        if (seg.length === 2 && method === 'GET') return json(voice);
        if (seg.length === 2 && method === 'PATCH') {
          if (
            body &&
            ['consent_hash', 'consent_scope', 'expires_at', 'revoked_at'].some((key) => key in body)
          ) {
            return apiError(422, 'invalid_input', '同意欄位不可由 PATCH 修改', {
              fields: [['body', 'consent_hash']],
            });
          }
          if (
            body?.expected_version !== undefined &&
            body.expected_version !== voice.version
          ) {
            return apiError(409, 'stale_version', '版本已更新', { current_version: voice.version });
          }
          if (body?.name !== undefined && !String(body.name).trim()) {
            return apiError(422, 'invalid_input', 'invalid_input', { fields: [['body', 'name']] });
          }
          if (body?.language !== undefined && String(body.language).trim().length < 2) {
            return apiError(422, 'invalid_input', 'invalid_input', { fields: [['body', 'language']] });
          }
          for (const key of ['name', 'role', 'language', 'description', 'style', 'tags']) {
            if (body && key in body) voice[key] = body[key];
          }
          voice.version += 1;
          voice.updated_at = T2;
          return json(voice);
        }
        if (seg[2] === 'clone' && method === 'POST') {
          if (!voice.consent_valid?.clone?.valid) {
            return apiError(409, 'voice_consent_missing', '聲音卡缺少有效 clone 同意');
          }
          const approval = approvalRecord(`apr_clone_${this.approvals.length + 1}`, {
            type: 'voice_clone',
            target: voice.id,
            payload: { voice_id: voice.id },
          });
          this.approvals.unshift(approval);
          return json(
            { status: 'pending_approval', approval_id: approval.id, approval, voice },
            202,
          );
        }
        if (seg[2] === 'consent' && method === 'POST') {
          if (voice.status === 'revoked' || voice.consent?.revoked_at) {
            return apiError(409, 'voice_consent_revoked', '同意已撤銷', { voice_id: voice.id });
          }
          if (
            body?.expected_version !== undefined &&
            body.expected_version !== voice.version
          ) {
            return apiError(409, 'stale_version', '版本已更新', { current_version: voice.version });
          }
          const hash = String(body?.consent_hash ?? '');
          if (!/^[A-Za-z0-9+/=_-]{8,256}$/.test(hash)) {
            return apiError(422, 'invalid_input', 'invalid consent_hash', {
              fields: [['body', 'consent_hash']],
            });
          }
          const scopes: string[] = Array.isArray(body?.consent_scope) ? body.consent_scope : [];
          const allowedScopes = ['dubbing', 'clone', 'training', 'marketing', 'all'];
          if (scopes.length === 0 || scopes.some((scope) => !allowedScopes.includes(scope))) {
            return apiError(422, 'invalid_input', 'invalid consent_scope', {
              fields: [['body', 'consent_scope']],
            });
          }
          if (!body?.expires_at || Number.isNaN(Date.parse(String(body.expires_at)))) {
            return apiError(422, 'invalid_input', 'invalid expires_at', {
              fields: [['body', 'expires_at']],
            });
          }
          if (
            body?.attachment?.sha256 &&
            !/^[0-9a-fA-F]{64}$/.test(String(body.attachment.sha256))
          ) {
            return apiError(422, 'invalid_input', 'invalid attachment.sha256', {
              fields: [['body', 'attachment', 'sha256']],
            });
          }
          const signedAt = body.consent_signed_at ?? T2;
          const consentRecord = {
            id: `vc_e2e_${voice.id}`,
            voice_id: voice.id,
            consent_hash: hash,
            consent_scope: scopes,
            purpose: body.purpose ?? null,
            signed_at: signedAt,
            expires_at: body.expires_at,
            document_path: null,
            attachment: body.attachment ?? null,
            granted_by: 'e2e-admin',
            created_by: 'e2e-admin',
            created_at: T2,
            revoked_at: null,
          };
          voice.consent = {
            hash,
            scope: scopes,
            signed_at: signedAt,
            expires_at: body.expires_at,
            revoked_at: null,
          };
          voice.consent_valid = {
            dubbing: { valid: true, reasons: [] },
            clone: { valid: true, reasons: [] },
          };
          if (voice.status === 'draft' || voice.status === 'designed') voice.status = 'active';
          voice.version += 1;
          voice.updated_at = T2;
          return json({ voice, consent: consentRecord, event: 'voice.consent_updated' });
        }
        if (seg[2] === 'revoke' && method === 'POST') {
          voice.status = 'revoked';
          voice.consent = { ...(voice.consent ?? {}), revoked_at: T2 };
          voice.consent_valid = {
            dubbing: { valid: false, reasons: ['voice_consent_revoked'] },
            clone: { valid: false, reasons: ['voice_consent_revoked'] },
          };
          voice.version += 1;
          voice.updated_at = T2;
          const rejected: string[] = [];
          for (const approval of this.approvals) {
            if (approval.target === voice.id && approval.status === 'pending') {
              approval.status = 'rejected';
              approval.decided_by = 'system';
              approval.reason = 'voice_consent_revoked';
              approval.decided_at = T2;
              approval.updated_at = T2;
              rejected.push(approval.id);
            }
          }
          return json({
            voice,
            revoked_at: T2,
            cascade: {
              dubbing_jobs: ['dub_e2e_1'],
              audio_assets: ['dub_e2e_asset'],
              rejected_approvals: rejected,
            },
            event: 'voice.consent_revoked',
          });
        }
        return null;
      }
      case 'voices:design': {
        if (method !== 'POST') return null;
        if (!body?.name || !String(body.name).trim() || !body?.description) {
          return apiError(422, 'invalid_input', '聲音設計需要 name 與 description', {
            fields: [['body', 'name'], ['body', 'description']],
          });
        }
        const voice = voiceProfile(`voice_design_${this.voices.length + 1}`, {
          name: String(body.name).trim(),
          role: body.role ?? null,
          language: body.language ?? 'en',
          description: body.description,
          style: body.style ?? null,
          status: 'designed',
          provider: 'fake-voice-design',
          model: 'voice-design-fake',
          consent: { hash: null, scope: [], signed_at: null, expires_at: null, revoked_at: null },
          consent_valid: {
            dubbing: { valid: false, reasons: ['voice_consent_missing'] },
            clone: { valid: false, reasons: ['voice_consent_missing'] },
          },
          voice_design: { ...body, provider: 'fake-voice-design', model: 'voice-design-fake' },
        });
        this.voices.unshift(voice);
        return json({ voice, design: voice.voice_design }, 201);
      }
      case 'dubbing': {
        if (seg[1] === 'jobs' && seg.length === 2 && method === 'POST') {
          if (!body?.episode_id) {
            return apiError(422, 'invalid_input', 'episode_id 必填', {
              fields: [['body', 'episode_id']],
            });
          }
          if (!body?.voice_map || Object.keys(body.voice_map).length === 0) {
            return apiError(422, 'invalid_input', 'voice_map 不可為空', {
              fields: [['body', 'voice_map']],
            });
          }
          const jobId = `dub_e2e_${Object.keys(this.dubbingJobs).length + 1}`;
          const job = this.buildDubbingJob(jobId, String(body.episode_id), body);
          this.dubbingJobs[jobId] = job;
          return json(job, 201);
        }
        if (seg[1] === 'jobs' && seg[2]) {
          const job = this.dubbingJobs[seg[2]];
          if (!job) return apiError(404, 'not_found', `找不到配音工單 ${seg[2]}`);
          if (seg.length === 3 && method === 'GET') return json(job);
          if (seg[3] === 'cancel' && method === 'POST') {
            if (
              body?.expected_version !== undefined &&
              body.expected_version !== job.version
            ) {
              return apiError(409, 'stale_version', '版本已更新', {
                current_version: job.version,
              });
            }
            if (!['queued', 'started', 'pending', 'running'].includes(String(job.status))) {
              return apiError(409, 'invalid_state', `狀態 ${job.status} 不可取消`);
            }
            job.status = 'cancelled';
            job.version += 1;
            job.updated_at = T2;
            return json(job);
          }
        }
        return null;
      }
      case 'training': {
        if (seg[1] === 'blind-reviews') {
          if (seg.length === 2 && method === 'POST') {
            const denied = this.requireOrganizer();
            if (denied) return denied;
            const pairs = body?.pairs;
            if (!Array.isArray(pairs) || pairs.length === 0) {
              return apiError(422, 'invalid_input', 'pairs must contain at least one pair', {
                fields: [['body', 'pairs']],
              });
            }
            const items = pairs.map((pair: Json, index: number) => {
              const baseImage = String(pair?.base_image ?? '').trim();
              const candidateImage = String(pair?.candidate_image ?? '').trim();
              return {
                id: `bri_e2e_new_${index + 1}`,
                pair_id: pair?.id || `pair_${String(index + 1).padStart(3, '0')}`,
                position: index,
                prompt: String(pair?.prompt ?? ''),
                base_image: baseImage,
                candidate_image: candidateImage,
                base_sha256: 'a'.repeat(64),
                candidate_sha256: 'b'.repeat(64),
                a_is_candidate: index % 2 === 0,
              };
            });
            if (items.some((item) => !item.base_image || !item.candidate_image)) {
              return apiError(422, 'invalid_input', 'base_image 與 candidate_image 必填', {
                fields: [['body', 'pairs']],
              });
            }
            this.blindCounter += 1;
            const id = `brs_e2e_${this.blindCounter}`;
            const session: Json = {
              id,
              title: String(body?.title ?? '').trim() || 'Tela training A/B blind review',
              job_id: body?.job_id ?? null,
              skill_id: body?.skill_id ?? null,
              series_id: body?.series_id ?? 'ollie',
              status: 'open',
              item_count: items.length,
              created_by: this.principal.agent,
              created_at: T2,
              updated_at: T2,
              closed_by: null,
              closed_at: null,
              salt_present: true,
              items,
              votes: [],
              reviewer_count: 0,
              warning: 'organizer view contains the secret A/B mapping; keep it away from reviewers',
            };
            this.blindReviews[id] = session;
            return json(this.blindSessionView(session), 201);
          }
          const sessionId = seg[2];
          const session = sessionId ? this.blindReviews[sessionId] : undefined;
          if (!session) return apiError(404, 'not_found', `找不到盲審 session ${sessionId}`);
          if (seg.length === 3 && method === 'GET') {
            const denied = this.requireOrganizer();
            if (denied) return denied;
            return json(this.blindSessionView(session));
          }
          if (seg.length === 4 && seg[3] === 'next' && method === 'POST') {
            const denied = this.requireReviewer(session);
            if (denied) return denied;
            if (session.status !== 'open') {
              return apiError(409, 'blind_review_closed', 'session 已關閉', {
                session_id: sessionId,
                session_status: session.status,
              });
            }
            const reviewerId = String(this.principal.agent);
            const items = (session.items as Json[]) ?? [];
            const votes = (session.votes as Json[]) ?? [];
            const next = items.find(
              (item) =>
                !votes.some(
                  (vote) => vote.item_id === item.id && vote.reviewer_id === reviewerId,
                ),
            );
            const progress = this.blindProgressFor(session, reviewerId);
            if (!next) {
              return json({
                session_id: sessionId,
                title: session.title,
                done: true,
                item: null,
                progress,
              });
            }
            const base = `/api/v1/training/blind-reviews/${sessionId}/items/${next.id}/image`;
            return json({
              session_id: sessionId,
              title: session.title,
              done: false,
              item: {
                id: next.id,
                number: Number(next.position) + 1,
                prompt: next.prompt ?? '',
                a_url: `${base}/a`,
                b_url: `${base}/b`,
              },
              progress,
            });
          }
          if (seg.length === 7 && seg[3] === 'items' && seg[5] === 'image' && method === 'GET') {
            const denied = this.requireReviewer(session);
            if (denied) return denied;
            const item = ((session.items as Json[]) ?? []).find((entry) => entry.id === seg[4]);
            if (!item) return apiError(404, 'not_found', `找不到盲審 item ${seg[4]}`);
            if (seg[6] !== 'a' && seg[6] !== 'b') {
              return apiError(422, 'invalid_input', 'side must be a or b', { fields: ['side'] });
            }
            return {
              status: 200,
              text: `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="#111827"/><text x="160" y="96" fill="#e5e7eb" text-anchor="middle">${seg[6].toUpperCase()} · ${item.id}</text></svg>`,
              contentType: 'image/svg+xml',
              headers: { 'Cache-Control': 'no-store' },
            };
          }
          if (seg.length === 4 && seg[3] === 'votes' && method === 'POST') {
            const denied = this.requireReviewer(session);
            if (denied) return denied;
            if (session.status !== 'open') {
              return apiError(409, 'blind_review_closed', 'session 已關閉', {
                session_id: sessionId,
                session_status: session.status,
              });
            }
            const itemId = String(body?.item_id ?? '');
            const vote = String(body?.vote ?? '');
            const allowed = ['a', 'b', 'tie', 'both_bad', 'skip'];
            if (!allowed.includes(vote)) {
              return apiError(422, 'invalid_input', 'invalid vote', { fields: [['body', 'vote']] });
            }
            const items = (session.items as Json[]) ?? [];
            if (!items.some((item) => item.id === itemId)) {
              return apiError(404, 'not_found', `找不到盲審 item ${itemId}`);
            }
            const reviewerId = String(this.principal.agent);
            const votes = (session.votes as Json[]) ?? [];
            const existing = votes.find(
              (entry) => entry.item_id === itemId && entry.reviewer_id === reviewerId,
            );
            if (existing) {
              existing.vote = vote;
              existing.updated_at = T2;
            } else {
              votes.push({
                item_id: itemId,
                reviewer_id: reviewerId,
                reviewer: reviewerId,
                vote,
                created_at: T2,
                updated_at: T2,
              });
            }
            session.votes = votes;
            return json({
              session_id: sessionId,
              item_id: itemId,
              vote,
              recorded: true,
              updated: Boolean(existing),
              progress: this.blindProgressFor(session, reviewerId),
            });
          }
          if (seg.length === 4 && seg[3] === 'close' && method === 'POST') {
            const denied = this.requireOrganizer();
            if (denied) return denied;
            const already = session.status === 'closed';
            session.status = 'closed';
            session.closed_by = this.principal.agent;
            session.closed_at = T2;
            session.updated_at = T2;
            return json({
              session_id: sessionId,
              closed: true,
              already_closed: already,
              status: 'closed',
              closed_at: T2,
            });
          }
          if (seg.length === 4 && seg[3] === 'aggregate' && method === 'GET') {
            const denied = this.requireOrganizer();
            if (denied) return denied;
            return json(this.blindAggregate(session, query.include_unblinded === 'true'));
          }
          return null;
        }
        if (seg[1] === 'datasets') {
          if (seg.length === 2 && method === 'GET') return json(this.trainingDatasets);
          if (seg.length === 2 && method === 'POST') {
            if (!body?.name || !String(body.name).trim()) {
              return apiError(422, 'invalid_input', 'invalid_input', {
                fields: [['body', 'name']],
              });
            }
            const dataset = trainingDataset(`ds_e2e_${this.trainingDatasets.length + 1}`, {
              name: String(body.name).trim(),
              kind: body.kind ?? 'style',
              type: body.kind ?? 'style',
              series_id: body.series_id ?? null,
              description: body.description ?? '',
              license: body.license ?? null,
              created_at: T2,
              updated_at: T2,
            });
            this.trainingDatasets.unshift(dataset);
            this.datasetItems[dataset.id] = [];
            return json(dataset, 201);
          }
          const dataset = this.trainingDatasets.find((item) => item.id === seg[2]);
          if (!dataset) return apiError(404, 'not_found', `找不到資料集 ${seg[2]}`);
          if (seg.length === 3 && method === 'GET') {
            return json({ ...dataset, items: this.datasetItems[dataset.id] ?? [] });
          }
          if (seg[3] === 'items' && method === 'POST') {
            if (dataset.status === 'frozen') {
              return apiError(409, 'dataset_frozen', '資料集已凍結，不可再加 item');
            }
            if (!body?.source_id || !String(body.source_id).trim()) {
              return apiError(422, 'invalid_input', 'source_id 必填', {
                fields: [['body', 'source_id']],
              });
            }
            const list = this.datasetItems[dataset.id] ?? (this.datasetItems[dataset.id] = []);
            const item = datasetItem(dataset.id, {
              id: `dsi_${dataset.id}_${list.length + 1}`,
              source_type: body.source_type ?? 'render',
              source_id: String(body.source_id).trim(),
              source_review_id: body.source_review_id ?? null,
              split: body.split ?? (body.negative ? 'val' : 'train'),
              negative: Boolean(body.negative),
              caption: body.caption ?? null,
              tags: Array.isArray(body.tags) ? body.tags : [],
              path: body.path ?? null,
            });
            list.push(item);
            dataset.item_count = list.length;
            dataset.train_count = list.filter((entry) => entry.split === 'train').length;
            dataset.val_count = list.filter((entry) => entry.split === 'val').length;
            dataset.negative_count = list.filter((entry) => entry.negative).length;
            dataset.version += 1;
            dataset.updated_at = T2;
            return json(item, 201);
          }
          if (seg[3] === 'snapshot' && method === 'POST') {
            if (
              body?.expected_version !== undefined &&
              body.expected_version !== dataset.version
            ) {
              return apiError(409, 'stale_version', '版本已更新', {
                current_version: dataset.version,
              });
            }
            if ((dataset.item_count ?? 0) === 0) {
              return apiError(409, 'dataset_empty', '資料集沒有 items');
            }
            const manifest = {
              dataset_id: dataset.id,
              manifest_hash: 'c'.repeat(64),
              item_count: dataset.item_count,
              train_count: dataset.train_count,
              val_count: dataset.val_count,
              negative_count: dataset.negative_count,
              note: body?.note ?? null,
            };
            Object.assign(dataset, {
              status: 'frozen',
              manifest_hash: manifest.manifest_hash,
              manifest_path: `D:/TelaStudio/training/datasets/${dataset.id}/manifest.json`,
              manifest,
              frozen_at: T2,
              version: dataset.version + 1,
              updated_at: T2,
            });
            return json(dataset);
          }
          if (seg[3] === 'manifest' && method === 'GET') {
            if (dataset.status !== 'frozen') {
              return apiError(409, 'dataset_not_frozen', '資料集尚未凍結');
            }
            return json(dataset.manifest ?? { dataset_id: dataset.id, manifest_hash: dataset.manifest_hash });
          }
          return null;
        }
        if (seg[1] === 'jobs') {
          if (seg.length === 2 && method === 'GET') {
            return json(
              this.trainingJobs.filter((job) => {
                if (query.status && job.status !== query.status) return false;
                if (query.dataset_id && job.dataset_id !== query.dataset_id) return false;
                return true;
              }),
            );
          }
          if (seg.length === 2 && method === 'POST') {
            const dataset = this.trainingDatasets.find((item) => item.id === body?.dataset_id);
            if (!dataset) return apiError(404, 'not_found', `找不到資料集 ${body?.dataset_id}`);
            if (dataset.status !== 'frozen') {
              return apiError(409, 'dataset_not_frozen', '資料集尚未凍結');
            }
            if (body?.gpu?.mode && body.gpu.mode !== 'exclusive') {
              return apiError(422, 'exclusive_required', 'training 需要 exclusive GPU', {
                fields: [['body', 'gpu', 'mode']],
              });
            }
            let approvalId: string | null = null;
            let approvalStatus = 'not_required';
            if (body?.require_approval) {
              const approval = approvalRecord(`apr_train_${this.approvals.length + 1}`, {
                type: 'training',
                target: body?.dataset_id,
                payload: { dataset_id: body?.dataset_id },
              });
              this.approvals.unshift(approval);
              approvalId = approval.id;
              approvalStatus = 'pending';
            }
            const autoStart = body?.auto_start !== false;
            const job = trainingJob(`trj_e2e_${this.trainingJobs.length + 1}`, {
              dataset_id: body.dataset_id,
              manifest_hash: dataset.manifest_hash,
              skill_type: body.skill_type ?? null,
              skill_name: body.skill_name ?? null,
              base_model: body.base_model ?? null,
              base_checkpoint: body.base_checkpoint ?? null,
              trainer_adapter: body.trainer_adapter ?? 'fake-trainer',
              config: body.config ?? {},
              priority: body.priority ?? 0,
              gpu: {
                mode: body.gpu?.mode ?? 'exclusive',
                vram_mb: body.gpu?.vram_mb ?? 80000,
                lease_id: null,
                lease_token: null,
                leased: false,
              },
              status: autoStart ? 'succeeded' : 'queued',
              progress: autoStart ? 100 : 0,
              approval_id: approvalId,
              approval_status: approvalStatus,
              created_at: T2,
              started_at: autoStart ? T2 : null,
              finished_at: autoStart ? T2 : null,
              updated_at: T2,
            });
            this.trainingJobs.unshift(job);
            return json(job, 202);
          }
          const job = this.trainingJobs.find((item) => item.id === seg[2]);
          if (!job) return apiError(404, 'not_found', `找不到訓練 job ${seg[2]}`);
          if (seg.length === 3 && method === 'GET') {
            return json({ ...job, checkpoints: [trainingCheckpoint(job.id)] });
          }
          if (seg[3] === 'cancel' && method === 'POST') {
            if (
              body?.expected_version !== undefined &&
              body.expected_version !== job.version
            ) {
              return apiError(409, 'stale_version', '版本已更新', {
                current_version: job.version,
              });
            }
            if (!['queued', 'running', 'checkpointing'].includes(String(job.status))) {
              return apiError(409, 'invalid_state', `狀態 ${job.status} 不可取消`);
            }
            Object.assign(job, {
              status: 'cancelled',
              version: job.version + 1,
              updated_at: T2,
              finished_at: T2,
            });
            return json(job);
          }
          if (seg[3] === 'retry' && method === 'POST') {
            if (
              body?.expected_version !== undefined &&
              body.expected_version !== job.version
            ) {
              return apiError(409, 'stale_version', '版本已更新', {
                current_version: job.version,
              });
            }
            if (!['failed', 'cancelled'].includes(String(job.status))) {
              return apiError(409, 'invalid_state', `狀態 ${job.status} 不可重試`);
            }
            Object.assign(job, {
              status: body?.auto_start === false ? 'queued' : 'succeeded',
              retry_count: (job.retry_count ?? 0) + 1,
              error: null,
              error_code: null,
              version: job.version + 1,
              updated_at: T2,
            });
            return json(job);
          }
          if (seg[3] === 'eval' && method === 'POST') {
            if (job.status !== 'succeeded') {
              return apiError(409, 'job_not_succeeded', 'job 尚未 succeeded');
            }
            const result = trainingEval(job.id, {
              skill_id: body?.skill_id ?? null,
              seed: body?.seed ?? 12345,
              reviewer: body?.reviewer ?? 'owner（盲審）',
              baseline_metrics: body?.baseline_metrics ?? null,
            });
            return json(result);
          }
          if (seg[3] === 'checkpoints' && method === 'GET') {
            return json([trainingCheckpoint(job.id)]);
          }
          return null;
        }
        if (seg[1] === 'skills') {
          if (seg.length === 2 && method === 'GET') {
            return json(
              this.trainingSkills.filter((skill) => {
                if (query.status && skill.status !== query.status) return false;
                if (query.kind && skill.kind !== query.kind) return false;
                if (query.trigger_word && skill.trigger_word !== query.trigger_word) return false;
                return true;
              }),
            );
          }
          if (seg.length === 2 && method === 'POST') {
            if (!body?.name || !body?.semver || !body?.trigger_word) {
              return apiError(422, 'invalid_input', 'skill 需 name、semver 與 trigger_word', {
                fields: [['body', 'name']],
              });
            }
            if (body.trigger_word === '3dsrx') {
              return apiError(409, 'trigger_word_conflict', 'trigger_word 3dsrx 已存在', {
                trigger_word: body.trigger_word,
              });
            }
            const skill = trainingSkill(`skill_e2e_${this.trainingSkills.length + 1}`, {
              name: String(body.name).trim(),
              kind: body.kind ?? 'lora',
              base_model: body.base_model ?? null,
              training_job_id: body.training_job_id ?? null,
              job_id: body.training_job_id ?? null,
              dataset_id: body.dataset_id ?? null,
              semver: String(body.semver),
              trigger_word: String(body.trigger_word),
              recommended_strength: body.recommended_strength ?? 0.8,
              compatible_engine_versions: body.compatible_engine_versions ?? ['tela 0.5.20'],
              known_failures: body.known_failures ?? [],
              prohibited_uses: body.prohibited_uses ?? [],
              license: body.license ?? null,
              status: body.status ?? 'draft',
              last_eval_id: body.eval_id ?? null,
              last_eval: body.status === 'evaluated' ? trainingSkill('x').last_eval : null,
              notes: body.notes ?? null,
              created_at: T2,
              updated_at: T2,
            });
            this.trainingSkills.unshift(skill);
            return json(skill, 201);
          }
          const skill = this.trainingSkills.find((item) => item.id === seg[2]);
          if (!skill) return apiError(404, 'not_found', `找不到 Skill ${seg[2]}`);
          if (seg.length === 3 && method === 'GET') return json(skill);
          if (seg.length === 3 && method === 'PATCH') {
            if (
              body?.expected_version !== undefined &&
              body.expected_version !== skill.version
            ) {
              return apiError(409, 'stale_version', '版本已更新', {
                current_version: skill.version,
              });
            }
            if (body?.trigger_word === '3dsrx') {
              return apiError(409, 'trigger_word_conflict', 'trigger_word 與系列 style_lora 衝突', {
                trigger_word: body.trigger_word,
                conflict: { type: 'series', series_id: 'ollie' },
              });
            }
            for (const key of [
              'trigger_word',
              'recommended_strength',
              'compatible_engine_versions',
              'known_failures',
              'prohibited_uses',
              'notes',
              'tags',
              'license',
            ]) {
              if (body && key in body) skill[key] = body[key];
            }
            skill.version += 1;
            skill.updated_at = T2;
            return json(skill);
          }
          if (seg[3] === 'promote' && method === 'POST') {
            if (skill.status === 'retired') {
              return apiError(409, 'invalid_state', '已退役的 Skill 不可 promote');
            }
            if (!skill.last_eval || skill.last_eval.verdict !== 'pass') {
              return apiError(409, 'evaluation_required', '需要通過的留出集評估');
            }
            if (skill.trigger_word_conflict) {
              return apiError(409, 'trigger_word_conflict', 'trigger_word 衝突');
            }
            Object.assign(skill, {
              status: 'promoted',
              promoted_by: 'e2e-admin',
              promoted_at: T2,
              approval_id: body?.approval_request_id ?? skill.approval_id ?? null,
              version: skill.version + 1,
              updated_at: T2,
            });
            return json(skill);
          }
          if (seg[3] === 'bake' && method === 'POST') {
            if (skill.status !== 'promoted') {
              return apiError(409, 'skill_not_promoted', '只有 promoted Skill 可以 bake');
            }
            const result = trainingBake(skill.id, body?.quant ?? 'int4', {
              base_checkpoint: body?.base_checkpoint ?? 'h3-int4-fast8',
            });
            skill.baked = {
              quant: result.quant,
              path: result.path,
              placeholder: result.placeholder,
              created_at: result.created_at,
            };
            return json(result);
          }
          if (seg[3] === 'retire' && method === 'POST') {
            if (skill.status === 'retired') {
              return apiError(409, 'invalid_state', 'Skill 已退役');
            }
            Object.assign(skill, {
              status: 'retired',
              retired_at: T2,
              retire_reason: body?.reason ?? null,
              version: skill.version + 1,
              updated_at: T2,
            });
            return json(skill);
          }
          if (seg[3] === 'export' && method === 'GET') {
            if (!query.approval_request_id) {
              return apiError(409, 'approval_required', 'export 需要已通過的 approval_request');
            }
            return json({
              export_version: 1,
              export_id: `exp_e2e_${skill.id}`,
              generated_at: T2,
              generated_by: 'e2e-admin',
              skill,
              dataset: { id: skill.dataset_id ?? 'ds_e2e_frozen', manifest_hash: 'c'.repeat(64) },
              training_job: null,
              artifacts: [
                { name: 'model_card.json', sha256: '1'.repeat(64), size_bytes: 512 },
                { name: 'training_config.json', sha256: '2'.repeat(64), size_bytes: 256 },
              ],
              approval: approvalRecord(query.approval_request_id, {
                type: 'external_export',
                target: skill.id,
                status: 'approved',
                decided_by: 'fixture-admin',
                decided_at: T2,
              }),
              external_gpu: { required: true, owner_approval_required: true },
              redactions: { secrets_removed: true },
              approved: true,
              contains_secrets: false,
              metadata_only: true,
            });
          }
          return null;
        }
        return null;
      }
      case 'library': {
        if (seg[1] === 'characters') {
          if (seg.length === 2 && method === 'GET') {
            const rows = this.libraryCharacters.filter((row) => {
              if (this.deletedCharacters.has(row.id)) return false;
              if (query.status && row.status !== query.status) return false;
              if (query.tag && !(row.tags as string[]).includes(query.tag)) return false;
              return true;
            });
            const offset = Number(query.offset ?? 0);
            const limit = Number(query.limit ?? 100);
            return json(rows.slice(offset, offset + limit));
          }
          if (seg.length === 2 && method === 'POST') {
            if (!body?.name || !String(body.name).trim()) {
              return apiError(422, 'invalid_input', 'invalid_input', {
                fields: [['body', 'name']],
              });
            }
            const name = String(body.name).trim();
            const conflict = this.libraryCharacters.find(
              (row) => !this.deletedCharacters.has(row.id) && String(row.name).toLowerCase() === name.toLowerCase(),
            );
            if (conflict) {
              return apiError(409, 'name_conflict', '名稱重複', {
                resource: 'character',
                name,
                existing_id: conflict.id,
              });
            }
            const created = libraryCharacter(`char_e2e_${this.libraryCharacters.length + 1}`, {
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
              created_by: 'web-ui',
              updated_by: 'web-ui',
              created_at: T2,
              updated_at: T2,
            });
            this.libraryCharacters.unshift(created);
            return json(created, 201);
          }
          if (seg.length === 4 && seg[3] === 'similarity' && method === 'POST') {
            const scopes = (this.principal.scopes as string[]) ?? [];
            if (!this.principal.admin && !scopes.includes('produce')) {
              return apiError(403, 'forbidden', 'produce or admin scope required');
            }
            const target = this.libraryCharacters.find(
              (item) => item.id === seg[2] && !this.deletedCharacters.has(item.id),
            );
            if (!target) return apiError(404, 'not_found', `找不到角色卡 ${seg[2]}`);
            const candidates = this.libraryCharacters.filter(
              (item) => item.id !== target.id && !this.deletedCharacters.has(item.id),
            );
            const includeDetails = body?.include_details !== false;
            const comparisons = candidates.map((candidate, index) => {
              const score = index === 0 ? 0.91 : 0.35;
              const advisory = true;
              return {
                candidate: {
                  id: candidate.id,
                  name: candidate.name,
                  role: candidate.role ?? null,
                  status: candidate.status,
                  series_id: candidate.series_id ?? null,
                  reference_image_count: Array.isArray(candidate.reference_images)
                    ? candidate.reference_images.length
                    : 0,
                },
                score,
                suggestion:
                  score >= 0.8
                    ? 'advisory_same_character_suspected'
                    : score >= 0.65
                      ? 'advisory_related_or_variant'
                      : 'distinct',
                within_threshold: score >= 0.8,
                advisory,
                ...(includeDetails ? { components: { text: score, image: null } } : {}),
              };
            });
            comparisons.sort((a, b) => b.score - a.score);
            const suggestions = comparisons
              .filter((item) => item.suggestion !== 'distinct')
              .map((item) => ({
                character_id: item.candidate.id,
                name: item.candidate.name,
                score: item.score,
                suggestion: item.suggestion,
              }));
            return json({
              character_id: target.id,
              name: target.name,
              mode: body?.mode ?? 'auto',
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
              suggestions,
              reference_images_considered: Array.isArray(target.reference_images)
                ? target.reference_images.length
                : 0,
              missing_reference_images: [],
              computed_at: T2,
              notes: [
                'no external similarity backend configured; using local deterministic text/image feature similarity (not a learned semantic embedding)',
              ],
            });
          }
          const row = this.libraryCharacters.find(
            (item) => item.id === seg[2] && !this.deletedCharacters.has(item.id),
          );
          if (!row) {
            if (this.deletedCharacters.has(seg[2]) && method === 'DELETE') {
              return json({
                id: seg[2],
                deleted: true,
                already_deleted: true,
                deleted_at: T2,
                event: 'library.character.deleted',
              });
            }
            return apiError(404, 'not_found', `找不到角色卡 ${seg[2]}`);
          }
          if (seg.length === 3 && method === 'GET') return json(row);
          if (seg.length === 3 && method === 'PATCH') {
            if (
              body?.expected_version !== undefined &&
              body.expected_version !== row.version
            ) {
              return apiError(409, 'stale_version', '版本已更新', {
                current_version: row.version,
              });
            }
            if (body?.name !== undefined) {
              const nextName = String(body.name).trim();
              if (!nextName) {
                return apiError(422, 'invalid_input', 'invalid_input', {
                  fields: [['body', 'name']],
                });
              }
              const conflict = this.libraryCharacters.find(
                (item) =>
                  item.id !== row.id &&
                  !this.deletedCharacters.has(item.id) &&
                  String(item.name).toLowerCase() === nextName.toLowerCase(),
              );
              if (conflict) {
                return apiError(409, 'name_conflict', '名稱重複', {
                  resource: 'character',
                  name: nextName,
                  existing_id: conflict.id,
                });
              }
              row.name = nextName;
            }
            for (const key of [
              'role',
              'description',
              'appearance',
              'prompt_tokens',
              'reference_images',
              'voice_id',
              'tags',
              'status',
              'notes',
            ]) {
              if (body && key in body) row[key] = body[key];
            }
            row.version += 1;
            row.updated_by = 'web-ui';
            row.updated_at = T2;
            return json(row);
          }
          if (seg.length === 3 && method === 'DELETE') {
            this.deletedCharacters.add(String(row.id));
            return json({
              id: row.id,
              deleted: true,
              already_deleted: false,
              deleted_at: T2,
              event: 'library.character.deleted',
            });
          }
          return null;
        }
        if (seg[1] === 'scenes') {
          if (seg.length === 2 && method === 'GET') {
            const rows = this.libraryScenes.filter((row) => {
              if (this.deletedScenes.has(row.id)) return false;
              if (query.status && row.status !== query.status) return false;
              if (query.tag && !(row.tags as string[]).includes(query.tag)) return false;
              return true;
            });
            const offset = Number(query.offset ?? 0);
            const limit = Number(query.limit ?? 100);
            return json(rows.slice(offset, offset + limit));
          }
          if (seg.length === 2 && method === 'POST') {
            if (!body?.name || !String(body.name).trim()) {
              return apiError(422, 'invalid_input', 'invalid_input', {
                fields: [['body', 'name']],
              });
            }
            const name = String(body.name).trim();
            const conflict = this.libraryScenes.find(
              (row) => !this.deletedScenes.has(row.id) && String(row.name).toLowerCase() === name.toLowerCase(),
            );
            if (conflict) {
              return apiError(409, 'name_conflict', '名稱重複', {
                resource: 'scene',
                name,
                existing_id: conflict.id,
              });
            }
            const created = libraryScene(`scene_e2e_${this.libraryScenes.length + 1}`, {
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
              created_by: 'web-ui',
              updated_by: 'web-ui',
              created_at: T2,
              updated_at: T2,
            });
            this.libraryScenes.unshift(created);
            return json(created, 201);
          }
          const row = this.libraryScenes.find(
            (item) => item.id === seg[2] && !this.deletedScenes.has(item.id),
          );
          if (!row) {
            if (this.deletedScenes.has(seg[2]) && method === 'DELETE') {
              return json({
                id: seg[2],
                deleted: true,
                already_deleted: true,
                deleted_at: T2,
                event: 'library.scene.deleted',
              });
            }
            return apiError(404, 'not_found', `找不到場景卡 ${seg[2]}`);
          }
          if (seg.length === 3 && method === 'GET') return json(row);
          if (seg.length === 3 && method === 'PATCH') {
            if (
              body?.expected_version !== undefined &&
              body.expected_version !== row.version
            ) {
              return apiError(409, 'stale_version', '版本已更新', {
                current_version: row.version,
              });
            }
            if (body?.name !== undefined) {
              const nextName = String(body.name).trim();
              if (!nextName) {
                return apiError(422, 'invalid_input', 'invalid_input', {
                  fields: [['body', 'name']],
                });
              }
              const conflict = this.libraryScenes.find(
                (item) =>
                  item.id !== row.id &&
                  !this.deletedScenes.has(item.id) &&
                  String(item.name).toLowerCase() === nextName.toLowerCase(),
              );
              if (conflict) {
                return apiError(409, 'name_conflict', '名稱重複', {
                  resource: 'scene',
                  name: nextName,
                  existing_id: conflict.id,
                });
              }
              row.name = nextName;
            }
            for (const key of [
              'location',
              'time_of_day',
              'lighting',
              'description',
              'prompt_tokens',
              'reference_images',
              'tags',
              'status',
              'notes',
            ]) {
              if (body && key in body) row[key] = body[key];
            }
            row.version += 1;
            row.updated_by = 'web-ui';
            row.updated_at = T2;
            return json(row);
          }
          if (seg.length === 3 && method === 'DELETE') {
            this.deletedScenes.add(String(row.id));
            return json({
              id: row.id,
              deleted: true,
              already_deleted: false,
              deleted_at: T2,
              event: 'library.scene.deleted',
            });
          }
          return null;
        }
        if (seg[1] === 'uploads' && seg.length === 2 && method === 'POST') {
          const raw = String(body?.data_base64 ?? '').trim();
          if (!raw) {
            return apiError(422, 'invalid_input', 'data_base64 必填', {
              fields: [['body', 'data_base64']],
            });
          }
          const filename = String(body?.filename ?? '').trim();
          if (!filename) {
            return apiError(422, 'invalid_input', 'filename 必填', {
              fields: [['body', 'filename']],
            });
          }
          const mediaHint = raw.startsWith('data:') ? raw.slice(5).split(';')[0] : '';
          const contentType = String(body?.content_type ?? '').trim() || mediaHint || 'application/octet-stream';
          const ext = filename.includes('.') ? filename.slice(filename.lastIndexOf('.') + 1).toLowerCase() : '';
          const kind = contentType.startsWith('image/')
            ? 'image'
            : contentType.startsWith('audio/')
              ? 'audio'
              : contentType.startsWith('video/')
                ? 'video'
                : contentType.startsWith('text/') || ['json', 'txt', 'md', 'srt'].includes(ext)
                  ? 'text'
                  : 'other';
          this.uploadCounter += 1;
          const created = libraryAsset(`asset_upload_${this.uploadCounter}`, {
            kind,
            filename,
            content_type: contentType,
            size_bytes: Math.max(8, Math.floor((raw.length * 3) / 4)),
            sha256: 'c'.repeat(64),
            path: `library/uploads/cc/${'c'.repeat(64)}/${filename}`,
            source: body?.source ?? 'upload',
            episode_id: body?.episode_id ?? null,
            series_id: body?.episode_id ? 'ollie' : null,
            tags: Array.isArray(body?.tags) ? body.tags : [],
            notes: body?.notes ?? null,
            created_at: T2,
            updated_at: T2,
            reused: false,
          });
          this.libraryAssets.unshift(created);
          return json(created, 201);
        }
        if (seg[1] === 'assets') {
          if (seg.length === 2 && method === 'GET') {
            const rows = this.libraryAssets.filter((row) => {
              if (this.deletedLibraryAssets.has(row.id)) return false;
              if (query.kind && row.kind !== query.kind) return false;
              if (query.license_status && row.license_status !== query.license_status) return false;
              if (query.status && row.status !== query.status) return false;
              if (query.source && row.source !== query.source) return false;
              if (query.episode_id && row.episode_id !== query.episode_id) return false;
              return true;
            });
            const limit = Number(query.limit ?? 24);
            const offset = Number(query.offset ?? 0);
            const page = rows.slice(offset, offset + limit);
            const next = offset + page.length < rows.length ? offset + page.length : '';
            return json(page, 200, {
              'X-Total-Count': String(rows.length),
              'X-Limit': String(limit),
              'X-Offset': String(offset),
              ...(next !== '' ? { 'X-Next-Offset': String(next) } : {}),
            });
          }
          const row = this.libraryAssets.find((item) => item.id === seg[2]);
          if (!row) return apiError(404, 'not_found', `找不到 library asset ${seg[2]}`);
          if (seg[3] === 'thumb' && method === 'GET') {
            return {
              status: 200,
              text: `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="#111827"/><text x="160" y="96" fill="#9ca3af">${row.id}</text></svg>`,
              contentType: 'image/svg+xml',
            };
          }
          if (seg[3] === 'content' && method === 'GET') {
            if (row.kind === 'image') {
              return {
                status: 200,
                text: `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="#1f2937"/><text x="160" y="96" fill="#e5e7eb">${row.filename}</text></svg>`,
                contentType: 'image/svg+xml',
              };
            }
            return text(`fixture library content ${row.id}\n`);
          }
          if (seg.length === 3 && method === 'GET') {
            if (this.deletedLibraryAssets.has(row.id)) {
              return apiError(404, 'not_found', `找不到 library asset ${seg[2]}`);
            }
            return json(row);
          }
          if (seg.length === 3 && method === 'DELETE') {
            const purge = query.purge === 'true';
            if (this.deletedLibraryAssets.has(row.id)) {
              return json({
                id: row.id,
                deleted: true,
                already_deleted: true,
                purged: purge,
                status: 'deleted',
                deleted_at: T2,
                event: 'library.asset.deleted',
              });
            }
            this.deletedLibraryAssets.add(String(row.id));
            row.status = 'deleted';
            row.deleted_at = T2;
            row.version += 1;
            return json({
              id: row.id,
              deleted: true,
              already_deleted: false,
              purged: purge,
              status: 'deleted',
              deleted_at: T2,
              event: 'library.asset.deleted',
            });
          }
          if (seg[3] === 'license' && method === 'POST') {
            const allowed = ['unverified', 'verified', 'restricted', 'rejected'];
            if (!allowed.includes(String(body?.license_status))) {
              return apiError(422, 'invalid_input', 'invalid license_status', {
                fields: [['body', 'license_status']],
              });
            }
            if (
              body?.expected_version !== undefined &&
              body.expected_version !== row.version
            ) {
              return apiError(409, 'stale_version', '版本已更新', {
                current_version: row.version,
              });
            }
            row.license_status = body.license_status;
            row.license = {
              status: body.license_status,
              evidence: body.evidence ?? null,
              notes: body.notes ?? null,
              verified_by: 'e2e-admin',
              verified_at: T2,
            };
            row.version += 1;
            row.updated_by = 'e2e-admin';
            row.updated_at = T2;
            return json({
              id: row.id,
              license_status: body.license_status,
              evidence: body.evidence ?? null,
              notes: body.notes ?? null,
              verified_by: 'e2e-admin',
              verified_at: T2,
              synced: ['library_asset'],
              skipped: [],
              asset: row,
              model: null,
              event: 'library.license.updated',
            });
          }
          return null;
        }
        if (seg[1] === 'models') {
          if (seg.length === 2 && method === 'GET') {
            return json(
              this.libraryModels.filter((row) => {
                if (this.deletedModels.has(row.id)) return false;
                if (query.kind && row.kind !== query.kind) return false;
                if (query.status && row.status !== query.status) return false;
                if (query.license_status && row.license_status !== query.license_status) return false;
                return true;
              }),
            );
          }
          const row = this.libraryModels.find(
            (item) => item.id === seg[2] && !this.deletedModels.has(item.id),
          );
          if (!row) return apiError(404, 'not_found', `找不到模型 ${seg[2]}`);
          if (seg.length === 3 && method === 'GET') return json(row);
          return null;
        }
        if (seg[1] === 'checkpoints' || seg[1] === 'loras') {
          const kind = seg[1] === 'loras' ? 'lora' : 'checkpoint';
          if (seg.length === 2 && method === 'GET') {
            return json(
              this.libraryModels.filter((row) => {
                if (this.deletedModels.has(row.id)) return false;
                if (row.kind !== kind) return false;
                if (query.status && row.status !== query.status) return false;
                if (query.license_status && row.license_status !== query.license_status) return false;
                return true;
              }),
            );
          }
          if (seg.length === 2 && method === 'POST') {
            const name = String(body?.name ?? '').trim();
            const path = String(body?.path ?? '').trim();
            if (!name || !path) {
              return apiError(422, 'invalid_input', 'name 與 path 必填', {
                fields: [['body', 'name']],
              });
            }
            if (
              path.startsWith('/') ||
              path.startsWith('\\') ||
              /^[A-Za-z]:/.test(path) ||
              path.split(/[\\/]/).includes('..')
            ) {
              return apiError(422, 'invalid_path', 'path 必須是 data_root 內相對路徑', {
                field: 'path',
                reason: 'must_be_relative_inside_data_root',
              });
            }
            const conflict = this.libraryModels.find(
              (row) =>
                !this.deletedModels.has(row.id) &&
                row.kind === kind &&
                (String(row.name).toLowerCase() === name.toLowerCase() ||
                  String(row.path).toLowerCase() === path.toLowerCase()),
            );
            if (conflict) {
              return apiError(409, 'model_conflict', '同名或同路徑模型已存在', {
                field: String(conflict.name).toLowerCase() === name.toLowerCase() ? 'name' : 'path',
                kind,
                existing_id: conflict.id,
                name,
              });
            }
            const created = libraryModel(
              `mdl_e2e_${kind}_${this.libraryModels.length + 1}`,
              kind,
              {
                name,
                path,
                base_model: body.base_model ?? null,
                trigger_word: body.trigger_word ?? null,
                recommended_strength: body.recommended_strength ?? null,
                license_status: body.license_status ?? 'unverified',
                notes: body.notes ?? null,
                tags: body.tags ?? [],
                metadata: body.metadata ?? {},
                availability: !path.includes('missing'),
                status: 'registered',
                version: 1,
                created_by: 'web-ui',
                updated_by: 'web-ui',
                created_at: T2,
                updated_at: T2,
              },
            );
            created.license = licenseInfo(body.license_status ?? 'unverified');
            this.libraryModels.unshift(created);
            return json(created, 201);
          }
          const row = this.libraryModels.find(
            (item) => item.id === seg[2] && item.kind === kind && !this.deletedModels.has(item.id),
          );
          if (!row) return apiError(404, 'not_found', `找不到模型 ${seg[2]}`);
          if (seg.length === 3 && method === 'GET') return json(row);
          if (seg.length === 3 && method === 'PATCH') {
            if (
              body?.expected_version !== undefined &&
              body.expected_version !== row.version
            ) {
              return apiError(409, 'stale_version', '版本已更新', {
                current_version: row.version,
              });
            }
            if (body?.path !== undefined) {
              const nextPath = String(body.path).trim();
              if (
                nextPath.startsWith('/') ||
                /^[A-Za-z]:/.test(nextPath) ||
                nextPath.split(/[\\/]/).includes('..')
              ) {
                return apiError(422, 'invalid_path', 'path 必須是 data_root 內相對路徑', {
                  field: 'path',
                });
              }
              row.path = nextPath;
              row.availability = !nextPath.includes('missing');
            }
            for (const key of [
              'name',
              'base_model',
              'trigger_word',
              'recommended_strength',
              'notes',
              'tags',
              'metadata',
            ]) {
              if (body && key in body) row[key] = body[key];
            }
            row.version += 1;
            row.updated_by = 'web-ui';
            row.updated_at = T2;
            return json(row);
          }
          if (seg.length === 3 && method === 'DELETE') {
            this.deletedModels.add(String(row.id));
            return json({
              id: row.id,
              deleted: true,
              already_deleted: false,
              deleted_at: T2,
              event: 'library.model.deleted',
            });
          }
          return null;
        }
        if (seg[1] === 'music' && seg.length === 2 && method === 'GET') {
          return json(
            this.audioAssets.filter((asset) => {
              if (asset.type !== 'music') return false;
              if (query.episode && asset.episode_id !== query.episode) return false;
              if (query.license_status && asset.license_status !== query.license_status) return false;
              return true;
            }),
          );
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
        if (seg.length === 2 && method === 'DELETE') {
          const scopes = (this.principal.scopes as string[]) ?? [];
          if (!this.principal.admin && !scopes.includes('produce')) {
            return apiError(403, 'forbidden', 'produce or admin scope required');
          }
          const override = query.force === 'true' || query.cascade === 'true';
          if (override && !this.principal.admin) {
            return apiError(403, 'forbidden', 'force_requires_admin', {
              reason: 'force_requires_admin',
              hint: 'deleting a referenced render requires an admin token',
            });
          }
          const renderId = seg[1];
          const already = this.deletedRenders.has(renderId);
          this.deletedRenders.add(renderId);
          const force = query.force === 'true' || query.cascade === 'true';
          return json({
            id: renderId,
            deleted: true,
            already_deleted: already,
            soft_deleted: true,
            series_id: 'ollie',
            file_deleted: !already,
            reclaimed_bytes: already ? 0 : 1024,
            files_deleted: already ? [] : [{ path: `clips/${renderId}.mp4`, deleted: true, reclaimed_bytes: 1024 }],
            references: [],
            forced: force,
            ...(force ? { warnings: ['forced deletion left references in place'] } : {}),
            ...(query.cascade === 'true' ? { override_alias: 'force' } : {}),
            event: 'render.deleted',
          });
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
          if (this.deletedRenders.has(seg[1])) {
            return apiError(404, 'not_found', `找不到 render ${seg[1]}`);
          }
          return json(renderOut(seg[1], 'EP07-01'));
        }
        return null;
      }
      case 'shots': {
        const shotId = seg[1];
        if (seg[2] === 'renders' && method === 'GET') {
          return json(
            [
              renderOut('r_ep07_01', shotId),
              { ...renderOut('r_ep07_00', shotId), status: 'stale', stale: true, stale_reason: 'superseded' },
            ].filter((item) => !this.deletedRenders.has(String(item.id))),
          );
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
          return json({ lease_token: 'lease_e2e_token_123456', expires_at: 1790000300, expected_version: found.expected_version, nonce: 'nonce_e2e', signature: 'sig_e2e' });
        }
        if (seg[2] === 'heartbeat' && method === 'POST') {
          return json({ lease_token: body?.lease_token ?? 'lease_e2e_token_123456', expires_at: 1790000600 });
        }
        if (seg.length === 2 && method === 'PUT') {
          if (body?.expected_version !== undefined && body.expected_version !== found.expected_version) {
            return apiError(409, 'stale_version_or_lease_expired', 'expected_version 或 lease 已失效', {
              current_version: found.expected_version,
            });
          }
          if (body?.lease_token !== 'lease_e2e_token_123456') {
            return apiError(409, 'lease_expired', 'lease_token 無效或已過期');
          }
          Object.assign(found, {
            prompt: body?.prompt ?? found.prompt,
            status: 'submitted',
            expected_version: found.expected_version + 1,
            source: body?.source ?? found.source,
            skill_version: body?.skill_version ?? found.skill_version,
            nonce: body?.nonce ?? found.nonce,
            signature: body?.signature ?? found.signature,
            author_agent: body?.provider ?? 'web-ui',
            provider: body?.provider ?? found.provider,
            model: body?.model ?? found.model,
            lease_expires_at: null,
          });
          return json(found);
        }
        return null;
      }
      case 'providers': {
        if (seg[1] === 'setup' && seg.length === 2 && method === 'GET') {
          return json({ setups: this.providerSetups, count: this.providerSetups.length });
        }
        if (seg[1] === 'setup:draft' && method === 'POST') {
          if (!String(body?.docs ?? '').trim()) return apiError(422, 'invalid_input', 'docs 必填');
          const docs = String(body?.docs ?? '');
          const urlMatch = docs.match(/https?:\/\/[^\s"'<>`]+/i);
          const baseUrl = urlMatch ? urlMatch[0].replace(/\/(?:chat\/completions|images\/generations|models)\/?$/i, '') : null;
          const kind = body?.kind ?? (/comfyui|class_type/i.test(docs) ? 'comfyui' : /images\/generations|生圖|生图/i.test(docs) ? 'image' : 'llm');
          return json({
            schema: 'tela.providers.setup/1',
            source: 'template',
            kind,
            provider_id: 'demo-provider',
            name: 'Demo Provider',
            base_url: baseUrl,
            models: kind === 'llm' ? ['demo-chat'] : kind === 'image' ? ['demo-image'] : [],
            default_model: kind === 'llm' ? 'demo-chat' : kind === 'image' ? 'demo-image' : null,
            local: false,
            adapter: {
              type: kind === 'image' ? 'openai-images' : kind === 'comfyui' ? 'comfyui-prompt' : 'openai-compatible',
              path: kind === 'image' ? '/images/generations' : kind === 'comfyui' ? '/prompt' : '/chat/completions',
              poll_url: kind === 'comfyui' ? '/history/{id}' : null,
              result_json_path: kind === 'image' ? 'data.0.url' : kind === 'comfyui' ? 'outputs.*.images[0].filename' : 'choices.0.message.content',
              models_path: '/models',
              auth_header: 'Authorization',
              auth_prefix: 'Bearer',
              field_placeholders: { prompt: 'prompt', model: 'model' },
            },
            env: {
              api_key_env: 'TELA_DEMO_PROVIDER_API_KEY',
              export_lines: ["export TELA_DEMO_PROVIDER_API_KEY='<YOUR_API_KEY>'"],
              env_vars: { TELA_DEMO_PROVIDER_API_KEY: '<YOUR_API_KEY>' },
            },
            route: { task: body?.task ?? 'script.generate', target: { provider: 'demo-provider', model: 'demo-chat' }, local_only: false },
            notes: null,
            warnings: baseUrl ? [] : ['文件裡找不到可用的 API base URL，請手動填寫'],
            missing: baseUrl ? [] : ['base_url'],
            user_actions: ['fill_api_key', 'test_connection', 'save_setup'],
            llm: { used: false, reason: 'no_llm_provider', provider: null, model: null, error: null },
          });
        }
        if (seg[1] === 'setup:test' && method === 'POST') {
          const base = String(body?.base_url ?? '');
          if (!/^https?:\/\//i.test(base)) return apiError(422, 'invalid_input', 'base_url 必須是 http(s) URL');
          const hostMatch = base.match(/^https?:\/\/(?:\[([^\]]+)\]|([^/:]+))/i);
          const host = (hostMatch?.[1] ?? hostMatch?.[2] ?? '').toLowerCase();
          const isMetadata = /^169\.254\.|^fd00:ec2::254$/i.test(host);
          const isPrivate = host === 'localhost' || host === '::1' || /^127\./.test(host) || /^10\./.test(host) || /^192\.168\./.test(host) || /^169\.254\./.test(host) || /^fd[0-9a-f]{2}:/i.test(host) || /^fe80:/i.test(host);
          if (isMetadata) {
            return apiError(422, 'ssrf_blocked', 'ssrf blocked', { reason: 'link_local_or_metadata', host });
          }
          if (isPrivate && body?.allow_private !== true) {
            return apiError(422, 'ssrf_blocked', 'ssrf blocked', { reason: 'loopback_blocked', host });
          }
          if (isPrivate && body?.allow_private === true && !this.principal.admin) {
            return apiError(403, 'forbidden', 'forbidden', { reason: 'allow_private_requires_admin' });
          }
          const cleanBase = base.replace(/\/+$/, '');
          return json({
            schema: 'tela.providers.setup.test/1',
            ok: true,
            status_code: 200,
            latency_ms: 12.3,
            url: `${cleanBase}${body?.models_path ?? '/models'}`,
            models: ['demo-chat', 'demo-vl'],
            model_count: 2,
            warning: null,
            error: null,
            key_persisted: false,
            tested_at: T,
          });
        }
        if (seg[1] === 'setup:save' && method === 'POST') {
          const existing = this.providerSetups.find((item) => item.provider_id === body?.provider_id);
          if (existing) {
            if (body?.expected_version === undefined || body?.expected_version === null || body.expected_version !== existing.version) {
              return apiError(409, 'stale_version', '接入草稿版本已更新', { current_version: existing.version });
            }
          } else if (body?.expected_version !== undefined && body?.expected_version !== null && body.expected_version !== 0) {
            return apiError(409, 'stale_version', '接入草稿版本已更新', { current_version: 0 });
          }
          const record = {
            provider_id: body?.provider_id,
            name: body?.name,
            kind: body?.kind ?? 'custom',
            base_url: String(body?.base_url ?? '').replace(/\/+$/, ''),
            models: body?.models ?? [],
            default_model: body?.default_model ?? null,
            adapter: body?.adapter ?? {},
            env: body?.env ?? {},
            route: body?.route ?? null,
            notes: body?.notes ?? null,
            source: body?.source ?? null,
            created_by: existing?.created_by ?? 'web-ui',
            created_at: existing?.created_at ?? T,
            updated_at: T2,
            version: existing ? Number(existing.version) + 1 : 1,
          };
          if (existing) Object.assign(existing, record);
          else this.providerSetups.push(record);
          const apiKeyEnv = (body?.env?.api_key_env as string | undefined) ?? null;
          return json({
            saved: true,
            setup: record,
            persisted_key: false,
            env_snippet: {
              api_key_env: apiKeyEnv,
              export_lines: body?.env?.export_lines ?? (apiKeyEnv ? [`export ${apiKeyEnv}='<YOUR_API_KEY>'`] : []),
              env_vars: body?.env?.env_vars ?? {},
              note: '尚未保存任何 API key；請在主機環境變數或 secrets 目錄設定 key，再重啟後端讓 provider 註冊',
            },
            next_steps: [
              `在主機環境變數或 secrets 目錄設定 ${apiKeyEnv ?? 'API key'}`,
              '重啟後端讓 provider auto-register（GET /api/v1/providers 確認）',
              '需要 per-task 路由時用 POST /api/v1/model-routes/{task} 指向這個 provider/model',
            ],
          });
        }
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
      case 'usage': {
        let items = [...(this.usage.items as Json[])];
        if (query.provider) items = items.filter((item) => item.provider === query.provider);
        if (query.task) items = items.filter((item) => item.task === query.task);
        if (query.episode) items = items.filter((item) => item.episode === query.episode);
        if (query.status) items = items.filter((item) => item.status === query.status);
        return json({
          ...this.usage,
          filters: {
            provider: query.provider ?? null,
            task: query.task ?? null,
            episode: query.episode ?? null,
            status: query.status ?? null,
          },
          count: items.length,
          items,
        });
      }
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
        const found =
          this.assets.find((a) => a.id === seg[1]) ??
          (seg[1] === 'r_ep07_01' || seg[1] === 'r_ep07_02'
            ? {
                id: seg[1],
                kind: 'render',
                type: 'video',
                render_type: 'video',
                version: 1,
                status: 'succeeded',
                stale: false,
                series_id: 'ollie',
                episode_id: 'EP07',
                shot_id: seg[1] === 'r_ep07_01' ? 'EP07-01' : 'EP07-02',
                path: `projects/ollie/episodes/EP07/renders/${seg[1]}.mp4`,
                content_url: `/api/v1/assets/${seg[1]}/content`,
                thumb_url: `/api/v1/assets/${seg[1]}/thumb`,
                metadata: {},
                created_at: T,
                updated_at: T,
              }
            : undefined);
        if (!found) return apiError(404, 'not_found', `找不到 asset ${seg[1]}`);
        if (seg[2] === 'thumb' && method === 'GET') {
          return {
            status: 200,
            text: `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="#111827"/><text x="160" y="96" fill="#9ca3af">${found.id}</text></svg>`,
            contentType: 'image/svg+xml',
          };
        }
        if (seg[2] === 'content' && method === 'GET') {
          if (found.kind === 'render' && found.type === 'video') {
            return {
              status: 200,
              buffer: tinyWebm,
              contentType: 'video/webm',
            };
          }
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
        if (seg[1] === 'leases' && seg.length === 2 && method === 'POST') {
          const scopes = (this.principal.scopes as string[]) ?? [];
          if (!this.principal.admin && !scopes.includes('produce') && !scopes.includes('train')) {
            return apiError(403, 'forbidden', 'produce, train or admin scope required');
          }
          const jobType = String(body?.job_type ?? '').trim();
          const target = String(body?.target ?? '').trim();
          const vram = Number(body?.vram_mb ?? 0);
          if (!jobType || !target || !Number.isFinite(vram) || vram <= 0) {
            return apiError(422, 'invalid_input', 'job_type、target、vram_mb 必填', {
              fields: [['body', 'job_type']],
            });
          }
          const mode = body?.mode === 'exclusive' ? 'exclusive' : 'shared';
          if (
            (mode === 'exclusive' || jobType.toLowerCase() === 'training' || jobType.toLowerCase() === 'train') &&
            !this.principal.admin &&
            !scopes.includes('train')
          ) {
            return apiError(403, 'forbidden', 'exclusive or training GPU leases require train or admin scope');
          }
          this.leaseCounter += 1;
          const ttl = Math.max(1, Math.min(3600, Number(body?.ttl_sec ?? 60) || 60));
          const now = 1790000600;
          const lease = {
            id: `gl_e2e_${this.leaseCounter}`,
            job_type: jobType,
            target,
            vram_mb: Math.floor(vram),
            mode,
            preemptible: Boolean(body?.preemptible),
            origin: 'http',
            owner: this.principal.agent,
            ttl_sec: ttl,
            state: 'active',
            expired: false,
            lease_expires_at: now + ttl,
            heartbeat_at: now,
            created_at: now,
            lease_token_present: true,
          };
          (this.leases.leases as Json[]).unshift(lease);
          this.recountLeases();
          return json(lease, 201);
        }
        if (seg[1] === 'leases' && seg.length === 3 && method === 'DELETE') {
          const scopes = (this.principal.scopes as string[]) ?? [];
          if (!this.principal.admin && !scopes.includes('produce') && !scopes.includes('train')) {
            return apiError(403, 'forbidden', 'produce, train or admin scope required');
          }
          const leaseId = seg[2];
          const lease = (this.leases.leases as Json[]).find((item) => item.id === leaseId);
          if (!lease) return apiError(404, 'gpu_lease_not_found', `找不到租約 ${leaseId}`);
          if (!String(leaseId).startsWith('gl_') || lease.origin !== 'http') {
            return apiError(403, 'gpu_lease_not_releasable', 'only HTTP-created leases can be released');
          }
          if (!this.principal.admin && lease.owner !== this.principal.agent) {
            return apiError(403, 'gpu_lease_forbidden', 'only the lease owner or an admin can release this lease');
          }
          const already = lease.state === 'released';
          const wasActive = lease.state === 'active' && !lease.expired;
          lease.state = 'released';
          this.recountLeases();
          return json({ ...lease, released: true, already_released: already, was_active: wasActive });
        }
        return null;
      }
      case 'webhooks': {
        if (!this.principal.admin) return apiError(403, 'forbidden', 'admin scope required');
        if (seg.length === 1 && method === 'GET') {
          let items = [...this.webhooks];
          if (query.enabled !== undefined) {
            items = items.filter((item) => Boolean(item.enabled) === (query.enabled === 'true'));
          }
          if (query.event) {
            items = items.filter(
              (item) =>
                (item.events as string[]).includes(query.event) ||
                (item.events as string[]).includes('*'),
            );
          }
          const limit = Math.max(1, Math.min(200, Number(query.limit ?? 100) || 100));
          const page = items.slice(0, limit);
          return json({
            count: page.length,
            items: page,
            legacy: {
              configured: false,
              events: [],
              signed: false,
              host: null,
              allow_online: false,
              allowed_hosts: [],
            },
            checked_at: T,
          });
        }
        if (seg.length === 1 && method === 'POST') {
          const name = String(body?.name ?? '').trim();
          const url = String(body?.url ?? '').trim();
          const events = Array.isArray(body?.events) ? (body.events as string[]) : [];
          if (!name || !url || events.length === 0) {
            return apiError(422, 'invalid_input', 'name、url 與 events 必填', {
              fields: [!name ? ['body', 'name'] : ['body', 'url']],
            });
          }
          const allowedEvents = ['episode.delivered', 'resolve_bridge.completed', 'report.daily', '*'];
          if (events.some((eventName) => !allowedEvents.includes(String(eventName)))) {
            return apiError(422, 'invalid_input', 'unsupported event', {
              fields: [['body', 'events']],
              allowed: allowedEvents,
            });
          }
          if (!/^https?:\/\//i.test(url)) {
            return apiError(422, 'webhook_target_not_allowed', 'invalid webhook target', {
              reason: 'invalid_url',
            });
          }
          this.webhookCounter += 1;
          const id = `wh_e2e_${this.webhookCounter}`;
          const secret = `whsec_e2e_secret_${this.webhookCounter}`;
          const record = {
            id,
            name,
            url,
            host: new URL(url).hostname,
            events,
            description: body?.description ?? null,
            enabled: body?.enabled !== false,
            signed: true,
            secret_present: true,
            secret_masked: `whsec_…${secret.slice(-4)}`,
            created_by: this.principal.agent,
            created_at: T2,
            updated_at: T2,
            last_delivery_at: null,
            last_status: null,
            last_status_code: null,
            last_error: null,
          };
          this.webhooks.unshift(record);
          this.webhookDeliveries[id] = [];
          return json({ ...record, secret, secret_returned_once: true }, 201);
        }
        const webhookId = seg[1];
        const found = this.webhooks.find((item) => item.id === webhookId);
        if (!found) return apiError(404, 'webhook_not_found', `找不到 webhook ${webhookId}`);
        if (seg.length === 2 && method === 'GET') return json(found);
        if (seg.length === 2 && method === 'PATCH') {
          if (body?.events !== undefined) {
            const events = Array.isArray(body.events) ? (body.events as string[]) : [];
            const allowedEvents = ['episode.delivered', 'resolve_bridge.completed', 'report.daily', '*'];
            if (events.length === 0 || events.some((eventName) => !allowedEvents.includes(String(eventName)))) {
              return apiError(422, 'invalid_input', 'unsupported event', { fields: [['body', 'events']] });
            }
            found.events = events;
          }
          for (const key of ['name', 'url', 'description', 'enabled'] as const) {
            if (body && key in body) found[key] = body[key];
          }
          found.updated_at = T2;
          if (body?.rotate_secret) {
            this.webhookCounter += 1;
            const secret = `whsec_e2e_secret_${this.webhookCounter}`;
            found.secret_masked = `whsec_…${secret.slice(-4)}`;
            return json({ ...found, secret, secret_returned_once: true });
          }
          return json(found);
        }
        if (seg.length === 2 && method === 'DELETE') {
          this.webhooks = this.webhooks.filter((item) => item.id !== webhookId);
          delete this.webhookDeliveries[webhookId];
          return json({ deleted: true, id: webhookId });
        }
        if (seg.length === 3 && seg[2] === 'test' && method === 'POST') {
          this.webhookCounter += 1;
          const deliveryId = `whd_e2e_test_${this.webhookCounter}`;
          const receipt = {
            configured: true,
            subscription_id: webhookId,
            subscription_name: found.name,
            event: 'webhook.test',
            signed: true,
            trigger: 'test',
            host: found.host,
            status: 'delivered',
            delivered: true,
            status_code: 200,
            attempts: [{ attempt: 1, status_code: 200, error: null, retryable: false, duration_ms: 12 }],
            attempt_count: 1,
            duration_ms: 12,
            error: null,
            payload_id: 'evt_test_e2e',
          };
          const delivery = {
            id: deliveryId,
            subscription_id: webhookId,
            event: 'webhook.test',
            payload_id: 'evt_test_e2e',
            status: 'delivered',
            delivered: true,
            status_code: 200,
            attempts: 1,
            duration_ms: 12,
            error: null,
            trigger: 'test',
            receipt,
            created_at: T2,
          };
          (this.webhookDeliveries[webhookId] ??= []).unshift(delivery);
          found.last_delivery_at = T2;
          found.last_status = 'delivered';
          found.last_status_code = 200;
          found.last_error = null;
          return json({
            webhook_id: webhookId,
            event: 'webhook.test',
            webhook: receipt,
            delivery_id: deliveryId,
            subscription: found,
          });
        }
        if (seg.length === 3 && seg[2] === 'deliveries' && method === 'GET') {
          const limit = Math.max(1, Math.min(200, Number(query.limit ?? 50) || 50));
          const items = (this.webhookDeliveries[webhookId] ?? []).slice(0, limit);
          return json({ subscription_id: webhookId, count: items.length, items });
        }
        return null;
      }
      default:
        return null;
    }
  }

  private buildDailyReport(
    day: string,
    options: { stored: boolean; trigger: string; push: boolean; revision?: number },
  ): Json {
    const isCurrent = day === '2026-12-19';
    const revision = options.revision ?? (options.stored ? 1 : 0);
    return {
      schema: 'tela.ops.daily_report.v1',
      id: `dr_${day.replace(/-/g, '')}`,
      day,
      generated_at: T2,
      trigger: options.trigger,
      generated_by: 'e2e-admin',
      timezone: 'UTC',
      window: { start: `${day}T00:00:00Z`, end: `${day}T23:59:59Z` },
      revision,
      stored: options.stored,
      cached: options.stored,
      snapshot: {
        captured_at: T2,
        is_current_day: isCurrent,
        note: 'disk/gpu/gpu_leases/backups/jobs.backlog/qa.pending_current are live values captured at captured_at',
      },
      renders: {
        source: 'gen_render',
        total: 2,
        by_status: { succeeded: 1, failed: 0, running: 1 },
        succeeded_today: 1,
        failed_today: 0,
        cancelled_today: 0,
      },
      jobs: {
        source: 'job',
        total: 2,
        by_status: { succeeded: 1, queued: 1 },
        succeeded_today: 1,
        failed_today: 0,
        cancelled_today: 0,
        backlog: 1,
        backlog_snapshot_at: T2,
        backlog_snapshot_is_current_day: isCurrent,
      },
      qa: {
        source: 'review',
        total: 2,
        by_status: { pending: 1, decided: 1 },
        by_verdict: { pass: 1 },
        decided_today: 1,
        failed_today: 0,
        pending_current: 1,
        pending_current_snapshot_at: T2,
        pending_current_snapshot_is_current_day: isCurrent,
      },
      deliveries: {
        source: 'delivery_receipt',
        total: 1,
        episodes: 1,
        items: [],
        artifacts_today: 1,
        artifacts_by_kind: { srt: 1 },
      },
      failures: {
        source: 'none',
        by_kind: { jobs: 0, renders: 0, reviews: 0 },
        items: [],
        checked_at: T2,
      },
      disk: {
        available: true,
        path: 'TelaStudio',
        free_bytes: 520_000_000_000,
        total_bytes: 2_000_000_000_000,
        percent_used: 74,
        low_space: false,
        snapshot_at: T2,
        snapshot_is_current_day: isCurrent,
      },
      gpu: {
        status: 'available',
        count: 2,
        source: 'nvidia-smi',
        snapshot_at: T2,
        snapshot_is_current_day: isCurrent,
      },
      gpu_leases: {
        active_count: 1,
        counts: { active: 1, expired: 0, released: 0, other: 0 },
        total: 1,
        snapshot_at: T2,
        snapshot_is_current_day: isCurrent,
      },
      backups: {
        status: 'none',
        count: 0,
        latest: null,
        recent: [],
        snapshot_at: T2,
        snapshot_is_current_day: isCurrent,
      },
      webhook: options.push
        ? {
            event: 'report.daily',
            schema: 'tela.webhook.daily_report.v1',
            payload_id: 'evt_report_e2e_1',
            delivered: true,
            legacy: { status: 'delivered', delivered: true },
            managed: { attempted: 1, delivered: 1, subscriptions: [] },
            checked_at: T2,
          }
        : null,
    };
  }

  private blindProgressFor(session: Json, reviewerId: string): Json {
    const items = (session.items as Json[]) ?? [];
    const votes = (session.votes as Json[]) ?? [];
    const answered = votes.filter((vote) => vote.reviewer_id === reviewerId).length;
    return { total: items.length, answered, remaining: Math.max(0, items.length - answered) };
  }

  private blindSessionView(session: Json): Json {
    const votes = (session.votes as Json[]) ?? [];
    return {
      ...session,
      reviewer_count: new Set(votes.map((vote) => vote.reviewer_id)).size,
      warning:
        session.warning ??
        'organizer view contains the secret A/B mapping; keep it away from reviewers',
    };
  }

  private requireOrganizer(): ApiResult | null {
    const scopes = (this.principal.scopes as string[]) ?? [];
    if (!this.principal.admin && !scopes.includes('train')) {
      return apiError(403, 'forbidden', 'train or admin scope required');
    }
    return null;
  }

  private requireReviewer(session: Json): ApiResult | null {
    const scopes = (this.principal.scopes as string[]) ?? [];
    if (!scopes.includes('review')) {
      return apiError(403, 'forbidden', 'review scope required');
    }
    if (this.principal.admin || scopes.includes('train')) {
      return apiError(403, 'organizer_scopes_cannot_vote', 'organizer scopes cannot vote');
    }
    if (session.created_by && session.created_by === this.principal.agent) {
      return apiError(403, 'session_creator_cannot_vote', 'session creator cannot vote');
    }
    return null;
  }

  private recountLeases(): void {
    const leases = (this.leases.leases as Json[]) ?? [];
    const counts = { active: 0, expired: 0, released: 0, other: 0 };
    for (const lease of leases) {
      if (lease.state === 'active' && !lease.expired) counts.active += 1;
      else if (lease.expired) counts.expired += 1;
      else if (lease.state === 'released') counts.released += 1;
      else counts.other += 1;
    }
    this.leases.counts = counts;
    this.leases.active_count = counts.active;
    this.leases.total = leases.length;
    this.leases.count = leases.length;
  }

  private blindAggregate(session: Json, includeUnblinded: boolean): Json {
    const items = (session.items as Json[]) ?? [];
    const votes = (session.votes as Json[]) ?? [];
    const counts = { a: 0, b: 0, tie: 0, both_bad: 0, skip: 0 };
    let candidateWins = 0;
    let baseWins = 0;
    const perItem = items.map((item) => {
      const itemVotes = votes.filter((vote) => vote.item_id === item.id);
      const itemCounts = { a: 0, b: 0, tie: 0, both_bad: 0, skip: 0 };
      for (const vote of itemVotes) {
        const choice = String(vote.vote) as keyof typeof itemCounts;
        if (choice in itemCounts) itemCounts[choice] += 1;
      }
      const aIsCandidate = Boolean(item.a_is_candidate);
      const itemCandidate = aIsCandidate ? itemCounts.a : itemCounts.b;
      const itemBase = aIsCandidate ? itemCounts.b : itemCounts.a;
      counts.a += itemCounts.a;
      counts.b += itemCounts.b;
      counts.tie += itemCounts.tie;
      counts.both_bad += itemCounts.both_bad;
      counts.skip += itemCounts.skip;
      candidateWins += itemCandidate;
      baseWins += itemBase;
      return {
        item_id: item.id,
        pair_id: item.pair_id,
        a_is_candidate: aIsCandidate,
        votes: itemVotes.length,
        counts: itemCounts,
        candidate_wins: itemCandidate,
        base_wins: itemBase,
        ties: itemCounts.tie,
        both_bad: itemCounts.both_bad,
        skipped: itemCounts.skip,
      };
    });
    const scored = candidateWins + baseWins + counts.tie;
    const preference = scored ? (candidateWins + 0.5 * counts.tie) / scored : null;
    const conclusion =
      preference === null
        ? 'undecided'
        : preference > 0.5
          ? 'candidate'
          : preference < 0.5
            ? 'base'
            : 'tie';
    const reviewerIds = Array.from(new Set(votes.map((vote) => String(vote.reviewer_id))));
    return {
      session_id: session.id,
      title: session.title,
      status: session.status,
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
      reviewers: reviewerIds.map((reviewerId) => ({
        reviewer_id: reviewerId,
        reviewer: String(votes.find((vote) => vote.reviewer_id === reviewerId)?.reviewer ?? ''),
        votes: votes.filter((vote) => vote.reviewer_id === reviewerId).length,
      })),
      reviewer_count: reviewerIds.length,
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
      preference_score: preference === null ? null : Number(preference.toFixed(4)),
      conclusion,
      per_item: perItem,
      by_reviewer: reviewerIds.map((reviewerId) => {
        const reviewerVotes = votes.filter((vote) => vote.reviewer_id === reviewerId);
        return {
          reviewer_id: reviewerId,
          reviewer: String(reviewerVotes[0]?.reviewer ?? ''),
          votes: reviewerVotes.length,
          candidate_wins: 0,
          base_wins: 0,
          ties: 0,
          both_bad: 0,
          skipped: 0,
        };
      }),
    };
  }

  private handleAudioGenerate(kind: 'music' | 'sfx', body: any): ApiResult {
    if (!body?.prompt || !String(body.prompt).trim()) {
      return apiError(422, 'invalid_input', 'invalid_input', { fields: [['body', 'prompt']] });
    }
    const seq = Object.keys(this.generations).length + 1;
    const generationId = `${kind === 'sfx' ? 'sfxgen' : 'musicgen'}_e2e_${seq}`;
    const assetId = `${kind}_e2e_${seq}`;
    const asset = audioAsset(assetId, kind, {
      episode_id: body.episode_id ?? 'EP07',
      prompt: String(body.prompt).trim(),
      lyrics: body.lyrics ?? null,
      language: body.language ?? 'en',
      duration_sec: body.duration_sec ?? (kind === 'sfx' ? 2 : 12.25),
      provider: kind === 'sfx' ? 'fake-sfx-step' : 'fake-ace-step',
      model: kind === 'sfx' ? 'sfx-step-fake' : 'ace-step-1.5-fake',
    });
    const generation = audioGeneration(generationId, kind, asset, {
      request: body,
      route: kind === 'sfx' ? 'sfx.generate' : 'music.generate',
    });
    this.generations[generationId] = generation;
    this.audioAssets.unshift(asset);
    return json(generation, 201);
  }

  private createOpsRun(kind: 'c_scan' | 'backup', action: string, params: Json): Json {
    this.opsRunCounter += 1;
    const runId = `${kind.replace('_', '-')}-e2e-${this.opsRunCounter}`;
    const run = {
      run_id: runId,
      kind,
      action,
      status: 'running',
      outcome: null,
      returncode: null,
      timed_out: false,
      started_at: T2,
      finished_at: null,
      duration_sec: null,
      params,
      actor: 'e2e-admin',
      script: kind === 'c_scan' ? 'zero-c-scan.ps1' : 'backup-tela-workbench.ps1',
      argv: [],
      timeout_sec: kind === 'c_scan' ? 900 : 1800,
      error: null,
      stdout_tail: null,
      stderr_tail: null,
      receipt_path: `logs/ops-runs/${runId}.json`,
    };
    this.opsRuns.unshift(run);
    return run;
  }

  private buildDubbingJob(id: string, episodeId: string, body: any): Json {
    const lines: Json[] =
      Array.isArray(body?.lines) && body.lines.length > 0
        ? body.lines
        : [
            { text: 'What color is it?', speaker: 'ollie', start_sec: 0.5, end_sec: 2.5 },
            { text: "It's yellow!", speaker: 'pinch', start_sec: 2.8, end_sec: 4.8 },
          ];
    const results = lines.map((line, index) => {
      const start = Number(line.start_sec ?? 0.5);
      const end = Number(line.end_sec ?? 2.5);
      const duration = Math.max(0.2, Math.min(Math.max(end - start, 0.2), 4));
      return {
        index,
        text: line.text ?? '',
        speaker: line.speaker ?? null,
        status: 'ok',
        duration_sec: Number(duration.toFixed(2)),
        stretch_pct: 0,
        fit_status: 'ok',
      };
    });
    const total = results.reduce((sum: number, result) => sum + Number(result.duration_sec ?? 0), 0);
    return dubbingJob(id, episodeId, {
      script_version: body?.script_version ?? 1,
      target_language: body?.target_language ?? 'en',
      language: body?.target_language ?? 'en',
      voice_map: body?.voice_map ?? { ollie: 'voice_1' },
      lip_sync: Boolean(body?.lip_sync),
      lines: lines.map((line, index) => ({ index, ...line, status: 'ok' })),
      results,
      metrics: {
        lines: lines.length,
        needs_human: 0,
        total_duration_sec: Number(total.toFixed(2)),
      },
    });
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
