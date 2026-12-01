import { useId, useState } from "react";
import { ChevronDown, Clock3 } from "lucide-react";
import type { ProcessingTiming } from "../types";
import { englishPhaseLabel } from "./JobProgress";
// The cloud App imports this component too. Keep the local presentation as the
// single source of truth: field order, formatting, notes and missing-value rules.
interface ReconstructionSummaryData {
  algorithm_path: "worldmirror_sfm" | "sfm_only" | "native_worldmirror";
  validation_scope: "real_sfm_views" | "worldmirror_views" | "fitted_training_views";
  algorithm?: string | null;
  psnr: number | null;
  ssim: number | null;
  gaussians: number | null;
  training_views: number | null;
  input_images: number | null;
  sfm_registration_ratio: number | null;
}

const ALGORITHM_LABELS = {
  worldmirror_sfm: "WorldMirror splats with SfM cameras",
  sfm_only: "SfM reconstruction",
  native_worldmirror: "Native WorldMirror reconstruction",
} as const;

export function formatDuration(seconds: number): string {
  const rounded = Math.max(0, Math.round(seconds));
  const minutes = Math.floor(rounded / 60);
  const remainder = rounded % 60;
  return minutes > 0 ? `${minutes}m ${remainder}s` : `${remainder}s`;
}

function compactNumber(value: number): string {
  return new Intl.NumberFormat("en-US", {
    notation: "compact",
    maximumFractionDigits: 2,
  }).format(value);
}

export function ProcessingTimeSummary({ timing }: {
  timing?: ProcessingTiming | null;
}) {
  const [expanded, setExpanded] = useState(false);
  const detailsId = useId();
  if (!timing) return null;
  return (
    <section className="result-summary">
      <div className="metric-grid">
        <div><span>Processing time</span><b>{timing.processing_seconds != null ? formatDuration(timing.processing_seconds) : "Timing records are incomplete"}</b></div>
      </div>
      <button className="processing-times-toggle" type="button" aria-expanded={expanded}
        aria-controls={detailsId} onClick={() => setExpanded(value => !value)}>
        <Clock3 size={17} aria-hidden="true"/><span>Stage timings</span>
        <ChevronDown size={17} aria-hidden="true" className={expanded ? "expanded" : ""}/>
      </button>
      {expanded && <div className="processing-times-details" id={detailsId}>
        <small>{timing.legacy_unverified ? "The old version of the time record was not verified and was not used as a physical processing time." : "Only the actual processing phase is counted; the time line and waiting for resources is not included."}</small>
        {timing.total_seconds != null && <small>Total time: {formatDuration(timing.total_seconds)}(including queues and resources waiting)</small>}
        {timing.stages?.length ? <dl className="processing-stage-times">
          {timing.stages.map(row => <div key={row.stage}>
            <dt>{englishPhaseLabel(row.stage, row.label)}</dt><dd>{formatDuration(row.processing_seconds)}</dd>
          </div>)}
        </dl> : timing.processing_seconds != null ? <small>Unrecorded stage of historical mission</small> : null}
        {timing.waiting_seconds != null && timing.waiting_seconds > 0 && <small>Queue and resources to wait: {formatDuration(timing.waiting_seconds)}(not included)</small>}
      </div>}
    </section>
  );
}

export function ReconstructionSummary({ result }: {
  result?: ReconstructionSummaryData | null;
}) {
  if (!result) return null;
  return (
    <section className="result-summary">
      <div className="algorithm-result">
        <span>This time it’s adopted.</span>
        <b>{result.algorithm?.startsWith("ooosplat-") ? "OOOSplat · COLMAP + Brush" : ALGORITHM_LABELS[result.algorithm_path]}</b>
      </div>
      <div className="metric-grid">
        {result.psnr !== null && <div><span>PSNR</span><b>{result.psnr.toFixed(2)} dB</b></div>}
        {result.ssim !== null && <div><span>SSIM</span><b>{result.ssim.toFixed(4)}</b></div>}
        {result.gaussians !== null && <div><span>Number of Gaussians</span><b>{compactNumber(result.gaussians)}</b></div>}
        {result.training_views !== null && <div><span>Training perspective</span><b>{result.training_views}{result.input_images !== null ? ` / ${result.input_images}` : ""}</b></div>}
        {result.sfm_registration_ratio !== null && <div><span>SfM Enrolment rate</span><b>{(result.sfm_registration_ratio * 100).toFixed(1)}%</b></div>}
      </div>
      <small>{result.validation_scope === "fitted_training_views" ? "PSNR/SSIM Training perspectives are not subject to evaluation." : result.validation_scope === "worldmirror_views" ? "PSNR/SSIM Based on WorldMirror Keep your eyes open." : "PSNR/SSIM Based on reality. SfM Keep your eyes open."}</small>
    </section>
  );
}
