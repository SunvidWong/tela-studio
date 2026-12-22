import { useCallback, useEffect, useState } from 'react';
import type { ReviewRecordOut, ReviewVerdict, VerdictBody } from './backendTypes';

export const REVIEW_QUEUE_CACHE_STORAGE_KEY = 'tela-offline-review-queue-v1';
export const PENDING_VERDICTS_STORAGE_KEY = 'tela-offline-pending-verdicts-v1';
const PENDING_EVENT = 'tela-offline-pending-changed';

export interface ReviewQueueCacheEntry {
  savedAt: string;
  records: ReviewRecordOut[];
}

interface ReviewQueueCache {
  entries: Record<string, ReviewQueueCacheEntry>;
  latestKey: string | null;
}

export interface ReviewQueueCacheHit extends ReviewQueueCacheEntry {
  exact: boolean;
}

export interface PendingVerdict {
  id: string;
  review_id: string;
  verdict: ReviewVerdict;
  payload: VerdictBody;
  idempotency_key: string;
  created_at: string;
  status: 'pending' | 'failed';
  error?: string | null;
}

function storageAvailable(): boolean {
  return typeof window !== 'undefined' && typeof window.localStorage !== 'undefined';
}

export function isBrowserOnline(): boolean {
  if (typeof navigator === 'undefined') return true;
  return navigator.onLine !== false;
}

export function isNetworkLikeError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false;
  const kind = (error as { kind?: unknown }).kind;
  return kind === 'network' || kind === 'timeout';
}

export function reviewQueueCacheKey(filters: {
  status?: string;
  gate?: string;
  subject_type?: string;
}): string {
  return JSON.stringify({
    status: filters.status ?? '',
    gate: filters.gate ?? '',
    subject_type: filters.subject_type ?? '',
  });
}

function readQueueCache(): ReviewQueueCache {
  if (!storageAvailable()) return { entries: {}, latestKey: null };
  try {
    const raw = window.localStorage.getItem(REVIEW_QUEUE_CACHE_STORAGE_KEY);
    if (!raw) return { entries: {}, latestKey: null };
    const parsed = JSON.parse(raw) as Partial<ReviewQueueCache>;
    if (!parsed || typeof parsed !== 'object' || typeof parsed.entries !== 'object' || parsed.entries === null) {
      return { entries: {}, latestKey: null };
    }
    return {
      entries: parsed.entries as Record<string, ReviewQueueCacheEntry>,
      latestKey: typeof parsed.latestKey === 'string' ? parsed.latestKey : null,
    };
  } catch {
    return { entries: {}, latestKey: null };
  }
}

function writeQueueCache(cache: ReviewQueueCache): void {
  if (!storageAvailable()) return;
  try {
    window.localStorage.setItem(REVIEW_QUEUE_CACHE_STORAGE_KEY, JSON.stringify(cache));
  } catch {
    /* quota or private mode: offline cache is best effort */
  }
}

export function writeReviewQueueCache(key: string, records: ReviewRecordOut[]): ReviewQueueCacheEntry {
  const entry: ReviewQueueCacheEntry = { savedAt: new Date().toISOString(), records };
  const cache = readQueueCache();
  cache.entries[key] = entry;
  cache.entries.__latest__ = entry;
  cache.latestKey = key;
  // Keep the cache bounded to the most recent 12 filter combinations.
  const keys = Object.keys(cache.entries).filter((item) => item !== '__latest__');
  if (keys.length > 12) {
    const sorted = keys
      .map((item) => ({ item, savedAt: cache.entries[item]?.savedAt ?? '' }))
      .sort((a, b) => b.savedAt.localeCompare(a.savedAt));
    for (const { item } of sorted.slice(12)) {
      delete cache.entries[item];
    }
  }
  writeQueueCache(cache);
  return entry;
}

export function readReviewQueueCache(key: string): ReviewQueueCacheHit | null {
  const cache = readQueueCache();
  const exact = cache.entries[key];
  if (exact) return { ...exact, exact: true };
  const fallbackKey = cache.latestKey ?? '__latest__';
  const fallback = cache.entries[fallbackKey] ?? cache.entries.__latest__;
  if (fallback) return { ...fallback, exact: false };
  return null;
}

export function readPendingVerdicts(): PendingVerdict[] {
  if (!storageAvailable()) return [];
  try {
    const raw = window.localStorage.getItem(PENDING_VERDICTS_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (item): item is PendingVerdict =>
        Boolean(item) && typeof item === 'object' && typeof item.id === 'string' && typeof item.review_id === 'string',
    );
  } catch {
    return [];
  }
}

export function writePendingVerdicts(list: PendingVerdict[]): void {
  if (storageAvailable()) {
    try {
      window.localStorage.setItem(PENDING_VERDICTS_STORAGE_KEY, JSON.stringify(list));
    } catch {
      /* best effort */
    }
  }
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event(PENDING_EVENT));
  }
}

let pendingCounter = 0;

export function newPendingVerdictId(): string {
  pendingCounter += 1;
  return `pend_${Date.now().toString(36)}_${pendingCounter}`;
}

export function newOfflineIdempotencyKey(reviewId: string): string {
  pendingCounter += 1;
  return `offline-${reviewId}-${Date.now().toString(36)}-${pendingCounter}`;
}

export function useOnlineStatus(): boolean {
  const [online, setOnline] = useState<boolean>(() => isBrowserOnline());
  useEffect(() => {
    const onOnline = () => setOnline(true);
    const onOffline = () => setOnline(false);
    window.addEventListener('online', onOnline);
    window.addEventListener('offline', onOffline);
    setOnline(isBrowserOnline());
    return () => {
      window.removeEventListener('online', onOnline);
      window.removeEventListener('offline', onOffline);
    };
  }, []);
  return online;
}

export function usePendingVerdictCount(): { count: number; refresh: () => void } {
  const [count, setCount] = useState<number>(() => readPendingVerdicts().length);
  const refresh = useCallback(() => setCount(readPendingVerdicts().length), []);
  useEffect(() => {
    const onChange = () => setCount(readPendingVerdicts().length);
    const onStorage = (event: StorageEvent) => {
      if (!event.key || event.key === PENDING_VERDICTS_STORAGE_KEY) onChange();
    };
    window.addEventListener(PENDING_EVENT, onChange);
    window.addEventListener('storage', onStorage);
    window.addEventListener('online', onChange);
    window.addEventListener('offline', onChange);
    return () => {
      window.removeEventListener(PENDING_EVENT, onChange);
      window.removeEventListener('storage', onStorage);
      window.removeEventListener('online', onChange);
      window.removeEventListener('offline', onChange);
    };
  }, []);
  return { count, refresh };
}
