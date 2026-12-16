import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, ArrowLeft, Clock, Loader2 } from "lucide-react";
import { ApiError, getLab } from "../api/labs";
import {
  clearStoredSession,
  createSession,
  getSession,
  getSessionState,
  loadStoredSession,
  saveStoredSession,
  SESSION_STATE_EVENT,
  type SessionSnapshot,
  type SessionStateSnapshotEvent,
} from "../api/sessions";
import { startSessionPoller } from "../utils/sessionPoller";
import { runParallelStartup } from "../utils/parallelStartup";
import type { LabDetail, NodeBootStatus } from "../types/lab";
import { TaskChecklist } from "../components/TaskChecklist";
import { DeviceTabs } from "../components/DeviceTabs";
import type { TerminalViewHandle } from "../components/TerminalView";
import { TerminalSkeletonFallback } from "../components/SuspenseFallbacks";

const TerminalView = lazy(() => import("../components/TerminalView"));

const DEFAULT_LAB_ID = "etherchannel-vlan-routing";
const inFlightCliSessionPromises = new Map<string, Promise<SessionSnapshot>>();

function formatCountdown(seconds: number): string {
  const clamped = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(clamped / 60);
  const secs = clamped % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function CliPage({
  initialLabId,
  initialSessionId,
}: {
  initialLabId?: string;
  initialSessionId?: string;
}) {
  const targetId = initialLabId || DEFAULT_LAB_ID;
  const [lab, setLab] = useState<LabDetail | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [sessionSnapshot, setSessionSnapshot] =
    useState<SessionSnapshot | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [activeNodeName, setActiveNodeName] = useState("");
  const [nodeStatuses, setNodeStatuses] = useState<Record<string, NodeBootStatus>>({});
  const [completedTaskIds, setCompletedTaskIds] = useState<Set<string>>(new Set());
  const [checkingTasks, setCheckingTasks] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const terminalRef = useRef<TerminalViewHandle>(null);
  const hydratedSessionIdRef = useRef<string | null>(null);

  const loadCliSession = useCallback(async () => {
    setLoading(true);
    setError(null);
    const stored = loadStoredSession(targetId);
    const candidateSid = initialSessionId || stored?.sessionId;

    const ensureCliSession = async (): Promise<SessionSnapshot> => {
      let activePromise = inFlightCliSessionPromises.get(targetId);
      if (!activePromise) {
        activePromise = (async () => {
          if (candidateSid) {
            try {
              const existing = await getSession(candidateSid);
              if (
                existing.status !== "expired" &&
                existing.status !== "stopped" &&
                existing.status !== "stopping"
              ) {
                saveStoredSession(
                  targetId,
                  existing.session_id,
                  stored?.sessionToken
                );
                return existing;
              }
              clearStoredSession(targetId, candidateSid);
            } catch {
              clearStoredSession(targetId, candidateSid);
            }
          }
          return await createSession(targetId);
        })();
        inFlightCliSessionPromises.set(targetId, activePromise);
      }

      try {
        return await activePromise;
      } finally {
        inFlightCliSessionPromises.delete(targetId);
      }
    };

    const res = await runParallelStartup(
      () => getLab(targetId, { onRevalidate: setLab }),
      ensureCliSession
    );

    if (res.labError && !res.lab) {
      const err = res.labError;
      if (err instanceof ApiError && err.kind === "network") {
        setError(`Backend unreachable: ${err.message}`);
      } else if (err instanceof ApiError && err.status === 404) {
        setError(`Lab not found: ${err.message}`);
      } else {
        setError(
          err instanceof Error ? err.message : "Failed to load lab definition."
        );
      }
      setLoading(false);
      return;
    }

    if (res.sessionError && !res.session) {
      const err = res.sessionError;
      if (err instanceof ApiError && err.kind === "network") {
        setError(`Backend unreachable: ${err.message}`);
      } else {
        setError(
          err instanceof Error ? err.message : "Failed to open CLI session."
        );
      }
      setLoading(false);
      return;
    }

    if (res.lab && res.session) {
      const detail = res.lab;
      const snap = res.session;
      setLab(detail);
      setSessionSnapshot(snap);
      setSessionId(snap.session_id);
      setActiveNodeName(detail.nodes[0]?.name ?? "");
      if (snap.task_states) {
        hydratedSessionIdRef.current = snap.session_id;
        setCompletedTaskIds(new Set(snap.task_states.completed_task_ids));
        setCheckingTasks(Boolean(snap.task_states.checking));
      }

      const initialStatuses: Record<string, NodeBootStatus> = {};
      detail.nodes.forEach((n) => {
        const nodeStatus = snap.nodes[n.name]?.status;
        initialStatuses[n.name] =
          nodeStatus === "running" ? "running" : "booting";
      });
      setNodeStatuses(initialStatuses);
    }

    setLoading(false);
  }, [initialSessionId, targetId]);

  useEffect(() => {
    loadCliSession();
  }, [loadCliSession]);

  useEffect(() => {
    if (!sessionSnapshot?.expires_at) return;
    setNowMs(Date.now());
    const id = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [sessionSnapshot?.expires_at]);

  const expiresAtMs = sessionSnapshot?.expires_at
    ? Date.parse(
        sessionSnapshot.expires_at.endsWith("Z") ||
          /[+-]\d{2}:\d{2}$/.test(sessionSnapshot.expires_at)
          ? sessionSnapshot.expires_at
          : `${sessionSnapshot.expires_at}Z`
      )
    : null;
  const remainingSeconds =
    expiresAtMs !== null && Number.isFinite(expiresAtMs)
      ? Math.max(0, Math.floor((expiresAtMs - nowMs) / 1000))
      : null;
  const isExpired =
    sessionSnapshot?.status === "expired" ||
    sessionSnapshot?.status === "stopped" ||
    (remainingSeconds !== null && remainingSeconds <= 0);

  useEffect(() => {
    if (!sessionId || isExpired) return;
    const applyState = (state: SessionStateSnapshotEvent) => {
      setCompletedTaskIds(new Set(state.task_states.completed_task_ids));
      setCheckingTasks(state.task_states.checking);
    };

    const poller = startSessionPoller({
      intervalMs: 20000,
      skipInitialPoll: hydratedSessionIdRef.current === sessionId,
      fetchState: () => getSessionState(sessionId),
      onState: applyState,
      onExpired: () => {
        setSessionSnapshot((prev) =>
          prev ? { ...prev, status: "expired" } : prev
        );
      },
    });

    const onLocalCommandState = (ev: Event) => {
      const detail = (
        ev as CustomEvent<{
          sessionId: string;
          state: SessionStateSnapshotEvent;
        }>
      ).detail;
      if (detail?.sessionId === sessionId) {
        applyState(detail.state);
      }
    };
    window.addEventListener(SESSION_STATE_EVENT, onLocalCommandState);

    return () => {
      poller.stop();
      window.removeEventListener(SESSION_STATE_EVENT, onLocalCommandState);
    };
  }, [sessionId, isExpired]);

  async function handleCopyTerminal(): Promise<boolean> {
    const text = terminalRef.current?.getTextContent() ?? "";
    if (!text) return false;
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      return false;
    }
  }

  if (loading) {
    return (
      <div className="flex h-screen items-center justify-center gap-2 bg-[#0A0A0A] text-slate-300">
        <Loader2 className="h-5 w-5 animate-spin text-[#2563EB]" />
        <span className="text-xs font-medium">Opening CLI console...</span>
      </div>
    );
  }

  if (error || !lab) {
    return (
      <div className="flex h-screen items-center justify-center bg-[#F8FAFC] p-6">
        <div className="max-w-md rounded-lg border border-red-200 bg-white p-6 text-center">
          <AlertCircle className="mx-auto h-7 w-7 text-red-500" />
          <p className="mt-2 text-xs text-[#64748B]">{error || "Lab not found"}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-screen flex-col bg-white">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#E2E8F0] bg-[#0F2A4A] px-4 py-2 text-white">
        <div className="flex items-center gap-3">
          <span className="text-xs font-semibold">
            CLI Scenario — {lab.metadata.title}
          </span>
          {sessionSnapshot && (
            <span className="rounded bg-white/10 px-2 py-0.5 text-[11px] font-medium">
              {isExpired
                ? "Expired"
                : sessionSnapshot.driver === "simulator"
                  ? `${sessionSnapshot.status} • Simulated networking lab`
                  : sessionSnapshot.is_real_emulation
                    ? sessionSnapshot.status
                    : `${sessionSnapshot.status} • dev_stub`}
            </span>
          )}
          {remainingSeconds !== null && (
            <span className="inline-flex items-center gap-1 font-mono text-[11px] text-slate-200">
              <Clock className="h-3 w-3" aria-hidden="true" />
              <span>{formatCountdown(remainingSeconds)}</span>
            </span>
          )}
        </div>
        <a
          href="/"
          className="inline-flex items-center gap-1 rounded bg-white/10 px-2.5 py-1 text-xs font-medium text-white hover:bg-white/20"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Back to Lab</span>
        </a>
      </div>

      <TaskChecklist
        labName={lab.metadata.title}
        tasks={lab.tasks}
        completedTaskIds={completedTaskIds}
        checking={checkingTasks}
      />

      <DeviceTabs
        nodes={lab.nodes}
        activeNodeName={activeNodeName}
        nodeStatuses={nodeStatuses}
        onSelectNode={setActiveNodeName}
        onCopyTerminal={handleCopyTerminal}
      />

      <Suspense fallback={<TerminalSkeletonFallback />}>
        <TerminalView
          ref={terminalRef}
          sessionId={isExpired ? null : sessionId}
          nodes={lab.nodes}
          activeNodeName={activeNodeName}
          nodeStatuses={nodeStatuses}
          onNodeStatusChange={(nodeName, status) =>
            setNodeStatuses((prev) =>
              prev[nodeName] === status ? prev : { ...prev, [nodeName]: status }
            )
          }
          onSessionExpired={() =>
            setSessionSnapshot((prev) =>
              prev ? { ...prev, status: "expired" } : prev
            )
          }
        />
      </Suspense>
    </div>
  );
}

export default CliPage;
