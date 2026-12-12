import { api } from './api';

// Warm lightweight lists after the app has painted. Page requests can start
// immediately and share any identical request already in progress.
export function prefetchAllData(): () => void {
  const tasks: Array<() => Promise<unknown>> = [
    () => api.getStrategies(),
    () => api.getSavedBacktests(),
    () => api.getAvailablePairs(),
    () => api.getIndicators(),
    () => api.getDatasets(),
  ];
  let cancelled = false;
  let cancelScheduled: (() => void) | undefined;

  const run = () => {
    if (cancelled) return;
    const batch = tasks.splice(0, 2);
    void Promise.allSettled(batch.map((read) => Promise.resolve().then(read))).then(schedule);
  };

  function schedule() {
    if (cancelled || tasks.length === 0) return;
    if (typeof window.requestIdleCallback === 'function') {
      const callback = window.requestIdleCallback(run, { timeout: 1800 });
      cancelScheduled = () => window.cancelIdleCallback(callback);
    } else {
      const timer = window.setTimeout(run, 250);
      cancelScheduled = () => window.clearTimeout(timer);
    }
  }

  schedule();
  return () => {
    cancelled = true;
    cancelScheduled?.();
  };
}
