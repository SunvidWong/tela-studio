// Tela Studio 前端共用型別（對齊 docs/tela-h3-development-plan.md v4.7 的資料契約）

export type Priority = 'P0-MVP' | 'P0-上線' | 'P1';
export type AudioPolicy = 'native' | 'native_music_off' | 'external_dub';
export type Scope = 'read' | 'produce' | 'review' | 'models' | 'train' | 'voice' | 'admin';

export type BadgeTone =
  | 'p0mvp'
  | 'p0launch'
  | 'p1'
  | 'shadow'
  | 'online'
  | 'ok'
  | 'warn'
  | 'danger'
  | 'info'
  | 'neutral'
  | 'muted';

export interface CredentialSource {
  source: 'h3-prompt-writing';
  skillVersion: string;
  nonce: string;
  signature: string;
}

/* ── 總覽 / 系統 ─────────────────────────────────────────── */

export interface GpuInfo {
  index: number;
  name: string;
  vramTotalMiB: number;
  vramUsedMiB: number;
  utilPct: number;
  role: string;
  temperatureC: number;
}

export interface GpuLease {
  id: string;
  owner: 'tela' | 'ollama' | 'vlm' | 'ace-step' | 'qwen3-tts' | 'trainer';
  jobId: string;
  gpu: string;
  vramMb: number;
  mode: 'shared' | 'exclusive';
  preemptible: boolean;
  heartbeatAgoSec: number;
  ttlSec: number;
  state: 'active' | 'pending' | 'draining' | 'expired';
}

export interface EngineStatus {
  id: string;
  name: string;
  version: string;
  abi: string;
  state: 'ready' | 'busy' | 'down' | 'probing';
  health: string;
  probe: string;
  lastDoctor: string;
  listen: string;
}

export interface CGuardStatus {
  state: 'ok' | 'warning';
  lastScanAt: string;
  newFiles24h: number;
  excluded: string;
  scannedDirs: string[];
  jobObject: string;
}

export interface ApprovalRequest {
  id: string;
  action: string;
  requester: string;
  risk: '高' | '中';
  status: 'pending' | 'approved' | 'rejected';
  createdAt: string;
  detail: string;
}

/* ── 系列 / 集數 ─────────────────────────────────────────── */

export interface EpisodeStage {
  key: string;
  label: string;
  state: 'done' | 'active' | 'todo' | 'blocked';
}

export interface EpisodeSummary {
  id: string;
  code: string;
  title: string;
  status: string;
  stages: EpisodeStage[];
  updatedAt: string;
  targetLines: string[];
}

export interface Series {
  id: string;
  title: string;
  description: string;
  language: string;
  aspect: '16:9' | '9:16';
  resolution: string;
  frames: number;
  fps: number;
  styleSku: string;
  audioPolicy: AudioPolicy;
  ruleSet: string;
  episodes: EpisodeSummary[];
}

/* ── 劇本與分鏡 ─────────────────────────────────────────── */

export interface Beat {
  id: string;
  shotId: string;
  index: number;
  startFrame: number;
  endFrame: number;
  characters: string[];
  actionZh: string;
  cameraZh: string;
  lineEn: string;
  speaker: string;
  glossZh: string;
  isTarget?: boolean;
}

export interface RuleCheck {
  id: string;
  rule: string;
  scope: string;
  state: 'pass' | 'fail' | 'warn';
  detail: string;
}

export interface ScriptVersion {
  version: number;
  author: string;
  at: string;
  frozen: boolean;
  note: string;
  changes: string[];
}

/* ── 提示詞 ─────────────────────────────────────────────── */

export interface PromptSections {
  integrated_multimodal_description: string;
  overall_soundscape: string;
  non_diegetic_music: string;
}

export interface PromptTask {
  id: string;
  shotId: string;
  mode: 'I2VA' | 'FL2VA' | 'Ref2VA' | 'T2VA';
  status: 'open' | 'leased' | 'submitted' | 'rejected' | 'ready';
  leaseToken: string | null;
  leaseExpiresInSec: number | null;
  expectedVersion: number;
  triggerWord: string;
  characters: string[];
  sections: PromptSections;
  problems: string[];
  credential: CredentialSource;
  author: string;
  model: string;
  versions: { version: number; author: string; at: string; note: string }[];
}

/* ── 生成任務 ───────────────────────────────────────────── */

export interface GenerationJob {
  id: string;
  kind: '首幀' | '影片' | '重做' | 'VLM 預審' | '音樂' | 'TTS' | '訓練';
  target: string;
  status: 'queued' | 'running' | 'done' | 'failed' | 'parked' | 'cancelled';
  progress: number;
  elapsedSec: number;
  etaSec: number;
  priority: number;
  seed: number;
  engine: string;
  attempts: number;
  idempotencyKey: string;
  checkpoint: string;
  error?: string;
  note?: string;
}

/* ── 審核中心 ───────────────────────────────────────────── */

export interface Q1aCheck {
  label: string;
  measured: string;
  target: string;
  state: 'pass' | 'warn' | 'fail';
}

export interface Q2AudioItem {
  label: string;
  state: 'pass' | 'suspect' | 'fail';
  note: string;
}

export interface VlmShadowReview {
  mode: '影子模式';
  provider: string;
  model: string;
  requestId: string;
  verdict: 'pass' | 'fail' | 'unsure';
  confidence: number;
  timecode: string;
  evidence: string[];
  note: string;
}

export interface ReviewChecklistItem {
  id: string;
  label: string;
  state: 'pass' | 'fail' | 'unsure' | 'pass-flagged' | 'todo';
}

export interface ReviewItem {
  id: string;
  subjectType: 'prompt' | 'render' | 'cut';
  subjectId: string;
  title: string;
  version: number;
  gate: 'Q0' | 'Q1' | 'Q1a' | 'Q2' | 'Q3';
  gates: ('Q0' | 'Q1' | 'Q1a' | 'Q2' | 'Q3')[];
  state: 'pending' | 'approved' | 'rejected' | 'unsure' | 'stale';
  authorAgent: string;
  model: string;
  sampleRateNote: string;
  checklist: ReviewChecklistItem[];
  q1a: Q1aCheck[];
  q2Audio: Q2AudioItem[];
  vlm: VlmShadowReview | null;
  reasonTags: string[];
  contactSheet: { shotId: string; colorA: string; colorB: string; frames: string }[];
}

/* ── 集數詳情 / 剪輯 ───────────────────────────────────── */

export interface Shot {
  id: string;
  index: number;
  title: string;
  startFrame: number;
  endFrame: number;
  characters: string[];
  actionZh: string;
  lineEn: string;
  glossZh: string;
  promptVersion: number;
  firstFrame: 'ready' | 'missing' | 'rejected';
  video: 'ready' | 'rendering' | 'rejected' | 'stale' | 'pending';
  review: 'approved' | 'in_review' | 'rejected' | 'retake' | 'parked' | 'stale';
  seed: number;
  version: number;
  vramNote: string;
}

export interface CutTrack {
  kind: 'native' | 'dialogue' | 'music' | 'sfx';
  label: string;
  assetId: string;
  assetLabel: string;
  version: number;
  gainDb: number;
  ducking: boolean;
  muted: boolean;
  state: 'ready' | 'stale' | 'missing';
  loudness: string;
}

export interface CutClip {
  shotId: string;
  title: string;
  trimInFrames: number;
  trimOutFrames: number;
  fadeInMs: number;
  fadeOutMs: number;
  transition: '硬切' | '短淡化';
  durationSec: number;
  colorA: string;
  colorB: string;
}

/* ── 音樂與音效 ─────────────────────────────────────────── */

export interface MusicCandidate {
  id: string;
  title: string;
  kind: '配樂' | '片頭尾 jingle' | '環境音' | '音效';
  style: string;
  bpm: number;
  durationSec: number;
  instrumental: boolean;
  provider: string;
  model: string;
  seed: number;
  licenseStatus: 'local_mit' | 'verified' | 'unverified';
  state: 'candidate' | 'selected' | 'discarded';
  loop: boolean;
}

export interface MusicLibraryItem {
  id: string;
  title: string;
  kind: string;
  style: string;
  bpm: number;
  durationSec: number;
  source: string;
  version: number;
  licenseStatus: 'local_mit' | 'verified' | 'unverified';
  usedIn: string;
  loudness: string;
  tags: string[];
}

/* ── 配音與聲音 ─────────────────────────────────────────── */

export interface VoiceProfile {
  id: string;
  character: string;
  provider: string;
  language: string;
  description: string;
  refAudio: string;
  consentHash: string;
  purpose: string;
  expiresAt: string;
  state: 'active' | 'expiring' | 'revoked' | 'missing';
  expiresInDays: number;
  style: string;
}

export interface DubbingLine {
  id: string;
  shotId: string;
  speaker: string;
  textEn: string;
  glossZh: string;
  windowSec: number;
  ttsDurSec: number;
  stretchPct: number;
  strategy: '原生音訊' | '±8% time-stretch' | 'LLM 縮句' | '人工';
  state: 'ok' | 'warning' | 'overflow' | 'pending' | 'stale';
}

/* ── 資產庫 ─────────────────────────────────────────────── */

export interface AssetItem {
  id: string;
  kind: '角色卡' | '場景卡' | 'LoRA' | '檢查點' | '配樂';
  name: string;
  description: string;
  meta: string;
  priority: Priority;
  tags: string[];
  updatedAt: string;
  state: 'ready' | 'baking' | 'draft' | 'unverified';
  swatch: string;
}

/* ── 模型與路由 ─────────────────────────────────────────── */

export interface LocalModel {
  id: string;
  name: string;
  role: string;
  params: string;
  vram: string;
  ctx: string;
  state: 'loaded' | 'idle' | 'unloaded';
  keepAlive: string;
  note: string;
}

export interface OnlineProvider {
  id: string;
  name: string;
  kind: string;
  status: 'online' | 'offline' | 'degraded' | 'disabled';
  pricing: string;
  apiKeyMasked: string;
  priority: Priority | 'MVP';
  models: string[];
  outboundNote: string;
}

export interface ModelRoute {
  task: string;
  label: string;
  primary: string;
  fallback: string;
  localOnly: boolean;
  dailyCapUsd: number;
  usedUsd: number;
  outboundAllowed: boolean;
  dataTypes: string[];
  snapshot: string;
  note: string;
}

export interface UsageEntry {
  id: string;
  at: string;
  provider: string;
  model: string;
  task: string;
  units: string;
  costUsd: number;
  outbound: string;
  snapshot: string;
  status: 'settled' | 'preauthorized' | 'reconciled' | 'rejected';
}

export interface OutboundWhitelist {
  series: string;
  text: boolean;
  firstFrame: boolean;
  sampledFrames: boolean;
  shortClip: boolean;
  audioTrack: boolean;
  agentPrompt: boolean;
}

/* ── Agent 與 API ───────────────────────────────────────── */

export interface McpTool {
  name: string;
  phase: 'MVP' | 'P1';
  scope: Scope;
  description: string;
  returns: string;
}

export interface AgentConnection {
  id: string;
  name: string;
  transport: string;
  state: 'connected' | 'idle' | 'disconnected';
  lastSeen: string;
  tokenLabel: string;
  note: string;
}

export interface AgentToken {
  id: string;
  name: string;
  tokenMasked: string;
  kind: 'agent' | 'admin';
  scopes: Scope[];
  seriesLimit: string;
  dailyWrites: number;
  dailyLimit: number;
  rateLimit: string;
  lastSeen: string;
  state: 'active' | 'revoked';
}

/* ── 訓練 Skill 工坊 ────────────────────────────────────── */

export interface DatasetItem {
  id: string;
  name: string;
  source: string;
  items: number;
  approvedOnly: boolean;
  negativeSamples: number;
  split: string;
  manifestHash: string;
  state: 'draft' | 'snapshot' | 'exported';
  createdAt: string;
}

export interface TrainerAdapter {
  id: string;
  name: string;
  target: string;
  version: string;
  checksum: string;
  vramNote: string;
  state: 'available' | 'needs_offload' | 'blocked';
  recommended: boolean;
}

export interface TrainingJob {
  id: string;
  skill: string;
  trainer: string;
  status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled';
  progress: number;
  epoch: number;
  epochs: number;
  loss: number;
  lr: string;
  checkpoint: string;
  resume: boolean;
  gpuMode: 'exclusive';
  datasetHash: string;
  note?: string;
}

export interface SkillVersion {
  id: string;
  name: string;
  version: string;
  triggerWord: string;
  triggerConflict: boolean;
  recommendedStrength: string;
  compatibleEngine: string;
  evalScore: string;
  baselineScore: string;
  state: 'candidate' | 'promoted' | 'retired';
  knownFailures: string[];
  baked: boolean;
}

/* ── 設定 ───────────────────────────────────────────────── */

export interface PathSetting {
  key: string;
  path: string;
  note: string;
  usage: string;
  state: 'ok' | 'warn';
}

export interface EnvGuardItem {
  name: string;
  value: string;
  purpose: string;
}

export interface BackupStatus {
  lastBackupAt: string;
  target: string;
  size: string;
  restoreVerified: boolean;
  schedule: string;
}
