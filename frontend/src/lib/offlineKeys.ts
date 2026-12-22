/**
 * Token-scoped offline storage / service-worker cache helpers.
 *
 * Kept dependency-free so both `api.ts` (token store) and `offline.ts`
 * (review cache / pending verdicts) can import it without a module cycle.
 */

export const OFFLINE_KEY_PREFIX = 'tela-offline-v2:';
export const OFFLINE_PENDING_EVENT = 'tela-offline-pending-changed';
const LEGACY_OFFLINE_KEYS = ['tela-offline-review-queue-v1', 'tela-offline-pending-verdicts-v1'];
const API_CACHE_PREFIX = 'tela-api-';

function hex8(value: number): string {
  return (value >>> 0).toString(16).padStart(8, '0');
}

/**
 * Stable, non-reversible namespace fingerprint for a bearer token.
 *
 * Mirrors the synchronous hash in `public/sw.js` so localStorage namespaces
 * and Cache Storage bucket names use the same token fingerprint without ever
 * writing the raw token into a key or cache name. It is an isolation hash,
 * not a credential hash; the raw token is still required for the Authorization
 * header.
 */
export function tokenFingerprint(raw: string | null | undefined): string | null {
  const text = String(raw ?? '')
    .replace(/^Bearer\s+/i, '')
    .trim();
  if (!text) return null;
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let index = 0; index < text.length; index += 1) {
    const code = text.charCodeAt(index);
    h1 ^= code;
    h1 = Math.imul(h1, 0x01000193);
    h2 ^= code;
    h2 = Math.imul(h2, 0x85ebca6b);
  }
  return `${hex8(h1)}${hex8(h2)}`;
}

function storageAvailable(): boolean {
  try {
    return typeof window !== 'undefined' && typeof window.localStorage !== 'undefined';
  } catch {
    return false;
  }
}

export function offlineNamespace(token: string | null | undefined): string | null {
  const fp = tokenFingerprint(token);
  return fp ? `${OFFLINE_KEY_PREFIX}${fp}` : null;
}

export function reviewQueueStorageKey(token: string | null | undefined): string | null {
  const ns = offlineNamespace(token);
  return ns ? `${ns}:review-queue` : null;
}

export function pendingVerdictsStorageKey(token: string | null | undefined): string | null {
  const ns = offlineNamespace(token);
  return ns ? `${ns}:pending-verdicts` : null;
}

export function cleanupLegacyOfflineStorage(): void {
  if (!storageAvailable()) return;
  try {
    for (const key of LEGACY_OFFLINE_KEYS) {
      window.localStorage.removeItem(key);
    }
  } catch {
    /* ignore */
  }
}

export function notifyOfflinePendingChanged(): void {
  if (typeof window === 'undefined') return;
  try {
    window.dispatchEvent(new Event(OFFLINE_PENDING_EVENT));
  } catch {
    /* ignore */
  }
}

/** Remove every token-scoped offline queue/pending key (used on logout/token change). */
export function clearAllOfflineStorage(): void {
  if (!storageAvailable()) return;
  try {
    const doomed: string[] = [...LEGACY_OFFLINE_KEYS];
    for (let index = 0; index < window.localStorage.length; index += 1) {
      const key = window.localStorage.key(index);
      if (key && key.startsWith(OFFLINE_KEY_PREFIX)) doomed.push(key);
    }
    for (const key of doomed) window.localStorage.removeItem(key);
  } catch {
    /* ignore */
  }
  notifyOfflinePendingChanged();
}

/** Ask the production service worker to delete every `tela-api-*` cache bucket. */
export function clearServiceWorkerApiCaches(): void {
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return;
  const message = { type: 'CLEAR_API_CACHE' };
  try {
    const send = (registration?: ServiceWorkerRegistration | null) => {
      registration?.active?.postMessage(message);
    };
    if (navigator.serviceWorker.controller) {
      navigator.serviceWorker.controller.postMessage(message);
    }
    navigator.serviceWorker.ready.then(send).catch(() => undefined);
  } catch {
    /* service worker unavailable: nothing to clear */
  }
}

export { API_CACHE_PREFIX };
