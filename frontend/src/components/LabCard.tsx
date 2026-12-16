import { useState } from "react";
import { AppWindow, Check, ChevronDown, ChevronUp, Copy, Flag } from "lucide-react";
import type { LabDetail } from "../types/lab";
import { TopologyFigure } from "./TopologyFigure";
import { FlagForm } from "./FlagForm";
import { prefetchTerminalView } from "../utils/prefetch";

export interface LabCardProps {
  lab: LabDetail;
  releasedFlag?: string | null;
  resetKey?: number;
  onOpenScenario: () => void;
  onSelectNode?: (nodeName: string) => void;
  onSubmitFlag: (value: string) => Promise<{ valid: boolean; message?: string }> | { valid: boolean; message?: string };
}

function ObjectiveWithTooltip({
  objective,
  keyTerm,
  tooltip,
}: {
  objective: string;
  keyTerm?: string | null;
  tooltip?: string | null;
}) {
  if (!keyTerm || !tooltip) {
    return <p className="text-sm leading-relaxed text-[#1E293B]">{objective}</p>;
  }

  const idx = objective.toLowerCase().indexOf(keyTerm.toLowerCase());
  if (idx === -1) {
    return <p className="text-sm leading-relaxed text-[#1E293B]">{objective}</p>;
  }

  const before = objective.slice(0, idx);
  const matched = objective.slice(idx, idx + keyTerm.length);
  const after = objective.slice(idx + keyTerm.length);

  return (
    <p className="text-sm leading-relaxed text-[#1E293B]">
      {before}
      <span className="group relative inline-block">
        <button
          type="button"
          className="cursor-help border-b border-dotted border-[#2563EB] font-medium text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
          aria-describedby="lab-key-term-tooltip"
        >
          {matched}
        </button>
        <span
          id="lab-key-term-tooltip"
          role="tooltip"
          className="pointer-events-none invisible absolute left-0 top-full z-20 mt-1.5 w-64 rounded-md bg-[#0F2A4A] p-2.5 text-xs font-normal leading-snug text-white opacity-0 shadow-lg transition-opacity group-hover:visible group-hover:opacity-100 group-focus-within:visible group-focus-within:opacity-100"
        >
          {tooltip}
        </span>
      </span>
      {after}
    </p>
  );
}

export function LabCard({
  lab,
  releasedFlag,
  resetKey = 0,
  onOpenScenario,
  onSelectNode,
  onSubmitFlag,
}: LabCardProps) {
  const [expanded, setExpanded] = useState(true);
  const [copiedFlag, setCopiedFlag] = useState(false);

  async function handleCopyReleasedFlag() {
    if (!releasedFlag) return;
    try {
      await navigator.clipboard.writeText(releasedFlag);
      setCopiedFlag(true);
      window.setTimeout(() => setCopiedFlag(false), 1500);
    } catch {
      // Ignore clipboard failures
    }
  }

  return (
    <section
      aria-label={`Lab section ${lab.metadata.title}`}
      className="overflow-hidden rounded-lg border border-[#E2E8F0] bg-white shadow-xs"
    >
      <button
        type="button"
        aria-expanded={expanded}
        onClick={() => setExpanded((prev) => !prev)}
        className="flex w-full items-center justify-between bg-[#0F2A4A] px-4 py-3 text-left text-white transition-colors hover:bg-[#163861] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[#60A5FA]"
      >
        <div className="flex items-center gap-2.5">
          <span
            className="h-2.5 w-2.5 shrink-0 rounded-full bg-[#3B82F6]"
            aria-hidden="true"
          />
          <span className="text-sm font-semibold">
            1. LAB - {lab.metadata.title}
          </span>
        </div>
        {expanded ? (
          <ChevronUp className="h-4 w-4 text-slate-300" aria-hidden="true" />
        ) : (
          <ChevronDown className="h-4 w-4 text-slate-300" aria-hidden="true" />
        )}
      </button>

      {expanded && (
        <div className="space-y-5 border-l-4 border-[#2563EB] bg-white p-5">
          <ObjectiveWithTooltip
            objective={lab.metadata.objective}
            keyTerm={lab.metadata.key_term}
            tooltip={lab.metadata.key_term_tooltip}
          />

          <TopologyFigure
            nodes={lab.nodes}
            links={lab.links}
            groups={lab.groups}
            caption={
              lab.metadata.figure_caption ||
              `Figure 1 - ${lab.metadata.title} Lab Topology`
            }
            onSelectNode={onSelectNode}
          />

          {(() => {
            const pcNodes = lab.nodes
              .filter((n) => n.addressing != null)
              .slice()
              .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
            const svis = lab.target_svis ?? [];
            if (pcNodes.length === 0 && svis.length === 0) return null;

            const findSwitchPort = (pcName: string): string => {
              for (const link of lab.links) {
                const [ep0, ep1] = link.endpoints;
                if (ep0.node === pcName) return `${ep1.node} ${ep1.interface || ""}`.trim();
                if (ep1.node === pcName) return `${ep0.node} ${ep0.interface || ""}`.trim();
              }
              return "—";
            };

            return (
              <div
                aria-label="Addressing table"
                className="overflow-hidden rounded-md border border-[#E2E8F0] bg-[#F8FAFC]"
              >
                <div className="border-b border-[#E2E8F0] bg-[#F1F5F9] px-3 py-1.5 text-xs font-semibold text-[#0F2A4A]">
                  Addressing table
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-left text-xs">
                    <thead>
                      <tr className="border-b border-[#E2E8F0] bg-white text-[11px] font-semibold text-[#475569]">
                        <th className="px-3 py-1.5">Device</th>
                        <th className="px-3 py-1.5">Switch Port</th>
                        <th className="px-3 py-1.5">VLAN</th>
                        <th className="px-3 py-1.5">IP / Mask</th>
                        <th className="px-3 py-1.5">Default Gateway</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[#E2E8F0] bg-white text-[#1E293B]">
                      {pcNodes.map((pc) => {
                        const addr = pc.addressing!;
                        return (
                          <tr key={pc.name}>
                            <td className="px-3 py-1.5 font-medium">{pc.name}</td>
                            <td className="px-3 py-1.5 font-mono text-[11px] text-[#475569]">
                              {findSwitchPort(pc.name)}
                            </td>
                            <td className="px-3 py-1.5">VLAN {addr.target_vlan}</td>
                            <td className="px-3 py-1.5 font-mono text-[11px]">
                              {addr.ip}/{addr.prefix_len}
                            </td>
                            <td className="px-3 py-1.5 font-mono text-[11px]">
                              {addr.gateway}
                            </td>
                          </tr>
                        );
                      })}
                      {svis.map((svi) => (
                        <tr key={`${svi.device}-vlan-${svi.vlan}`} className="bg-[#F8FAFC]/70">
                          <td className="px-3 py-1.5 font-medium">{svi.device}</td>
                          <td className="px-3 py-1.5 font-mono text-[11px] text-[#475569]">
                            SVI Vlan{svi.vlan}
                          </td>
                          <td className="px-3 py-1.5">VLAN {svi.vlan}</td>
                          <td className="px-3 py-1.5 font-mono text-[11px]">
                            {svi.ip}/{svi.prefix_len}
                          </td>
                          <td className="px-3 py-1.5 text-[#64748B]">—</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            );
          })()}

          <div className="flex justify-center pt-1">
            <button
              type="button"
              onClick={onOpenScenario}
              onMouseEnter={() => prefetchTerminalView()}
              onFocus={() => prefetchTerminalView()}
              className="inline-flex h-9 items-center gap-2 rounded-md bg-[#2563EB] px-4 text-xs font-semibold text-white shadow-2xs transition-colors hover:bg-[#1D4ED8] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB] focus-visible:ring-offset-2"
            >
              <AppWindow className="h-4 w-4" aria-hidden="true" />
              <span>Open Scenario</span>
            </button>
          </div>

          {releasedFlag && (
            <div
              role="status"
              className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-green-200 bg-green-50 px-3 py-2 text-xs text-[#15803D]"
            >
              <div className="flex items-center gap-2">
                <Flag className="h-3.5 w-3.5 shrink-0 text-[#16A34A]" aria-hidden="true" />
                <span className="font-medium">Objective reached! Flag:</span>
                <code className="rounded bg-white px-1.5 py-0.5 font-mono font-semibold text-[#16A34A] border border-green-200">
                  {releasedFlag}
                </code>
              </div>
              <button
                type="button"
                onClick={handleCopyReleasedFlag}
                className="inline-flex h-6 items-center gap-1 rounded border border-green-300 bg-white px-2 text-[11px] font-medium text-[#15803D] hover:bg-green-100/60"
              >
                {copiedFlag ? (
                  <>
                    <Check className="h-3 w-3" aria-hidden="true" />
                    <span>Copied</span>
                  </>
                ) : (
                  <>
                    <Copy className="h-3 w-3" aria-hidden="true" />
                    <span>Copy</span>
                  </>
                )}
              </button>
            </div>
          )}

          <FlagForm
            key={resetKey}
            placeholder={lab.flag_placeholder}
            onSubmitFlag={onSubmitFlag}
          />
        </div>
      )}
    </section>
  );
}
