import { useState, type KeyboardEvent } from "react";
import { Check, Copy } from "lucide-react";
import type { LabNode, NodeBootStatus } from "../types/lab";

export interface DeviceTabsProps {
  nodes: LabNode[];
  activeNodeName: string;
  nodeStatuses: Record<string, NodeBootStatus>;
  onSelectNode: (name: string) => void;
  onCopyTerminal: () => Promise<boolean> | boolean;
}

const STATUS_DOT_CLASS: Record<NodeBootStatus, string> = {
  running: "bg-[#16A34A]",
  booting: "bg-amber-500 animate-pulse",
  reconnecting: "bg-amber-500 animate-pulse",
  disconnected: "bg-slate-400",
};

const STATUS_LABEL: Record<NodeBootStatus, string> = {
  running: "running",
  booting: "booting",
  reconnecting: "reconnecting",
  disconnected: "disconnected",
};

export function DeviceTabs({
  nodes,
  activeNodeName,
  nodeStatuses,
  onSelectNode,
  onCopyTerminal,
}: DeviceTabsProps) {
  const [copied, setCopied] = useState(false);

  async function handleCopy() {
    const ok = await onCopyTerminal();
    if (ok) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    }
  }

  function handleTabKeyDown(event: KeyboardEvent<HTMLButtonElement>, idx: number) {
    if (nodes.length === 0) return;
    if (event.key === "ArrowRight") {
      event.preventDefault();
      const next = nodes[(idx + 1) % nodes.length];
      onSelectNode(next.name);
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      const prev = nodes[(idx - 1 + nodes.length) % nodes.length];
      onSelectNode(prev.name);
    }
  }

  return (
    <div className="flex items-center justify-between border-b border-[#E2E8F0] bg-[#F8FAFC] px-2">
      <div
        role="tablist"
        aria-label="Lab devices"
        className="flex min-w-0 flex-1 items-center overflow-x-auto"
      >
        {nodes.length === 0 ? (
          <span className="px-3 py-2 text-xs text-[#64748B]">No devices</span>
        ) : (
          nodes.map((node, idx) => {
            const isActive = node.name === activeNodeName;
            const status = nodeStatuses[node.name] ?? "running";
            return (
              <button
                key={node.name}
                type="button"
                role="tab"
                aria-selected={isActive}
                tabIndex={isActive ? 0 : -1}
                onClick={() => onSelectNode(node.name)}
                onKeyDown={(e) => handleTabKeyDown(e, idx)}
                title={`${node.name} (${STATUS_LABEL[status]})`}
                className={`inline-flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[#2563EB] ${
                  isActive
                    ? "border-[#2563EB] bg-white font-bold text-[#2563EB]"
                    : "border-transparent font-medium text-[#64748B] hover:text-[#1E293B]"
                }`}
              >
                <span
                  className={`h-2 w-2 rounded-full ${STATUS_DOT_CLASS[status]}`}
                  aria-label={STATUS_LABEL[status]}
                />
                <span>{node.name}</span>
              </button>
            );
          })
        )}
      </div>

      <button
        type="button"
        onClick={handleCopy}
        disabled={nodes.length === 0}
        className="ml-2 inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-[#E2E8F0] bg-white px-2.5 text-xs font-medium text-[#1E293B] transition-colors hover:bg-[#F1F5F9] disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
      >
        {copied ? (
          <>
            <Check className="h-3.5 w-3.5 text-[#16A34A]" aria-hidden="true" />
            <span className="text-[#16A34A]">Copied</span>
          </>
        ) : (
          <>
            <Copy className="h-3.5 w-3.5 text-[#64748B]" aria-hidden="true" />
            <span>Copy</span>
          </>
        )}
      </button>
    </div>
  );
}
