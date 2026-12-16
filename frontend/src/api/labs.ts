import { buildApiUrl, isConfigError } from "../config/api";
import type { LabDetail, LabSummary } from "../types/lab";

export type ApiErrorKind = "config" | "network" | "http";

export class ApiError extends Error {
  status: number;
  kind: ApiErrorKind;

  constructor(message: string, status: number, kind: ApiErrorKind = "http") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.kind = kind;
  }
}

async function fetchJson<T>(path: string): Promise<T> {
  let url: string;
  try {
    url = buildApiUrl(path);
  } catch (err) {
    if (isConfigError(err)) {
      throw new ApiError(err.message, 0, "config");
    }
    throw err;
  }

  let res: Response;
  try {
    res = await fetch(url, {
      credentials: "include",
    });
  } catch {
    throw new ApiError(
      "Backend API is unreachable. Verify the external backend server and CORS configuration.",
      0,
      "network"
    );
  }

  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      if (typeof data?.detail === "string") detail = data.detail;
    } catch {
      // ignore non-json body
    }
    throw new ApiError(detail || `HTTP ${res.status}`, res.status, "http");
  }
  return res.json() as Promise<T>;
}

interface CachedLabEntry {
  etag: string | null;
  lab: LabDetail;
}

const labMemoryCache = new Map<string, CachedLabEntry>();

function labCacheStorageKey(labId: string): string {
  return `netlab:public-lab:${labId}`;
}

function readCachedLab(labId: string): CachedLabEntry | null {
  const mem = labMemoryCache.get(labId);
  if (mem) return mem;
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(labCacheStorageKey(labId));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<CachedLabEntry>;
    if (parsed && parsed.lab && typeof parsed.lab.metadata?.id === "string") {
      const entry: CachedLabEntry = {
        etag: typeof parsed.etag === "string" ? parsed.etag : null,
        lab: parsed.lab,
      };
      labMemoryCache.set(labId, entry);
      return entry;
    }
  } catch {
    // Ignore storage quota / privacy mode failures
  }
  return null;
}

function writeCachedLab(labId: string, entry: CachedLabEntry): void {
  labMemoryCache.set(labId, entry);
  if (typeof window === "undefined") return;
  try {
    // Strictly public lab definition only (never session IDs, tokens, or solutions).
    window.sessionStorage.setItem(labCacheStorageKey(labId), JSON.stringify(entry));
  } catch {
    // Ignore storage failures
  }
}

export function clearPublicLabCache(labId?: string): void {
  if (labId) {
    labMemoryCache.delete(labId);
    if (typeof window !== "undefined") {
      try {
        window.sessionStorage.removeItem(labCacheStorageKey(labId));
      } catch {
        // Ignore
      }
    }
    return;
  }
  labMemoryCache.clear();
}

export async function listLabs(): Promise<LabSummary[]> {
  return fetchJson<LabSummary[]>("/api/labs");
}

async function fetchPublicLabFromNetwork(
  labId: string,
  etag?: string | null
): Promise<{ status: number; entry: CachedLabEntry | null }> {
  let url: string;
  try {
    url = buildApiUrl(`/api/labs/${encodeURIComponent(labId)}`);
  } catch (err) {
    if (isConfigError(err)) {
      throw new ApiError(err.message, 0, "config");
    }
    throw err;
  }

  const headers: Record<string, string> = {};
  if (etag) {
    headers["If-None-Match"] = etag;
  }

  let res: Response;
  try {
    res = await fetch(url, { headers });
  } catch {
    throw new ApiError(
      "Backend API is unreachable. Verify the external backend server and CORS configuration.",
      0,
      "network"
    );
  }

  if (res.status === 304) {
    return { status: 304, entry: null };
  }

  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      if (typeof data?.detail === "string") detail = data.detail;
    } catch {
      // Ignore non-json body
    }
    throw new ApiError(detail || `HTTP ${res.status}`, res.status, "http");
  }

  const lab = (await res.json()) as LabDetail;
  const entry: CachedLabEntry = {
    etag: res.headers.get("etag"),
    lab,
  };
  writeCachedLab(labId, entry);
  return { status: res.status, entry };
}

export async function getLab(
  labId: string,
  options?: { onRevalidate?: (fresh: LabDetail) => void }
): Promise<LabDetail> {
  const cached = readCachedLab(labId);
  if (cached) {
    // Serve immediately and revalidate public lab definition in background.
    void fetchPublicLabFromNetwork(labId, cached.etag)
      .then((res) => {
        if (res.entry) {
          options?.onRevalidate?.(res.entry.lab);
        }
      })
      .catch(() => {
        // Keep cached public definition on transient background revalidation error
      });
    return cached.lab;
  }

  const res = await fetchPublicLabFromNetwork(labId);
  if (res.entry) {
    return res.entry.lab;
  }
  throw new ApiError(`Lab '${labId}' not found`, 404, "http");
}
