import { ChevronRight, Home } from "lucide-react";

export interface BreadcrumbItem {
  label: string;
  onClick?: () => void;
}

export interface BreadcrumbProps {
  items: BreadcrumbItem[];
}

export function Breadcrumb({ items }: BreadcrumbProps) {
  return (
    <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1.5 text-xs text-[#64748B]">
      <a
        href="#home"
        onClick={(e) => {
          e.preventDefault();
          items[0]?.onClick?.();
        }}
        className="inline-flex items-center gap-1 rounded text-[#64748B] hover:text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
      >
        <Home className="h-3.5 w-3.5" aria-hidden="true" />
        <span>Home</span>
      </a>

      {items.map((item, idx) => {
        const isLast = idx === items.length - 1;
        return (
          <span key={`${item.label}-${idx}`} className="inline-flex items-center gap-1.5">
            <ChevronRight className="h-3.5 w-3.5 text-[#94A3B8]" aria-hidden="true" />
            {isLast ? (
              <span className="font-semibold text-[#2563EB]" aria-current="page">
                {item.label}
              </span>
            ) : (
              <button
                type="button"
                onClick={item.onClick}
                className="rounded hover:text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
              >
                {item.label}
              </button>
            )}
          </span>
        );
      })}
    </nav>
  );
}
