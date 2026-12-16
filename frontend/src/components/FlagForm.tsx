import { useState, type FormEvent } from "react";
import { CheckCircle2, Send } from "lucide-react";

export interface FlagFormProps {
  placeholder: string;
  onSubmitFlag: (value: string) => Promise<{ valid: boolean; message?: string }> | { valid: boolean; message?: string };
}

export function FlagForm({ placeholder, onSubmitFlag }: FlagFormProps) {
  const [value, setValue] = useState("");
  const [status, setStatus] = useState<"idle" | "submitting" | "success" | "error">("idle");
  const [errorMessage, setErrorMessage] = useState<string>("");
  const [shakeKey, setShakeKey] = useState(0);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    const trimmed = value.trim();
    if (!trimmed) {
      setStatus("error");
      setErrorMessage("Please enter a flag before submitting.");
      setShakeKey((k) => k + 1);
      return;
    }

    setStatus("submitting");
    setErrorMessage("");
    try {
      const result = await onSubmitFlag(trimmed);
      if (result.valid) {
        setStatus("success");
      } else {
        setStatus("error");
        setErrorMessage(
          result.message || "Incorrect flag. Verify all tasks are complete and try again."
        );
        setShakeKey((k) => k + 1);
      }
    } catch {
      setStatus("error");
      setErrorMessage("Could not verify flag right now. Please try again.");
      setShakeKey((k) => k + 1);
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-3">
        <span className="shrink-0 text-xs font-semibold text-[#2563EB]">
          Answer the question below
        </span>
        <div className="h-px flex-1 bg-[#E2E8F0]" />
      </div>

      <form onSubmit={handleSubmit} className="space-y-2" noValidate>
        <label
          htmlFor="netlab-flag-input"
          className="block text-sm font-medium text-[#1E293B]"
        >
          Enter the flag you obtained.
        </label>

        <div
          key={shakeKey}
          className={`flex items-center gap-2 ${
            status === "error" ? "animate-shake" : ""
          }`}
        >
          <div className="relative flex-1">
            <input
              id="netlab-flag-input"
              type="text"
              value={value}
              onChange={(e) => {
                setValue(e.target.value);
                if (status === "error") {
                  setStatus("idle");
                  setErrorMessage("");
                }
              }}
              placeholder={placeholder}
              disabled={status === "success" || status === "submitting"}
              aria-invalid={status === "error"}
              aria-describedby={status === "error" ? "flag-error-msg" : undefined}
              className={`h-9 w-full rounded-md border px-3 font-mono text-xs tracking-wider text-[#1E293B] placeholder:text-[#94A3B8] focus-visible:outline-none focus-visible:ring-2 ${
                status === "error"
                  ? "border-red-500 bg-red-50/40 focus-visible:ring-red-500"
                  : status === "success"
                    ? "border-[#16A34A] bg-green-50/50 focus-visible:ring-[#16A34A]"
                    : "border-[#E2E8F0] bg-white focus-visible:ring-[#2563EB]"
              }`}
            />
            {status === "success" && (
              <CheckCircle2
                className="absolute right-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-[#16A34A]"
                aria-hidden="true"
              />
            )}
          </div>

          <button
            type="submit"
            disabled={status === "success" || status === "submitting"}
            className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-md bg-[#2563EB] px-4 text-xs font-semibold text-white shadow-2xs transition-colors hover:bg-[#1D4ED8] disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB] focus-visible:ring-offset-1"
          >
            <Send className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{status === "success" ? "Submitted" : "Submit"}</span>
          </button>
        </div>

        {status === "error" && errorMessage && (
          <p id="flag-error-msg" role="alert" className="text-xs font-medium text-red-600">
            {errorMessage}
          </p>
        )}

        {status === "success" && (
          <p className="flex items-center gap-1.5 text-xs font-medium text-[#16A34A]">
            <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Flag accepted — lab completed!</span>
          </p>
        )}
      </form>
    </div>
  );
}
