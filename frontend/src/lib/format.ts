export function formatMicroUsd(micro: number | null | undefined): string {
  if (micro === null || micro === undefined) return '—';
  return `$${(micro / 1_000_000).toFixed(2)}`;
}

export function formatEpochSeconds(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '—';
  try {
    return new Date(seconds * 1000).toLocaleString('zh-TW', { hour12: false });
  } catch {
    return String(seconds);
  }
}

export function formatCountdown(expiresAt: number | null | undefined): string {
  if (expiresAt === null || expiresAt === undefined || !Number.isFinite(expiresAt)) return '—';
  const remaining = Math.max(0, Math.round(expiresAt - Date.now() / 1000));
  const m = Math.floor(remaining / 60);
  const s = remaining % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

export function formatTimestamp(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—';
  // 後端 api_key.last_used_at 是 SQLite REAL（Unix epoch 秒），其他時間欄位多是 ISO 字串。
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return '—';
    try {
      return new Date(value * 1000).toLocaleString('zh-TW', { hour12: false });
    } catch {
      return String(value);
    }
  }
  const text = String(value);
  return text.replace('T', ' ').replace(/\.000Z$/, 'Z');
}

export function truncateText(value: string | null | undefined, max = 80): string {
  if (!value) return '—';
  if (value.length <= max) return value;
  return `${value.slice(0, max)}…`;
}

export function prettyJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function parseLines(value: string): string[] {
  return value
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export function parseCommaList(value: string): string[] {
  return value
    .split(/[,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

export function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  if (value < 1024) return `${value} B`;
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KiB`;
  if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(2)} MiB`;
  if (value < 1024 ** 4) return `${(value / 1024 ** 3).toFixed(2)} GiB`;
  return `${(value / 1024 ** 4).toFixed(2)} TiB`;
}
