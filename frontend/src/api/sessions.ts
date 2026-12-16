import { buildApiUrl, isConfigError } from "../config/api";
import { ApiError } from "./labs";
import type { LabLink, LabNode, TopologyGroup } from "../types/lab";

export interface SessionConsoleEndpoint {
  node_name: string;
  transport: "telnet" | "tcp" | "serial" | "dev_stub" | "simulator";
  host: string;
  port: number;
  status: "booting" | "running" | "stopped" | "error";
  is_real_emulation?: boolean;
}

export interface SessionNodeInfo {
  name: string;
  type: string;
  status: "booting" | "running" | "stopped" | "error";
  console: SessionConsoleEndpoint;
}

export interface SessionSnapshot {
  session_id: string;
  lab_id: string;
  driver: string;
  status: string;
  cleanup_status?: string;
  is_real_emulation?: boolean;
  nodes: Record<string, SessionNodeInfo>;
  created_at: string;
  provisioning_deadline_at?: string;
  started_at?: string | null;
  expires_at?: string | null;
  ended_at?: string | null;
  active_duration_seconds?: number;
  last_error?: string | null;
  session_token?: string | null;
  revision?: number;
  task_states?: TaskCheckState | null;
  flag?: string | null;
  server_time?: string | null;
}

export interface TaskEvaluationDetail {
  task_id: string;
  passed: boolean;
  message: string;
  missing: string[];
}

export interface TaskCheckState {
  session_id: string;
  completed_task_ids: string[];
  task_results: Record<string, boolean>;
  task_details?: Record<string, TaskEvaluationDetail>;
  total_tasks: number;
  all_passed: boolean;
  flag: string | null;
  checking: boolean;
  last_checked_at: string | null;
}

export interface SubmitFlagResponse {
  valid: boolean;
  message: string;
}

export interface SolutionBlock {
  device: string;
  title: string;
  explanation: string;
  commands: string;
}

export interface SessionSolutionResponse {
  lab_id: string;
  summary: string | null;
  blocks: SolutionBlock[];
}

export interface PcCommandResponse {
  node_id: string;
  kind: string;
  success: boolean;
  is_real_emulation: boolean;
  output: string;
  clear_screen: boolean;
}

export type TerminalCliMode =
  | "user"
  | "priv"
  | "config"
  | "config_vlan"
  | "config_if"
  | "config_if_range";

export interface TerminalContextState {
  mode: TerminalCliMode;
  interfaces: string[];
  interface_kind: "physical" | "port_channel" | "svi" | null;
  vlan_id: number | null;
}

export interface CommandOutputLine {
  text: string;
  delay_ms: number;
}

export interface NodeCommandResponse {
  output_lines: CommandOutputLine[];
  prompt: string;
  terminal_context: TerminalContextState;
  task_states: TaskCheckState;
  flag: string | null;
  revision: number;
  expires_at: string | null;
  server_time: string;
  clear_screen: boolean;
}

export interface SessionStateResponse {
  session_id: string;
  status: string;
  revision: number;
  task_states: TaskCheckState;
  flag: string | null;
  expires_at: string | null;
  server_time: string;
}

export function defaultTerminalContext(): TerminalContextState {
  return {
    mode: "user",
    interfaces: [],
    interface_kind: null,
    vlan_id: null,
  };
}

export interface StoredSessionRecord {
  sessionId: string;
  sessionToken?: string;
}

const sessionTokens = new Map<string, string>();

function sessionLabKey(labId: string): string {
  return `netlab:session:${labId}`;
}

function sessionTokenKey(sessionId: string): string {
  return `netlab:session-token:${sessionId}`;
}

export function rememberSessionToken(sessionId: string, token?: string | null): void {
  if (!sessionId || !token) return;
  sessionTokens.set(sessionId, token);
  try {
    window.localStorage.setItem(sessionTokenKey(sessionId), token);
  } catch {
    // ignore storage restrictions
  }
}

export function getSessionToken(sessionId: string): string | undefined {
  const mem = sessionTokens.get(sessionId);
  if (mem) return mem;
  try {
    const stored = window.localStorage.getItem(sessionTokenKey(sessionId));
    if (stored) {
      sessionTokens.set(sessionId, stored);
      return stored;
    }
  } catch {
    // ignore storage restrictions
  }
  return undefined;
}

export function saveStoredSession(
  labId: string,
  sessionId: string,
  sessionToken?: string | null
): void {
  if (sessionToken) {
    rememberSessionToken(sessionId, sessionToken);
  }
  const payload = JSON.stringify({
    sessionId,
    sessionToken: sessionToken || getSessionToken(sessionId) || undefined,
  });
  try {
    window.localStorage.setItem(sessionLabKey(labId), payload);
  } catch {
    // ignore storage restrictions
  }
}

export function loadStoredSession(labId: string): StoredSessionRecord | null {
  try {
    const raw =
      window.localStorage.getItem(sessionLabKey(labId)) ||
      window.sessionStorage.getItem(sessionLabKey(labId));
    if (!raw) return null;
    if (raw.startsWith("{")) {
      const parsed = JSON.parse(raw) as Partial<StoredSessionRecord>;
      if (typeof parsed.sessionId === "string" && parsed.sessionId) {
        if (typeof parsed.sessionToken === "string" && parsed.sessionToken) {
          rememberSessionToken(parsed.sessionId, parsed.sessionToken);
        }
        return {
          sessionId: parsed.sessionId,
          sessionToken: parsed.sessionToken,
        };
      }
      return null;
    }
    return {
      sessionId: raw,
      sessionToken: getSessionToken(raw),
    };
  } catch {
    return null;
  }
}

export function clearStoredSession(labId: string, sessionId?: string | null): void {
  try {
    const existing = loadStoredSession(labId);
    const sidToClear = sessionId || existing?.sessionId;
    window.localStorage.removeItem(sessionLabKey(labId));
    window.sessionStorage.removeItem(sessionLabKey(labId));
    if (sidToClear) {
      sessionTokens.delete(sidToClear);
      window.localStorage.removeItem(sessionTokenKey(sidToClear));
    }
  } catch {
    // ignore storage restrictions
  }
}

async function requestJson<T>(
  path: string,
  options?: RequestInit,
  sessionId?: string
): Promise<T> {
  let url: string;
  try {
    url = buildApiUrl(path);
  } catch (err) {
    if (isConfigError(err)) {
      throw new ApiError(err.message, 0, "config");
    }
    throw err;
  }

  const token = sessionId ? getSessionToken(sessionId) : undefined;
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options?.headers as Record<string, string> | undefined),
  };
  if (token) {
    headers["X-Session-Token"] = token;
  }

  let response: Response;
  try {
    response = await fetch(url, {
      credentials: "include",
      ...options,
      headers,
    });
  } catch {
    throw new ApiError(
      "Backend API is unreachable. Check VITE_API_BASE_URL, backend health, and CORS settings.",
      0,
      "network"
    );
  }

  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body?.detail) detail = body.detail;
    } catch {
      // Ignore non-JSON bodies
    }
    throw new ApiError(detail, response.status, "http");
  }
  return (await response.json()) as T;
}

export interface SandboxTopologyPayload {
  title: string;
  nodes: LabNode[];
  links: LabLink[];
  groups: TopologyGroup[];
  startup_configs: Record<string, string>;
}

export async function createSession(labId: string): Promise<SessionSnapshot> {
  const snap = await requestJson<SessionSnapshot>("/api/sessions", {
    method: "POST",
    body: JSON.stringify({ lab_id: labId }),
  });
  saveStoredSession(labId, snap.session_id, snap.session_token);
  return snap;
}

export async function createSandboxSession(
  sandbox: SandboxTopologyPayload
): Promise<SessionSnapshot> {
  const snap = await requestJson<SessionSnapshot>("/api/sessions", {
    method: "POST",
    body: JSON.stringify({ sandbox }),
  });
  rememberSessionToken(snap.session_id, snap.session_token);
  return snap;
}

export function getSession(sessionId: string): Promise<SessionSnapshot> {
  return requestJson<SessionSnapshot>(
    `/api/sessions/${encodeURIComponent(sessionId)}`,
    undefined,
    sessionId
  );
}

export function resetSession(sessionId: string): Promise<SessionSnapshot> {
  return requestJson<SessionSnapshot>(
    `/api/sessions/${encodeURIComponent(sessionId)}/reset`,
    { method: "POST" },
    sessionId
  );
}

export async function stopSession(sessionId: string): Promise<void> {
  let url: string;
  try {
    url = buildApiUrl(`/api/sessions/${encodeURIComponent(sessionId)}`);
  } catch (err) {
    if (isConfigError(err)) {
      throw new ApiError(err.message, 0, "config");
    }
    throw err;
  }

  const token = getSessionToken(sessionId);
  const headers: Record<string, string> = {};
  if (token) {
    headers["X-Session-Token"] = token;
  }

  let response: Response;
  try {
    response = await fetch(url, {
      method: "DELETE",
      credentials: "include",
      headers,
    });
  } catch {
    throw new ApiError("Backend API is unreachable.", 0, "network");
  }
  if (!response.ok && response.status !== 404) {
    throw new ApiError(
      `Failed to stop session (${response.status})`,
      response.status,
      "http"
    );
  }
}

export function getSessionState(sessionId: string): Promise<SessionStateResponse> {
  return requestJson<SessionStateResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/state`,
    undefined,
    sessionId
  );
}

export function getSessionSolution(sessionId: string): Promise<SessionSolutionResponse> {
  return requestJson<SessionSolutionResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/solution`,
    undefined,
    sessionId
  );
}

export function executeNodeCommand(
  sessionId: string,
  nodeName: string,
  command: string,
  terminalContext: TerminalContextState
): Promise<NodeCommandResponse> {
  return requestJson<NodeCommandResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/nodes/${encodeURIComponent(
      nodeName
    )}/command`,
    {
      method: "POST",
      body: JSON.stringify({
        command,
        terminal_context: terminalContext,
      }),
    },
    sessionId
  );
}

export function executePcCommand(
  sessionId: string,
  nodeName: string,
  command: string
): Promise<PcCommandResponse> {
  return requestJson<PcCommandResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/nodes/${encodeURIComponent(
      nodeName
    )}/pc-command`,
    {
      method: "POST",
      body: JSON.stringify({ command }),
    },
    sessionId
  );
}

export function getSessionTasks(
  sessionId: string,
  refresh = false
): Promise<TaskCheckState> {
  const query = refresh ? "?refresh=true" : "";
  return requestJson<TaskCheckState>(
    `/api/sessions/${encodeURIComponent(sessionId)}/tasks${query}`,
    undefined,
    sessionId
  );
}

export function submitSessionFlag(
  sessionId: string,
  flag: string
): Promise<SubmitFlagResponse> {
  return requestJson<SubmitFlagResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/flag`,
    {
      method: "POST",
      body: JSON.stringify({ flag }),
    },
    sessionId
  );
}

export const SESSION_STATE_EVENT = "netlab:session-state";

export type SessionStateSnapshotEvent = Pick<
  SessionStateResponse,
  "task_states" | "flag" | "expires_at" | "server_time" | "revision"
>;

export function publishSessionStateUpdate(
  sessionId: string,
  state: SessionStateSnapshotEvent
): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(
    new CustomEvent<{ sessionId: string; state: SessionStateSnapshotEvent }>(
      SESSION_STATE_EVENT,
      { detail: { sessionId, state } }
    )
  );
}
