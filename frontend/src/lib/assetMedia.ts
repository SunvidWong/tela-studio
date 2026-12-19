import type { AssetOut } from './backendTypes';

export type AssetMediaKind = 'image' | 'video' | 'audio' | 'text' | 'binary';

const TEXT_EXTENSIONS = new Set(['srt', 'ass', 'txt', 'json', 'edl', 'fcpxml', 'xml', 'csv', 'md']);
const IMAGE_EXTENSIONS = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp', 'svg']);
const VIDEO_EXTENSIONS = new Set(['mp4', 'mov', 'webm', 'mkv', 'm4v']);
const AUDIO_EXTENSIONS = new Set(['wav', 'mp3', 'm4a', 'flac', 'ogg', 'aac']);

export function assetExtension(asset: AssetOut): string {
  const raw = asset.path ?? '';
  const clean = raw.split(/[?#]/)[0] ?? '';
  const idx = clean.lastIndexOf('.');
  return idx >= 0 ? clean.slice(idx + 1).toLowerCase() : '';
}

function tokensOf(asset: AssetOut): string {
  return [
    asset.kind,
    asset.type,
    asset.asset_type,
    asset.render_type,
    asset.artifact_kind,
  ]
    .filter((value): value is string => typeof value === 'string' && value.trim().length > 0)
    .join(' ')
    .toLowerCase();
}

/**
 * 依後端 asset view 的 kind／type／artifact_kind／render_type 與副檔名推測預覽方式。
 * 這是 UI 端的保守推測（後端沒有獨立的 MIME 欄位）；content 端點實際 type 以回應
 * Content-Type 為準。
 */
export function assetMediaKind(asset: AssetOut): AssetMediaKind {
  const ext = assetExtension(asset);
  const tokens = tokensOf(asset);

  if (asset.kind === 'audio_asset' || tokens.includes('voice') || tokens.includes('music') || tokens.includes('sfx') || tokens.includes('dubbing') || tokens.includes('lipsync')) {
    // voice_profile 的內容通常是參考音檔；audio_asset 都是音訊。
    if (asset.kind === 'voice_profile' || asset.kind === 'audio_asset') return 'audio';
  }
  if (asset.kind === 'render') {
    if (asset.type === 'first_frame') return 'image';
    if (VIDEO_EXTENSIONS.has(ext)) return 'video';
    if (IMAGE_EXTENSIONS.has(ext)) return 'image';
    if (asset.type === 'video') return 'video';
  }
  if (AUDIO_EXTENSIONS.has(ext)) return 'audio';
  if (VIDEO_EXTENSIONS.has(ext)) return 'video';
  if (IMAGE_EXTENSIONS.has(ext)) return 'image';
  if (TEXT_EXTENSIONS.has(ext)) return 'text';
  if (tokens.includes('first_frame') || tokens.includes('image') || tokens.includes('frame') || tokens.includes('thumbnail')) return 'image';
  return 'binary';
}

export function assetTypeLabel(asset: AssetOut): string {
  const type = asset.type ?? asset.artifact_kind ?? asset.render_type ?? '';
  return type ? `${asset.kind} · ${type}` : asset.kind;
}

export function assetDisplayName(asset: AssetOut): string {
  if (asset.name) return asset.name;
  if (asset.prompt) return asset.prompt;
  return asset.id;
}

export const PLACEHOLDER_SVG_MARKUP = `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180" viewBox="0 0 320 180" role="img" aria-label="Tela Studio asset placeholder"><rect width="320" height="180" fill="#111827"/><rect x="8" y="8" width="304" height="164" rx="12" fill="#1f2937" stroke="#374151"/><circle cx="128" cy="64" r="10" fill="#6b7280"/><path d="M126 116l24-30 18 22 12-14 24 30z" fill="#4b5563"/><text x="160" y="152" font-family="sans-serif" font-size="12" fill="#9ca3af" text-anchor="middle">TELA ASSET</text></svg>`;
