import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../api/labs";
import { startSessionPoller } from "./sessionPoller";
import { playOutputLines } from "./terminalPlayback";

describe("playOutputLines (ping delay playback & Ctrl+C abort)", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("plays output lines sequentially respecting delay_ms", async () => {
    const delays: number[] = [];
    const emitted: string[] = [];

    const result = await playOutputLines(
      [
        { text: "Pinging 192.168.20.14 with 32 bytes of data:", delay_ms: 0 },
        { text: "Reply from 192.168.20.14: bytes=32 time=2ms TTL=127", delay_ms: 250 },
        { text: "Reply from 192.168.20.14: bytes=32 time=1ms TTL=127", delay_ms: 250 },
      ],
      (line) => emitted.push(line.text),
      {
        wait: async (ms) => {
          delays.push(ms);
        },
      }
    );

    expect(result.aborted).toBe(false);
    expect(delays).toEqual([250, 250]);
    expect(emitted).toHaveLength(3);
  });

  it("aborts client playback immediately on Ctrl+C without emitting remaining lines", async () => {
    const controller = new AbortController();
    const emitted: string[] = [];

    const result = await playOutputLines(
      [
        { text: "Pinging 192.168.20.14 with 32 bytes of data:", delay_ms: 0 },
        { text: "Reply 1", delay_ms: 200 },
        { text: "Reply 2", delay_ms: 200 },
        { text: "Reply 3", delay_ms: 200 },
      ],
      (line) => emitted.push(line.text),
      {
        signal: controller.signal,
        wait: async () => {
          // Simulate user pressing Ctrl+C during second line delay
          if (emitted.length === 1) {
            controller.abort();
            throw new DOMException("Aborted", "AbortError");
          }
        },
      }
    );

    expect(result.aborted).toBe(true);
    expect(emitted).toEqual(["Pinging 192.168.20.14 with 32 bytes of data:"]);
  });
});

describe("startSessionPoller (5s polling, visibility pause, 410 expiry)", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("pauses polling when tab is hidden and resumes when visible", async () => {
    vi.useFakeTimers();

    let visibility: DocumentVisibilityState = "visible";
    const listenerBox: { current?: () => void } = {};
    const fetchState = vi.fn().mockResolvedValue({ revision: 1 });
    const onState = vi.fn();

    const poller = startSessionPoller({
      intervalMs: 5000,
      fetchState,
      onState,
      getVisibilityState: () => visibility,
      subscribeVisibilityChange: (handler) => {
        listenerBox.current = handler;
        return () => {
          listenerBox.current = undefined;
        };
      },
    });

    // Flush initial immediate fetch
    await Promise.resolve();
    expect(fetchState).toHaveBeenCalledTimes(1);

    // Advance 5s while visible -> 2nd poll
    await vi.advanceTimersByTimeAsync(5000);
    expect(fetchState).toHaveBeenCalledTimes(2);

    // Hide tab -> polling pauses completely
    visibility = "hidden";
    listenerBox.current?.();
    await vi.advanceTimersByTimeAsync(20000);
    expect(fetchState).toHaveBeenCalledTimes(2);

    // Tab becomes visible again -> immediate refresh + interval resumed
    visibility = "visible";
    listenerBox.current?.();
    await Promise.resolve();
    expect(fetchState).toHaveBeenCalledTimes(3);

    await vi.advanceTimersByTimeAsync(5000);
    expect(fetchState).toHaveBeenCalledTimes(4);

    poller.stop();
  });

  it("stops polling and triggers onExpired when backend returns 410", async () => {
    vi.useFakeTimers();

    const fetchState = vi
      .fn()
      .mockRejectedValue(new ApiError("Session expired", 410));
    const onState = vi.fn();
    const onExpired = vi.fn();

    startSessionPoller({
      intervalMs: 5000,
      fetchState,
      onState,
      onExpired,
      getVisibilityState: () => "visible",
      subscribeVisibilityChange: () => () => {},
    });

    await Promise.resolve();
    await Promise.resolve();

    expect(onExpired).toHaveBeenCalledTimes(1);
    expect(onState).not.toHaveBeenCalled();

    // Ensure interval was cancelled after 410
    await vi.advanceTimersByTimeAsync(15000);
    expect(fetchState).toHaveBeenCalledTimes(1);
  });

  it("stops polling and triggers onAuthError on 401/403", async () => {
    vi.useFakeTimers();

    const fetchState = vi
      .fn()
      .mockRejectedValue(new ApiError("Invalid session token", 403));
    const onAuthError = vi.fn();

    startSessionPoller({
      intervalMs: 5000,
      fetchState,
      onState: vi.fn(),
      onAuthError,
      getVisibilityState: () => "visible",
      subscribeVisibilityChange: () => () => {},
    });

    await Promise.resolve();
    await Promise.resolve();

    expect(onAuthError).toHaveBeenCalledWith(403, "Invalid session token");

    await vi.advanceTimersByTimeAsync(15000);
    expect(fetchState).toHaveBeenCalledTimes(1);
  });
});
