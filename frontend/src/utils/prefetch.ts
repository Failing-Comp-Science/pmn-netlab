let terminalPrefetched = false;
let cliPagePrefetched = false;

export function prefetchTerminalView(): void {
  if (terminalPrefetched) return;
  terminalPrefetched = true;
  void import("../components/TerminalView");
}

export function prefetchCliPage(): void {
  if (cliPagePrefetched) return;
  cliPagePrefetched = true;
  void import("../pages/CliPage");
}

export function scheduleIdlePrefetch(): () => void {
  if (typeof window === "undefined") return () => {};
  const win = window as Window & {
    requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number;
    cancelIdleCallback?: (id: number) => void;
  };
  if (typeof win.requestIdleCallback === "function") {
    const id = win.requestIdleCallback(() => prefetchTerminalView(), {
      timeout: 2500,
    });
    return () => win.cancelIdleCallback?.(id);
  }
  const timer = window.setTimeout(() => prefetchTerminalView(), 1200);
  return () => window.clearTimeout(timer);
}
