import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  MissingApiConfigError,
  resolveBackendConfig,
} from "./api";

describe("resolveBackendConfig", () => {
  it("resolves https:// VITE_API_BASE_URL cleanly without trailing slash", () => {
    const cfg = resolveBackendConfig({
      rawApiBaseUrl: "https://api.netlab.example.com",
      isDev: false,
      windowOrigin: "https://netlab.vercel.app",
    });

    expect(cfg.apiBaseUrl).toBe("https://api.netlab.example.com");
    expect(cfg.isCrossOrigin).toBe(true);
    expect(cfg.isDevFallback).toBe(false);
  });

  it("normalizes trailing slashes on https:// and http:// URLs", () => {
    const prodCfg = resolveBackendConfig({
      rawApiBaseUrl: "https://api.netlab.example.com///",
      isDev: false,
      windowOrigin: "https://netlab.vercel.app",
    });
    expect(prodCfg.apiBaseUrl).toBe("https://api.netlab.example.com");

    const localCfg = resolveBackendConfig({
      rawApiBaseUrl: "http://localhost:8000/",
      isDev: true,
      windowOrigin: "http://localhost:5173",
    });
    expect(localCfg.apiBaseUrl).toBe("http://localhost:8000");
  });

  it("supports development relative fallback when VITE_API_BASE_URL is omitted in dev", () => {
    const devHttp = resolveBackendConfig({
      rawApiBaseUrl: "",
      isDev: true,
      windowProtocol: "http:",
      windowHost: "localhost:5173",
      windowOrigin: "http://localhost:5173",
    });
    expect(devHttp.apiBaseUrl).toBe("");
    expect(devHttp.isDevFallback).toBe(true);
  });

  it("throws MissingApiConfigError in production when VITE_API_BASE_URL is missing", () => {
    expect(() =>
      resolveBackendConfig({
        rawApiBaseUrl: "",
        isDev: false,
        windowOrigin: "https://netlab.vercel.app",
      })
    ).toThrow(MissingApiConfigError);

    expect(() =>
      resolveBackendConfig({
        rawApiBaseUrl: "   ",
        isDev: false,
      })
    ).toThrow(/VITE_API_BASE_URL/);
  });

  it("rejects non-http protocols, malformed URLs, and embedded credentials", () => {
    expect(() =>
      resolveBackendConfig({
        rawApiBaseUrl: "/api",
        isDev: false,
      })
    ).toThrow(MissingApiConfigError);

    expect(() =>
      resolveBackendConfig({
        rawApiBaseUrl: "ftp://api.example.com",
        isDev: false,
      })
    ).toThrow(MissingApiConfigError);

    expect(() =>
      resolveBackendConfig({
        rawApiBaseUrl: "https://user:pass@api.example.com",
        isDev: false,
      })
    ).toThrow(MissingApiConfigError);
  });
});

describe("Vercel deployment SPA rewrite config", () => {
  it("routes deep links for Lab and Scenario routes to /index.html while sparing /assets/*", () => {
    const vercelPath = path.resolve(__dirname, "../../vercel.json");
    const raw = fs.readFileSync(vercelPath, "utf-8");
    const parsed = JSON.parse(raw) as {
      rewrites?: Array<{ source: string; destination: string }>;
    };

    expect(Array.isArray(parsed.rewrites)).toBe(true);
    expect(parsed.rewrites!.length).toBeGreaterThanOrEqual(1);
    const rule = parsed.rewrites![0];
    expect(rule.destination).toBe("/index.html");

    const regex = new RegExp(`^${rule.source}$`);
    expect(regex.test("/")).toBe(true);
    expect(regex.test("/scenario")).toBe(true);
    expect(regex.test("/labs/etherchannel-vlan-routing")).toBe(true);
    expect(regex.test("/labs/etherchannel-vlan-routing/scenario")).toBe(true);
    expect(regex.test("/assets/index-abc123.js")).toBe(false);
  });
});
