import { useCallback, useEffect, useState } from "react";

/** Load data, and reload it every `everyMs` while the page is open. */
export function usePoll<T>(load: () => Promise<T>, everyMs = 0, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const refresh = useCallback(load, deps);
  const reload = useCallback(async () => {
    try {
      setData(await refresh());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [refresh]);
  useEffect(() => {
    void reload();
    if (!everyMs) return;
    const id = window.setInterval(() => void reload(), everyMs);
    return () => window.clearInterval(id);
  }, [reload, everyMs]);
  return { data, error, reload };
}
