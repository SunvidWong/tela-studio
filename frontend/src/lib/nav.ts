import type { Priority } from './types';

export type RouteId =
  | 'overview'
  | 'series'
  | 'script'
  | 'episode'
  | 'prompts'
  | 'jobs'
  | 'review'
  | 'timeline'
  | 'music'
  | 'voice'
  | 'image'
  | 'face-swap'
  | 'comfyui-video'
  | 'assets'
  | 'models'
  | 'agent-api'
  | 'training'
  | 'settings';

export interface NavItem {
  id: RouteId;
  index: number;
  label: string;
  icon: string;
  group: string;
  hint: string;
  priority?: Priority | 'P0-上線';
}

export const NAV_GROUPS = ['製作流程', '生成與審核', '音樂與聲音', '模型與資源', '平台與治理'] as const;

export const NAV_ITEMS: NavItem[] = [
  { id: 'overview', index: 1, label: '總覽', icon: '◎', group: '製作流程', hint: 'GPU／gpu_lease、佇列、待審、待審批、C: 掃描告警' },
  { id: 'series', index: 2, label: '系列', icon: '▤', group: '製作流程', hint: '系列清單、集數 10 階段進度、audio_policy' },
  { id: 'script', index: 3, label: '劇本與分鏡', icon: '✎', group: '製作流程', hint: '劇本編輯、分鏡表（段×拍）、規則校驗、版本 diff' },
  { id: 'episode', index: 4, label: '集數詳情', icon: '▦', group: '製作流程', hint: '分鏡×首幀／影片／提示詞／審核狀態、tracks[]' },
  { id: 'prompts', index: 5, label: '提示詞工坊', icon: '⌘', group: '製作流程', hint: '工單 lease、三段式編輯器、校驗、source nonce 簽名' },
  { id: 'jobs', index: 6, label: '生成任務', icon: '▶', group: '生成與審核', hint: '任務列表、進度／ETA、取消／插隊／parked' },
  { id: 'review', index: 7, label: '審核中心', icon: '✓', group: '生成與審核', hint: '待審佇列、Q0–Q3＋Q1a、VLM 影子預審、鍵盤判定' },
  { id: 'timeline', index: 8, label: '剪輯時間線', icon: '▬', group: '生成與審核', hint: '片段列、tracks lanes、trim／淡化／接點試播／ducking' },
  { id: 'music', index: 9, label: '音樂與音效', icon: '♪', group: '音樂與聲音', priority: 'P0-上線', hint: '配樂／音效生成表單、候選試聽、音樂庫授權狀態' },
  { id: 'voice', index: 10, label: '配音與聲音', icon: '◍', group: '音樂與聲音', priority: 'P0-上線', hint: '角色聲音卡同意狀態、逐句時間窗、±8% time-stretch' },
  { id: 'image', index: 16, label: '生圖', icon: '▣', group: '生成與審核', hint: '本地 ComfyUI：Krea2 白玉 AIO 文生圖、LoRA／seed／SeedVR2 放大／後期' },
  { id: 'face-swap', index: 17, label: '影片換臉 / 換人', icon: '◉', group: '生成與審核', hint: '本地 ComfyUI H3 FaceRefine：修臉／換臉、自動分鏡、逐鏡進度、對比與 QA；換人 501 預留' },
  { id: 'comfyui-video', index: 18, label: 'ComfyUI 視頻', icon: '▷', group: '生成與審核', hint: '本地 ComfyUI SingularityV3：TimelinePlanner 分段＋SelfLift、GPU lease、mp4／縮圖／歷史' },
  { id: 'assets', index: 11, label: '資產庫', icon: '❖', group: '模型與資源', hint: '角色／場景／LoRA／檢查點／配樂' },
  { id: 'models', index: 12, label: '模型與路由', icon: '⇄', group: '模型與資源', hint: '本地 Ollama、線上 provider、per-task route、local_only、預算' },
  { id: 'agent-api', index: 13, label: 'Agent 與 API', icon: '⚙', group: '平台與治理', hint: 'MCP 7 工具、token/scopes、審批佇列、OpenAPI/SSE' },
  { id: 'training', index: 14, label: '訓練 Skill 工坊', icon: '✦', group: '平台與治理', priority: 'P1', hint: '資料集／manifest、trainer、訓練 job、eval/A-B、promote' },
  { id: 'settings', index: 15, label: '設定', icon: '⚒', group: '平台與治理', hint: '路徑 D:\\TelaStudio、env／C: 守衛、音訊政策、備份、授權' },
];

export interface PageProps {
  onNavigate: (route: RouteId) => void;
}

export function routeLabel(id: RouteId): string {
  return NAV_ITEMS.find((n) => n.id === id)?.label ?? '總覽';
}

export function isRouteId(value: string): value is RouteId {
  return NAV_ITEMS.some((n) => n.id === value);
}
