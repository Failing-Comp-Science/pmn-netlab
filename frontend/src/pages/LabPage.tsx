import {
  Suspense,
  lazy,
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import {
  AlertCircle,
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Copy,
  GripVertical,
  Loader2,
  Terminal as TerminalIcon,
} from "lucide-react";
import { ApiError, getLab } from "../api/labs";
import {
  clearStoredSession,
  createSession,
  getSession,
  getSessionSolution,
  getSessionState,
  loadStoredSession,
  resetSession,
  saveStoredSession,
  SESSION_STATE_EVENT,
  submitSessionFlag,
  type SessionSnapshot,
  type SessionSolutionResponse,
  type SessionStateSnapshotEvent,
} from "../api/sessions";
import { startSessionPoller } from "../utils/sessionPoller";
import { runParallelStartup } from "../utils/parallelStartup";
import type { LabDetail, NodeBootStatus } from "../types/lab";
import { LabHeader, type HelpAction } from "../components/LabHeader";
import { LabCard } from "../components/LabCard";
import { TaskChecklist } from "../components/TaskChecklist";
import { DeviceTabs } from "../components/DeviceTabs";
import type { TerminalViewHandle } from "../components/TerminalView";
import { TerminalSkeletonFallback } from "../components/SuspenseFallbacks";
import { scheduleIdlePrefetch } from "../utils/prefetch";
import { Modal } from "../components/Modal";

const TerminalView = lazy(() => import("../components/TerminalView"));

const DEFAULT_LAB_ID = "etherchannel-vlan-routing";
const inFlightSessionPromises = new Map<string, Promise<SessionSnapshot>>();

interface LabErrorInfo {
  title: string;
  detail: string;
  kind: "config" | "network" | "unavailable" | "error";
}

export function classifyLabError(err: unknown): LabErrorInfo {
  if (err instanceof ApiError) {
    if (err.kind === "config") {
      return {
        title: "Backend URL Not Configured",
        detail: err.message,
        kind: "config",
      };
    }
    if (err.kind === "network") {
      return {
        title: "Backend Unreachable",
        detail: err.message,
        kind: "network",
      };
    }
    if (err.status === 404) {
      return {
        title: "Lab not found",
        detail: err.message,
        kind: "error",
      };
    }
    if (err.status === 503) {
      return {
        title: "Cisco Runtime / Appliance Unavailable",
        detail: err.message,
        kind: "unavailable",
      };
    }
    return {
      title: "Failed to Load Lab",
      detail: err.message,
      kind: "error",
    };
  }
  return {
    title: "Failed to Load Lab",
    detail:
      err instanceof Error ? err.message : "Failed to load lab environment.",
    kind: "error",
  };
}

function formatCountdown(seconds: number): string {
  const clamped = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(clamped / 60);
  const secs = clamped % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function LabPage({ initialLabId }: { initialLabId?: string }) {
  const [selectedLabId] = useState<string>(initialLabId || DEFAULT_LAB_ID);
  const [lab, setLab] = useState<LabDetail | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [sessionSnapshot, setSessionSnapshot] =
    useState<SessionSnapshot | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [loading, setLoading] = useState(true);
  const [sessionLoading, setSessionLoading] = useState(true);
  const [errorInfo, setErrorInfo] = useState<LabErrorInfo | null>(null);
  const [sessionErrorInfo, setSessionErrorInfo] = useState<LabErrorInfo | null>(null);
  const hydratedSessionIdRef = useRef<string | null>(null);

  // Split pane state (console hidden by default until Open Scenario is clicked)
  const [consoleOpen, setConsoleOpen] = useState(false);
  const [leftPercent, setLeftPercent] = useState(50);
  const isDraggingRef = useRef(false);
  const splitContainerRef = useRef<HTMLDivElement>(null);
  const [mobileConsoleOpen, setMobileConsoleOpen] = useState(true);

  // Console & task state
  const [activeNodeName, setActiveNodeName] = useState("");
  const [nodeStatuses, setNodeStatuses] = useState<Record<string, NodeBootStatus>>({});
  const [completedTaskIds, setCompletedTaskIds] = useState<Set<string>>(new Set());
  const [checkingTasks, setCheckingTasks] = useState(false);
  const [releasedFlag, setReleasedFlag] = useState<string | null>(null);
  const terminalRef = useRef<TerminalViewHandle>(null);

  // Modals / Drawers / Toast
  const [helpModal, setHelpModal] = useState<HelpAction | null>(null);
  const [solutionData, setSolutionData] = useState<SessionSolutionResponse | null>(null);
  const [solutionActiveDevice, setSolutionActiveDevice] = useState<string>("");
  const [solutionLoading, setSolutionLoading] = useState(false);
  const [solutionError, setSolutionError] = useState<string | null>(null);
  const [solutionCopiedDevice, setSolutionCopiedDevice] = useState<string | null>(null);
  const warned5MinRef = useRef(false);
  const warned1MinRef = useRef(false);
  const [resetModalOpen, setResetModalOpen] = useState(false);
  const [resetNonce, setResetNonce] = useState(0);
  const [resetting, setResetting] = useState(false);
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const [feedbackText, setFeedbackText] = useState("");
  const [toastMessage, setToastMessage] = useState<string | null>(null);

  const showToast = useCallback((msg: string) => {
    setToastMessage(msg);
    window.setTimeout(() => {
      setToastMessage((curr) => (curr === msg ? null : curr));
    }, 3500);
  }, []);

  const ensureSessionForLab = useCallback(async (targetId: string) => {
    const existingPromise = inFlightSessionPromises.get(targetId);
    if (existingPromise) return existingPromise;

    const promise = (async () => {
      const stored = loadStoredSession(targetId);
      if (stored?.sessionId) {
        try {
          const existing = await getSession(stored.sessionId);
          if (
            existing.status !== "expired" &&
            existing.status !== "stopped" &&
            existing.status !== "stopping"
          ) {
            saveStoredSession(targetId, existing.session_id, stored.sessionToken);
            return existing;
          }
          clearStoredSession(targetId, stored.sessionId);
        } catch {
          clearStoredSession(targetId, stored.sessionId);
        }
      }
      return await createSession(targetId);
    })();

    inFlightSessionPromises.set(targetId, promise);
    try {
      return await promise;
    } finally {
      inFlightSessionPromises.delete(targetId);
    }
  }, []);

  const hydrateFromSnapshot = useCallback((snap: SessionSnapshot) => {
    setSessionSnapshot(snap);
    setSessionId(snap.session_id);
    if (snap.task_states) {
      hydratedSessionIdRef.current = snap.session_id;
      setCompletedTaskIds(new Set(snap.task_states.completed_task_ids));
      setCheckingTasks(Boolean(snap.task_states.checking));
      setReleasedFlag(snap.flag ?? snap.task_states.flag ?? null);
    } else {
      hydratedSessionIdRef.current = null;
      setCompletedTaskIds(new Set());
      setReleasedFlag(snap.flag ?? null);
    }
  }, []);

  const retrySessionOnly = useCallback(
    async (labIdToLoad: string) => {
      setSessionLoading(true);
      setSessionErrorInfo(null);
      try {
        const snap = await ensureSessionForLab(labIdToLoad);
        hydrateFromSnapshot(snap);
      } catch (err) {
        setSessionErrorInfo(classifyLabError(err));
      } finally {
        setSessionLoading(false);
      }
    },
    [ensureSessionForLab, hydrateFromSnapshot]
  );

  const loadLabData = useCallback(
    async (labIdToLoad: string) => {
      setLoading(true);
      setSessionLoading(true);
      setErrorInfo(null);
      setSessionErrorInfo(null);

      await runParallelStartup(
        () =>
          getLab(labIdToLoad, {
            onRevalidate: (fresh) => {
              setLab(fresh);
            },
          }),
        () => ensureSessionForLab(labIdToLoad),
        {
          onLab: (detail) => {
            setLab(detail);
            setActiveNodeName((curr) => curr || (detail.nodes[0]?.name ?? ""));
            setLoading(false);
          },
          onLabError: (err) => {
            setErrorInfo(classifyLabError(err));
            setLoading(false);
          },
          onSession: (snap) => {
            hydrateFromSnapshot(snap);
            setSessionLoading(false);
          },
          onSessionError: (err) => {
            setSessionErrorInfo(classifyLabError(err));
            setSessionLoading(false);
          },
        }
      );
    },
    [ensureSessionForLab, hydrateFromSnapshot]
  );

  useEffect(() => {
    if (!lab || !sessionSnapshot) return;
    const initialStatuses: Record<string, NodeBootStatus> = {};
    lab.nodes.forEach((n) => {
      const nodeStatus = sessionSnapshot.nodes[n.name]?.status;
      initialStatuses[n.name] =
        nodeStatus === "running" ? "running" : "booting";
    });
    setNodeStatuses((prev) =>
      Object.keys(prev).length > 0 ? prev : initialStatuses
    );
  }, [lab, sessionSnapshot]);

  useEffect(() => {
    loadLabData(selectedLabId);
    return scheduleIdlePrefetch();
  }, [selectedLabId, loadLabData]);

  // Display-only 1-second timer driven strictly by backend `expires_at`.
  useEffect(() => {
    if (!sessionSnapshot?.expires_at) return;
    setNowMs(Date.now());
    const id = window.setInterval(() => {
      setNowMs(Date.now());
    }, 1000);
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
  const isSessionExpired =
    sessionSnapshot?.status === "expired" ||
    sessionSnapshot?.status === "stopped" ||
    (remainingSeconds !== null && remainingSeconds <= 0);

  useEffect(() => {
    warned5MinRef.current = false;
    warned1MinRef.current = false;
    setSolutionData(null);
    setSolutionError(null);
  }, [sessionId]);

  useEffect(() => {
    if (remainingSeconds === null || remainingSeconds <= 0) return;
    if (remainingSeconds <= 300 && !warned5MinRef.current) {
      warned5MinRef.current = true;
      showToast("5 minutes remaining in this 1-hour lab session.");
    }
    if (remainingSeconds <= 60 && !warned1MinRef.current) {
      warned1MinRef.current = true;
      showToast("1 minute remaining before session expiry.");
    }
  }, [remainingSeconds, showToast]);

  // Poll GET /state every 20 seconds while tab is visible (paused when hidden),
  // skipping the initial poll when create/get hydrated task_states, and syncing
  // immediately whenever a command finishes in TerminalView.
  useEffect(() => {
    if (!sessionId) return;
    const alreadyHydrated = hydratedSessionIdRef.current === sessionId;
    if (!alreadyHydrated) {
      setReleasedFlag(null);
      setCheckingTasks(false);
    }

    const applyState = (state: SessionStateSnapshotEvent) => {
      setCompletedTaskIds(new Set(state.task_states.completed_task_ids));
      setCheckingTasks(state.task_states.checking);
      setReleasedFlag(state.flag ?? state.task_states.flag ?? null);
      if (state.expires_at) {
        setSessionSnapshot((prev) =>
          prev ? { ...prev, expires_at: state.expires_at } : prev
        );
      }
    };

    const poller = startSessionPoller({
      intervalMs: 20000,
      skipInitialPoll: alreadyHydrated,
      fetchState: () => getSessionState(sessionId),
      onState: applyState,
      onExpired: () => {
        setSessionSnapshot((prev) =>
          prev ? { ...prev, status: "expired" } : prev
        );
      },
      onAuthError: (_status, msg) => {
        setErrorInfo({
          kind: "error",
          title: "Session Authorization Error",
          detail: msg,
        });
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
  }, [sessionId]);

  // Desktop draggable splitter handlers
  useEffect(() => {
    const onMouseMove = (event: MouseEvent) => {
      if (!isDraggingRef.current || !splitContainerRef.current) return;
      const rect = splitContainerRef.current.getBoundingClientRect();
      if (rect.width <= 0) return;
      const rawPct = ((event.clientX - rect.left) / rect.width) * 100;
      const clamped = Math.min(72, Math.max(28, rawPct));
      setLeftPercent(clamped);
    };

    const onMouseUp = () => {
      if (isDraggingRef.current) {
        isDraggingRef.current = false;
        document.body.style.cursor = "";
        document.body.style.userSelect = "";
      }
    };

    window.addEventListener("mousemove", onMouseMove);
    window.addEventListener("mouseup", onMouseUp);
    return () => {
      window.removeEventListener("mousemove", onMouseMove);
      window.removeEventListener("mouseup", onMouseUp);
    };
  }, []);

  function startDraggingDivider() {
    isDraggingRef.current = true;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  }

  function handleDividerKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      setLeftPercent((p) => Math.max(28, p - 2));
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      setLeftPercent((p) => Math.min(72, p + 2));
    }
  }

  const handleNodeStatusChange = useCallback(
    (nodeName: string, status: NodeBootStatus) => {
      setNodeStatuses((prev) =>
        prev[nodeName] === status ? prev : { ...prev, [nodeName]: status }
      );
    },
    []
  );

  const handleSessionExpired = useCallback(() => {
    setSessionSnapshot((prev) =>
      prev ? { ...prev, status: "expired" } : prev
    );
  }, []);

  async function handleStartNewSession() {
    if (!lab) return;
    clearStoredSession(lab.metadata.id, sessionId);
    setLoading(true);
    setErrorInfo(null);
    try {
      const fresh = await createSession(lab.metadata.id);
      setSessionSnapshot(fresh);
      setSessionId(fresh.session_id);
      setCompletedTaskIds(new Set());
      setReleasedFlag(null);
      setResetNonce((n) => n + 1);
      terminalRef.current?.resetAll();
      showToast("Started a fresh 1-hour lab session.");
    } catch (err) {
      setErrorInfo(classifyLabError(err));
    } finally {
      setLoading(false);
    }
  }

  async function handleResetLab() {
    if (!lab || !sessionId) {
      setResetModalOpen(false);
      return;
    }
    setResetting(true);
    try {
      const updated = await resetSession(sessionId);
      setSessionSnapshot(updated);
      setCompletedTaskIds(new Set());
      setReleasedFlag(null);
      setResetNonce((n) => n + 1);
      setSolutionData(null);
      setSolutionError(null);
      const readyMap: Record<string, NodeBootStatus> = {};
      lab.nodes.forEach((n) => {
        readyMap[n.name] = "running";
      });
      setNodeStatuses(readyMap);
      terminalRef.current?.resetAll();
      setResetModalOpen(false);
      showToast("Lab environment reset to initial startup configs (expiry preserved).");
    } catch (err) {
      setResetModalOpen(false);
      if (err instanceof ApiError && err.status === 410) {
        handleSessionExpired();
      }
      showToast(
        err instanceof Error ? err.message : "Failed to reset lab session."
      );
    } finally {
      setResetting(false);
    }
  }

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

  function handleOpenScenario() {
    setConsoleOpen(true);
    setMobileConsoleOpen(true);
  }

  function handleSelectTopologyNode(nodeName: string) {
    setActiveNodeName(nodeName);
    setConsoleOpen(true);
    setMobileConsoleOpen(true);
  }

  async function handleSubmitFlag(value: string) {
    if (!lab || !sessionId) {
      return { valid: false, message: "No active lab session loaded." };
    }
    const result = await submitSessionFlag(sessionId, value);
    if (result.valid) {
      showToast("Lab completed");
    }
    return result;
  }

  const splitVars = {
    "--left-pane": `${leftPercent}%`,
    "--right-pane": `${100 - leftPercent}%`,
  } as CSSProperties;

  return (
    <div className="relative min-h-screen bg-[#F8FAFC] text-[#1E293B]">
      {/* Fixed vertical Feedback tab on left edge */}
      <button
        type="button"
        onClick={() => setFeedbackOpen(true)}
        className="fixed left-0 top-1/2 z-40 rounded-r-md bg-[#2563EB] px-1.5 py-3 text-[11px] font-semibold tracking-wide text-white shadow-md transition-colors hover:bg-[#1D4ED8] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB] focus-visible:ring-offset-1"
        style={{
          writingMode: "vertical-rl",
          transform: "translateY(-50%) rotate(180deg)",
        }}
      >
        Feedback
      </button>

      {/* Toast notification */}
      {toastMessage && (
        <div
          role="status"
          aria-live="polite"
          className="fixed right-4 top-4 z-50 flex items-center gap-2 rounded-lg border border-green-200 bg-[#16A34A] px-4 py-2.5 text-xs font-semibold text-white shadow-lg"
        >
          <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
          <span>{toastMessage}</span>
        </div>
      )}

      {/* Error State (only when public lab definition itself failed to load) */}
      {!loading && errorInfo && !lab && (
        <div className="flex min-h-screen items-center justify-center p-6">
          <div className="w-full max-w-md rounded-lg border border-red-200 bg-white p-6 text-center shadow-xs">
            <AlertCircle
              className="mx-auto h-8 w-8 text-red-500"
              aria-hidden="true"
            />
            <h1 className="mt-3 text-base font-semibold text-[#1E293B]">
              {errorInfo.title}
            </h1>
            <p className="mt-1 text-xs text-[#64748B]">{errorInfo.detail}</p>
            <button
              type="button"
              onClick={() => loadLabData(selectedLabId)}
              className="mt-4 inline-flex h-9 items-center rounded-md bg-[#2563EB] px-4 text-xs font-semibold text-white hover:bg-[#1D4ED8] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
            >
              Retry
            </button>
          </div>
        </div>
      )}

      {/* Empty State */}
      {!loading && !errorInfo && !lab && (
        <div className="flex min-h-screen items-center justify-center p-6">
          <div className="w-full max-w-md rounded-lg border border-[#E2E8F0] bg-white p-6 text-center shadow-xs">
            <h1 className="text-base font-semibold text-[#1E293B]">
              No labs found
            </h1>
            <p className="mt-1 text-xs text-[#64748B]">
              Add a valid lab definition under the <code>labs/</code>{" "}
              directory to get started.
            </p>
          </div>
        </div>
      )}

      {/* Main Split Workspace — renders shell immediately while lab/session load */}
      {(loading || lab) && (
        <div
          ref={splitContainerRef}
          style={splitVars}
          className="flex min-h-screen flex-col lg:h-screen lg:flex-row lg:overflow-hidden"
        >
          {/* LEFT PANE (full width while console hidden, 50% default when Open Scenario is active) */}
          <div
            className={`flex flex-col bg-[#F8FAFC] lg:h-screen lg:shrink-0 lg:overflow-y-auto lg:pb-8 ${
              consoleOpen ? "lg:w-[var(--left-pane)]" : "w-full"
            } ${consoleOpen && mobileConsoleOpen ? "pb-[54vh]" : "pb-16"}`}
          >
            <main
              className={`mx-auto w-full space-y-5 px-6 py-5 pl-8 ${
                consoleOpen ? "max-w-3xl" : "max-w-4xl"
              }`}
            >
              <LabHeader
                title={
                  lab?.metadata.title ??
                  "EtherChannel, VLANs & Inter-VLAN Routing"
                }
                completedTasks={completedTaskIds.size}
                totalTasks={lab?.tasks.length ?? 6}
                onHelpAction={(action) => {
                  if (action === "solution") {
                    setSolutionError(null);
                    setSolutionCopiedDevice(null);
                  }
                  setHelpModal(action);
                }}
                onResetClick={() => setResetModalOpen(true)}
                showCatalogButton={false}
              />

              {/* Runtime status skeleton while session is connecting */}
              {!sessionSnapshot && sessionLoading && (
                <div
                  role="status"
                  aria-label="Connecting to lab session"
                  className="flex items-center justify-between gap-2 rounded-lg border border-[#E2E8F0] bg-white px-3.5 py-2.5 text-xs shadow-2xs"
                >
                  <div className="flex items-center gap-2 text-[#64748B]">
                    <Loader2
                      className="h-3.5 w-3.5 animate-spin text-[#2563EB]"
                      aria-hidden="true"
                    />
                    <span>Starting isolated lab session...</span>
                  </div>
                  <div className="h-3.5 w-24 animate-pulse rounded bg-slate-200" />
                </div>
              )}

              {/* Independent session error banner (lab overview stays usable) */}
              {!sessionSnapshot && !sessionLoading && sessionErrorInfo && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs text-red-800">
                  <div className="flex items-center gap-2">
                    <AlertCircle className="h-4 w-4 shrink-0 text-red-500" aria-hidden="true" />
                    <span>
                      <strong>{sessionErrorInfo.title}:</strong>{" "}
                      {sessionErrorInfo.detail}
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={() => retrySessionOnly(selectedLabId)}
                    className="rounded bg-[#2563EB] px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-[#1D4ED8]"
                  >
                    Retry Session
                  </button>
                </div>
              )}

              {/* Runtime status, backend-driven countdown & prerequisite banner */}
              {sessionSnapshot && (
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[#E2E8F0] bg-white px-3.5 py-2 text-xs shadow-2xs">
                    <div className="flex items-center gap-2">
                      <span
                        className={`inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold capitalize ${
                          isSessionExpired
                            ? "bg-red-100 text-red-700"
                            : sessionSnapshot.status === "ready"
                              ? "bg-emerald-100 text-emerald-700"
                              : sessionSnapshot.status === "failed"
                                ? "bg-red-100 text-red-700"
                                : "bg-amber-100 text-amber-800"
                        }`}
                      >
                        {isSessionExpired ? "expired" : sessionSnapshot.status}
                      </span>
                      <span className="text-[#64748B]">
                        Mode:{" "}
                        <strong className="font-medium text-[#1E293B]">
                          {sessionSnapshot.driver === "simulator"
                            ? "Simulated networking lab"
                            : sessionSnapshot.is_real_emulation
                              ? sessionSnapshot.driver
                              : `${sessionSnapshot.driver} (no real emulation)`}
                        </strong>
                      </span>
                    </div>

                    <div className="flex items-center gap-2">
                      {remainingSeconds !== null && (
                        <span
                          className={`inline-flex items-center gap-1 font-mono text-[11px] font-medium ${
                            remainingSeconds <= 60
                              ? "text-red-700"
                              : remainingSeconds <= 300
                                ? "text-amber-700"
                                : "text-[#475569]"
                          }`}
                        >
                          <Clock className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                          <span>{formatCountdown(remainingSeconds)} remaining</span>
                        </span>
                      )}
                      {isSessionExpired && (
                        <button
                          type="button"
                          onClick={handleStartNewSession}
                          className="rounded bg-[#2563EB] px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-[#1D4ED8]"
                        >
                          Start New Session
                        </button>
                      )}
                    </div>
                  </div>

                  {sessionSnapshot.driver === "simulator" ? (
                    <div className="flex items-start gap-2 rounded-lg border border-blue-200 bg-blue-50 px-3.5 py-2 text-[11px] text-blue-900">
                      <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-blue-600" aria-hidden="true" />
                      <span>
                        <strong>Simulated networking lab:</strong> Switch CLI,
                        VLANs, LACP EtherChannel, and SVIs run in a
                        deterministic educational simulator (not actual Cisco
                        IOS, Windows, or real ICMP packets; only the documented
                        lab command subset is supported).
                      </span>
                    </div>
                  ) : (
                    !sessionSnapshot.is_real_emulation && (
                      <div className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2 text-[11px] text-amber-900">
                        <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" aria-hidden="true" />
                        <span>
                          <strong>Development stub active:</strong> No real Cisco
                          virtual switch appliance or packet network is attached on
                          this backend. Switch prompts, packet forwarding, and task
                          completion checks remain locked until a verified CML or
                          licensed GNS3 host is configured.
                        </span>
                      </div>
                    )
                  )}

                  {isSessionExpired && (
                    <div className="flex items-center justify-between gap-2 rounded-lg border border-red-200 bg-red-50 px-3.5 py-2 text-[11px] text-red-800">
                      <span>
                        <strong>Session expired:</strong> The 1-hour lab
                        window has ended. Start a fresh session to continue.
                      </span>
                    </div>
                  )}
                </div>
              )}

              {lab ? (
                <LabCard
                  lab={lab}
                  releasedFlag={releasedFlag}
                  resetKey={resetNonce}
                  onOpenScenario={handleOpenScenario}
                  onSelectNode={handleSelectTopologyNode}
                  onSubmitFlag={handleSubmitFlag}
                />
              ) : (
                <section
                  aria-label="Loading lab details"
                  className="overflow-hidden rounded-lg border border-[#E2E8F0] bg-white shadow-xs"
                >
                  <div className="flex items-center justify-between bg-[#0F2A4A] px-4 py-3 text-white">
                    <div className="h-4 w-56 animate-pulse rounded bg-white/20" />
                    <div className="h-4 w-4 animate-pulse rounded bg-white/20" />
                  </div>
                  <div className="space-y-4 p-5">
                    <div className="h-4 w-5/6 animate-pulse rounded bg-slate-200" />
                    <div className="h-48 animate-pulse rounded-md bg-slate-100" />
                    <div className="h-32 animate-pulse rounded-md bg-slate-100" />
                  </div>
                </section>
              )}
            </main>
          </div>

          {/* DRAGGABLE DIVIDER & RIGHT CONSOLE PANE (opens when Open Scenario is clicked) */}
          {consoleOpen && lab && (
            <>
              <div
                role="separator"
                tabIndex={0}
                aria-orientation="vertical"
                aria-label="Resize lab description and console panes"
                aria-valuemin={28}
                aria-valuemax={72}
                aria-valuenow={Math.round(leftPercent)}
                onMouseDown={startDraggingDivider}
                onKeyDown={handleDividerKeyDown}
                className="hidden w-1.5 shrink-0 cursor-col-resize items-center justify-center bg-[#E2E8F0] transition-colors hover:bg-[#2563EB] focus-visible:bg-[#2563EB] focus-visible:outline-none lg:flex"
              >
                <GripVertical
                  className="h-4 w-4 text-[#64748B]"
                  aria-hidden="true"
                />
              </div>

              <aside
                aria-label="Lab console pane"
                className={`fixed inset-x-0 bottom-0 z-30 flex flex-col border-t border-[#CBD5E1] bg-white shadow-2xl transition-[height] duration-200 lg:static lg:z-auto lg:h-screen lg:min-w-0 lg:flex-1 lg:overflow-hidden lg:border-t-0 lg:shadow-none ${
                  mobileConsoleOpen ? "h-[52vh]" : "h-11"
                }`}
              >
                <button
                  type="button"
                  onClick={() => setMobileConsoleOpen((prev) => !prev)}
                  aria-expanded={mobileConsoleOpen}
                  className="flex h-11 shrink-0 items-center justify-between border-b border-[#E2E8F0] bg-[#0F2A4A] px-4 text-xs font-semibold text-white lg:hidden"
                >
                  <span className="inline-flex items-center gap-2">
                    <TerminalIcon
                      className="h-3.5 w-3.5 text-[#60A5FA]"
                      aria-hidden="true"
                    />
                    <span>Lab Console ({activeNodeName || "Devices"})</span>
                  </span>
                  {mobileConsoleOpen ? (
                    <ChevronDown className="h-4 w-4" aria-hidden="true" />
                  ) : (
                    <ChevronUp className="h-4 w-4" aria-hidden="true" />
                  )}
                </button>

                <div
                  className={`min-h-0 flex-1 flex-col ${
                    mobileConsoleOpen ? "flex" : "hidden lg:flex"
                  }`}
                >
                  <TaskChecklist
                    labName={lab.metadata.title}
                    tasks={lab.tasks}
                    completedTaskIds={completedTaskIds}
                    checking={checkingTasks}
                    onCloseConsole={() => setConsoleOpen(false)}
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
                      sessionId={isSessionExpired ? null : sessionId}
                      nodes={lab.nodes}
                      activeNodeName={activeNodeName}
                      nodeStatuses={nodeStatuses}
                      onNodeStatusChange={handleNodeStatusChange}
                      onSessionExpired={handleSessionExpired}
                    />
                  </Suspense>
                </div>
              </aside>
            </>
          )}
        </div>
      )}

      {/* Help Modal */}
      <Modal
        open={helpModal !== null && lab !== null}
        title={
          helpModal === "hint"
            ? "Lab Hints"
            : helpModal === "solution"
              ? "Reference Solution"
              : "Topology Info"
        }
        onClose={() => setHelpModal(null)}
        maxWidthClass="max-w-2xl"
      >
        {lab && helpModal === "hint" && (
          <div className="space-y-2.5">
            {lab.metadata.hints.length === 0 ? (
              <p className="text-xs text-[#64748B]">
                No hints defined for this lab.
              </p>
            ) : (
              <ul className="list-disc space-y-2 pl-5 text-xs leading-relaxed text-[#1E293B]">
                {lab.metadata.hints.map((hint, idx) => (
                  <li key={idx}>{hint}</li>
                ))}
              </ul>
            )}
          </div>
        )}

        {lab && helpModal === "solution" && (
          <div className="space-y-3">
            {!solutionData ? (
              <div className="space-y-3">
                <p className="text-xs leading-relaxed text-[#475569]">
                  Viewing the solution is logged. Continue?
                </p>
                <p className="text-[11px] text-[#64748B]">
                  Opening the solution does not apply commands automatically,
                  complete tasks, or release the session flag.
                </p>
                {solutionError && (
                  <p className="rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
                    {solutionError}
                  </p>
                )}
                <div className="flex justify-end gap-2">
                  <button
                    type="button"
                    disabled={solutionLoading}
                    onClick={() => setHelpModal(null)}
                    className="h-8 rounded-md border border-[#E2E8F0] bg-white px-3 text-xs font-medium text-[#1E293B] hover:bg-[#F8FAFC] disabled:opacity-50"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    disabled={solutionLoading || !sessionId}
                    onClick={async () => {
                      if (!sessionId) return;
                      setSolutionLoading(true);
                      setSolutionError(null);
                      try {
                        const res = await getSessionSolution(sessionId);
                        setSolutionData(res);
                        setSolutionActiveDevice(res.blocks[0]?.device ?? "");
                      } catch (err) {
                        if (err instanceof ApiError && err.status === 410) {
                          handleSessionExpired();
                          setSolutionError(
                            "Session expired. Start a fresh session to view the solution."
                          );
                        } else {
                          setSolutionError(
                            err instanceof Error
                              ? err.message
                              : "Failed to load solution."
                          );
                        }
                      } finally {
                        setSolutionLoading(false);
                      }
                    }}
                    className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[#2563EB] px-3 text-xs font-semibold text-white hover:bg-[#1D4ED8] disabled:opacity-60"
                  >
                    {solutionLoading && (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                    )}
                    <span>{solutionLoading ? "Loading..." : "Continue"}</span>
                  </button>
                </div>
              </div>
            ) : (
              <div className="space-y-3">
                {solutionData.summary && (
                  <p className="text-xs leading-relaxed text-[#1E293B]">
                    {solutionData.summary}
                  </p>
                )}
                <p className="rounded-md border border-blue-200 bg-blue-50 px-3 py-2 text-[11px] text-blue-900">
                  Copy a command block below and paste it directly into the
                  corresponding device tab in the terminal pane. Multi-line
                  pastes run one line at a time in order.
                </p>

                {solutionData.blocks.length === 0 ? (
                  <p className="text-xs text-[#64748B]">
                    No solution commands defined for this lab.
                  </p>
                ) : (
                  <>
                    <div className="flex flex-wrap gap-1.5 border-b border-[#E2E8F0] pb-2">
                      {solutionData.blocks.map((block) => {
                        const active =
                          (solutionActiveDevice || solutionData.blocks[0]?.device) ===
                          block.device;
                        return (
                          <button
                            key={block.device}
                            type="button"
                            onClick={() => setSolutionActiveDevice(block.device)}
                            className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                              active
                                ? "bg-[#0F2A4A] text-white"
                                : "border border-[#E2E8F0] bg-white text-[#1E293B] hover:bg-[#F8FAFC]"
                            }`}
                          >
                            {block.device}
                          </button>
                        );
                      })}
                    </div>

                    {(() => {
                      const activeBlock =
                        solutionData.blocks.find(
                          (b) => b.device === solutionActiveDevice
                        ) ?? solutionData.blocks[0];
                      if (!activeBlock) return null;
                      const isCopied = solutionCopiedDevice === activeBlock.device;
                      return (
                        <div className="space-y-2">
                          <div className="flex items-start justify-between gap-2">
                            <div>
                              <h4 className="text-xs font-semibold text-[#0F2A4A]">
                                {activeBlock.title}
                              </h4>
                              <p className="mt-0.5 text-[11px] leading-relaxed text-[#475569]">
                                {activeBlock.explanation}
                              </p>
                            </div>
                            <button
                              type="button"
                              onClick={async () => {
                                try {
                                  await navigator.clipboard.writeText(activeBlock.commands);
                                  setSolutionCopiedDevice(activeBlock.device);
                                  window.setTimeout(() => {
                                    setSolutionCopiedDevice((curr) =>
                                      curr === activeBlock.device ? null : curr
                                    );
                                  }, 2000);
                                } catch {
                                  // Ignore clipboard errors
                                }
                              }}
                              className="inline-flex shrink-0 items-center gap-1 rounded border border-[#E2E8F0] bg-white px-2.5 py-1 text-[11px] font-medium text-[#1E293B] hover:bg-[#F8FAFC]"
                            >
                              {isCopied ? (
                                <>
                                  <Check className="h-3 w-3 text-emerald-600" aria-hidden="true" />
                                  <span>Copied!</span>
                                </>
                              ) : (
                                <>
                                  <Copy className="h-3 w-3 text-[#64748B]" aria-hidden="true" />
                                  <span>Copy {activeBlock.device}</span>
                                </>
                              )}
                            </button>
                          </div>
                          <pre className="max-h-72 overflow-y-auto rounded-md bg-[#0A0A0A] p-3 font-mono text-[11px] leading-relaxed text-slate-200">
                            {activeBlock.commands}
                          </pre>
                        </div>
                      );
                    })()}
                  </>
                )}
              </div>
            )}
          </div>
        )}

        {lab && helpModal === "topology" && (
          <div className="space-y-4">
            {lab.metadata.scenario_description && (
              <p className="text-xs leading-relaxed text-[#1E293B]">
                {lab.metadata.scenario_description}
              </p>
            )}
            <div>
              <h3 className="mb-2 text-xs font-semibold text-[#0F2A4A]">
                Devices ({lab.nodes.length})
              </h3>
              <div className="overflow-hidden rounded-md border border-[#E2E8F0]">
                <table className="w-full text-left text-xs">
                  <thead className="bg-[#F8FAFC] text-[#64748B]">
                    <tr>
                      <th className="px-3 py-1.5 font-medium">Name</th>
                      <th className="px-3 py-1.5 font-medium">Type</th>
                      <th className="px-3 py-1.5 font-medium">Image</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#E2E8F0]">
                    {lab.nodes.map((node) => (
                      <tr key={node.name}>
                        <td className="px-3 py-1.5 font-semibold">{node.name}</td>
                        <td className="px-3 py-1.5 text-[#64748B]">{node.type}</td>
                        <td className="px-3 py-1.5 font-mono text-[11px] text-[#64748B]">
                          {node.image}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}
      </Modal>

      {/* Reset Confirmation Modal */}
      <Modal
        open={resetModalOpen}
        title="Reset Lab Environment"
        onClose={() => !resetting && setResetModalOpen(false)}
        maxWidthClass="max-w-sm"
      >
        <p className="text-xs leading-relaxed text-[#475569]">
          This will restore all devices to their initial startup configurations
          and clear completed task progress. Continue?
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <button
            type="button"
            disabled={resetting}
            onClick={() => setResetModalOpen(false)}
            className="h-8 rounded-md border border-[#E2E8F0] bg-white px-3 text-xs font-medium text-[#1E293B] hover:bg-[#F8FAFC] disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={resetting}
            onClick={handleResetLab}
            className="h-8 rounded-md bg-[#2563EB] px-3 text-xs font-semibold text-white hover:bg-[#1D4ED8] disabled:opacity-60"
          >
            {resetting ? "Resetting..." : "Confirm Reset"}
          </button>
        </div>
      </Modal>

      {/* Feedback Modal */}
      <Modal
        open={feedbackOpen}
        title="Send Lab Feedback"
        onClose={() => setFeedbackOpen(false)}
        maxWidthClass="max-w-md"
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setFeedbackOpen(false);
            setFeedbackText("");
            showToast("Thank you for your feedback!");
          }}
          className="space-y-3"
        >
          <textarea
            rows={4}
            required
            value={feedbackText}
            onChange={(e) => setFeedbackText(e.target.value)}
            placeholder="Share a bug report or suggestion about this lab..."
            className="w-full rounded-md border border-[#E2E8F0] p-2.5 text-xs text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
          />
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setFeedbackOpen(false)}
              className="h-8 rounded-md border border-[#E2E8F0] px-3 text-xs font-medium text-[#1E293B]"
            >
              Cancel
            </button>
            <button
              type="submit"
              className="h-8 rounded-md bg-[#2563EB] px-3 text-xs font-semibold text-white hover:bg-[#1D4ED8]"
            >
              Submit Feedback
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
