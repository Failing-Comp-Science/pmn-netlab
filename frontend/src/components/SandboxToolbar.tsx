import { useEffect, useRef, useState } from "react";
import {
  Cable,
  Check,
  ChevronDown,
  CloudCheck,
  HardDrive,
  Laptop,
  Loader2,
  MousePointer,
  Network,
  Redo2,
  Router,
  Server,
  Shield,
  Square,
  Type,
  Undo2,
} from "lucide-react";
import type { GroupColor, NodeType } from "../types/lab";

export type SandboxToolMode = "select" | "link";

export interface SandboxToolbarProps {
  title: string;
  onTitleChange: (title: string) => void;
  saveStatus: "saved" | "saving" | "unsaved";
  activeColor: GroupColor;
  onColorChange: (color: GroupColor) => void;
  activeTool: SandboxToolMode;
  onToolChange: (tool: SandboxToolMode) => void;
  onAddDevice: (type: NodeType) => void;
  onAddTextLabel: () => void;
  onAddGroupBox: () => void;
  onFileAction: (action: "new" | "open" | "save" | "export") => void;
  canUndo: boolean;
  canRedo: boolean;
  onUndo: () => void;
  onRedo: () => void;
  sessionStatus: "idle" | "starting" | "running" | "error";
  onStartOrSyncSession: () => void;
}

const COLOR_SWATCHES: { id: GroupColor; label: string; hex: string }[] = [
  { id: "blue", label: "VLAN Blue", hex: "#2563EB" },
  { id: "green", label: "VLAN Green", hex: "#16A34A" },
  { id: "amber", label: "Amber", hex: "#D97706" },
  { id: "slate", label: "Slate", hex: "#475569" },
];

export function SandboxToolbar({
  title,
  onTitleChange,
  saveStatus,
  activeColor,
  onColorChange,
  activeTool,
  onToolChange,
  onAddDevice,
  onAddTextLabel,
  onAddGroupBox,
  onFileAction,
  canUndo,
  canRedo,
  onUndo,
  onRedo,
  sessionStatus,
  onStartOrSyncSession,
}: SandboxToolbarProps) {
  const [fileMenuOpen, setFileMenuOpen] = useState(false);
  const [swatchOpen, setSwatchOpen] = useState(false);
  const fileRef = useRef<HTMLDivElement>(null);
  const swatchRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onMouseDown = (e: MouseEvent) => {
      if (fileRef.current && !fileRef.current.contains(e.target as Node)) {
        setFileMenuOpen(false);
      }
      if (swatchRef.current && !swatchRef.current.contains(e.target as Node)) {
        setSwatchOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setFileMenuOpen(false);
        setSwatchOpen(false);
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  const currentSwatch =
    COLOR_SWATCHES.find((s) => s.id === activeColor) ?? COLOR_SWATCHES[0];

  return (
    <div className="pointer-events-none absolute left-4 right-4 top-3 z-20 flex flex-wrap items-center gap-2.5">
      {/* Card 1: Brand, autosave, editable title, swatch, File dropdown */}
      <div className="pointer-events-auto flex h-10 items-center gap-2 rounded-lg border border-[#E2E8F0] bg-white px-2.5 shadow-sm">
        <a
          href="/"
          title="Back to NetLab Labs"
          className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-1 text-xs font-bold text-[#0F2A4A] hover:bg-[#F8FAFC] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
        >
          <span className="inline-flex h-6 w-6 items-center justify-center rounded-md bg-[#2563EB] text-white">
            <Network className="h-3.5 w-3.5" aria-hidden="true" />
          </span>
          <span className="hidden sm:inline">NetLab</span>
        </a>

        <span
          title={
            saveStatus === "saving"
              ? "Saving..."
              : saveStatus === "saved"
                ? "Autosaved locally"
                : "Unsaved changes"
          }
          className="inline-flex items-center text-[#64748B]"
        >
          {saveStatus === "saving" ? (
            <Loader2 className="h-4 w-4 animate-spin text-[#2563EB]" aria-hidden="true" />
          ) : (
            <CloudCheck
              className={`h-4 w-4 ${
                saveStatus === "saved" ? "text-[#16A34A]" : "text-[#94A3B8]"
              }`}
              aria-hidden="true"
            />
          )}
        </span>

        <input
          type="text"
          aria-label="Sandbox topology title"
          value={title}
          onChange={(e) => onTitleChange(e.target.value)}
          className="h-7 w-32 rounded border border-transparent px-1.5 text-xs font-semibold text-[#1E293B] hover:border-[#E2E8F0] focus:border-[#2563EB] focus:bg-[#F8FAFC] focus:outline-none sm:w-44"
        />

        {/* Colour swatch dropdown */}
        <div className="relative" ref={swatchRef}>
          <button
            type="button"
            aria-label="Choose group box color"
            aria-expanded={swatchOpen}
            onClick={() => setSwatchOpen((p) => !p)}
            className="inline-flex h-7 items-center gap-1 rounded-md border border-[#E2E8F0] px-1.5 hover:bg-[#F8FAFC] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
          >
            <span
              className="h-3.5 w-3.5 rounded-full border border-black/15"
              style={{ backgroundColor: currentSwatch.hex }}
            />
            <ChevronDown className="h-3 w-3 text-[#64748B]" aria-hidden="true" />
          </button>
          {swatchOpen && (
            <div className="absolute left-0 top-full z-30 mt-1.5 w-36 rounded-lg border border-[#E2E8F0] bg-white p-1.5 shadow-lg">
              {COLOR_SWATCHES.map((swatch) => (
                <button
                  key={swatch.id}
                  type="button"
                  onClick={() => {
                    onColorChange(swatch.id);
                    setSwatchOpen(false);
                  }}
                  className="flex w-full items-center justify-between rounded-md px-2 py-1.5 text-xs text-[#1E293B] hover:bg-[#F8FAFC]"
                >
                  <span className="flex items-center gap-2">
                    <span
                      className="h-3 w-3 rounded-full"
                      style={{ backgroundColor: swatch.hex }}
                    />
                    <span>{swatch.label}</span>
                  </span>
                  {swatch.id === activeColor && (
                    <Check className="h-3.5 w-3.5 text-[#2563EB]" aria-hidden="true" />
                  )}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* File dropdown */}
        <div className="relative" ref={fileRef}>
          <button
            type="button"
            aria-haspopup="menu"
            aria-expanded={fileMenuOpen}
            onClick={() => setFileMenuOpen((p) => !p)}
            className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs font-medium text-[#1E293B] hover:bg-[#F1F5F9] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
          >
            <span>File</span>
            <ChevronDown className="h-3.5 w-3.5 text-[#64748B]" aria-hidden="true" />
          </button>
          {fileMenuOpen && (
            <div
              role="menu"
              className="absolute right-0 top-full z-30 mt-1.5 w-36 rounded-lg border border-[#E2E8F0] bg-white py-1 shadow-lg"
            >
              {(["new", "open", "save", "export"] as const).map((action) => (
                <button
                  key={action}
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setFileMenuOpen(false);
                    onFileAction(action);
                  }}
                  className="block w-full px-3 py-1.5 text-left text-xs capitalize text-[#1E293B] hover:bg-[#F8FAFC] focus-visible:bg-[#EFF6FF] focus-visible:outline-none"
                >
                  {action}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Card 2: Node & drawing tool icons */}
      <div
        role="toolbar"
        aria-label="Topology tools"
        className="pointer-events-auto flex h-10 items-center gap-0.5 rounded-lg border border-[#E2E8F0] bg-white px-1.5 shadow-sm"
      >
        <ToolButton
          label="Select / Move"
          active={activeTool === "select"}
          onClick={() => onToolChange("select")}
        >
          <MousePointer className="h-4 w-4" aria-hidden="true" />
        </ToolButton>

        <div className="mx-1 h-5 w-px bg-[#E2E8F0]" />

        <ToolButton label="Add Router" onClick={() => onAddDevice("router")}>
          <Router className="h-4 w-4" aria-hidden="true" />
        </ToolButton>
        <ToolButton label="Add Switch" onClick={() => onAddDevice("iosvl2")}>
          <HardDrive className="h-4 w-4" aria-hidden="true" />
        </ToolButton>
        <ToolButton label="Add Firewall" onClick={() => onAddDevice("firewall")}>
          <Shield className="h-4 w-4" aria-hidden="true" />
        </ToolButton>
        <ToolButton label="Add PC" onClick={() => onAddDevice("vpcs")}>
          <Laptop className="h-4 w-4" aria-hidden="true" />
        </ToolButton>
        <ToolButton label="Add Server" onClick={() => onAddDevice("server")}>
          <Server className="h-4 w-4" aria-hidden="true" />
        </ToolButton>

        <div className="mx-1 h-5 w-px bg-[#E2E8F0]" />

        <ToolButton
          label="Cable / Link Tool"
          active={activeTool === "link"}
          onClick={() =>
            onToolChange(activeTool === "link" ? "select" : "link")
          }
        >
          <Cable className="h-4 w-4" aria-hidden="true" />
        </ToolButton>
        <ToolButton label="Add Text Label" onClick={onAddTextLabel}>
          <Type className="h-4 w-4" aria-hidden="true" />
        </ToolButton>
        <ToolButton label="Add Group Box" onClick={onAddGroupBox}>
          <Square className="h-4 w-4" aria-hidden="true" />
        </ToolButton>
      </div>

      {/* Card 3: Undo & Redo pill */}
      <div className="pointer-events-auto flex h-10 items-center gap-0.5 rounded-lg border border-[#E2E8F0] bg-white px-1.5 shadow-sm">
        <ToolButton label="Undo" disabled={!canUndo} onClick={onUndo}>
          <Undo2 className="h-4 w-4" aria-hidden="true" />
        </ToolButton>
        <ToolButton label="Redo" disabled={!canRedo} onClick={onRedo}>
          <Redo2 className="h-4 w-4" aria-hidden="true" />
        </ToolButton>
      </div>

      {/* Session status / start pill */}
      <button
        type="button"
        onClick={onStartOrSyncSession}
        disabled={sessionStatus === "starting"}
        className={`pointer-events-auto inline-flex h-8 items-center gap-1.5 rounded-md px-3 text-xs font-semibold shadow-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB] ${
          sessionStatus === "running"
            ? "border border-green-200 bg-green-50 text-[#15803D] hover:bg-green-100"
            : "bg-[#2563EB] text-white hover:bg-[#1D4ED8]"
        }`}
      >
        {sessionStatus === "starting" ? (
          <>
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
            <span>Starting...</span>
          </>
        ) : sessionStatus === "running" ? (
          <>
            <span className="h-2 w-2 rounded-full bg-[#16A34A]" />
            <span>Sync Session</span>
          </>
        ) : (
          <span>Start Session</span>
        )}
      </button>
    </div>
  );
}

function ToolButton({
  label,
  active = false,
  disabled = false,
  onClick,
  children,
}: {
  label: string;
  active?: boolean;
  disabled?: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      aria-pressed={active || undefined}
      disabled={disabled}
      onClick={onClick}
      className={`inline-flex h-7 w-7 items-center justify-center rounded-md transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB] disabled:cursor-not-allowed disabled:opacity-40 ${
        active
          ? "bg-[#EFF6FF] text-[#2563EB]"
          : "text-[#475569] hover:bg-[#F1F5F9] hover:text-[#1E293B]"
      }`}
    >
      {children}
    </button>
  );
}
