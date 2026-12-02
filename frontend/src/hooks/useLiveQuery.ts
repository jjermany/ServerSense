import { useCallback, useEffect, useState, type SetStateAction } from "react";
import { api } from "../api";

export const LIVE_REFRESH_INTERVAL_MS = 5_000;
export const DOCKER_REFRESH_INTERVAL_MS = 15_000;
export const SLOW_REFRESH_INTERVAL_MS = 60_000;

const MAX_CACHE_ENTRIES = 50;
type CacheEntry = { data: unknown; updatedAt: number };
const liveDataCache = new Map<string, CacheEntry>();

export function clearLiveQueryCache() {
  liveDataCache.clear();
}

function cacheLiveData<T>(path: string, data: T, updatedAt: number) {
  liveDataCache.delete(path);
  liveDataCache.set(path, { data, updatedAt });
  if (liveDataCache.size > MAX_CACHE_ENTRIES) {
    const oldest = liveDataCache.keys().next().value;
    if (oldest !== undefined) liveDataCache.delete(oldest);
  }
}

/**
 * Poll a read-only API path while the page is visible.
 *
 * `error` is reported only while no data exists (the first load failed).
 * Once data exists, a failed refresh keeps the last data visible and sets
 * `stale`; `lastUpdatedAt` is when that data was fetched (epoch ms).
 */
export function useLiveQuery<T>(
  path: string,
  intervalMs = LIVE_REFRESH_INTERVAL_MS,
) {
  const [data, setData] = useState<T | undefined>(
    () => liveDataCache.get(path)?.data as T | undefined,
  );
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | undefined>(
    () => liveDataCache.get(path)?.updatedAt,
  );
  const [stale, setStale] = useState(false);
  const [error, setError] = useState("");
  const [currentPath, setCurrentPath] = useState(path);
  if (currentPath !== path) {
    // Never show data or an error that belongs to the previous path.
    const cached = liveDataCache.get(path);
    setCurrentPath(path);
    setData(cached?.data as T | undefined);
    setLastUpdatedAt(cached?.updatedAt);
    setStale(false);
    setError("");
  }
  const [refreshVersion, setRefreshVersion] = useState(0);
  const refresh = useCallback(() => setRefreshVersion((value) => value + 1), []);
  const updateData = useCallback(
    (update: SetStateAction<T | undefined>) => {
      setData((current) => {
        const next =
          typeof update === "function"
            ? (update as (value: T | undefined) => T | undefined)(current)
            : update;
        if (next === undefined) liveDataCache.delete(path);
        else
          cacheLiveData(
            path,
            next,
            liveDataCache.get(path)?.updatedAt ?? Date.now(),
          );
        return next;
      });
    },
    [path],
  );

  useEffect(() => {
    let active = true;
    let hasData = liveDataCache.has(path);
    let refreshing = false;

    const refresh = async () => {
      if (refreshing || document.visibilityState === "hidden") return;
      refreshing = true;
      try {
        const next = await api<T>(path);
        if (active) {
          const updatedAt = Date.now();
          hasData = true;
          cacheLiveData(path, next, updatedAt);
          setData(next);
          setLastUpdatedAt(updatedAt);
          setStale(false);
          setError("");
        }
      } catch (reason) {
        if (!active) return;
        if (hasData) setStale(true);
        else
          setError(
            reason instanceof Error ? reason.message : "Unable to load live data",
          );
      } finally {
        refreshing = false;
      }
    };

    const refreshWhenVisible = () => {
      if (document.visibilityState === "visible") void refresh();
    };

    void refresh();
    const timer = window.setInterval(() => void refresh(), intervalMs);
    document.addEventListener("visibilitychange", refreshWhenVisible);
    return () => {
      active = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshWhenVisible);
    };
  }, [intervalMs, path, refreshVersion]);

  return { data, error, stale, lastUpdatedAt, refresh, setData: updateData };
}

export type LiveQueryStaleness = {
  stale: boolean;
  lastUpdatedAt?: number;
  refresh: () => void;
};

/** Combine several live queries into one stale state (oldest stale data wins). */
export function combineStaleness(queries: LiveQueryStaleness[]) {
  const staleQueries = queries.filter((query) => query.stale);
  const times = staleQueries
    .map((query) => query.lastUpdatedAt)
    .filter((value): value is number => value !== undefined);
  return {
    stale: staleQueries.length > 0,
    lastUpdatedAt: times.length ? Math.min(...times) : undefined,
    onRetry: () => staleQueries.forEach((query) => query.refresh()),
  };
}
