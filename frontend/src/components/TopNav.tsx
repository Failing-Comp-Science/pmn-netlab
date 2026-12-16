import {
  Bell,
  BookOpen,
  Dumbbell,
  Flame,
  LayoutDashboard,
  Search,
  Trophy,
} from "lucide-react";

export interface TopNavProps {
  streakCount?: number;
  activeSection?: "dashboard" | "courses" | "labs" | "ranking" | "notifications";
  onNavClick?: (section: string) => void;
}

const NAV_ITEMS = [
  { id: "dashboard", label: "Dashboard & Progress", Icon: LayoutDashboard },
  { id: "courses", label: "Courses", Icon: BookOpen },
  { id: "labs", label: "Hands-on Labs", Icon: Dumbbell },
  { id: "ranking", label: "Ranking", Icon: Trophy },
  { id: "notifications", label: "Notifications", Icon: Bell },
] as const;

export function TopNav({
  streakCount = 9,
  activeSection = "labs",
  onNavClick,
}: TopNavProps) {
  return (
    <header className="flex h-12 items-center justify-between border-b border-[#E2E8F0] bg-white px-4">
      <nav aria-label="Primary navigation" className="flex items-center gap-1">
        {NAV_ITEMS.map(({ id, label, Icon }) => {
          const isActive = activeSection === id;
          return (
            <button
              key={id}
              type="button"
              aria-label={label}
              title={label}
              aria-current={isActive ? "page" : undefined}
              onClick={() => onNavClick?.(id)}
              className={`inline-flex h-8 w-8 items-center justify-center rounded-md transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB] ${
                isActive
                  ? "bg-[#EFF6FF] text-[#2563EB]"
                  : "text-[#64748B] hover:bg-[#F1F5F9] hover:text-[#1E293B]"
              }`}
            >
              <Icon className="h-4 w-4" aria-hidden="true" />
            </button>
          );
        })}
      </nav>

      <div className="flex items-center gap-3">
        <button
          type="button"
          aria-label="Search labs"
          title="Search labs"
          onClick={() => onNavClick?.("search")}
          className="inline-flex h-8 w-8 items-center justify-center rounded-md text-[#64748B] transition-colors hover:bg-[#F1F5F9] hover:text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
        >
          <Search className="h-4 w-4" aria-hidden="true" />
        </button>

        <div
          className="flex items-center gap-1 rounded-md px-1.5 py-1 text-xs font-semibold text-[#1E293B]"
          title={`${streakCount}-day streak`}
        >
          <Flame className="h-4 w-4 text-orange-500 fill-orange-500" aria-hidden="true" />
          <span>{streakCount}</span>
        </div>

        <button
          type="button"
          aria-label="User profile"
          title="User profile"
          onClick={() => onNavClick?.("profile")}
          className="inline-flex h-7 w-7 items-center justify-center rounded-full bg-[#0F2A4A] text-[11px] font-semibold text-white ring-2 ring-[#2563EB] ring-offset-1 focus-visible:outline-none focus-visible:ring-[#2563EB]"
        >
          NL
        </button>
      </div>
    </header>
  );
}
