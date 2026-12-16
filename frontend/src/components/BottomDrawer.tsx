import { Suspense, lazy, useEffect, useRef, useState, type KeyboardEvent } from "react";
import {
  Check,
  Copy,
  Globe,
  GripHorizontal,
  Maximize2,
  Minimize2,
  Monitor,
  Server,
  Settings,
  Terminal as TerminalIcon,
  Trash2,
  X,
} from "lucide-react";
import type { LabNode, NodeBootStatus } from "../types/lab";
import type { TerminalViewHandle } from "./TerminalView";
import { TerminalSkeletonFallback } from "./SuspenseFallbacks";

const TerminalView = lazy(() => import("./TerminalView"));

type PcDrawerMode = "desktop" | "terminal" | "services";

export interface BottomDrawerProps {
  open: boolean;
  sessionId: string | null;
  allNodes: LabNode[];
  startupConfigs?: Record<string, string>;
  openTabNames: string[];
  activeTabName: string;
  nodeStatuses: Record<string, NodeBootStatus>;
  onSelectTab: (name: string) => void;
  onCloseTab: (name: string) => void;
  onCloseDrawer: () => void;
  onNodeStatusChange: (name: string, status: NodeBootStatus) => void;
  onSessionExpired?: () => void;
}

const STATUS_DOT: Record<NodeBootStatus, string> = {
  running: "bg-[#16A34A]",
  booting: "bg-amber-500 animate-pulse",
  reconnecting: "bg-amber-500 animate-pulse",
  disconnected: "bg-slate-400",
};

export function BottomDrawer({
  open,
  sessionId,
  allNodes,
  startupConfigs = {},
  openTabNames,
  activeTabName,
  nodeStatuses,
  onSelectTab,
  onCloseTab,
  onCloseDrawer,
  onNodeStatusChange,
  onSessionExpired,
}: BottomDrawerProps) {
  const [heightPx, setHeightPx] = useState(290);
  const [expanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState(false);
  const [pcModes, setPcModes] = useState<Record<string, PcDrawerMode>>({});
  const isDraggingRef = useRef(false);
  const terminalRef = useRef<TerminalViewHandle>(null);

  useEffect(() => {
    const onMouseMove = (event: MouseEvent) => {
      if (!isDraggingRef.current) return;
      const nextHeight = window.innerHeight - event.clientY;
      const maxH = Math.round(window.innerHeight * 0.8);
      setHeightPx(Math.min(maxH, Math.max(160, nextHeight)));
      setExpanded(false);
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

  if (!open) return null;

  const activeHeight = expanded
    ? Math.round(window.innerHeight * 0.72)
    : heightPx;

  const openNodes = openTabNames
    .map((name) => allNodes.find((n) => n.name === name))
    .filter((n): n is LabNode => Boolean(n));

  const activeNode = allNodes.find((n) => n.name === activeTabName);
  const isActivePc = activeNode?.type === "lab_pc" || activeNode?.type === "vpcs";
  const activePcMode: PcDrawerMode = isActivePc
    ? pcModes[activeTabName] ?? "desktop"
    : "terminal";

  async function handleCopy() {
    const txt = terminalRef.current?.getTextContent() ?? "";
    if (!txt) return;
    try {
      await navigator.clipboard.writeText(txt);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Ignore clipboard failures
    }
  }

  function handleGripKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key === "ArrowUp") {
      e.preventDefault();
      setHeightPx((h) => Math.min(Math.round(window.innerHeight * 0.8), h + 24));
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      setHeightPx((h) => Math.max(160, h - 24));
    }
  }

  const pcConfigLines = (startupConfigs[activeTabName] || "")
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  const ipCfg = pcConfigLines.find((l) => l.startsWith("ip ")) || "Not configured";

  return (
    <section
      aria-label="Sandbox terminal drawer"
      style={{ height: `${activeHeight}px` }}
      className="relative z-30 flex shrink-0 flex-col border-t border-[#CBD5E1] bg-white shadow-[0_-4px_18px_rgba(15,23,42,0.08)]"
    >
      {/* Draggable splitter grip */}
      <div
        role="separator"
        tabIndex={0}
        aria-orientation="horizontal"
        aria-label="Resize terminal drawer"
        onMouseDown={() => {
          isDraggingRef.current = true;
          document.body.style.cursor = "row-resize";
          document.body.style.userSelect = "none";
        }}
        onKeyDown={handleGripKeyDown}
        className="flex h-3 w-full cursor-row-resize items-center justify-center bg-[#F8FAFC] hover:bg-[#E2E8F0] focus-visible:bg-[#E2E8F0] focus-visible:outline-none"
      >
        <GripHorizontal className="h-3.5 w-3.5 text-[#94A3B8]" aria-hidden="true" />
      </div>

      {/* Tabs & drawer actions */}
      <div className="flex h-9 items-center justify-between border-b border-[#E2E8F0] bg-[#F8FAFC] px-2">
        <div
          role="tablist"
          aria-label="Opened device consoles"
          className="flex min-w-0 flex-1 items-center gap-1 overflow-x-auto"
        >
          {openTabNames.map((name) => {
            const isActive = name === activeTabName;
            const status = nodeStatuses[name] ?? "booting";
            return (
              <div
                key={name}
                role="tab"
                aria-selected={isActive}
                className={`inline-flex h-8 shrink-0 items-center gap-1.5 rounded-t-md border-b-2 px-2.5 text-xs transition-colors ${
                  isActive
                    ? "border-[#2563EB] bg-white font-semibold text-[#2563EB]"
                    : "border-transparent font-medium text-[#64748B] hover:text-[#1E293B]"
                }`}
              >
                <button
                  type="button"
                  onClick={() => onSelectTab(name)}
                  className="inline-flex items-center gap-1.5 focus-visible:outline-none"
                >
                  <span className={`h-2 w-2 rounded-full ${STATUS_DOT[status]}`} />
                  <span>{name}</span>
                </button>
                <button
                  type="button"
                  aria-label={`Close ${name} tab`}
                  onClick={(e) => {
                    e.stopPropagation();
                    onCloseTab(name);
                  }}
                  className="rounded p-0.5 text-[#94A3B8] hover:bg-[#E2E8F0] hover:text-[#1E293B]"
                >
                  <X className="h-3 w-3" aria-hidden="true" />
                </button>
              </div>
            );
          })}
        </div>

        <div className="flex items-center gap-1.5 pl-2">
          {isActivePc && (
            <div className="mr-1 flex items-center gap-0.5 rounded-md border border-[#E2E8F0] bg-white p-0.5">
              <button
                type="button"
                onClick={() =>
                  setPcModes((p) => ({ ...p, [activeTabName]: "desktop" }))
                }
                className={`inline-flex h-6 items-center gap-1 rounded px-2 text-[11px] font-medium transition-colors ${
                  activePcMode === "desktop"
                    ? "bg-[#2563EB] text-white"
                    : "text-[#475569] hover:bg-[#F1F5F9]"
                }`}
              >
                <Monitor className="h-3 w-3" aria-hidden="true" />
                <span>Desktop</span>
              </button>
              <button
                type="button"
                onClick={() =>
                  setPcModes((p) => ({ ...p, [activeTabName]: "terminal" }))
                }
                className={`inline-flex h-6 items-center gap-1 rounded px-2 text-[11px] font-medium transition-colors ${
                  activePcMode === "terminal"
                    ? "bg-[#2563EB] text-white"
                    : "text-[#475569] hover:bg-[#F1F5F9]"
                }`}
              >
                <TerminalIcon className="h-3 w-3" aria-hidden="true" />
                <span>Terminal</span>
              </button>
              <button
                type="button"
                onClick={() =>
                  setPcModes((p) => ({ ...p, [activeTabName]: "services" }))
                }
                className={`inline-flex h-6 items-center gap-1 rounded px-2 text-[11px] font-medium transition-colors ${
                  activePcMode === "services"
                    ? "bg-[#2563EB] text-white"
                    : "text-[#475569] hover:bg-[#F1F5F9]"
                }`}
              >
                <Server className="h-3 w-3" aria-hidden="true" />
                <span>Services</span>
              </button>
            </div>
          )}

          {openTabNames.length > 0 && activePcMode === "terminal" && (
            <button
              type="button"
              onClick={handleCopy}
              title="Copy terminal contents"
              className="inline-flex h-7 items-center gap-1 rounded-md border border-[#E2E8F0] bg-white px-2 text-[11px] font-medium text-[#1E293B] hover:bg-[#F1F5F9]"
            >
              {copied ? (
                <>
                  <Check className="h-3 w-3 text-[#16A34A]" aria-hidden="true" />
                  <span className="text-[#16A34A]">Copied</span>
                </>
              ) : (
                <>
                  <Copy className="h-3 w-3 text-[#64748B]" aria-hidden="true" />
                  <span>Copy</span>
                </>
              )}
            </button>
          )}

          <button
            type="button"
            aria-label={expanded ? "Restore drawer size" : "Expand drawer"}
            title={expanded ? "Restore drawer size" : "Expand drawer"}
            onClick={() => setExpanded((p) => !p)}
            className="inline-flex h-7 w-7 items-center justify-center rounded-md text-[#64748B] hover:bg-[#E2E8F0]/70 hover:text-[#1E293B]"
          >
            {expanded ? (
              <Minimize2 className="h-3.5 w-3.5" aria-hidden="true" />
            ) : (
              <Maximize2 className="h-3.5 w-3.5" aria-hidden="true" />
            )}
          </button>

          <button
            type="button"
            aria-label="Close terminal drawer"
            title="Close terminal drawer"
            onClick={onCloseDrawer}
            className="inline-flex h-7 w-7 items-center justify-center rounded-md text-[#64748B] hover:bg-[#E2E8F0]/70 hover:text-[#1E293B]"
          >
            <X className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        </div>
      </div>

      {/* Body */}
      {openNodes.length === 0 ? (
        <div className="flex flex-1 items-center justify-center bg-[#0A0A0A] text-xs text-slate-400">
          Double-click a device node on the canvas to open its console.
        </div>
      ) : activePcMode === "desktop" ? (
        <div
          className="relative flex flex-1 flex-col justify-between overflow-hidden"
          style={{
            background:
              "linear-gradient(180deg, #1E3A8A 0%, #3B82F6 45%, #0F172A 100%)",
          }}
        >
          <div className="grid w-fit grid-cols-2 gap-3 p-4 text-[11px] font-medium text-white">
            <button
              type="button"
              onClick={() =>
                setPcModes((p) => ({ ...p, [activeTabName]: "services" }))
              }
              className="flex w-20 flex-col items-center gap-1 rounded p-1.5 hover:bg-white/15"
            >
              <Settings className="h-6 w-6 text-slate-100" aria-hidden="true" />
              <span>Settings</span>
            </button>
            <button
              type="button"
              onClick={() =>
                setPcModes((p) => ({ ...p, [activeTabName]: "terminal" }))
              }
              className="flex w-20 flex-col items-center gap-1 rounded p-1.5 hover:bg-white/15"
            >
              <TerminalIcon className="h-6 w-6 text-emerald-300" aria-hidden="true" />
              <span className="text-center leading-tight">Command Prompt</span>
            </button>
            <button
              type="button"
              onClick={() =>
                setPcModes((p) => ({ ...p, [activeTabName]: "services" }))
              }
              className="flex w-20 flex-col items-center gap-1 rounded p-1.5 hover:bg-white/15"
            >
              <Monitor className="h-6 w-6 text-sky-200" aria-hidden="true" />
              <span>This PC</span>
            </button>
            <div className="flex w-20 flex-col items-center gap-1 rounded p-1.5 opacity-80">
              <Trash2 className="h-6 w-6 text-slate-200" aria-hidden="true" />
              <span>Recycle Bin</span>
            </div>
          </div>

          <div className="flex h-7 items-center justify-between bg-slate-900/85 px-3 text-[11px] text-slate-200 backdrop-blur-xs">
            <div className="flex items-center gap-2">
              <Globe className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
              <span className="font-semibold">{activeTabName}</span>
              <span className="font-mono text-[10px] text-slate-400">
                {ipCfg}
              </span>
            </div>
            <button
              type="button"
              onClick={() =>
                setPcModes((p) => ({ ...p, [activeTabName]: "terminal" }))
              }
              className="rounded bg-[#2563EB] px-2 py-0.5 text-[10px] font-semibold text-white hover:bg-[#1D4ED8]"
            >
              Open CLI
            </button>
          </div>
        </div>
      ) : activePcMode === "services" ? (
        <div className="flex-1 overflow-y-auto bg-[#F8FAFC] p-4 text-xs text-[#1E293B]">
          <div className="mx-auto max-w-xl rounded-lg border border-[#E2E8F0] bg-white p-4 shadow-2xs">
            <h3 className="font-semibold text-[#0F2A4A]">
              {activeTabName} — Network &amp; Services
            </h3>
            <p className="mt-1 text-[#64748B]">
              Static IPv4 configuration applied to this Lab PC endpoint:
            </p>
            <pre className="mt-3 rounded-md bg-[#0A0A0A] p-3 font-mono text-xs text-slate-200">
              {pcConfigLines.join("\n") || "No startup commands"}
            </pre>
          </div>
        </div>
      ) : (
        <Suspense fallback={<TerminalSkeletonFallback />}>
          <TerminalView
            ref={terminalRef}
            sessionId={sessionId}
            nodes={openNodes}
            activeNodeName={activeTabName}
            nodeStatuses={nodeStatuses}
            onNodeStatusChange={onNodeStatusChange}
            onSessionExpired={onSessionExpired}
          />
        </Suspense>
      )}
    </section>
  );
}
