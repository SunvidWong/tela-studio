/**
 * Object URL 生命週期管理（只用 fetch + Authorization 取得的 Blob 建立 blob: URL）。
 *
 * - token 永不放入 URL；URL 只會是 blob:... 或由 assetBlobPath() 產生的同源路徑。
 * - 每個 key 只保留一個 URL，覆寫或 release 時一定呼叫 revokeObjectURL，避免洩漏。
 * - env 可注入，方便在 Node／smoke 測試中驗證 create/revoke 次數。
 */

export interface BlobUrlEnv {
  createObjectURL?: (blob: Blob) => string;
  revokeObjectURL?: (url: string) => void;
}

export function browserBlobUrlEnv(): BlobUrlEnv {
  try {
    if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
      return {
        createObjectURL: (blob) => URL.createObjectURL(blob),
        revokeObjectURL: (url) => URL.revokeObjectURL(url),
      };
    }
  } catch {
    /* 環境不支援時回傳空 env（呼叫端 fallback placeholder） */
  }
  return {};
}

export function createBlobUrl(blob: Blob, env: BlobUrlEnv = browserBlobUrlEnv()): string | null {
  if (!env.createObjectURL) return null;
  try {
    return env.createObjectURL(blob);
  } catch {
    return null;
  }
}

export function revokeBlobUrl(url: string | null | undefined, env: BlobUrlEnv = browserBlobUrlEnv()): void {
  if (!url || !env.revokeObjectURL) return;
  try {
    env.revokeObjectURL(url);
  } catch {
    /* 忽略重複撤銷／已釋放 URL */
  }
}

export class BlobUrlRegistry {
  private urls = new Map<string, string>();
  private env: BlobUrlEnv;

  constructor(env: BlobUrlEnv = browserBlobUrlEnv()) {
    this.env = env;
  }

  get(key: string): string | null {
    return this.urls.get(key) ?? null;
  }

  get activeCount(): number {
    return this.urls.size;
  }

  /** 設定 key 的 Blob URL；同一 key 舊 URL 會先釋放。建立失敗回 null。 */
  set(key: string, blob: Blob): string | null {
    this.release(key);
    const url = createBlobUrl(blob, this.env);
    if (url) this.urls.set(key, url);
    return url;
  }

  release(key: string): void {
    const url = this.urls.get(key);
    if (url === undefined) return;
    this.urls.delete(key);
    revokeBlobUrl(url, this.env);
  }

  releaseAll(): void {
    for (const key of Array.from(this.urls.keys())) this.release(key);
  }
}
