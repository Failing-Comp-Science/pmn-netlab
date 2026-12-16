export interface BackendConfig {
  apiBaseUrl: string;
  isCrossOrigin: boolean;
  isDevFallback: boolean;
}

export class MissingApiConfigError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "MissingApiConfigError";
  }
}

export interface ResolveBackendConfigOptions {
  rawApiBaseUrl?: string;
  isDev: boolean;
  sameOriginProxy?: boolean;
  windowProtocol?: string;
  windowHost?: string;
  windowOrigin?: string;
}

function stripTrailingSlashes(value: string): string {
  return value.replace(/\/+$/, "");
}

/**
 * Resolve HTTPS API base URL from `VITE_API_BASE_URL`.
 * - Production builds MUST explicitly define `VITE_API_BASE_URL` (no localhost fallback).
 * - Trailing slashes on `VITE_API_BASE_URL` are normalized away.
 */
export function resolveBackendConfig(
  options: ResolveBackendConfigOptions
): BackendConfig {
  const trimmed = (options.rawApiBaseUrl ?? "").trim();

  if (options.sameOriginProxy && !trimmed) {
    return {
      apiBaseUrl: "",
      isCrossOrigin: false,
      isDevFallback: false,
    };
  }

  if (!trimmed) {
    if (!options.isDev) {
      throw new MissingApiConfigError(
        "Missing VITE_API_BASE_URL configuration. Set VITE_API_BASE_URL in your Vercel environment variables (e.g. https://api.netlab.example.com) so the browser connects directly to the external backend."
      );
    }

    return {
      apiBaseUrl: "",
      isCrossOrigin: false,
      isDevFallback: true,
    };
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new MissingApiConfigError(
      `Invalid VITE_API_BASE_URL (${JSON.stringify(trimmed)}). Expected an absolute http:// or https:// URL such as https://api.netlab.example.com.`
    );
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new MissingApiConfigError(
      `Unsupported protocol in VITE_API_BASE_URL (${parsed.protocol}). Use https:// (or http:// for local development).`
    );
  }

  if (parsed.username || parsed.password) {
    throw new MissingApiConfigError(
      "VITE_API_BASE_URL must not contain embedded credentials."
    );
  }

  const normalizedPath = stripTrailingSlashes(parsed.pathname);
  const apiBaseUrl = `${parsed.origin}${normalizedPath}`;
  const isCrossOrigin =
    typeof options.windowOrigin === "string" &&
    options.windowOrigin.length > 0 &&
    parsed.origin !== options.windowOrigin;

  return {
    apiBaseUrl,
    isCrossOrigin,
    isDevFallback: false,
  };
}

let cachedConfig: BackendConfig | null = null;

export function getBackendConfig(): BackendConfig {
  if (cachedConfig) return cachedConfig;

  const isWindow = typeof window !== "undefined";
  cachedConfig = resolveBackendConfig({
    rawApiBaseUrl: import.meta.env.VITE_API_BASE_URL,
    isDev: Boolean(import.meta.env.DEV),
    sameOriginProxy: import.meta.env.VITE_SAME_ORIGIN_API_PROXY === "true",
    windowProtocol: isWindow ? window.location.protocol : "http:",
    windowHost: isWindow ? window.location.host : "localhost:5173",
    windowOrigin: isWindow ? window.location.origin : "",
  });
  return cachedConfig;
}

export function buildApiUrl(path: string): string {
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const cfg = getBackendConfig();
  return `${cfg.apiBaseUrl}${normalizedPath}`;
}

export function isConfigError(error: unknown): error is MissingApiConfigError {
  return error instanceof MissingApiConfigError;
}

export function isBackendUnreachableError(error: unknown): boolean {
  if (isConfigError(error)) return false;
  if (error instanceof TypeError) return true;
  if (error instanceof Error) {
    const msg = error.message.toLowerCase();
    return (
      msg.includes("failed to fetch") ||
      msg.includes("networkerror") ||
      msg.includes("network error") ||
      msg.includes("load failed") ||
      msg.includes("backend unreachable")
    );
  }
  return false;
}
