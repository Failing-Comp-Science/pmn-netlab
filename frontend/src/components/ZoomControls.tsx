import { Maximize2, MessageSquare, Minus, Moon, Plus, Sun } from "lucide-react";

export interface ZoomControlsProps {
  zoomPercent: number;
  darkCanvas: boolean;
  onFitView: () => void;
  onZoomOut: () => void;
  onZoomIn: () => void;
  onToggleTheme: () => void;
  onFeedback: () => void;
}

export function ZoomControls({
  zoomPercent,
  darkCanvas,
  onFitView,
  onZoomOut,
  onZoomIn,
  onToggleTheme,
  onFeedback,
}: ZoomControlsProps) {
  return (
    <div
      aria-label="Canvas zoom and view controls"
      className="flex h-9 items-center gap-0.5 rounded-lg border border-[#E2E8F0] bg-white px-1.5 shadow-sm"
    >
      <button
        type="button"
        title="Fit to screen"
        aria-label="Fit to screen"
        onClick={onFitView}
        className="inline-flex h-7 w-7 items-center justify-center rounded-md text-[#475569] hover:bg-[#F1F5F9] hover:text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
      >
        <Maximize2 className="h-3.5 w-3.5" aria-hidden="true" />
      </button>

      <button
        type="button"
        title="Zoom out"
        aria-label="Zoom out"
        onClick={onZoomOut}
        className="inline-flex h-7 w-7 items-center justify-center rounded-md text-[#475569] hover:bg-[#F1F5F9] hover:text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
      >
        <Minus className="h-3.5 w-3.5" aria-hidden="true" />
      </button>

      <span className="min-w-[42px] text-center text-xs font-medium tabular-nums text-[#1E293B]">
        {zoomPercent}%
      </span>

      <button
        type="button"
        title="Zoom in"
        aria-label="Zoom in"
        onClick={onZoomIn}
        className="inline-flex h-7 w-7 items-center justify-center rounded-md text-[#475569] hover:bg-[#F1F5F9] hover:text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
      >
        <Plus className="h-3.5 w-3.5" aria-hidden="true" />
      </button>

      <div className="mx-1 h-4 w-px bg-[#E2E8F0]" />

      <button
        type="button"
        title={darkCanvas ? "Light canvas theme" : "Dark canvas theme"}
        aria-label="Toggle canvas theme"
        onClick={onToggleTheme}
        className="inline-flex h-7 w-7 items-center justify-center rounded-md text-[#475569] hover:bg-[#F1F5F9] hover:text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
      >
        {darkCanvas ? (
          <Moon className="h-3.5 w-3.5" aria-hidden="true" />
        ) : (
          <Sun className="h-3.5 w-3.5" aria-hidden="true" />
        )}
      </button>

      <button
        type="button"
        title="Send feedback"
        aria-label="Send feedback"
        onClick={onFeedback}
        className="inline-flex h-7 w-7 items-center justify-center rounded-md text-[#475569] hover:bg-[#F1F5F9] hover:text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
      >
        <MessageSquare className="h-3.5 w-3.5" aria-hidden="true" />
      </button>
    </div>
  );
}
