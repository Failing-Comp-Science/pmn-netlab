export function TerminalSkeletonFallback() {
  return (
    <div
      role="status"
      aria-label="Loading terminal console"
      className="flex min-h-0 flex-1 flex-col justify-between bg-[#0A0A0A] p-4 font-mono text-xs text-slate-400"
    >
      <div className="space-y-2">
        <div className="h-3.5 w-64 animate-pulse rounded bg-slate-800" />
        <div className="h-3.5 w-48 animate-pulse rounded bg-slate-800/80" />
        <div className="mt-4 flex items-center gap-2 text-slate-300">
          <span>Loading simulated terminal...</span>
          <span className="inline-block h-3.5 w-2 animate-pulse bg-[#2563EB]" />
        </div>
      </div>
      <div className="h-5 w-44 animate-pulse rounded bg-slate-800/60" />
    </div>
  );
}

export function PageShellSkeletonFallback() {
  return (
    <div
      role="status"
      aria-label="Loading NetLab workspace"
      className="min-h-screen bg-[#F8FAFC]"
    >
      <div className="mx-auto w-full max-w-4xl space-y-5 px-6 py-5 pl-8">
        <div className="flex h-12 items-center justify-between rounded-lg border border-[#E2E8F0] bg-white px-4">
          <div className="h-4 w-56 animate-pulse rounded bg-slate-200" />
          <div className="flex items-center gap-2">
            <div className="h-6 w-20 animate-pulse rounded bg-slate-200" />
            <div className="h-7 w-16 animate-pulse rounded bg-slate-200" />
          </div>
        </div>
        <div className="h-14 animate-pulse rounded-lg border border-[#E2E8F0] bg-white" />
        <div className="overflow-hidden rounded-lg border border-[#E2E8F0] bg-white">
          <div className="h-11 bg-[#0F2A4A]" />
          <div className="space-y-4 p-5">
            <div className="h-4 w-3/4 animate-pulse rounded bg-slate-200" />
            <div className="h-44 animate-pulse rounded bg-slate-100" />
          </div>
        </div>
      </div>
    </div>
  );
}

export function SandboxCanvasFallback() {
  return (
    <div
      role="status"
      aria-label="Loading topology canvas"
      className="flex flex-1 flex-col items-center justify-center gap-2 bg-[#F8FAFC]"
    >
      <div className="h-7 w-7 animate-spin rounded-full border-2 border-[#2563EB] border-t-transparent" />
      <p className="text-xs font-medium text-[#64748B]">
        Loading topology canvas...
      </p>
    </div>
  );
}
