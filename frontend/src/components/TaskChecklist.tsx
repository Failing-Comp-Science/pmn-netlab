import { useState } from "react";
import { Check, ChevronDown, ChevronUp, Loader2, X } from "lucide-react";
import type { LabTaskPublic } from "../types/lab";

export interface TaskChecklistProps {
  labName: string;
  tasks: LabTaskPublic[];
  completedTaskIds: Set<string>;
  checking?: boolean;
  onCloseConsole?: () => void;
}

export function TaskChecklist({
  labName,
  tasks,
  completedTaskIds,
  checking = false,
  onCloseConsole,
}: TaskChecklistProps) {
  const [hidden, setHidden] = useState(false);

  const completedCount = tasks.filter((t) => completedTaskIds.has(t.id)).length;

  return (
    <section
      aria-label="Task checklist"
      className="border-b border-[#E2E8F0] bg-white"
    >
      <div className="flex items-center justify-between px-4 py-2.5">
        <div className="flex min-w-0 items-center gap-2">
          <h2 className="truncate text-sm font-bold text-[#1E293B]">
            {labName}
          </h2>
          <span
            className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold ${
              completedCount === tasks.length && tasks.length > 0
                ? "bg-green-100 text-[#16A34A]"
                : "bg-[#F1F5F9] text-[#475569]"
            }`}
          >
            {completedCount} / {tasks.length}
          </span>
          {checking && (
            <Loader2
              className="h-3.5 w-3.5 shrink-0 animate-spin text-[#2563EB]"
              aria-label="Verifying tasks"
            />
          )}
        </div>

        <div className="flex items-center gap-1">
          <button
            type="button"
            aria-expanded={!hidden}
            onClick={() => setHidden((prev) => !prev)}
            className="inline-flex items-center gap-1 rounded px-2 py-1 text-xs font-medium text-[#64748B] transition-colors hover:bg-[#F1F5F9] hover:text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
          >
            <span>{hidden ? "Show" : "Hide"}</span>
            {hidden ? (
              <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
            ) : (
              <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
            )}
          </button>

          {onCloseConsole && (
            <button
              type="button"
              aria-label="Hide lab console"
              title="Hide lab console"
              onClick={onCloseConsole}
              className="hidden h-6 w-6 items-center justify-center rounded text-[#64748B] transition-colors hover:bg-[#F1F5F9] hover:text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB] lg:inline-flex"
            >
              <X className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      {!hidden && (
        <div className="max-h-44 overflow-y-auto border-t border-[#F1F5F9] px-4 py-2">
          {tasks.length === 0 ? (
            <p className="py-1 text-xs text-[#64748B]">
              No tasks configured for this lab.
            </p>
          ) : (
            <ul className="space-y-1">
              {tasks.map((task, idx) => {
                const passed = completedTaskIds.has(task.id);
                return (
                  <li
                    key={task.id}
                    className="flex min-h-[23px] items-start gap-2 text-xs leading-[20px]"
                  >
                    <span
                      role="checkbox"
                      aria-checked={passed}
                      aria-readonly="true"
                      aria-label={`Task ${idx + 1}: ${task.title}`}
                      className={`mt-0.5 inline-flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors ${
                        passed
                          ? "border-[#16A34A] bg-[#16A34A] text-white"
                          : "border-[#CBD5E1] bg-white"
                      }`}
                    >
                      {passed && <Check className="h-3 w-3 stroke-[3]" aria-hidden="true" />}
                    </span>

                    <div className="min-w-0 text-[#1E293B]">
                      <span className="mr-1.5 font-bold">Task {idx + 1}</span>
                      <span
                        className={
                          passed ? "text-[#64748B] line-through" : "font-normal"
                        }
                      >
                        {task.title}
                      </span>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}
