import fs from "node:fs";
import path from "node:path";
import { createElement, lazy, Suspense } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { resolveBackendConfig } from "../config/api";
import { ApiError, clearPublicLabCache, getLab } from "../api/labs";
import { createSession } from "../api/sessions";
import { classifyLabError } from "../pages/LabPage";
import {
  PageShellSkeletonFallback,
  SandboxCanvasFallback,
  TerminalSkeletonFallback,
} from "../components/SuspenseFallbacks";
import { runParallelStartup } from "./parallelStartup";
import { startSessionPoller } from "./sessionPoller";

describe("vercel.json hashed-asset Cache-Control scoping", () => {
  it("applies immutable caching only to hashed /assets/* files and must-revalidate elsewhere", () => {
    const cfgPath = path.resolve(__dirname, "../../vercel.json");
    const vercelJson = JSON.parse(fs.readFileSync(cfgPath, "utf-8")) as {
      headers: Array<{ source: string; headers: Array<{ key: string; value: string }> }>;
      rewrites: Array<{ source: string; destination: string }>;
    };

    const immutableRule = vercelJson.headers.find((h) =>
      h.headers.some((kv) => kv.key === "Cache-Control" && kv.value.includes("immutable"))
    );
    expect(immutableRule).toBeDefined();
    expect(immutableRule?.headers[0].value).toBe(
      "public, max-age=31536000, immutable"
    );

    // Mirror Vercel path-to-regexp compilation of :name([A-Za-z0-9_.-]+)-:hash([A-Za-z0-9_-]{8}).:ext(js|css|woff2)
    expect(immutableRule?.source).toContain(":hash([A-Za-z0-9_-]{8})");
    const compiledImmutable = /^\/assets\/([A-Za-z0-9_.-]+)-([A-Za-z0-9_-]{8})\.(js|css|woff2)$/;
    expect(compiledImmutable.test("/assets/index-ZVhrPqdX.js")).toBe(true);
    expect(compiledImmutable.test("/assets/vendor-react-CI6SGl1L.js")).toBe(true);
    expect(compiledImmutable.test("/assets/inter-latin-400-normal-C38fXH4l.woff2")).toBe(true);
    expect(compiledImmutable.test("/assets/xyz.js")).toBe(false);
    expect(compiledImmutable.test("/assets/style.css")).toBe(false);
    expect(compiledImmutable.test("/index.html")).toBe(false);

    const htmlRule = vercelJson.headers.find((h) => h.source === "/index.html");
    expect(htmlRule?.headers[0].value).toBe("public, max-age=0, must-revalidate");
    expect(vercelJson.rewrites).toEqual([
      { source: "/((?!assets/).*)", destination: "/index.html" },
    ]);
  });
});

describe("startSessionPoller skipInitialPoll & 20s relaxed interval", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("skips the immediate poll on mount when hydrated and starts after intervalMs", async () => {
    vi.useFakeTimers();
    let visibility: DocumentVisibilityState = "visible";
    const listenerBox: { current?: () => void } = {};
    const fetchState = vi.fn().mockResolvedValue({ revision: 2 });
    const onState = vi.fn();

    const poller = startSessionPoller({
      intervalMs: 20000,
      skipInitialPoll: true,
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

    await Promise.resolve();
    expect(fetchState).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(19999);
    expect(fetchState).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(1);
    expect(fetchState).toHaveBeenCalledTimes(1);

    visibility = "hidden";
    listenerBox.current?.();
    await vi.advanceTimersByTimeAsync(40000);
    expect(fetchState).toHaveBeenCalledTimes(1);

    poller.stop();
  });
});

describe("runParallelStartup independent error handling", () => {
  it("returns lab data even when session creation fails, and vice versa", async () => {
    const onLab = vi.fn();
    const onSessionError = vi.fn();

    const r1 = await runParallelStartup(
      async () => ({ id: "etherchannel-vlan-routing" }),
      async () => {
        throw new Error("DB temporary failure");
      },
      { onLab, onSessionError }
    );
    expect(r1.lab).toEqual({ id: "etherchannel-vlan-routing" });
    expect(r1.labError).toBeNull();
    expect(r1.session).toBeNull();
    expect((r1.sessionError as Error).message).toBe("DB temporary failure");
    expect(onLab).toHaveBeenCalledTimes(1);
    expect(onSessionError).toHaveBeenCalledTimes(1);

    const r2 = await runParallelStartup(
      async () => {
        throw new Error("Lab lookup failed");
      },
      async () => ({ session_id: "sess-1" })
    );
    expect(r2.lab).toBeNull();
    expect((r2.labError as Error).message).toBe("Lab lookup failed");
    expect(r2.session).toEqual({ session_id: "sess-1" });
  });
});

describe("public lab cache & same-origin proxy config flag", () => {
  afterEach(() => {
    clearPublicLabCache();
    vi.restoreAllMocks();
  });

  it("serves cached public lab definition immediately and revalidates with If-None-Match", async () => {
    const sampleLab = {
      schema_version: 1,
      metadata: {
        id: "etherchannel-vlan-routing",
        title: "EtherChannel Lab",
        category: "Switching",
        course: "NetLab",
        difficulty: "intermediate",
        estimated_minutes: 60,
        objective: "Test objective",
        hints: [],
      },
      active_duration_seconds: 3600,
      groups: [],
      nodes: [],
      links: [],
      target_svis: [],
      tasks: [],
      flag_length: 25,
      flag_placeholder: "NETLAB{...}",
    };

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify(sampleLab), {
          status: 200,
          headers: { "Content-Type": "application/json", ETag: '"abc123"' },
        })
      )
      .mockResolvedValueOnce(new Response(null, { status: 304 }));
    vi.stubGlobal("fetch", fetchMock);

    const first = await getLab("etherchannel-vlan-routing");
    expect(first.metadata.id).toBe("etherchannel-vlan-routing");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    const second = await getLab("etherchannel-vlan-routing");
    expect(second.metadata.title).toBe("EtherChannel Lab");
    await Promise.resolve();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const secondInit = fetchMock.mock.calls[1]?.[1] as RequestInit;
    expect((secondInit.headers as Record<string, string>)["If-None-Match"]).toBe(
      '"abc123"'
    );
  });

  it("keeps cross-origin strictness by default and supports opt-in sameOriginProxy", () => {
    expect(() =>
      resolveBackendConfig({ rawApiBaseUrl: "", isDev: false })
    ).toThrow(/Missing VITE_API_BASE_URL/);

    const proxied = resolveBackendConfig({
      rawApiBaseUrl: "",
      isDev: false,
      sameOriginProxy: true,
    });
    expect(proxied).toEqual({
      apiBaseUrl: "",
      isCrossOrigin: false,
      isDevFallback: false,
    });
  });
});

describe("lazy chunk Suspense fallbacks", () => {
  it("renders matching terminal, page shell, and sandbox fallbacks without loading lazy chunks", () => {
    const LazyDummy = lazy(() => new Promise<{ default: () => null }>(() => {}));
    const termHtml = renderToStaticMarkup(
      createElement(Suspense, { fallback: createElement(TerminalSkeletonFallback) }, createElement(LazyDummy))
    );
    expect(termHtml).toContain("Loading simulated terminal");

    const shellHtml = renderToStaticMarkup(
      createElement(Suspense, { fallback: createElement(PageShellSkeletonFallback) }, createElement(LazyDummy))
    );
    expect(shellHtml).toContain("Loading NetLab workspace");

    const sandboxHtml = renderToStaticMarkup(
      createElement(Suspense, { fallback: createElement(SandboxCanvasFallback) }, createElement(LazyDummy))
    );
    expect(sandboxHtml).toContain("Loading topology canvas");
  });
});

describe("opaque lab ID handling and 404 error classification", () => {
  afterEach(() => {
    clearPublicLabCache();
    vi.unstubAllGlobals();
  });

  it("sends full untruncated etherchannel-vlan-routing ID in getLab and createSession", async () => {
    const appSource = fs.readFileSync(path.resolve(__dirname, "../App.tsx"), "utf-8");
    expect(appSource).toContain('FIXED_LAB_ID = "etherchannel-vlan-routing"');

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            metadata: {
              id: "etherchannel-vlan-routing",
              title: "EtherChannel + VLANs + Inter-VLAN routing",
              category: "network",
              course: "ccna",
              difficulty: "intermediate",
              estimated_minutes: 60,
              objective: "obj",
            },
            nodes: [],
            links: [],
            tasks: [],
            active_duration_seconds: 3600,
            flag_length: 28,
            flag_placeholder: "NETLAB{...}",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            session_id: "sess123",
            lab_id: "etherchannel-vlan-routing",
            status: "ready",
            started_at: null,
            expires_at: null,
            server_time: "2026-01-01T00:00:00Z",
            active_duration_seconds: 3600,
            nodes: [],
            session_token: "tok",
          }),
          { status: 201, headers: { "Content-Type": "application/json" } }
        )
      );
    vi.stubGlobal("fetch", fetchMock);

    const lab = await getLab("etherchannel-vlan-routing");
    expect(lab.metadata.id).toBe("etherchannel-vlan-routing");
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      "/api/labs/etherchannel-vlan-routing"
    );

    await createSession("etherchannel-vlan-routing");
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain("/api/sessions");
    const postInit = fetchMock.mock.calls[1]?.[1] as RequestInit;
    expect(JSON.parse(String(postInit.body))).toEqual({
      lab_id: "etherchannel-vlan-routing",
    });
  });

  it("maps HTTP 404 to 'Lab not found' instead of 'Backend Unreachable'", () => {
    const notFound = classifyLabError(
      new ApiError("Lab 'etherchannel-vlan-routin' not found", 404, "http")
    );
    expect(notFound.title).toBe("Lab not found");
    expect(notFound.kind).toBe("error");
    expect(notFound.detail).toContain("etherchannel-vlan-routin");

    const networkErr = classifyLabError(
      new ApiError("Failed to fetch", 0, "network")
    );
    expect(networkErr.title).toBe("Backend Unreachable");
    expect(networkErr.kind).toBe("network");
  });
});
