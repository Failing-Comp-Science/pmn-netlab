import { ApiError } from "../api/labs";

export interface SessionPollerOptions<T> {
  intervalMs?: number;
  skipInitialPoll?: boolean;
  fetchState: () => Promise<T>;
  onState: (state: T) => void;
  onExpired?: () => void;
  onAuthError?: (status: number, message: string) => void;
  onError?: (err: unknown) => void;
  getVisibilityState?: () => DocumentVisibilityState;
  subscribeVisibilityChange?: (handler: () => void) => () => void;
}

export interface SessionPollerHandle {
  refreshNow: () => Promise<void>;
  stop: () => void;
}

/**
 * Poll session state every ~5s while the browser tab is visible, pause when hidden,
 * and stop cleanly on 401/403/404/410 responses.
 */
export function startSessionPoller<T>(
  options: SessionPollerOptions<T>
): SessionPollerHandle {
  const intervalMs = options.intervalMs ?? 5000;
  const getVisibility =
    options.getVisibilityState ??
    (() =>
      typeof document !== "undefined" ? document.visibilityState : "visible");
  const subscribeVisibility =
    options.subscribeVisibilityChange ??
    ((handler: () => void) => {
      if (typeof document === "undefined") {
        return () => {};
      }
      document.addEventListener("visibilitychange", handler);
      return () => document.removeEventListener("visibilitychange", handler);
    });

  let stopped = false;
  let timer: ReturnType<typeof setInterval> | null = null;
  let inFlight = false;

  const clearTimer = () => {
    if (timer !== null) {
      clearInterval(timer);
      timer = null;
    }
  };

  const stop = () => {
    if (stopped) return;
    stopped = true;
    clearTimer();
    unsubscribeVisibility();
  };

  const pollOnce = async () => {
    if (stopped || inFlight) return;
    if (getVisibility() === "hidden") return;
    inFlight = true;
    try {
      const state = await options.fetchState();
      if (!stopped) {
        options.onState(state);
      }
    } catch (err) {
      if (stopped) return;
      if (err instanceof ApiError) {
        if (err.status === 410 || err.status === 404) {
          stop();
          options.onExpired?.();
          return;
        }
        if (err.status === 401 || err.status === 403) {
          stop();
          options.onAuthError?.(err.status, err.message);
          return;
        }
      }
      options.onError?.(err);
    } finally {
      inFlight = false;
    }
  };

  const ensureTimer = () => {
    if (stopped || timer !== null || getVisibility() === "hidden") return;
    timer = setInterval(() => {
      void pollOnce();
    }, intervalMs);
  };

  const onVisibilityChange = () => {
    if (stopped) return;
    if (getVisibility() === "hidden") {
      clearTimer();
    } else {
      ensureTimer();
      void pollOnce();
    }
  };

  const unsubscribeVisibility = subscribeVisibility(onVisibilityChange);

  if (getVisibility() !== "hidden") {
    ensureTimer();
    if (!options.skipInitialPoll) {
      void pollOnce();
    }
  }

  return {
    refreshNow: async () => {
      if (stopped) return;
      await pollOnce();
    },
    stop,
  };
}
