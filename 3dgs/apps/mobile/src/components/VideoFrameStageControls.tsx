import { Check, ChevronRight, RotateCcw, ScanLine } from "lucide-react";
import type { VideoFrameProgress } from "../guidedCapture";

interface Props {
  progress: VideoFrameProgress | null;
  result: { summary: string; timing: string; largerThanSource: boolean } | null;
  busy: boolean;
  uploadStarted: boolean;
  onStart: () => void;
  onCancel: () => void;
  onUseOriginal: () => void;
}

export function VideoFrameStageControls({ progress, result, busy, uploadStarted, onStart, onCancel, onUseOriginal }: Props) {
  const phaseLabel = progress?.phase === "scoring" ? "Analyzing video on device" : "Exporting and packaging images";
  const percent = Math.max(0, Math.min(100, Math.round(progress?.percent ?? 0)));

  return <div className="frame-stage" data-video-frame-stage>
    {progress ? <div className="frame-stage-panel">
      <div className="frame-stage-progress-heading">
        <strong role="status">{phaseLabel}</strong><span aria-hidden="true">{percent}%</span>
      </div>
      <progress className="frame-stage-progress" aria-label={phaseLabel} value={percent} max={100} />
      <div className="frame-stage-actions"><button type="button" className="frame-stage-secondary" onClick={onCancel}>Cancel selection</button></div>
    </div> : result ? <div className="frame-stage-panel">
      <div className="frame-stage-result">
        <span className="frame-stage-icon" aria-hidden="true"><Check size={20} /></span>
        <div className="frame-stage-copy"><strong role="status">Frames ready</strong><span>{result.summary}</span></div>
      </div>
      <small className="frame-stage-detail">{result.timing}</small>
      {result.largerThanSource && <p className="frame-stage-note">The image archive is larger. You can upload the original video instead.</p>}
      {!uploadStarted && <div className="frame-stage-actions">
        <button type="button" className="frame-stage-secondary" disabled={busy} onClick={onUseOriginal}>
          <RotateCcw size={14} aria-hidden="true" />Use original video
        </button>
      </div>}
    </div> : <button type="button" className="frame-stage-start" disabled={busy || uploadStarted} onClick={onStart}>
      <span className="frame-stage-icon" aria-hidden="true"><ScanLine size={21} /></span>
      <span className="frame-stage-copy"><strong>Select frames on device</strong><small>Select sharp frames without uploading.</small></span>
      <ChevronRight size={19} className="frame-stage-arrow" aria-hidden="true" />
    </button>}
  </div>;
}
