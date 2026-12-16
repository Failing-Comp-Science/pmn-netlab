import { Suspense, lazy } from "react";
import { LabPage } from "./pages/LabPage";
import { PageShellSkeletonFallback } from "./components/SuspenseFallbacks";

const CliPage = lazy(() => import("./pages/CliPage"));

const FIXED_LAB_ID = "etherchannel-vlan-routing";

export default function App() {
  const params = new URLSearchParams(window.location.search);
  const view = params.get("view");
  const sid = params.get("sid") || undefined;
  const pathname = window.location.pathname.replace(/\/+$/, "") || "/";

  const isScenarioRoute =
    view === "cli" ||
    pathname === "/scenario" ||
    pathname === `/labs/${FIXED_LAB_ID}/scenario`;

  if (isScenarioRoute) {
    return (
      <Suspense fallback={<PageShellSkeletonFallback />}>
        <CliPage initialLabId={FIXED_LAB_ID} initialSessionId={sid} />
      </Suspense>
    );
  }

  return <LabPage initialLabId={FIXED_LAB_ID} />;
}
