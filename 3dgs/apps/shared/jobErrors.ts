import catalog from "../../services/backend/src/gsplat_service/public_errors.json";

const byCode = new Map(Object.entries(catalog));
const byDisplay = new Map(Object.values(catalog).map(entry => [entry.display_code, entry]));
const aliases = new Map([
  ["NATIVE_ENGINE_CRASH", "RECAPTURE_FAILED"],
  ["EXPERIMENT_WORKER_INTERRUPTED", "WORKER_INTERRUPTED"],
  ["OOOSPLAT_WORKER_INTERRUPTED", "WORKER_INTERRUPTED"],
  ["API_RESTARTED", "WORKER_INTERRUPTED"],
  ["EXPORT_REPAIR_FAILED", "EXPORT_FAILED"],
]);

// Never show server-provided free-form text, including old platform snapshots.
export function publicJobError(code?: string | null, displayCode?: string | null) {
  const key = typeof code === "string" ? code.toUpperCase() : "";
  return byDisplay.get(displayCode ?? key) ?? byCode.get(aliases.get(key) ?? key) ?? catalog.RECONSTRUCTION_FAILED;
}
