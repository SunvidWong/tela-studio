import { useCallback, useEffect, useMemo, useRef, useState, type DependencyList } from 'react';
import { ApiError, api, subscribeToken, tokenSummary, type TokenSummary } from './api';
import type { SystemPrincipalOut } from './backendTypes';

export interface LiveResource<T> {
  data: T | null;
  loading: boolean;
  error: Error | null;
  reload: () => void;
}

/**
 * Live 頁面的資料載入 hook：loading／error／reload；保留上一次成功資料直到新資料回來。
 * 只在 live 元件內使用（initial render 為 loading，SSR 不會發請求）。
 */
export function useLiveResource<T>(
  loader: () => Promise<T>,
  deps: DependencyList,
  enabled = true,
): LiveResource<T> {
  const [state, setState] = useState<{ data: T | null; loading: boolean; error: Error | null }>({
    data: null,
    loading: enabled,
    error: null,
  });
  const [tick, setTick] = useState(0);
  const loaderRef = useRef(loader);
  loaderRef.current = loader;

  useEffect(() => {
    if (!enabled) {
      setState({ data: null, loading: false, error: null });
      return;
    }
    let cancelled = false;
    setState((prev) => ({ data: prev.data, loading: true, error: null }));
    Promise.resolve()
      .then(() => loaderRef.current())
      .then((data) => {
        if (!cancelled) setState({ data, loading: false, error: null });
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setState((prev) => ({
            data: prev.data,
            loading: false,
            error: error instanceof Error ? error : new Error(String(error)),
          }));
        }
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, tick, ...deps]);

  const reload = useCallback(() => setTick((value) => value + 1), []);
  return { ...state, reload };
}

export interface ActionState {
  pending: boolean;
  error: Error | null;
  clearError: () => void;
}

export function useAction() {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<Error | null>(null);

  const run = useCallback(async <T,>(fn: () => Promise<T>): Promise<T | undefined> => {
    setPending(true);
    setError(null);
    try {
      return await fn();
    } catch (err) {
      setError(err instanceof Error ? err : new Error(String(err)));
      return undefined;
    } finally {
      setPending(false);
    }
  }, []);

  const clearError = useCallback(() => setError(null), []);
  return { pending, error, run, clearError } satisfies ActionState & {
    run: <T>(fn: () => Promise<T>) => Promise<T | undefined>;
  };
}

export function useApiTokenSummary(): TokenSummary {
  const [revision, setRevision] = useState(0);
  useEffect(() => subscribeToken(() => setRevision((value) => value + 1)), []);
  return useMemo(() => {
    void revision;
    return tokenSummary();
  }, [revision]);
}

/** 每 N 毫秒呼叫 callback（僅在 enabled 時）；用於任務列表／總覽的自動重新整理。 */
export function useAutoRefresh(callback: () => void, intervalMs: number, enabled: boolean): void {
  const ref = useRef(callback);
  ref.current = callback;
  useEffect(() => {
    if (!enabled || intervalMs <= 0) return;
    const id = setInterval(() => ref.current(), intervalMs);
    return () => clearInterval(id);
  }, [enabled, intervalMs]);
}

export interface PrincipalState {
  resource: LiveResource<SystemPrincipalOut>;
  principal: SystemPrincipalOut | null;
  loading: boolean;
  error: Error | null;
  isAdmin: boolean;
  /** GET /system/principal 回 403（例如最小權限的 review／train／produce token 沒有 read scope）時為 true。 */
  permissionUnknown: boolean;
  hasScope: (scope: string) => boolean;
}

/** Live 頁面共用：GET /system/principal 取目前 token 的 scope／admin（供隱藏受限操作；後端仍會把關）。 */
export function usePrincipal(enabled = true): PrincipalState {
  const resource = useLiveResource(() => api.systemPrincipal(), [], enabled);
  const principal = resource.data;
  const scopes = useMemo(() => new Set(principal?.scopes ?? []), [principal]);
  const isAdmin = Boolean(principal?.admin);
  const permissionUnknown = Boolean(
    !principal &&
      !resource.loading &&
      resource.error instanceof ApiError &&
      resource.error.status === 403,
  );
  return {
    resource,
    principal,
    loading: resource.loading,
    error: resource.error,
    isAdmin,
    permissionUnknown,
    hasScope: (scope: string) => permissionUnknown || isAdmin || scopes.has(scope),
  };
}
