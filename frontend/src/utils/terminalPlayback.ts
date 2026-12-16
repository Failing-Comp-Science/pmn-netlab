export interface PlaybackLine {
  text: string;
  delay_ms: number;
}

export interface PlayOutputOptions {
  signal?: AbortSignal;
  wait?: (ms: number, signal?: AbortSignal) => Promise<void>;
}

function defaultWait(ms: number, signal?: AbortSignal): Promise<void> {
  if (ms <= 0) {
    return Promise.resolve();
  }
  if (signal?.aborted) {
    return Promise.reject(new DOMException("Aborted", "AbortError"));
  }
  return new Promise<void>((resolve, reject) => {
    const timer = window.setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);

    const onAbort = () => {
      window.clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    };

    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Play back precomputed command output lines according to `delay_ms`.
 * Aborting via `signal` stops client-side playback immediately (no server side effect).
 */
export async function playOutputLines(
  lines: PlaybackLine[],
  onLine: (line: PlaybackLine) => void,
  options: PlayOutputOptions = {}
): Promise<{ aborted: boolean }> {
  const { signal, wait = defaultWait } = options;

  for (const line of lines) {
    if (signal?.aborted) {
      return { aborted: true };
    }
    if (line.delay_ms > 0) {
      try {
        await wait(line.delay_ms, signal);
      } catch {
        return { aborted: true };
      }
    }
    if (signal?.aborted) {
      return { aborted: true };
    }
    onLine(line);
  }

  return { aborted: false };
}
