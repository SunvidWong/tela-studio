import type {
  AgentConnection,
  AgentToken,
  ApprovalRequest,
  AssetItem,
  AudioPolicy,
  BackupStatus,
  Beat,
  CGuardStatus,
  CutClip,
  CutTrack,
  DatasetItem,
  DubbingLine,
  EngineStatus,
  EnvGuardItem,
  EpisodeStage,
  EpisodeSummary,
  GenerationJob,
  GpuInfo,
  GpuLease,
  LocalModel,
  McpTool,
  ModelRoute,
  MusicCandidate,
  MusicLibraryItem,
  OnlineProvider,
  OutboundWhitelist,
  PathSetting,
  PromptTask,
  Q1aCheck,
  ReviewItem,
  RuleCheck,
  Scope,
  ScriptVersion,
  Series,
  Shot,
  SkillVersion,
  TrainerAdapter,
  TrainingJob,
  UsageEntry,
  VoiceProfile,
} from './types';

/* ── 全域常數 ─────────────────────────────────────────────── */

export const APP_VERSION = 'v4.7';
export const FPS = 24;
export const SHOT_FRAMES = 294; // 12.25 秒 @ 24fps
export const SHOT_SECONDS = SHOT_FRAMES / FPS;
export const EPISODE_SHOTS = 9;
export const EPISODE_SECONDS = +(SHOT_SECONDS * EPISODE_SHOTS).toFixed(2);

export const AUDIO_POLICY_META: Record<
  AudioPolicy,
  { label: string; badge: string; description: string; detail: string }
> = {
  native: {
    label: 'native',
    badge: '預設',
    description: '保留 H3 原生對白＋配樂',
    detail: '提示詞需寫入音樂描述與 low volume under the dialogue，不另疊配樂，避免雙重配樂。',
  },
  native_music_off: {
    label: 'native_music_off',
    badge: '後期配樂',
    description: '提示詞寫 no music，後期再疊 ACE-Step 配樂',
    detail: 'H3 只生成對白與環境音，配樂由音樂與音效頁生成後套入 tracks[music]。',
  },
  external_dub: {
    label: 'external_dub',
    badge: '外部配音',
    description: '外部配音驅動 --audio <path>',
    detail: 'Q0 需檢查角色聲音卡同意/授權；逐句時間窗對齊，永不溢 12.25 秒。',
  },
};

export const SCOPE_LABELS: Record<Scope, string> = {
  read: '讀取',
  produce: '生產',
  review: '審核',
  models: '模型',
  train: '訓練',
  voice: '聲音',
  admin: '管理',
};

/* ── 目前工作上下文（頂部列） ─────────────────────────────── */

export const SESSION_CONTEXT = {
  user: 'studio-admin',
  role: 'admin',
  roleLabel: 'owner / admin（mock token）',
  tokenMasked: 'tela_admin_••••9f2c',
  seriesId: 'ollie',
  episodeId: 'EP07',
  mode: 'mock' as const,
  backendUrl: 'http://127.0.0.1:8000/api/v1',
  boundHost: '127.0.0.1（MVP 僅本機）',
};

/* ── 階段定義（10 階段） ──────────────────────────────────── */

export const EPISODE_STAGE_LABELS = [
  '立項',
  '劇本分鏡',
  '提示詞',
  '首幀',
  '影片',
  'Q1 檢查',
  'Q2 審核',
  '選片凍結',
  '剪輯/字幕',
  'Q3/交付',
] as const;

function buildStages(done: number, active: number | null, blocked: number | null = null): EpisodeStage[] {
  return EPISODE_STAGE_LABELS.map((label, i) => {
    let state: EpisodeStage['state'] = 'todo';
    if (i < done) state = 'done';
    else if (blocked === i) state = 'blocked';
    else if (active === i) state = 'active';
    return { key: `s${i + 1}`, label, state };
  });
}

/* ── 系列與集數 ───────────────────────────────────────────── */

export const SERIES_LIST: Series[] = [
  {
    id: 'ollie',
    title: 'Ollie 兒童英語系列',
    description: '首個落地場景：每集 9 段 × 12.25 秒，3D 繪本風格，英語教學句型重複練習。',
    language: '英文（繁中釋義）',
    aspect: '16:9',
    resolution: '1376×768',
    frames: 294,
    fps: 24,
    styleSku: '3dsrx（3D 風格 LoRA，branch）',
    audioPolicy: 'native',
    ruleSet: 'Ollie 規則集 v4（目標句去重、每句 ≥2 次、禁用詞、每段 ≤3 句、角色在場、時間軸 294 幀）',
    episodes: [
      {
        id: 'EP05',
        code: 'EP05',
        title: 'Morning Routines',
        status: '已交付',
        stages: buildStages(10, null),
        updatedAt: '2026-12-18 21:04',
        targetLines: ['I brush my teeth.', 'I eat breakfast.'],
      },
      {
        id: 'EP06',
        code: 'EP06',
        title: 'At the Zoo',
        status: '已交付',
        stages: buildStages(10, null),
        updatedAt: '2026-12-19 09:37',
        targetLines: ['Look at the lion!', 'It is big.'],
      },
      {
        id: 'EP07',
        code: 'EP07',
        title: 'Colors All Around',
        status: 'Q2 審核中（1 段待審）',
        stages: buildStages(6, 6),
        updatedAt: '2026-12-19 14:32',
        targetLines: ['What color is it?', "It's yellow!", "It's blue!", "It's red!"],
      },
      {
        id: 'EP08',
        code: 'EP08',
        title: 'My Family',
        status: '劇本分鏡（規則校驗 1 錯誤）',
        stages: buildStages(2, 2, 1),
        updatedAt: '2026-12-19 13:55',
        targetLines: ['This is my mom.', 'This is my dad.'],
      },
      {
        id: 'EP09',
        code: 'EP09',
        title: 'Weather Today',
        status: '立項完成',
        stages: buildStages(1, 1),
        updatedAt: '2026-12-19 11:20',
        targetLines: ['It is sunny today.', 'It is rainy today.'],
      },
    ],
  },
  {
    id: 'landlady',
    title: '房東姐姐有點怪',
    description: '短劇試點：9:16 直式、每集 9 段，audio_policy 走 external_dub（外部配音驅動）。',
    language: '中文',
    aspect: '9:16',
    resolution: '768×1376',
    frames: 294,
    fps: 24,
    styleSku: '3dsrx（branch）',
    audioPolicy: 'external_dub',
    ruleSet: '短劇規則集 v1（禁用詞：真實現實品牌、文字招牌）',
    episodes: [
      {
        id: 'EP01',
        code: 'EP01',
        title: '奇怪的房客',
        status: '劇本分鏡（待人工確認）',
        stages: buildStages(1, 1),
        updatedAt: '2026-12-19 10:12',
        targetLines: [],
      },
      {
        id: 'EP02',
        code: 'EP02',
        title: '半夜的敲門聲',
        status: '草稿',
        stages: buildStages(0, 0),
        updatedAt: '2026-12-19 10:40',
        targetLines: [],
      },
    ],
  },
];

/* ── 總覽：GPU / 引擎 / 佇列 / C: 守衛 ───────────────────── */

export const GPU_LIST: GpuInfo[] = [
  {
    index: 0,
    name: 'NVIDIA RTX 6000D',
    vramTotalMiB: 85651,
    vramUsedMiB: 64730,
    utilPct: 87,
    role: 'tela 生成、Ollama 文字模型、VLM 預審、ACE-Step、TTS',
    temperatureC: 64,
  },
  {
    index: 1,
    name: 'NVIDIA GeForce GTX 1660 Ti',
    vramTotalMiB: 6144,
    vramUsedMiB: 1420,
    utilPct: 22,
    role: '桌面、NVENC、縮圖與聯絡表（不跑 VLM/生成）',
    temperatureC: 48,
  },
];

export const GPU_LEASES: GpuLease[] = [
  {
    id: 'lease_7f3a',
    owner: 'tela',
    jobId: 'job_5521',
    gpu: 'RTX 6000D',
    vramMb: 14800,
    mode: 'exclusive',
    preemptible: false,
    heartbeatAgoSec: 2,
    ttlSec: 30,
    state: 'active',
  },
  {
    id: 'lease_7f31',
    owner: 'vlm',
    jobId: 'job_5519',
    gpu: 'RTX 6000D',
    vramMb: 6400,
    mode: 'shared',
    preemptible: true,
    heartbeatAgoSec: 4,
    ttlSec: 30,
    state: 'active',
  },
  {
    id: 'lease_7f2d',
    owner: 'qwen3-tts',
    jobId: 'job_5516',
    gpu: 'RTX 6000D',
    vramMb: 3900,
    mode: 'shared',
    preemptible: true,
    heartbeatAgoSec: 9,
    ttlSec: 30,
    state: 'draining',
  },
  {
    id: 'lease_7f22',
    owner: 'ollama',
    jobId: 'job_5515',
    gpu: 'RTX 6000D',
    vramMb: 21000,
    mode: 'shared',
    preemptible: true,
    heartbeatAgoSec: 31,
    ttlSec: 30,
    state: 'pending',
  },
];

export const ENGINE_STATUS: EngineStatus = {
  id: 'tela-local',
  name: 'tela serve',
  version: '0.5.20',
  abi: 'abi v5',
  state: 'busy',
  health: 'GET /health 200 OK',
  probe: 'capability probe：已完成（版本鎖定 0.5.20 / abi v5）',
  lastDoctor: 'doctor --json：6/6 項通過（ffmpeg 9.0、CUDA 13.3、sm_120）',
  listen: '127.0.0.1:7870（僅本機）',
};

export const C_GUARD: CGuardStatus = {
  state: 'ok',
  lastScanAt: '2026-12-19 14:00',
  newFiles24h: 0,
  excluded: 'OS pagefile／崩潰傾印（不在管轄）',
  scannedDirs: ['C:\\Data\\example', 'C:\\Windows\\Temp', 'C:\\ProgramData'],
  jobObject: 'Windows Job Object 已綁定 3 個子行程樹（tela／Ollama／Qwen3-TTS）',
};

export const APPROVALS: ApprovalRequest[] = [
  {
    id: 'apr_301',
    action: '聲音克隆（Qwen3-TTS / VoxCPM2）',
    requester: 'agent:agent-voice-01（voice scope）',
    risk: '高',
    status: 'pending',
    createdAt: '2026-12-19 14:18',
    detail: '角色 Ollie 新增聲音卡 clone：同意書 hash 0x8c41…，用途「兒童英語教學配音」，需 owner 網頁確認。',
  },
  {
    id: 'apr_302',
    action: '外部 GPU 訓練匯出包',
    requester: 'agent:agent-trainer-02（train scope）',
    risk: '高',
    status: 'pending',
    createdAt: '2026-12-19 13:47',
    detail: '訓練 Skill DS-001（Ollie 核准首幀 128 張）匯出外部 GPU 訓練包，含資料集 manifest 與 env.lock。',
  },
  {
    id: 'apr_300',
    action: '訓練 job（ai-toolkit 1.3.0 / Qwen Image 2.1 LoRA）',
    requester: 'studio-admin（admin, 本機）',
    risk: '中',
    status: 'approved',
    createdAt: '2026-12-19 10:05',
    detail: '夜間窗口 00:00–06:00 執行，exclusive GPU lease（先 drain、卸載 Ollama）。',
  },
];

/* ── 劇本與分鏡（EP07 Colors All Around） ────────────────── */

export const EP07_SHOTS: Shot[] = [
  {
    id: 'EP07-01',
    index: 1,
    title: '開場問候',
    startFrame: 0,
    endFrame: 294,
    characters: ['ollie', 'pinch'],
    actionZh: 'Ollie 與 Pinch 在海邊花園打招呼，鏡頭緩慢推進。',
    lineEn: 'Hello, hello! / Look over here!',
    glossZh: '哈囉，哈囉！／看這邊！',
    promptVersion: 3,
    firstFrame: 'ready',
    video: 'ready',
    review: 'approved',
    seed: 884101,
    version: 3,
    vramNote: '14.8 GB 峰值',
  },
  {
    id: 'EP07-02',
    index: 2,
    title: '黃色在哪裡',
    startFrame: 0,
    endFrame: 294,
    characters: ['ollie', 'pinch'],
    actionZh: 'Ollie 轉頭詢問，Pinch 指向花園裡的黃色小花。',
    lineEn: "What color is it? / It's yellow!",
    glossZh: '這是什麼顏色？／是黃色！',
    promptVersion: 4,
    firstFrame: 'ready',
    video: 'ready',
    review: 'approved',
    seed: 884120,
    version: 3,
    vramNote: '14.6 GB 峰值',
  },
  {
    id: 'EP07-03',
    index: 3,
    title: '黃色像太陽',
    startFrame: 0,
    endFrame: 294,
    characters: ['ollie', 'pinch'],
    actionZh: 'Pinch 高舉黃色貝殼，陽光從樹葉間灑落。',
    lineEn: "Yellow, yellow, yellow! / Yellow like the sun!",
    glossZh: '黃色、黃色、黃色！／像太陽一樣黃！',
    promptVersion: 5,
    firstFrame: 'ready',
    video: 'ready',
    review: 'in_review',
    seed: 884213,
    version: 4,
    vramNote: '14.9 GB 峰值',
  },
  {
    id: 'EP07-04',
    index: 4,
    title: '藍色在哪裡',
    startFrame: 0,
    endFrame: 294,
    characters: ['stella', 'ollie'],
    actionZh: 'Stella 揮動觸手，指向礁石旁的海水。',
    lineEn: "What color is it? / It's blue!",
    glossZh: '這是什麼顏色？／是藍色！',
    promptVersion: 4,
    firstFrame: 'ready',
    video: 'ready',
    review: 'approved',
    seed: 884244,
    version: 3,
    vramNote: '14.7 GB 峰值',
  },
  {
    id: 'EP07-05',
    index: 5,
    title: '藍色像大海',
    startFrame: 0,
    endFrame: 294,
    characters: ['pinch', 'stella'],
    actionZh: 'Pinch 與 Stella 面向海浪，Stella 五角橘色外型完整入鏡。',
    lineEn: 'Blue, blue, blue! / Blue like the sea!',
    glossZh: '藍色、藍色、藍色！／像大海一樣藍！',
    promptVersion: 4,
    firstFrame: 'rejected',
    video: 'rejected',
    review: 'retake',
    seed: 884301,
    version: 2,
    vramNote: '重做中（換種子）',
  },
  {
    id: 'EP07-06',
    index: 6,
    title: '紅色在哪裡',
    startFrame: 0,
    endFrame: 294,
    characters: ['ollie', 'pinch'],
    actionZh: 'Pinch 指向紅色珊瑚，Ollie 驚訝張嘴。',
    lineEn: "What color is it? / It's red!",
    glossZh: '這是什麼顏色？／是紅色！',
    promptVersion: 4,
    firstFrame: 'ready',
    video: 'ready',
    review: 'approved',
    seed: 884333,
    version: 3,
    vramNote: '14.8 GB 峰值',
  },
  {
    id: 'EP07-07',
    index: 7,
    title: '紅色像蘋果',
    startFrame: 0,
    endFrame: 294,
    characters: ['stella', 'ollie'],
    actionZh: 'Stella 舉起紅色圓球，Ollie 拍手。',
    lineEn: "Red, red, red! / It's yellow!",
    glossZh: '紅色、紅色、紅色！／是黃色！',
    promptVersion: 4,
    firstFrame: 'ready',
    video: 'ready',
    review: 'approved',
    seed: 884350,
    version: 3,
    vramNote: '14.7 GB 峰值',
  },
  {
    id: 'EP07-08',
    index: 8,
    title: '藍與黃',
    startFrame: 0,
    endFrame: 294,
    characters: ['pinch', 'ollie'],
    actionZh: 'Pinch 與 Ollie 並肩看著藍色貝殼與黃色小花。',
    lineEn: "It's blue! / Blue and yellow!",
    glossZh: '是藍色！／藍色和黃色！',
    promptVersion: 4,
    firstFrame: 'ready',
    video: 'stale',
    review: 'stale',
    seed: 884388,
    version: 1,
    vramNote: '首幀替換 → 影片與判定作廢（stale）',
  },
  {
    id: 'EP07-09',
    index: 9,
    title: '顏色大集合',
    startFrame: 0,
    endFrame: 294,
    characters: ['ollie', 'pinch', 'stella'],
    actionZh: '三個角色在花園中央合影，畫面停在彩色花朵上。',
    lineEn: "It's red! / Red, yellow, blue!",
    glossZh: '是紅色！／紅色、黃色、藍色！',
    promptVersion: 4,
    firstFrame: 'ready',
    video: 'ready',
    review: 'approved',
    seed: 884410,
    version: 3,
    vramNote: '14.9 GB 峰值',
  },
];

export const EP07_BEATS: Beat[] = [
  // 段 1（3 句，時間軸 0–294）
  { id: 'b1-1', shotId: 'EP07-01', index: 1, startFrame: 0, endFrame: 98, characters: ['ollie'], actionZh: 'Ollie 揮手走進花園', cameraZh: '中景，慢推', lineEn: 'Hello, hello!', speaker: 'Ollie', glossZh: '哈囉，哈囉！' },
  { id: 'b1-2', shotId: 'EP07-01', index: 2, startFrame: 98, endFrame: 196, characters: ['pinch'], actionZh: 'Pinch 從貝殼後探頭', cameraZh: '中景，微微右搖', lineEn: 'Look over here!', speaker: 'Pinch', glossZh: '看這邊！' },
  { id: 'b1-3', shotId: 'EP07-01', index: 3, startFrame: 196, endFrame: 294, characters: ['ollie', 'pinch'], actionZh: '兩個角色相視而笑', cameraZh: '中景，固定', lineEn: "Let's learn colors today!", speaker: 'Ollie', glossZh: '我們今天來學顏色吧！' },
  // 段 2
  { id: 'b2-1', shotId: 'EP07-02', index: 1, startFrame: 0, endFrame: 147, characters: ['ollie'], actionZh: 'Ollie 轉頭看向花叢', cameraZh: '中景，跟隨轉頭', lineEn: 'What color is it?', speaker: 'Ollie', glossZh: '這是什麼顏色？', isTarget: true },
  { id: 'b2-2', shotId: 'EP07-02', index: 2, startFrame: 147, endFrame: 294, characters: ['ollie', 'pinch'], actionZh: 'Pinch 指向黃色小花', cameraZh: '中景，拉近花朵', lineEn: "It's yellow!", speaker: 'Pinch', glossZh: '是黃色！', isTarget: true },
  // 段 3
  { id: 'b3-1', shotId: 'EP07-03', index: 1, startFrame: 0, endFrame: 147, characters: ['pinch'], actionZh: 'Pinch 舉起黃色貝殼', cameraZh: '中景，固定', lineEn: 'Yellow, yellow, yellow!', speaker: 'Pinch', glossZh: '黃色、黃色、黃色！' },
  { id: 'b3-2', shotId: 'EP07-03', index: 2, startFrame: 147, endFrame: 294, characters: ['pinch', 'ollie'], actionZh: '陽光灑落，Ollie 仰望', cameraZh: '中景，上搖', lineEn: 'Yellow like the sun!', speaker: 'Pinch', glossZh: '像太陽一樣黃！' },
  // 段 4
  { id: 'b4-1', shotId: 'EP07-04', index: 1, startFrame: 0, endFrame: 147, characters: ['stella'], actionZh: 'Stella 揮動觸手', cameraZh: '中景，固定', lineEn: 'What color is it?', speaker: 'Stella', glossZh: '這是什麼顏色？', isTarget: true },
  { id: 'b4-2', shotId: 'EP07-04', index: 2, startFrame: 147, endFrame: 294, characters: ['stella', 'ollie'], actionZh: 'Stella 指向海水', cameraZh: '中景，橫搖到海面', lineEn: "It's blue!", speaker: 'Ollie', glossZh: '是藍色！', isTarget: true },
  // 段 5
  { id: 'b5-1', shotId: 'EP07-05', index: 1, startFrame: 0, endFrame: 147, characters: ['pinch', 'stella'], actionZh: 'Pinch 與 Stella 走向海邊', cameraZh: '中景，跟拍', lineEn: 'Blue, blue, blue!', speaker: 'Pinch', glossZh: '藍色、藍色、藍色！' },
  { id: 'b5-2', shotId: 'EP07-05', index: 2, startFrame: 147, endFrame: 294, characters: ['stella', 'pinch'], actionZh: '海浪拍打礁石，兩個角色微笑', cameraZh: '中景，固定', lineEn: 'Blue like the sea!', speaker: 'Stella', glossZh: '像大海一樣藍！' },
  // 段 6
  { id: 'b6-1', shotId: 'EP07-06', index: 1, startFrame: 0, endFrame: 147, characters: ['ollie'], actionZh: 'Ollie 轉向紅色珊瑚', cameraZh: '中景，固定', lineEn: 'What color is it?', speaker: 'Ollie', glossZh: '這是什麼顏色？', isTarget: true },
  { id: 'b6-2', shotId: 'EP07-06', index: 2, startFrame: 147, endFrame: 294, characters: ['ollie', 'pinch'], actionZh: 'Pinch 指向紅色珊瑚', cameraZh: '中景，Pinch 指向牆上鏡子（待改：禁用詞「鏡子」）', lineEn: "It's red!", speaker: 'Pinch', glossZh: '是紅色！', isTarget: true },
  // 段 7
  { id: 'b7-1', shotId: 'EP07-07', index: 1, startFrame: 0, endFrame: 147, characters: ['stella'], actionZh: 'Stella 舉起紅色圓球', cameraZh: '中景，固定', lineEn: 'Red, red, red!', speaker: 'Stella', glossZh: '紅色、紅色、紅色！' },
  { id: 'b7-2', shotId: 'EP07-07', index: 2, startFrame: 147, endFrame: 294, characters: ['stella', 'ollie'], actionZh: 'Ollie 拍手，鏡頭帶到黃色小花', cameraZh: '中景，橫搖', lineEn: "It's yellow!", speaker: 'Ollie', glossZh: '是黃色！', isTarget: true },
  // 段 8
  { id: 'b8-1', shotId: 'EP07-08', index: 1, startFrame: 0, endFrame: 147, characters: ['pinch'], actionZh: 'Pinch 指著藍色貝殼', cameraZh: '中景，固定', lineEn: "It's blue!", speaker: 'Pinch', glossZh: '是藍色！', isTarget: true },
  { id: 'b8-2', shotId: 'EP07-08', index: 2, startFrame: 147, endFrame: 294, characters: ['pinch', 'ollie'], actionZh: 'Ollie 指著黃色小花，兩個角色點頭', cameraZh: '中景，拉遠', lineEn: 'Blue and yellow!', speaker: 'Ollie', glossZh: '藍色和黃色！' },
  // 段 9
  { id: 'b9-1', shotId: 'EP07-09', index: 1, startFrame: 0, endFrame: 147, characters: ['stella'], actionZh: 'Stella 指向紅色貝殼', cameraZh: '中景，固定', lineEn: "It's red!", speaker: 'Stella', glossZh: '是紅色！', isTarget: true },
  { id: 'b9-2', shotId: 'EP07-09', index: 2, startFrame: 147, endFrame: 294, characters: ['ollie', 'pinch', 'stella'], actionZh: '三個角色在花園中央揮手', cameraZh: '中景，拉遠', lineEn: 'Red, yellow, blue!', speaker: 'Ollie', glossZh: '紅色、黃色、藍色！' },
];

export const EP07_SCRIPT_TEXT = `EP07 Colors All Around（Ollie 兒童英語系列）
目標句型：What color is it? / It's yellow! / It's blue! / It's red!
場景：海邊花園（上午，柔和陽光）
角色：Ollie（黃色小鴨、頭頂一撮毛、青綠色圍巾）、Pinch（藍白條紋螺殼）、Stella（五角橘色海星）

[S01] Ollie: Hello, hello!  Pinch: Look over here!  Ollie: Let's learn colors today!
[S02] Ollie: What color is it?  Pinch: It's yellow!
[S03] Pinch: Yellow, yellow, yellow!  Pinch: Yellow like the sun!
[S04] Stella: What color is it?  Ollie: It's blue!
[S05] Pinch: Blue, blue, blue!  Stella: Blue like the sea!
[S06] Ollie: What color is it?  Pinch: It's red!
[S07] Stella: Red, red, red!  Ollie: It's yellow!
[S08] Pinch: It's blue!  Ollie: Blue and yellow!
[S09] Stella: It's red!  Ollie: Red, yellow, blue!`;

export const EP07_RULE_CHECKS: RuleCheck[] = [
  { id: 'rc1', rule: '目標句不重複（含跨集去重）', scope: 'EP07 + 跨集', state: 'pass', detail: '4 句目標句在 EP07 與 EP01–EP06 均無重複。' },
  { id: 'rc2', rule: '每句至少出現 2 次', scope: 'EP07', state: 'pass', detail: "What color is it? ×3、It's yellow! ×2、It's blue! ×2、It's red! ×2。" },
  { id: 'rc3', rule: '禁用詞（物種名、鏡子、旋轉、特寫、文字招牌）', scope: '段 6 第 2 拍', state: 'fail', detail: 'b6-2 鏡位描述含「鏡子」（禁用詞），請改寫動作描述後重跑校驗。' },
  { id: 'rc4', rule: '每段最多 3 句台詞', scope: 'EP07 全段', state: 'pass', detail: '最多為段 1 的 3 句，其餘各段 2 句。' },
  { id: 'rc5', rule: '角色必須在場才能被提到', scope: 'EP07 全段', state: 'pass', detail: '所有台詞說話者均在該拍 characters 內。' },
  { id: 'rc6', rule: '時間軸連續到 294 幀（12.25 秒）', scope: 'EP07 全段 9 段', state: 'pass', detail: '每段拍起訖幀連續由 0 到 294，無空隙、無重疊。' },
];

export const EP07_SCRIPT_VERSIONS: ScriptVersion[] = [
  {
    version: 4,
    author: 'studio-admin（人工定稿）',
    at: '2026-12-19 12:48',
    frozen: false,
    note: '修正段 4 台詞說話者、新增段 9 收尾句；待處理段 6 禁用詞',
    changes: ['段 4 第 2 拍：Ollie 說 It\'s blue!（原 Pinch）', '段 9 第 2 拍：新增 Red, yellow, blue!', '段 2 第 1 拍：標記為目標句'],
  },
  {
    version: 3,
    author: 'qwen3.8:27b（script.generate）',
    at: '2026-12-19 12:10',
    frozen: true,
    note: 'LLM 結構化生成，規則校驗 6/6 通過後人工確認',
    changes: ['依大綱產生 9 段 × 2–3 拍分鏡 JSON', '目標句重複次數自動補齊至 ≥2 次'],
  },
  {
    version: 2,
    author: 'studio-admin',
    at: '2026-12-19 11:32',
    frozen: true,
    note: '調整段 5 與段 6 動作描述',
    changes: ['段 5：加入海浪拍打礁石', '段 6：Pinch 改為指向紅色珊瑚'],
  },
];

/* ── 提示詞工坊 ───────────────────────────────────────────── */

export const PROMPT_TASKS: PromptTask[] = [
  {
    id: 'pt_8812',
    shotId: 'EP07-03',
    mode: 'I2VA',
    status: 'leased',
    leaseToken: 'lease_7f3a',
    leaseExpiresInSec: 252,
    expectedVersion: 3,
    triggerWord: '3dsrx',
    characters: ['ollie', 'pinch'],
    sections: {
      integrated_multimodal_description:
        '[0.0s–3.5s] 3dsrx, 3D animated children\'s storybook style. Pinch, a hermit crab with a blue-and-white striped shell, stands in a sunny seaside garden and lifts a bright yellow shell. [3.5s–7.0s] Pinch says, "Yellow, yellow, yellow!" while the camera stays at a medium shot. [7.0s–12.0s] Warm sunlight filters through leaves as Ollie, a small yellow duckling with a tuft of hair on top and a teal-green scarf, looks up and Pinch says, "Yellow like the sun!"',
      overall_soundscape:
        'Gentle ocean waves in the background, distant seagulls, soft grass footsteps, clear child-friendly dialogue centered in the mix.',
      non_diegetic_music:
        'Light ukulele and glockenspiel bed at 92 BPM, gentle fade out at 12.0s.',
    },
    problems: [
      '時間軸需連續覆蓋 0 到 12.25 秒（目前最後一段結束於 12.0s）',
      'non_diegetic_music 需寫明「low volume under the dialogue」',
      '提示：每句台詞必須逐字引用分鏡英文原文（目前 2/2 符合）',
    ],
    credential: {
      source: 'h3-prompt-writing',
      skillVersion: '2026-11',
      nonce: 'n_7f3a91c2',
      signature: 'sig_9c2e…4b7a',
    },
    author: 'studio-admin',
    model: 'qwen4:35b-a3b',
    versions: [
      { version: 3, author: 'studio-admin', at: '2026-12-19 13:41', note: '手動補上 3dsrx 觸發詞與三段式欄位（來源憑證已重簽）' },
      { version: 2, author: 'agent:agent-prompt-writer', at: '2026-12-19 13:20', note: '模型依工單撰寫，時間軸 0–12.0s' },
      { version: 1, author: 'qwen4:35b-a3b', at: '2026-12-19 13:02', note: '首次生成（結構校驗未過）' },
    ],
  },
  {
    id: 'pt_8813',
    shotId: 'EP07-04',
    mode: 'I2VA',
    status: 'open',
    leaseToken: null,
    leaseExpiresInSec: null,
    expectedVersion: 1,
    triggerWord: '3dsrx',
    characters: ['stella', 'ollie'],
    sections: {
      integrated_multimodal_description:
        '[0.0s–6.0s] 3dsrx, 3D animated children\'s storybook style. Stella, a five-pointed orange starfish, waves her arms beside the rocky shore. [6.0s–12.25s] Stella points at the blue sea and says, "What color is it?" Ollie, a small yellow duckling with a teal-green scarf, answers, "It\'s blue!"',
      overall_soundscape: 'Soft waves, light breeze, dialogue clear and centered.',
      non_diegetic_music: 'Playful ukulele bed, 92 BPM, low volume under the dialogue, fades at 12.25s.',
    },
    problems: [],
    credential: {
      source: 'h3-prompt-writing',
      skillVersion: '2026-11',
      nonce: 'n_11c0a4e8',
      signature: '—',
    },
    author: '—',
    model: '—',
    versions: [],
  },
  {
    id: 'pt_8814',
    shotId: 'EP07-05',
    mode: 'I2VA',
    status: 'rejected',
    leaseToken: null,
    leaseExpiresInSec: null,
    expectedVersion: 4,
    triggerWord: '3dsrx',
    characters: ['pinch', 'stella'],
    sections: {
      integrated_multimodal_description:
        '[0.0s–5.0s] 3dsrx, Pinch and Stella walk toward the shore. [5.0s–10.0s] They smile at the waves as Pinch says, "Blue, blue, blue!" and Stella says, "Blue like the sea!"',
      overall_soundscape: 'Ocean waves, seagulls, soft footsteps.',
      non_diegetic_music: 'Warm acoustic guitar, 88 BPM, low volume under the dialogue.',
    },
    problems: [
      'timeline must end at 12.25s, ends at 10.0s',
      '段 5 第 2 拍台詞「Blue like the sea!」未放在 5.0s–12.25s 內',
    ],
    credential: {
      source: 'h3-prompt-writing',
      skillVersion: '2026-11',
      nonce: 'n_expired_4a20',
      signature: 'sig_expired',
    },
    author: 'agent:agent-prompt-writer',
    model: 'qwen3.8:27b',
    versions: [
      { version: 4, author: 'agent:agent-prompt-writer', at: '2026-12-19 13:05', note: '422 rejected：時間軸只到 10.0s' },
      { version: 3, author: 'studio-admin', at: '2026-12-19 12:58', note: '手改動作描述' },
    ],
  },
];

/* ── 生成任務 ─────────────────────────────────────────────── */

export const JOBS: GenerationJob[] = [
  {
    id: 'job_5521',
    kind: '影片',
    target: 'EP07-03 v4',
    status: 'running',
    progress: 62,
    elapsedSec: 148,
    etaSec: 92,
    priority: 5,
    seed: 884213,
    engine: 'tela 0.5.20 / h3-int4-fast8 + 3dsrx:branch',
    attempts: 0,
    idempotencyKey: 'idem_7c4e-5521',
    checkpoint: 'h3-int4-3dsrx-baked-v2',
    note: '294 幀 @24fps，--audio generate',
  },
  {
    id: 'job_5523',
    kind: '重做',
    target: 'EP07-05 v3',
    status: 'queued',
    progress: 0,
    elapsedSec: 0,
    etaSec: 210,
    priority: 9,
    seed: 884375,
    engine: 'tela 0.5.20 / h3-int4-fast8 + 3dsrx:branch',
    attempts: 1,
    idempotencyKey: 'idem_7c4e-5523',
    checkpoint: 'h3-int4-3dsrx-baked-v2',
    note: '審核退回（角色外觀不符）→ 換種子重做，優先插隊；第 1/2 次',
  },
  {
    id: 'job_5522',
    kind: '首幀',
    target: 'EP07-05 v2',
    status: 'queued',
    progress: 0,
    elapsedSec: 0,
    etaSec: 28,
    priority: 4,
    seed: 20017,
    engine: 'tela 0.5.20 / qwen-image-2.1-firstframe',
    attempts: 0,
    idempotencyKey: 'idem_7c4e-5522',
    checkpoint: 'qwen-image-2.1-int4',
    note: '多候選 2 張（讓審核挑）',
  },
  {
    id: 'job_5519',
    kind: 'VLM 預審',
    target: 'EP07-03 v4（影子模式）',
    status: 'done',
    progress: 100,
    elapsedSec: 24,
    etaSec: 0,
    priority: 3,
    seed: 0,
    engine: 'ollama qwen3-vl:8b（每 2 秒抽幀 + 首幀）',
    attempts: 0,
    idempotencyKey: 'idem_7c4e-5519',
    checkpoint: 'qwen3-vl:8b',
    note: '僅記錄建議，不影響流程、不自動放行',
  },
  {
    id: 'job_5520',
    kind: '影片',
    target: 'EP07-09 v3',
    status: 'done',
    progress: 100,
    elapsedSec: 236,
    etaSec: 0,
    priority: 5,
    seed: 884410,
    engine: 'tela 0.5.20 / h3-int4-fast8 + 3dsrx:branch',
    attempts: 0,
    idempotencyKey: 'idem_7c4e-5520',
    checkpoint: 'h3-int4-3dsrx-baked-v2',
    note: 'sidecar 已寫入：engine/checkpoint/LoRA/sampling/seed/frames/fps',
  },
  {
    id: 'job_5518',
    kind: '影片',
    target: 'EP07-06 v3',
    status: 'parked',
    progress: 100,
    elapsedSec: 705,
    etaSec: 0,
    priority: 5,
    seed: 884333,
    engine: 'tela 0.5.20 / h3-int4-fast8 + 3dsrx:branch',
    attempts: 3,
    idempotencyKey: 'idem_7c4e-5518',
    checkpoint: 'h3-int4-3dsrx-baked-v2',
    error: 'tela render 連續失敗 3 次（exit code 1：decode timeout）→ 擱置待裁決 parked',
    note: '不做耗盡重試自動放行；可改提示詞重寫／換首幀／人工處理',
  },
  {
    id: 'job_5517',
    kind: '音樂',
    target: 'EP07 配樂候選 #2',
    status: 'done',
    progress: 100,
    elapsedSec: 7,
    etaSec: 0,
    priority: 3,
    seed: 4412,
    engine: 'ACE-Step 1.5（本地，MIT，<4 GB VRAM）',
    attempts: 0,
    idempotencyKey: 'idem_7c4e-5517',
    checkpoint: 'ace-step-1.5',
    note: 'instrumental、96 BPM、loop、-16 LUFS',
  },
  {
    id: 'job_5516',
    kind: 'TTS',
    target: 'EP07-05 第 2 句（external_dub 測試）',
    status: 'done',
    progress: 100,
    elapsedSec: 4,
    etaSec: 0,
    priority: 3,
    seed: 0,
    engine: 'Qwen3-TTS（本地，~4 GB VRAM）',
    attempts: 0,
    idempotencyKey: 'idem_7c4e-5516',
    checkpoint: 'qwen3-tts-1.7b',
    note: '時間窗 5.18s，TTS 3.42s → 需 LLM 縮句',
  },
  {
    id: 'job_5515',
    kind: '訓練',
    target: 'skill-ollie-style eval（P1 佇列示意）',
    status: 'cancelled',
    progress: 12,
    elapsedSec: 54,
    etaSec: 0,
    priority: 2,
    seed: 0,
    engine: 'ai-toolkit 1.3.0 / Qwen Image 2.1 LoRA（exclusive）',
    attempts: 1,
    idempotencyKey: 'idem_7c4e-5515',
    checkpoint: 'step-0040',
    error: '使用者取消；checkpoint step-0040 已保留可 resume',
    note: '訓練為 exclusive gpu_lease：先 drain 再卸載 Ollama',
  },
];

/* ── 審核中心 ─────────────────────────────────────────────── */

const Q1A_PASS: Q1aCheck[] = [
  { label: '整合響度（LUFS）', measured: '-16.2 LUFS', target: '-16 ±1.0 LUFS', state: 'pass' },
  { label: 'True peak', measured: '-1.4 dBTP', target: '≤ -1.0 dBTP', state: 'pass' },
  { label: '靜音段', measured: '0 段（>200ms）', target: '≤ 1 段', state: 'pass' },
  { label: '爆音（clipping）', measured: '0 次', target: '0 次', state: 'pass' },
  { label: '時長', measured: '12.25s（294 幀 @24fps）', target: '≤ 12.25s', state: 'pass' },
];

const Q2_AUDIO_PASS: ReviewItem['q2Audio'] = [
  { label: '台詞完整（無漏句）', state: 'pass', note: 'Whisper 逐句比對：2/2 句命中' },
  { label: '無跳音／截斷', state: 'pass', note: '波形連續，接點無突波' },
  { label: '配樂不蓋過對白', state: 'suspect', note: '配樂 8.0–10.5s 峰值 -19 LUFS 接近對白 -18 LUFS，標疑點待抽樣人聽' },
  { label: '對白與口型／畫面同步', state: 'pass', note: '對白起始 ±1 幀內' },
];

function makeContactSheet(seed: number): ReviewItem['contactSheet'] {
  const palettes = [
    ['#f6c453', '#f08a5d'],
    ['#7ec8e3', '#2f6f9f'],
    ['#f08a8a', '#b83b5e'],
    ['#9ad0a0', '#3d7a55'],
    ['#f2d16b', '#c48f2c'],
    ['#e98a6b', '#8f3d2b'],
    ['#8fb8e8', '#325a8f'],
    ['#d7b0e8', '#6d3f8f'],
    ['#f6c453', '#3d7a55'],
  ];
  return Array.from({ length: 9 }, (_, i) => ({
    shotId: `EP07-0${i + 1}`,
    colorA: palettes[(i + seed) % palettes.length][0],
    colorB: palettes[(i + seed) % palettes.length][1],
    frames: '0s / 2s / 4s / 6s / 8s / 10s',
  }));
}

export const REVIEW_QUEUE: ReviewItem[] = [
  {
    id: 'rv_1201',
    subjectType: 'render',
    subjectId: 'EP07-03',
    title: 'EP07-03 · 黃色像太陽（影片 v4）',
    version: 4,
    gate: 'Q2',
    gates: ['Q1', 'Q1a', 'Q2'],
    state: 'pending',
    authorAgent: 'agent:agent-prompt-writer',
    model: 'qwen4:35b-a3b',
    sampleRateNote: '影子期：100% 人工複審；VLM 僅記錄建議',
    checklist: [
      { id: 'c1', label: '每個角色恰好一個（無複製、無缺角色）', state: 'pass' },
      { id: 'c2', label: '角色外觀符合角色卡（Ollie 黃色＋頭頂一撮毛＋青綠圍巾；Pinch 藍白條紋螺殼）', state: 'pass' },
      { id: 'c3', label: '符合該段首幀描述（地點、道具、時間）', state: 'pass' },
      { id: 'c4', label: '畫面上沒有文字、縫線', state: 'pass' },
      { id: 'c5', label: '無臉部融化、多肢、風格突變；劇情動作有發生', state: 'unsure' },
      { id: 'c6', label: '可接受的小問題（遠景細節差異、少量睫毛）', state: 'todo' },
    ],
    q1a: Q1A_PASS,
    q2Audio: Q2_AUDIO_PASS,
    vlm: {
      mode: '影子模式',
      provider: 'ollama（本地）',
      model: 'qwen3-vl:8b',
      requestId: 'vlmreq_9f2a41',
      verdict: 'unsure',
      confidence: 0.62,
      timecode: '00:04–00:06',
      evidence: [
        '4.0s：Pinch 螺紋方向與角色卡一致（藍白條紋）。',
        '5.5s：黃色貝殼與黃色角色色相接近，可能造成主體辨識混淆。',
        '6.2s：Ollie 圍巾顏色正確（青綠色），頭頂一撮毛可見。',
        '抽幀：每 2 秒一幀（6 幀）＋首幀，共 7 張多圖送入。',
      ],
      note: '影子模式：僅記錄建議，不影響流程、不自動放行；unsure 一律進人工佇列。',
    },
    reasonTags: ['角色外觀不符', '多出角色或缺角色', '畫面有文字／縫線', '動作未發生', '風格突變', '配樂蓋過對白', '台詞缺漏／截斷', '字幕不同步', '首幀與描述不符', '其他（填寫原因）'],
    contactSheet: makeContactSheet(0),
  },
  {
    id: 'rv_1202',
    subjectType: 'render',
    subjectId: 'EP07-08',
    title: 'EP07-08 · 藍與黃（影片 v2）',
    version: 2,
    gate: 'Q2',
    gates: ['Q1', 'Q1a', 'Q2'],
    state: 'pending',
    authorAgent: 'agent:agent-prompt-writer',
    model: 'qwen4:35b-a3b',
    sampleRateNote: 'Q1a true peak 超標（-0.4 dBTP）：音訊 job 可重試，不自動判退',
    checklist: [
      { id: 'c1', label: '每個角色恰好一個（無複製、無缺角色）', state: 'pass' },
      { id: 'c2', label: '角色外觀符合角色卡', state: 'pass' },
      { id: 'c3', label: '符合該段首幀描述（地點、道具、時間）', state: 'pass' },
      { id: 'c4', label: '畫面上沒有文字、縫線', state: 'pass' },
      { id: 'c5', label: '無臉部融化、多肢、風格突變；劇情動作有發生', state: 'pass' },
      { id: 'c6', label: '可接受的小問題（遠景細節差異、少量睫毛）', state: 'pass-flagged' },
    ],
    q1a: [
      { label: '整合響度（LUFS）', measured: '-15.6 LUFS', target: '-16 ±1.0 LUFS', state: 'pass' },
      { label: 'True peak', measured: '-0.4 dBTP', target: '≤ -1.0 dBTP', state: 'fail' },
      { label: '靜音段', measured: '0 段（>200ms）', target: '≤ 1 段', state: 'pass' },
      { label: '爆音（clipping）', measured: '2 次（9.8s, 11.9s）', target: '0 次', state: 'fail' },
      { label: '時長', measured: '12.25s（294 幀 @24fps）', target: '≤ 12.25s', state: 'pass' },
    ],
    q2Audio: [
      { label: '台詞完整（無漏句）', state: 'pass', note: 'Whisper 命中 2/2 句' },
      { label: '無跳音／截斷', state: 'suspect', note: '9.8s 出現爆音，可能影響聽感' },
      { label: '配樂不蓋過對白', state: 'pass', note: '對白清楚' },
      { label: '對白與口型／畫面同步', state: 'pass', note: '±1 幀內' },
    ],
    vlm: {
      mode: '影子模式',
      provider: 'dashscope（線上）',
      model: 'Qwen3.8-Omni-Flash',
      requestId: 'vlmreq_9f2a77',
      verdict: 'pass',
      confidence: 0.71,
      timecode: '00:00–00:12',
      evidence: [
        '短片預審（720p/1fps，原生音視頻）全段 12 幀：角色與道具一致。',
        '0.8s：Pinch 藍白條紋螺殼完整；3.1s：Ollie 圍巾顏色正確。',
        '外送白名單：短片（EP07-08）已允許；成本 $0.41 由預扣結算。',
      ],
      note: '影子模式：pass 仍依抽查比例（初期 100%）進人工複審。',
    },
    reasonTags: ['角色外觀不符', '多出角色或缺角色', '畫面有文字／縫線', '動作未發生', '風格突變', '配樂蓋過對白', '台詞缺漏／截斷', '字幕不同步', '首幀與描述不符', '其他（填寫原因）'],
    contactSheet: makeContactSheet(3),
  },
  {
    id: 'rv_1203',
    subjectType: 'cut',
    subjectId: 'EP07-cut-v4',
    title: 'EP07 成片（cut v4）',
    version: 4,
    gate: 'Q3',
    gates: ['Q3'],
    state: 'pending',
    authorAgent: 'service:assembler',
    model: 'ffmpeg 9.0 + faster-whisper (CPU)',
    sampleRateNote: 'Q3 只擋交付；不得由生成者自審',
    checklist: [
      { id: 'q3-1', label: '字幕對齊（以最終混音 Whsiper 重對齊，無漂移）', state: 'pass' },
      { id: 'q3-2', label: '台詞核對（無漏句、重複次數正確、標疑點已人聽）', state: 'unsure' },
      { id: 'q3-3', label: '無跳音、接點平順、短淡化正常', state: 'pass' },
      { id: 'q3-4', label: '節奏正常、片頭片尾與配樂正確（ducking ≤ -16 LUFS）', state: 'pass' },
      { id: 'q3-5', label: '音樂／音訊 license_status 已確認（未確認不可 delivered）', state: 'pass' },
    ],
    q1a: [
      { label: '成片總混 LUFS', measured: '-16.0 LUFS', target: '-16 ±1.0 LUFS', state: 'pass' },
      { label: '成片 True peak', measured: '-1.1 dBTP', target: '≤ -1.0 dBTP', state: 'pass' },
      { label: '總時長', measured: '110.25s（9 段）', target: '≈ 110.25s', state: 'pass' },
      { label: '音軌狀態', measured: 'native / dialogue / music / sfx 皆 ready', target: '4/4 ready', state: 'pass' },
    ],
    q2Audio: [
      { label: '台詞完整（整集 20 句）', state: 'suspect', note: 'Whisper 標記 1 句疑點：EP07-04 第 2 句 “It\'s blue!” 尾音收音偏低，需人聽確認' },
      { label: '無跳音／截斷（全片）', state: 'pass', note: '0 處突波' },
      { label: '配樂不蓋過對白（全片）', state: 'pass', note: 'ducking 側鏈正常' },
      { label: '對白與口型／畫面同步（全片）', state: 'pass', note: '±1 幀內' },
    ],
    vlm: null,
    reasonTags: ['字幕不對齊', '台詞缺漏／重複次數不符', '跳音／接點不平順', '配樂／片頭尾錯誤', '音量平衡不佳', '節奏問題', '授權未確認', '其他（填寫原因）'],
    contactSheet: makeContactSheet(0),
  },
  {
    id: 'rv_1204',
    subjectType: 'prompt',
    subjectId: 'pt_8814',
    title: 'EP07-05 · 提示詞 v4（Q0 閘門）',
    version: 4,
    gate: 'Q0',
    gates: ['Q0'],
    state: 'pending',
    authorAgent: 'agent:agent-prompt-writer',
    model: 'qwen3.8:27b',
    sampleRateNote: 'Q0 擋渲染：不合格不進渲染；來源憑證需有效',
    checklist: [
      { id: 'q0-1', label: '來源憑證有效（source=h3-prompt-writing、skill_version=2026-11、nonce＋簽名）', state: 'fail' },
      { id: 'q0-2', label: '結構校驗 0 錯誤（三段式欄位、3dsrx 觸發詞）', state: 'pass' },
      { id: 'q0-3', label: '時間軸連續覆蓋 0 到 12.25 秒', state: 'fail' },
      { id: 'q0-4', label: '每句台詞逐字引用分鏡英文原文', state: 'pass' },
      { id: 'q0-5', label: '音樂寫明 low volume under the dialogue', state: 'pass' },
      { id: 'q0-6', label: '聲音卡同意／授權存在（external_dub 時檢查；本系列為 native，不適用）', state: 'pass' },
    ],
    q1a: [],
    q2Audio: [],
    vlm: null,
    reasonTags: ['來源憑證失效', '時間軸未到 12.25 秒', '台詞未逐字引用', '缺少觸發詞 3dsrx', '結構欄位缺漏', '台詞超時／縮句不足', '其他（填寫原因）'],
    contactSheet: makeContactSheet(6),
  },
  {
    id: 'rv_1190',
    subjectType: 'render',
    subjectId: 'EP07-08',
    title: 'EP07-08 · 藍與黃（影片 v1，已作廢）',
    version: 1,
    gate: 'Q2',
    gates: ['Q1', 'Q1a', 'Q2'],
    state: 'stale',
    authorAgent: 'agent:agent-prompt-writer',
    model: 'qwen4:35b-a3b',
    sampleRateNote: '首幀替換 → 對應影片與已送判定失效（404/409 stale），不沿用舊通過結果',
    checklist: [],
    q1a: [],
    q2Audio: [],
    vlm: null,
    reasonTags: [],
    contactSheet: makeContactSheet(3),
  },
];

/* ── 集數詳情：選片集 tracks[] ───────────────────────────── */

export const EP07_TRACKS: CutTrack[] = [
  { kind: 'native', label: 'native（H3 原生混音）', assetId: 'ast_ep07_native', assetLabel: 'EP07_native_v3', version: 3, gainDb: 0, ducking: false, muted: false, state: 'ready', loudness: '-16.1 LUFS' },
  { kind: 'dialogue', label: 'dialogue（對白 stem）', assetId: 'ast_ep07_dlg', assetLabel: 'EP07_dialogue_whisper_v2', version: 2, gainDb: 0, ducking: false, muted: false, state: 'ready', loudness: '-16.2 LUFS' },
  { kind: 'music', label: 'music（配樂）', assetId: 'ast_mus_07c', assetLabel: 'colors_jingle_ace_v2', version: 2, gainDb: -3, ducking: true, muted: false, state: 'ready', loudness: '-19.4 LUFS（ducking）' },
  { kind: 'sfx', label: 'sfx（環境音／音效）', assetId: 'ast_sfx_07', assetLabel: 'garden_ambience_v1', version: 1, gainDb: -6, ducking: false, muted: false, state: 'stale', loudness: '-24.0 LUFS' },
];

export const EP07_CUT_CLIPS: CutClip[] = [
  { shotId: 'EP07-01', title: '開場問候', trimInFrames: 0, trimOutFrames: 2, fadeInMs: 200, fadeOutMs: 0, transition: '短淡化', durationSec: 12.25, colorA: '#f6c453', colorB: '#f08a5d' },
  { shotId: 'EP07-02', title: '黃色在哪裡', trimInFrames: 0, trimOutFrames: 0, fadeInMs: 0, fadeOutMs: 0, transition: '硬切', durationSec: 12.25, colorA: '#f6c453', colorB: '#3d7a55' },
  { shotId: 'EP07-03', title: '黃色像太陽', trimInFrames: 0, trimOutFrames: 0, fadeInMs: 0, fadeOutMs: 0, transition: '硬切', durationSec: 12.25, colorA: '#f2d16b', colorB: '#c48f2c' },
  { shotId: 'EP07-04', title: '藍色在哪裡', trimInFrames: 0, trimOutFrames: 0, fadeInMs: 0, fadeOutMs: 0, transition: '硬切', durationSec: 12.25, colorA: '#7ec8e3', colorB: '#2f6f9f' },
  { shotId: 'EP07-05', title: '藍色像大海', trimInFrames: 4, trimOutFrames: 0, fadeInMs: 0, fadeOutMs: 0, transition: '硬切', durationSec: 12.08, colorA: '#8fb8e8', colorB: '#325a8f' },
  { shotId: 'EP07-06', title: '紅色在哪裡', trimInFrames: 0, trimOutFrames: 0, fadeInMs: 0, fadeOutMs: 0, transition: '硬切', durationSec: 12.25, colorA: '#f08a8a', colorB: '#b83b5e' },
  { shotId: 'EP07-07', title: '紅色像蘋果', trimInFrames: 0, trimOutFrames: 0, fadeInMs: 0, fadeOutMs: 0, transition: '硬切', durationSec: 12.25, colorA: '#e98a6b', colorB: '#8f3d2b' },
  { shotId: 'EP07-08', title: '藍與黃', trimInFrames: 0, trimOutFrames: 0, fadeInMs: 0, fadeOutMs: 0, transition: '短淡化', durationSec: 12.25, colorA: '#8fb8e8', colorB: '#325a8f' },
  { shotId: 'EP07-09', title: '顏色大集合', trimInFrames: 0, trimOutFrames: 0, fadeInMs: 0, fadeOutMs: 300, transition: '短淡化', durationSec: 12.25, colorA: '#9ad0a0', colorB: '#3d7a55' },
];

/* ── 音樂與音效 ───────────────────────────────────────────── */

export const MUSIC_CANDIDATES: MusicCandidate[] = [
  {
    id: 'mus_c1',
    title: 'Colors Jingle（片頭 8s）',
    kind: '片頭尾 jingle',
    style: 'playful ukulele, glockenspiel, happy',
    bpm: 96,
    durationSec: 8,
    instrumental: true,
    provider: '本地 ACE-Step 1.5',
    model: 'ace-step-1.5',
    seed: 4412,
    licenseStatus: 'local_mit',
    state: 'selected',
    loop: false,
  },
  {
    id: 'mus_c2',
    title: 'Garden Ukulele Loop',
    kind: '配樂',
    style: 'light acoustic ukulele, gentle, storybook',
    bpm: 92,
    durationSec: 24,
    instrumental: true,
    provider: '本地 ACE-Step 1.5',
    model: 'ace-step-1.5',
    seed: 4413,
    licenseStatus: 'local_mit',
    state: 'candidate',
    loop: true,
  },
  {
    id: 'mus_c3',
    title: 'Ocean Breeze Bed',
    kind: '環境音',
    style: 'soft ocean waves, seagulls, calm morning',
    bpm: 0,
    durationSec: 30,
    instrumental: true,
    provider: '本地 ACE-Step 1.5',
    model: 'ace-step-1.5',
    seed: 4414,
    licenseStatus: 'local_mit',
    state: 'candidate',
    loop: true,
  },
];

export const MUSIC_LIBRARY: MusicLibraryItem[] = [
  {
    id: 'lib_m01',
    title: 'Colors Jingle',
    kind: '片頭尾 jingle',
    style: 'playful ukulele, glockenspiel',
    bpm: 96,
    durationSec: 8,
    source: 'ACE-Step 1.5（本地）',
    version: 2,
    licenseStatus: 'local_mit',
    usedIn: 'EP07 片頭',
    loudness: '-16.0 LUFS',
    tags: ['jingle', 'colors', 'ollie'],
  },
  {
    id: 'lib_m02',
    title: 'Garden Ukulele Loop',
    kind: '配樂',
    style: 'light acoustic, gentle',
    bpm: 92,
    durationSec: 24,
    source: 'ACE-Step 1.5（本地）',
    version: 2,
    licenseStatus: 'local_mit',
    usedIn: 'EP07 tracks[music]',
    loudness: '-19.4 LUFS（ducking）',
    tags: ['loop', 'storybook'],
  },
  {
    id: 'lib_m03',
    title: 'Morning Zoo Jingle',
    kind: '片頭尾 jingle',
    style: 'bright marimba, claps',
    bpm: 104,
    durationSec: 6,
    source: 'Suno V6（線上，P1 示意）',
    version: 1,
    licenseStatus: 'unverified',
    usedIn: 'EP06（已確認授權後交付）',
    loudness: '-16.2 LUFS',
    tags: ['jingle', 'zoo'],
  },
  {
    id: 'lib_m04',
    title: 'Bedtime Soft Piano',
    kind: '配樂',
    style: 'soft piano, lullaby',
    bpm: 70,
    durationSec: 32,
    source: '手動上傳（原創）',
    version: 1,
    licenseStatus: 'verified',
    usedIn: '未使用',
    loudness: '-18.5 LUFS',
    tags: ['piano', 'calm'],
  },
];

/* ── 配音與聲音 ───────────────────────────────────────────── */

export const VOICE_PROFILES: VoiceProfile[] = [
  {
    id: 'voice_ollie',
    character: 'Ollie（黃色小鴨）',
    provider: 'Qwen3-TTS（本地）',
    language: 'en-US',
    description: '明亮、童聲、語速稍慢；句尾微微上揚。',
    refAudio: 'refs/ollie_en_clean_12s.wav',
    consentHash: '0x8c41f2a9…d3e7',
    purpose: '兒童英語教學配音（Ollie 系列）',
    expiresAt: '2027-06-30',
    state: 'active',
    expiresInDays: 193,
    style: 'cheerful, child, slow',
  },
  {
    id: 'voice_pinch',
    character: 'Pinch（螺殼小蟹）',
    provider: 'Qwen3-TTS（本地）',
    language: 'en-US',
    description: '活潑、略帶鼻音，尾音短促。',
    refAudio: 'refs/pinch_en_clean_9s.wav',
    consentHash: '0x2b77c0e1…91aa',
    purpose: '兒童英語教學配音（Pinch 系列）',
    expiresAt: '2026-12-31',
    state: 'expiring',
    expiresInDays: 12,
    style: 'playful, quick',
  },
  {
    id: 'voice_stella',
    character: 'Stella（五角橘色海星）',
    provider: 'VoxCPM2（本地）',
    language: 'en-US',
    description: '溫柔、清楚、句間留白充足。',
    refAudio: '—',
    consentHash: '—（尚未簽署）',
    purpose: '—',
    expiresAt: '—',
    state: 'missing',
    expiresInDays: 0,
    style: 'gentle, clear',
  },
  {
    id: 'voice_landlady',
    character: '房東姐姐（短劇）',
    provider: 'Qwen3-TTS（本地）',
    language: 'zh-TW',
    description: '成熟、冷淡、語速中等。',
    refAudio: 'refs/landlady_zh_15s.wav',
    consentHash: '0x5d90aa42…7f10',
    purpose: '短劇配音（限《房東姐姐有點怪》）',
    expiresAt: '2026-12-10（已撤銷）',
    state: 'revoked',
    expiresInDays: 0,
    style: 'calm, mature',
  },
];

export const DUBBING_LINES: DubbingLine[] = [
  { id: 'dl_1', shotId: 'EP07-01', speaker: 'Ollie', textEn: 'Hello, hello!', glossZh: '哈囉，哈囉！', windowSec: 4.08, ttsDurSec: 1.12, stretchPct: 0, strategy: '原生音訊', state: 'ok' },
  { id: 'dl_2', shotId: 'EP07-02', speaker: 'Ollie', textEn: 'What color is it?', glossZh: '這是什麼顏色？', windowSec: 6.13, ttsDurSec: 1.24, stretchPct: 0, strategy: '原生音訊', state: 'ok' },
  { id: 'dl_3', shotId: 'EP07-03', speaker: 'Pinch', textEn: 'Yellow like the sun!', glossZh: '像太陽一樣黃！', windowSec: 2.75, ttsDurSec: 2.98, stretchPct: -7.7, strategy: '±8% time-stretch', state: 'ok' },
  { id: 'dl_4', shotId: 'EP07-04', speaker: 'Stella', textEn: 'What color is it?', glossZh: '這是什麼顏色？', windowSec: 6.13, ttsDurSec: 1.21, stretchPct: 0, strategy: '原生音訊', state: 'ok' },
  { id: 'dl_5', shotId: 'EP07-05', speaker: 'Stella', textEn: 'Blue like the sea and yellow like the sun!', glossZh: '像大海一樣藍，像太陽一樣黃！', windowSec: 2.75, ttsDurSec: 3.42, stretchPct: 0, strategy: 'LLM 縮句', state: 'warning' },
  { id: 'dl_6', shotId: 'EP07-08', speaker: 'Pinch', textEn: "It's blue!", glossZh: '是藍色！', windowSec: 6.13, ttsDurSec: 0.96, stretchPct: 0, strategy: '原生音訊', state: 'ok' },
  { id: 'dl_7', shotId: 'EP07-09', speaker: 'Ollie', textEn: 'Red, yellow, blue!', glossZh: '紅色、黃色、藍色！', windowSec: 2.2, ttsDurSec: 2.4, stretchPct: -8, strategy: '人工', state: 'overflow' },
  { id: 'dl_8', shotId: 'EP07-06', speaker: 'Pinch', textEn: "It's red!", glossZh: '是紅色！', windowSec: 2.75, ttsDurSec: 1.05, stretchPct: 0, strategy: '原生音訊', state: 'stale' },
];

/* ── 資產庫 ───────────────────────────────────────────────── */

export const ASSETS: AssetItem[] = [
  { id: 'char_ollie', kind: '角色卡', name: 'Ollie', description: '黃色小鴨，頭頂一撮毛，青綠色圍巾；個性好奇、友善。', meta: '參考圖 6 張 · 聲音卡 voice_ollie（active）', priority: 'P0-MVP', tags: ['ollie', '主角'], updatedAt: '2026-12-18', state: 'ready', swatch: '#f6c453' },
  { id: 'char_pinch', kind: '角色卡', name: 'Pinch', description: '寄居蟹，藍白條紋螺殼；動作快、愛指東西。', meta: '參考圖 5 張 · 聲音卡 voice_pinch（12 天後到期）', priority: 'P0-MVP', tags: ['pinch', '配角'], updatedAt: '2026-12-18', state: 'ready', swatch: '#7ec8e3' },
  { id: 'char_stella', kind: '角色卡', name: 'Stella', description: '五角橘色海星；溫柔、說話慢。', meta: '參考圖 4 張 · 聲音卡缺同意書', priority: 'P0-MVP', tags: ['stella', '配角'], updatedAt: '2026-12-17', state: 'ready', swatch: '#f08a6b' },
  { id: 'scene_garden', kind: '場景卡', name: '海邊花園（上午）', description: '柔和陽光、黃色小花、藍色海水與礁石，3D 繪本風格。', meta: '參考圖 8 張 · 用於 EP07 / EP09', priority: 'P0-MVP', tags: ['場景', 'ollie'], updatedAt: '2026-12-16', state: 'ready', swatch: '#9ad0a0' },
  { id: 'scene_zoo', kind: '場景卡', name: '動物園入口', description: '木牌、綠樹、紅色屋頂；禁用文字招牌。', meta: '參考圖 5 張 · 用於 EP06', priority: 'P0-MVP', tags: ['場景', 'ollie'], updatedAt: '2026-12-15', state: 'ready', swatch: '#d7b0e8' },
  { id: 'lora_3dsrx', kind: 'LoRA', name: '3dsrx（3D 風格）', description: '3D 繪本風格 LoRA，branch 模式掛載，觸發詞 3dsrx。', meta: 'lora_3dsrx_v2.safetensors · 已烘焙至 h3-int4-3dsrx-baked-v2', priority: 'P0-MVP', tags: ['style', 'trigger:3dsrx'], updatedAt: '2026-12-19', state: 'ready', swatch: '#c48f2c' },
  { id: 'lora_ollie_style', kind: 'LoRA', name: 'skill-ollie-style v0.3.0', description: '訓練 Skill（P1）候選版本，尚未 promote。', meta: 'candidate · trigger_word: 待檢查衝突', priority: 'P1', tags: ['training-skill', 'candidate'], updatedAt: '2026-12-19', state: 'draft', swatch: '#8f6fe8' },
  { id: 'ckpt_h3_int4', kind: '檢查點', name: 'h3-int4-fast8', description: 'MiniMax H3 INT4 檢查點（FastH3 8 步蒸餾）。', meta: '12.4 GB · abi v5 · 常駐不開串流', priority: 'P0-MVP', tags: ['H3', 'INT4'], updatedAt: '2026-12-19', state: 'ready', swatch: '#5b8def' },
  { id: 'ckpt_h3_int4_baked', kind: '檢查點', name: 'h3-int4-3dsrx-baked-v2', description: '以 tela quantize --lora 烘焙 3dsrx LoRA 的專用檢查點。', meta: '12.6 GB · 烘焙狀態：baking 72%', priority: 'P0-MVP', tags: ['H3', 'baked', 'quantize --lora'], updatedAt: '2026-12-19', state: 'baking', swatch: '#5b8def' },
  { id: 'ckpt_qwen_img', kind: '檢查點', name: 'qwen-image-2.1-int4', description: '首幀生成用 Qwen Image 2.1（可設定為預設或備援）。', meta: 'INT4 · 首幀 --frames 1', priority: 'P0-MVP', tags: ['first-frame'], updatedAt: '2026-12-18', state: 'ready', swatch: '#7ec8e3' },
  { id: 'music_colors_jingle', kind: '配樂', name: 'Colors Jingle', description: 'EP07 片頭 jingle（ACE-Step 1.5 本地生成）。', meta: '8s · 96 BPM · license: local_mit（MIT）', priority: 'P0-上線', tags: ['jingle', 'EP07'], updatedAt: '2026-12-19', state: 'ready', swatch: '#f6c453' },
  { id: 'music_garden_loop', kind: '配樂', name: 'Garden Ukulele Loop', description: 'EP07 配樂，loop 24s，ducking 後 -19.4 LUFS。', meta: '24s · 92 BPM · license: local_mit（MIT）', priority: 'P0-上線', tags: ['loop', 'EP07'], updatedAt: '2026-12-19', state: 'ready', swatch: '#9ad0a0' },
];

/* ── 模型與路由 ───────────────────────────────────────────── */

export const LOCAL_MODELS: LocalModel[] = [
  { id: 'qwen4:35b-a3b', name: 'qwen4:35b-a3b', role: '提示詞撰寫／改寫、VLM 影片候選', params: '35B-A3B（4-bit）', vram: '21–36 GB', ctx: '32K–64K', state: 'idle', keepAlive: '5m', note: '3B 為激活量，非常駐權重；與 tela 同卡時同時只常駐一個大文字模型。' },
  { id: 'qwen3.8:27b', name: 'qwen3.8:27b（官方）', role: '劇本／分鏡生成（預設候選）', params: '27B（4-bit）', vram: '16.5–18 GB', ctx: '32K–64K', state: 'loaded', keepAlive: '5m', note: '正式對照不使用 uncensored 版；Ollie 任務 A/B 後決定預設模型。' },
  { id: 'qwen3.5:27b', name: 'qwen3.5:27b', role: '目前基準／備用文字模型', params: '27B', vram: '17 GB', ctx: '16K–32K', state: 'unloaded', keepAlive: '2m', note: '與 qwen3.8:27b 做 A/B 對照。' },
  { id: 'qwen3-vl:8b', name: 'qwen3-vl:8b', role: '影片審核 VLM（影子模式）', params: '8B', vram: '6.1 GB', ctx: '16K', state: 'loaded', keepAlive: '5m', note: '每 1.5–2 秒抽一幀＋首幀多圖送入；多圖順序理解待 M0 驗證。' },
  { id: 'qwen38-uncensored:27b', name: 'qwen38-uncensored:27b', role: '僅 fallback', params: '27B', vram: '17 GB', ctx: '16K', state: 'unloaded', keepAlive: '2m', note: '不作正式對照；只在明確降級事件後使用。' },
];

export const ONLINE_PROVIDERS: OnlineProvider[] = [
  {
    id: 'openai-compatible',
    name: 'OpenAI-compatible（DashScope 相容模式）',
    kind: '通用 adapter',
    status: 'online',
    pricing: '依模型計價（token）',
    apiKeyMasked: 'sk-••••••••7f3a',
    priority: 'MVP',
    models: ['qwen-plus', 'qwen-max'],
    outboundNote: '需 per-series 白名單；金鑰存 D:\\TelaStudio\\secrets（不入庫、不進 log）。',
  },
  {
    id: 'dashscope-omni',
    name: 'DashScope Qwen3.8-Omni-Flash',
    kind: '短片預審（原生音視頻 720p/1fps）',
    status: 'online',
    pricing: '$0.15 / $0.47 per M tokens',
    apiKeyMasked: 'sk-••••••••7f3a',
    priority: 'MVP',
    models: ['Qwen3.8-Omni-Flash'],
    outboundNote: '外送資料類型：短片子集（12.25s 鏡頭）；注意資料出境與內容合規。',
  },
  {
    id: 'gemini',
    name: 'Google Gemini 4 Argon',
    kind: '整集第二意見（原生 adapter）',
    status: 'disabled',
    pricing: '—',
    apiKeyMasked: '（未設定）',
    priority: 'P1',
    models: ['gemini-4-argon'],
    outboundNote: 'P1：原生 adapter 與整集第二意見，尚未啟用。',
  },
  {
    id: 'anthropic',
    name: 'Anthropic Claude',
    kind: '原生 adapter',
    status: 'disabled',
    pricing: '—',
    apiKeyMasked: '（未設定）',
    priority: 'P1',
    models: ['claude-sonnet'],
    outboundNote: 'P1：原生 adapter。',
  },
];

export const MODEL_ROUTES: ModelRoute[] = [
  { task: 'script.generate', label: '劇本生成', primary: 'ollama / qwen3.8:27b', fallback: 'openai-compatible（白名單）', localOnly: true, dailyCapUsd: 1.5, usedUsd: 0.42, outboundAllowed: false, dataTypes: ['文字'], snapshot: 'qwen3.8:27b@2026-11', note: '結構化 JSON 輸出；錯誤帶回模型重試最多 2 次。' },
  { task: 'storyboard.generate', label: '分鏡生成', primary: 'ollama / qwen3.8:27b', fallback: 'openai-compatible（白名單）', localOnly: true, dailyCapUsd: 1.5, usedUsd: 0.18, outboundAllowed: false, dataTypes: ['文字'], snapshot: 'qwen3.8:27b@2026-11', note: '規則校驗沿用 build_episodes.py --check 可配置規則集。' },
  { task: 'prompt.write', label: '提示詞撰寫', primary: 'ollama / qwen4:35b-a3b', fallback: 'openai-compatible（白名單）', localOnly: true, dailyCapUsd: 1.0, usedUsd: 0.0, outboundAllowed: false, dataTypes: ['文字', '工單'], snapshot: 'qwen4:35b-a3b@2026-12', note: 'h3-prompt-writing 工單；需要 lease_token／nonce／簽名。' },
  { task: 'prompt.rewrite', label: '提示詞退回改寫', primary: 'ollama / qwen4:35b-a3b', fallback: 'openai-compatible（白名單）', localOnly: true, dailyCapUsd: 1.0, usedUsd: 0.0, outboundAllowed: false, dataTypes: ['文字', '工單'], snapshot: 'qwen4:35b-a3b@2026-12', note: '由退回原因驅動改寫。' },
  { task: 'review.vlm', label: 'VLM 影子預審', primary: 'ollama / qwen3-vl:8b', fallback: 'dashscope / Qwen3.8-Omni-Flash', localOnly: false, dailyCapUsd: 3.0, usedUsd: 1.06, outboundAllowed: true, dataTypes: ['抽幀', '首幀', '短片'], snapshot: 'qwen3-vl:8b@2026-11 / Qwen3.8-Omni-Flash@2026-12', note: '影子模式：僅記錄建議，不影響流程、不自動放行；信心由多幀一致性推算。' },
  { task: 'music.generate', label: '音樂／音效生成', primary: 'local / ace-step-1.5', fallback: '—（Suno V6／ElevenLabs Music v2／Lyria 3 列 P1）', localOnly: true, dailyCapUsd: 0.5, usedUsd: 0.0, outboundAllowed: false, dataTypes: ['文字'], snapshot: 'ace-step-1.5@local', note: '本地 ACE-Step 1.5（MIT）優先；-16 LUFS 與 license_status 檢查。' },
  { task: 'tts.synthesize', label: 'TTS／配音', primary: 'local / qwen3-tts', fallback: '—（MiniMax／Qwen-Audio／ElevenLabs 列 P1）', localOnly: true, dailyCapUsd: 0.5, usedUsd: 0.0, outboundAllowed: false, dataTypes: ['文字', '音軌'], snapshot: 'qwen3-tts-1.7b@local', note: '聲音卡同意／授權為前置；TTS 超窗先 ±8% stretch。' },
];

export const USAGE_ENTRIES: UsageEntry[] = [
  { id: 'pc_9001', at: '2026-12-19 14:28', provider: 'ollama', model: 'qwen3-vl:8b', task: 'review.vlm', units: '7 張抽幀', costUsd: 0, outbound: '無（本地）', snapshot: 'qwen3-vl:8b@2026-11', status: 'settled' },
  { id: 'pc_9002', at: '2026-12-19 14:05', provider: 'dashscope', model: 'Qwen3.8-Omni-Flash', task: 'review.vlm', units: '1 短片（12.25s）', costUsd: 0.41, outbound: '短片＋抽幀', snapshot: 'Qwen3.8-Omni-Flash@2026-12', status: 'settled' },
  { id: 'pc_9003', at: '2026-12-19 13:52', provider: 'dashscope', model: 'Qwen3.8-Omni-Flash', task: 'review.vlm', units: '1 短片（預扣中）', costUsd: 0.12, outbound: '短片（EP07-05）', snapshot: 'Qwen3.8-Omni-Flash@2026-12', status: 'preauthorized' },
  { id: 'pc_9004', at: '2026-12-19 13:20', provider: 'ollama', model: 'qwen4:35b-a3b', task: 'prompt.write', units: '3,180 tokens', costUsd: 0, outbound: '無（本地）', snapshot: 'qwen4:35b-a3b@2026-12', status: 'settled' },
  { id: 'pc_9005', at: '2026-12-19 12:54', provider: 'ollama', model: 'qwen3.8:27b', task: 'storyboard.generate', units: '2,940 tokens', costUsd: 0, outbound: '無（本地）', snapshot: 'qwen3.8:27b@2026-11', status: 'settled' },
  { id: 'pc_9006', at: '2026-12-19 12:10', provider: 'ollama', model: 'qwen3.8:27b', task: 'script.generate', units: '4,210 tokens', costUsd: 0, outbound: '無（本地）', snapshot: 'qwen3.8:27b@2026-11', status: 'settled' },
  { id: 'pc_9007', at: '2026-12-19 11:48', provider: 'local', model: 'ace-step-1.5', task: 'music.generate', units: '2 首（8s / 24s）', costUsd: 0, outbound: '無（本地）', snapshot: 'ace-step-1.5@local', status: 'settled' },
  { id: 'pc_9008', at: '2026-12-19 11:30', provider: 'dashscope', model: 'qwen-plus', task: 'script.generate', units: '1 次（預扣）', costUsd: 0.0, outbound: '文字', snapshot: 'qwen-plus@2026-12', status: 'rejected' },
];

export const OUTBOUND_WHITELIST: OutboundWhitelist[] = [
  { series: 'Ollie 兒童英語系列', text: true, firstFrame: false, sampledFrames: true, shortClip: true, audioTrack: false, agentPrompt: false },
  { series: '房東姐姐有點怪', text: false, firstFrame: false, sampledFrames: false, shortClip: false, audioTrack: false, agentPrompt: false },
];

/* ── Agent 與 API ─────────────────────────────────────────── */

export const MCP_TOOLS: McpTool[] = [
  { name: 'studio_status', phase: 'MVP', scope: 'read', description: '引擎、Ollama、線上供應商、佇列與用量摘要。', returns: '{ engine, gpu, queue, reviews, budget }' },
  { name: 'list_models', phase: 'MVP', scope: 'read', description: '合併 list_providers：本地／線上模型、可用性與路由摘要。', returns: '{ local[], online[], routes[] }' },
  { name: 'next_prompt_task', phase: 'MVP', scope: 'produce', description: '原子領單，回傳分鏡、角色卡、模式、規則、lease_token 與 expected_version。', returns: '{ task, lease_token, expires_at, expected_version }' },
  { name: 'heartbeat_prompt_task', phase: 'MVP', scope: 'produce', description: '續約工單 lease，避免逾時被釋放。', returns: '{ lease_token, expires_at }' },
  { name: 'submit_prompt', phase: 'MVP', scope: 'produce', description: '提交提示詞（lease_token／expected_version／idempotency_key／來源憑證），立即校驗。', returns: '{ status, problems[] } | 409／422' },
  { name: 'get_job', phase: 'MVP', scope: 'read', description: '查詢非同步任務進度、ETA、錯誤與結果。', returns: '{ job_id, status, progress, eta_sec }' },
  { name: 'wait_for_event', phase: 'MVP', scope: 'read', description: '單次等待上限 25 秒，回傳 cursor／since；游標過期需重查快照。', returns: '{ events[], cursor }' },
  { name: 'next_review / submit_verdict', phase: 'P1', scope: 'review', description: '取得待審（含聯絡表）與繳交判定（expected_version，衝突回 409）。', returns: '{ review, contact_sheet_url }' },
  { name: 'render_shot / retake_shot', phase: 'P1', scope: 'produce', description: '提交首幀／影片生成與換種子重做。', returns: '{ job_id, dedup }' },
  { name: 'generate_music / start_dubbing', phase: 'P1', scope: 'voice', description: '音樂／音效生成與逐句配音工單（需外送白名單與預算）。', returns: '{ audio_job_id }' },
  { name: 'create_dataset_snapshot / promote_skill', phase: 'P1', scope: 'train', description: '訓練 Skill 資料集快照、評估與 promote（需 approval_request）。', returns: '{ dataset_hash, skill_version }' },
];

export const AGENT_CONNECTIONS: AgentConnection[] = [
  { id: 'agent-a', name: 'Agent A', transport: 'Streamable HTTP', state: 'connected', lastSeen: '12 秒前', tokenLabel: 'tela_agent_a_••••a1f0', note: 'Streamable HTTP：POST http://127.0.0.1:8000/mcp（Bearer token）。' },
  { id: 'agent-b', name: 'Agent B', transport: 'Streamable HTTP / REST', state: 'connected', lastSeen: '3 秒前', tokenLabel: 'tela_agent_b_••••4c2b', note: 'Bearer header；Streamable HTTP 或 REST／OpenAPI。' },
  { id: 'agent-c', name: 'Agent C', transport: 'Streamable HTTP', state: 'idle', lastSeen: '18 分鐘前', tokenLabel: 'tela_agent_c_••••9e77', note: 'YAML config → mcp_servers: 加入 endpoint 與 token。' },
  { id: 'claude-code', name: 'Claude Code / Codex', transport: 'stdio（tela-studio-mcp）', state: 'disconnected', lastSeen: '—', tokenLabel: '（未設定）', note: '不支援 MCP 時直接用 REST／OpenAPI。' },
];

export const AGENT_TOKENS: AgentToken[] = [
  { id: 'tok_agent_a', name: 'Agent A', tokenMasked: 'tela_agent_a_••••a1f0', kind: 'agent', scopes: ['read', 'produce', 'review'], seriesLimit: 'Ollie 兒童英語系列', dailyWrites: 128, dailyLimit: 500, rateLimit: '60 req/min', lastSeen: '12 秒前', state: 'active' },
  { id: 'tok_agent_b', name: 'Agent B', tokenMasked: 'tela_agent_b_••••4c2b', kind: 'agent', scopes: ['read', 'produce', 'review', 'models'], seriesLimit: '全部（Ollie + 短劇）', dailyWrites: 311, dailyLimit: 1000, rateLimit: '120 req/min', lastSeen: '3 秒前', state: 'active' },
  { id: 'tok_agent_c', name: 'Agent C', tokenMasked: 'tela_agent_c_••••9e77', kind: 'agent', scopes: ['read', 'produce'], seriesLimit: 'Ollie 兒童英語系列', dailyWrites: 0, dailyLimit: 200, rateLimit: '30 req/min', lastSeen: '18 分鐘前', state: 'active' },
  { id: 'tok_trainer', name: 'Trainer Agent（P1）', tokenMasked: 'tela_agent_trainer_••••0d55', kind: 'agent', scopes: ['read', 'train'], seriesLimit: 'Ollie 兒童英語系列', dailyWrites: 4, dailyLimit: 20, rateLimit: '10 req/min', lastSeen: '1 小時前', state: 'active' },
  { id: 'tok_admin', name: 'studio-admin（本機 admin）', tokenMasked: 'tela_admin_••••9f2c', kind: 'admin', scopes: ['read', 'produce', 'review', 'models', 'train', 'voice', 'admin'], seriesLimit: '全部', dailyWrites: 42, dailyLimit: 9999, rateLimit: '無限（僅 REST／本機）', lastSeen: '現在', state: 'active' },
];

export const EVENT_TYPES = [
  'job.queued', 'job.started', 'job.progress', 'job.done', 'job.failed', 'prompt_task.opened',
  'review.needed', 'vlm_review.done', 'episode.stage_changed', 'episode.delivered', 'engine.down',
  'model.downgraded', 'budget.exceeded', 'music.queued', 'music.done', 'music.failed', 'sfx.done',
  'voice.synthesized', 'dubbing.queued', 'dubbing.done', 'dubbing.failed', 'voice.consent_revoked',
  'approval.requested', 'approval.decided', 'training.queued', 'training.progress', 'training.done',
  'skill.promoted', 'skill.retired',
];

/* ── 訓練 Skill 工坊（P1） ───────────────────────────────── */

export const DATASETS: DatasetItem[] = [
  { id: 'ds_001', name: 'Ollie 核准首幀', source: '已核准首幀（source_review_id 已記錄）', items: 128, approvedOnly: true, negativeSamples: 14, split: 'train 90% / val 10%', manifestHash: 'sha256:9f2a41c7…e8b3', state: 'snapshot', createdAt: '2026-12-19 10:02' },
  { id: 'ds_002', name: 'Ollie 核准影片片段', source: '已核准影片（排除 pass-flagged、重做過的片）', items: 41, approvedOnly: true, negativeSamples: 6, split: 'train 85% / val 15%', manifestHash: '（尚未快照）', state: 'draft', createdAt: '2026-12-19 13:40' },
  { id: 'ds_003', name: '角色卡參考圖', source: '角色卡（Ollie / Pinch / Stella）', items: 15, approvedOnly: true, negativeSamples: 0, split: 'train 100%', manifestHash: 'sha256:4c2b77a1…09de', state: 'exported', createdAt: '2026-12-18 17:15' },
];

export const TRAINERS: TrainerAdapter[] = [
  { id: 'ai-toolkit', name: 'ai-toolkit 1.3.0', target: 'Qwen Image 2.1 首幀 LoRA', version: '1.3.0 / commit 7c4e2a', checksum: 'sha256:1a2b…9f01', vramNote: '首選起步：RTX 6000D 83.6GB 可跑', state: 'available', recommended: true },
  { id: 'miles-diffusion', name: 'miles-diffusion（H3-Base FL2VA LoRA SFT）', target: 'H3 影片 LoRA', version: '官方配方 / commit 4d90c1', checksum: 'sha256:77aa…3c12', vramNote: 'BF16 約 144GB → 需 QLoRA／offload／外部 GPU', state: 'needs_offload', recommended: false },
  { id: 'musubi-tuner', name: 'musubi-tuner', target: 'H3 影片 LoRA', version: '0.9.2', checksum: 'sha256:55e0…7a44', vramNote: '備選 adapter；待 M0 驗證', state: 'available', recommended: false },
  { id: 'unsloth', name: 'Unsloth（MiniMax-H3 video LoRA）', target: 'H3 影片 LoRA', version: '2026.12', checksum: 'sha256:0f11…d9b2', vramNote: '需 96GB 或 QLoRA offload；本機先做資料集與評估', state: 'blocked', recommended: false },
];

export const TRAINING_JOBS: TrainingJob[] = [
  { id: 'trj_201', skill: 'skill-ollie-style', trainer: 'ai-toolkit 1.3.0', status: 'running', progress: 72, epoch: 4, epochs: 6, loss: 0.0412, lr: '1e-4', checkpoint: 'step-0120', resume: true, gpuMode: 'exclusive', datasetHash: 'sha256:9f2a41c7…e8b3' },
  { id: 'trj_200', skill: 'skill-ollie-style', trainer: 'ai-toolkit 1.3.0', status: 'cancelled', progress: 12, epoch: 1, epochs: 6, loss: 0.187, lr: '1e-4', checkpoint: 'step-0040', resume: true, gpuMode: 'exclusive', datasetHash: 'sha256:9f2a41c7…e8b3' },
  { id: 'trj_198', skill: 'skill-ollie-pinch', trainer: 'miles-diffusion（H3 FL2VA）', status: 'failed', progress: 38, epoch: 2, epochs: 5, loss: 0.092, lr: '5e-5', checkpoint: 'step-0080', resume: false, gpuMode: 'exclusive', datasetHash: 'sha256:4c2b77a1…09de', note: 'VRAM OOM：需 QLoRA／offload 或改外部 GPU' },
];

export const SKILL_VERSIONS: SkillVersion[] = [
  { id: 'skill_01', name: 'skill-ollie-style', version: '0.3.0', triggerWord: '3dsrx_ollie', triggerConflict: false, recommendedStrength: '0.65–0.8', compatibleEngine: 'tela 0.5.20（abi v5）', evalScore: '82.5%（留出集） vs 基準 74.0%', baselineScore: '74.0%', state: 'candidate', knownFailures: ['全遠景時角色比例偏小', '黃色貝殼與角色色相混淆'], baked: false },
  { id: 'skill_02', name: 'skill-ollie-style', version: '0.2.0', triggerWord: '3dsrx', triggerConflict: true, recommendedStrength: '0.6–0.7', compatibleEngine: 'tela 0.5.20（abi v5）', evalScore: '76.1%（留出集） vs 基準 74.0%', baselineScore: '74.0%', state: 'retired', knownFailures: ['trigger_word 與既有 3dsrx 衝突'], baked: false },
  { id: 'skill_03', name: 'ollie-firstframe-qwen', version: '1.0.0', triggerWord: 'olliefr', triggerConflict: false, recommendedStrength: '0.75', compatibleEngine: 'tela 0.5.20（abi v5）', evalScore: '88.2%（Ollie QA 盲審） vs 基準 79.4%', baselineScore: '79.4%', state: 'promoted', knownFailures: ['雨天場景偶爾出現多餘雨滴'], baked: true },
];

/* ── 設定 ─────────────────────────────────────────────────── */

export const PATH_SETTINGS: PathSetting[] = [
  { key: 'root', path: 'D:\\TelaStudio', note: '本專案唯一開發與執行根目錄（不使用 C:）', usage: '剩餘 1.86 TB', state: 'ok' },
  { key: 'app', path: 'D:\\TelaStudio\\app', note: '原始碼（本 repo 部署位置）', usage: '—', state: 'ok' },
  { key: 'studio.db', path: 'D:\\TelaStudio\\studio.db', note: 'SQLite（WAL、單一寫入者、busy_timeout）', usage: '412 MB', state: 'ok' },
  { key: 'projects', path: 'D:\\TelaStudio\\projects', note: '系列／集數專案與生成版本', usage: '318 GB', state: 'ok' },
  { key: 'library', path: 'D:\\TelaStudio\\library', note: 'music／voices／characters／scenes', usage: '96 GB', state: 'ok' },
  { key: 'models', path: 'D:\\TelaStudio\\models', note: 'H3 檢查點、LoRA、Ollama、ACE-Step、TTS', usage: '1.02 TB', state: 'ok' },
  { key: 'tools', path: 'D:\\TelaStudio\\tools', note: 'tela／ffmpeg／venv／node（版本鎖定）', usage: '8.4 GB', state: 'ok' },
  { key: 'secrets', path: 'D:\\TelaStudio\\secrets', note: 'API 金鑰（ACL 限制，不進 DB／log）', usage: '—', state: 'ok' },
  { key: 'cache', path: 'D:\\TelaStudio\\cache', note: 'HF／TORCH／CUDA／TRITON／pip／npm 快取', usage: '226 GB', state: 'ok' },
  { key: 'archive', path: 'E:\\TelaStudioArchive', note: '可選歸檔舊版素材（非 C:）', usage: '剩餘 14.5 TB', state: 'ok' },
  { key: 'backup', path: 'D:\\TelaStudioBackup', note: '每日備份 DB 與關鍵 metadata（非 C:）', usage: '剩餘 11.2 TB', state: 'ok' },
  { key: 'c-drive', path: 'C:\\（禁止寫入）', note: '只保留 OS 與既有系統；OS pagefile／崩潰傾印除外', usage: '守衛啟用中', state: 'ok' },
];

export const ENV_GUARD_ITEMS: EnvGuardItem[] = [
  { name: 'TMP / TEMP', value: 'D:\\TelaStudio\\temp', purpose: '暫存檔不落 C:' },
  { name: 'HF_HOME', value: 'D:\\TelaStudio\\cache\\huggingface', purpose: '模型快取' },
  { name: 'TORCH_HOME', value: 'D:\\TelaStudio\\cache\\torch', purpose: 'PyTorch 權重快取' },
  { name: 'CUDA_CACHE_PATH', value: 'D:\\TelaStudio\\cache\\cuda', purpose: 'CUDA JIT 快取' },
  { name: 'TRITON_CACHE_DIR', value: 'D:\\TelaStudio\\cache\\triton', purpose: 'Triton 編譯快取' },
  { name: 'PYTHONPYCACHEPREFIX', value: 'D:\\TelaStudio\\cache\\pycache', purpose: 'Python 位元碼快取' },
  { name: 'PIP_CACHE_DIR', value: 'D:\\TelaStudio\\cache\\pip', purpose: 'pip 快取' },
  { name: 'npm_config_cache', value: 'D:\\TelaStudio\\cache\\npm', purpose: 'npm 快取' },
  { name: 'OLLAMA_MODELS', value: 'D:\\TelaStudio\\models\\ollama', purpose: 'Ollama 模型' },
  { name: 'H3_MODELS', value: 'D:\\TelaStudio\\models\\h3', purpose: 'tela H3 模型' },
  { name: 'H3_CACHE', value: 'D:\\TelaStudio\\cache\\h3', purpose: 'tela 編譯／張量快取' },
  { name: 'TELA_OUTPUT_DIR', value: 'D:\\TelaStudio\\projects\\_renders', purpose: '生成輸出（先暫存再原子改名）' },
];

export const BACKUP_STATUS: BackupStatus = {
  lastBackupAt: '2026-12-19 03:30',
  target: 'D:\\TelaStudioBackup',
  size: '1.42 GB（DB + metadata + 關鍵設定）',
  restoreVerified: true,
  schedule: '每日 03:30（含還原驗證腳本）',
};

export const AUDIO_DEFAULT_POLICY: AudioPolicy = 'native';

/* ── 衍生查詢（純函式） ──────────────────────────────────── */

export function findSeries(id: string): Series {
  return SERIES_LIST.find((s) => s.id === id) ?? SERIES_LIST[0];
}

export function episodesWithProgress(series: Series): EpisodeSummary[] {
  return series.episodes;
}

export function beatsForShot(shotId: string): Beat[] {
  return EP07_BEATS.filter((b) => b.shotId === shotId);
}

export function stageProgress(stages: EpisodeStage[]): number {
  return Math.round((stages.filter((s) => s.state === 'done').length / stages.length) * 100);
}
