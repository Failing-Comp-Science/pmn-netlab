import { useEffect, useRef, useState } from "react";
import { ChevronDown, HelpCircle, Menu, RotateCcw } from "lucide-react";

export type HelpAction = "hint" | "solution" | "topology";

export interface LabHeaderProps {
  title: string;
  completedTasks: number;
  totalTasks: number;
  onHelpAction: (action: HelpAction) => void;
  onResetClick: () => void;
  onOpenLabList?: () => void;
  showCatalogButton?: boolean;
}

export function LabHeader({
  title,
  completedTasks,
  totalTasks,
  onHelpAction,
  onResetClick,
  onOpenLabList,
  showCatalogButton = true,
}: LabHeaderProps) {
  const [helpOpen, setHelpOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!helpOpen) return;
    const handleOutside = (event: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        setHelpOpen(false);
      }
    };
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setHelpOpen(false);
    };
    document.addEventListener("mousedown", handleOutside);
    document.addEventListener("keydown", handleKey);
    return () => {
      document.removeEventListener("mousedown", handleOutside);
      document.removeEventListener("keydown", handleKey);
    };
  }, [helpOpen]);

  const progressPct =
    totalTasks > 0 ? Math.min(100, Math.round((completedTasks / totalTasks) * 100)) : 0;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold tracking-tight text-[#1E293B]">
          LAB - {title}
        </h1>

        <div className="flex items-center gap-2">
          <div className="relative" ref={menuRef}>
            <button
              type="button"
              aria-haspopup="menu"
              aria-expanded={helpOpen}
              onClick={() => setHelpOpen((prev) => !prev)}
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[#E2E8F0] bg-white px-3 text-xs font-medium text-[#1E293B] shadow-2xs transition-colors hover:bg-[#F8FAFC] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
            >
              <HelpCircle className="h-3.5 w-3.5 text-[#64748B]" aria-hidden="true" />
              <span>Help</span>
              <ChevronDown className="h-3.5 w-3.5 text-[#64748B]" aria-hidden="true" />
            </button>

            {helpOpen && (
              <div
                role="menu"
                className="absolute right-0 z-30 mt-1.5 w-44 rounded-lg border border-[#E2E8F0] bg-white py-1 shadow-md"
              >
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setHelpOpen(false);
                    onHelpAction("hint");
                  }}
                  className="block w-full px-3 py-1.5 text-left text-xs text-[#1E293B] hover:bg-[#F8FAFC] focus-visible:bg-[#EFF6FF] focus-visible:outline-none"
                >
                  Hint
                </button>
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setHelpOpen(false);
                    onHelpAction("solution");
                  }}
                  className="block w-full px-3 py-1.5 text-left text-xs text-[#1E293B] hover:bg-[#F8FAFC] focus-visible:bg-[#EFF6FF] focus-visible:outline-none"
                >
                  Show solution
                </button>
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setHelpOpen(false);
                    onHelpAction("topology");
                  }}
                  className="block w-full px-3 py-1.5 text-left text-xs text-[#1E293B] hover:bg-[#F8FAFC] focus-visible:bg-[#EFF6FF] focus-visible:outline-none"
                >
                  Topology info
                </button>
              </div>
            )}
          </div>

          <button
            type="button"
            onClick={onResetClick}
            className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[#E2E8F0] bg-white px-3 text-xs font-medium text-[#1E293B] shadow-2xs transition-colors hover:bg-[#F8FAFC] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
          >
            <RotateCcw className="h-3.5 w-3.5 text-[#64748B]" aria-hidden="true" />
            <span>Reset</span>
          </button>

          {showCatalogButton && onOpenLabList && (
            <button
              type="button"
              aria-label="Open lab list"
              title="Lab outline & catalog"
              onClick={onOpenLabList}
              className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-[#E2E8F0] bg-white text-[#1E293B] shadow-2xs transition-colors hover:bg-[#F8FAFC] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
            >
              <Menu className="h-4 w-4 text-[#64748B]" aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      <div
        role="progressbar"
        aria-label="Lab task progress"
        aria-valuemin={0}
        aria-valuemax={totalTasks}
        aria-valuenow={completedTasks}
        className="h-1.5 w-full overflow-hidden rounded-full bg-[#E2E8F0]"
      >
        <div
          className="h-full rounded-full bg-[#2563EB] transition-all duration-300"
          style={{ width: `${progressPct}%` }}
        />
      </div>
    </div>
  );
}
