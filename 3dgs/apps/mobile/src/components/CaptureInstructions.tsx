import "./CaptureInstructions.css";

// Keep this copy identical in Cloud/Local; native stage/help strings are checked too.
export const CAPTURE_PREPARATION = "Hold the phone in landscape at chest height. Keep the lens level before you start.";
export const CAPTURE_STEPS = [
  { title: "Pan in place", instruction: "Turn slowly in place. Align the center ball with each ring.", detail: "Hold the phone in landscape and turn slowly in place. Align the solid ball with each ring. This overview does not replace translated views." },
  { title: "Eye-level pass", instruction: "Keep the phone level at chest height and walk slowly along the room perimeter.", detail: "Walk slowly along the perimeter at chest height, facing into the room. Keep furniture, door frames, and corners in view so adjacent frames overlap." },
  { title: "High pass", instruction: "Raise the phone to eye level and point down about 45 degrees.", detail: "Follow a safe path at eye level, pointing down about 45 degrees. Keep furniture and corners in view rather than pointing straight at the floor." },
  { title: "Low pass", instruction: "Lower the phone near knee height and point up about 45 degrees.", detail: "Hold the phone near knee height, or higher if needed for safety. Point up about 45 degrees and include furniture or door frames, not just the ceiling." },
  { title: "Detail pass", instruction: "Capture missed details from another position. Include areas you have already scanned.", detail: "Move to a different position or height to capture occlusions, doorways, and missed details. Start with familiar views and move gradually into the missing area." },
];
export const CAPTURE_QUALITY = "Clean the lens, keep lighting stable, and use the same lens and zoom. Move slowly and keep visible details in frame.";
export const CAPTURE_ROOMS = "For multiple rooms, capture each room before moving through a doorway. Capture the door frame and nearby areas from both sides.";
export const CAPTURE_COVERAGE = "The rings and live preview are guides and do not prove complete surface coverage.";
export const RECAPTURE_INSTRUCTIONS = "Start in an area already captured, then move slowly towards the missing region. Keep old and new views overlapping.";
export const CAPTURE_GUIDE_LABELS = { wall_sweep: "Sweep Up and Down", multi_height: "Scan Along the Walls" } as const;

const WALL_GUIDE_STEPS = [
  { title: "Pan in place", detail: "Turn slowly in place. Move the guide ball onto each ring in order." },
  { title: "Wide-area coverage", detail: "Step back until your back is near a wall. Tilt the phone up and down to capture the space opposite you. Move sideways a short distance and repeat to cover all the walls." },
  { title: "Detail pass", detail: "Circle the objects and corners that need more coverage. Stay at least 50 cm away and move slowly." },
];

export function CaptureInstructions({ recapture = false, wallGuide = false, guideChoice = false }:
  { recapture?: boolean; wallGuide?: boolean; guideChoice?: boolean }) {
  const routes = guideChoice ? [
    { label: `${CAPTURE_GUIDE_LABELS.wall_sweep} · 3 steps`, steps: WALL_GUIDE_STEPS },
    { label: `${CAPTURE_GUIDE_LABELS.multi_height} · 5 steps`, steps: CAPTURE_STEPS },
  ] : [{ label: wallGuide ? "View the three capture steps" : "View the five capture steps",
    steps: wallGuide ? WALL_GUIDE_STEPS : CAPTURE_STEPS }];
  return <aside className="capture-guide" aria-label={recapture ? "Recapture guide" : "Capture guide"}>
    <strong>{recapture ? "Recapture guide" : "Indoor capture guide"}</strong>
    <p>{recapture ? RECAPTURE_INSTRUCTIONS : guideChoice ? "Both routes start with the same in-place pan. Choose how to cover the rest of the room."
      : wallGuide ? "Pan in place, sweep along the walls, then fill in any missing details." : "Move slowly and keep neighboring views overlapping."}</p>
    {routes.map(({ label, steps }) => <details key={label}>
      <summary>{label}</summary>
      <div className="capture-guide-content">
        <p>{CAPTURE_PREPARATION}</p>
        <ol>{steps.map(step => <li key={step.title}><b>{step.title}</b><p>{step.detail}</p></li>)}</ol>
        <h3>Image quality and continuity</h3><p>{CAPTURE_QUALITY}</p>
        <h3>Multi-room connection.</h3><p>{CAPTURE_ROOMS}</p>
        <p className="capture-guide-note">{CAPTURE_COVERAGE}</p>
      </div>
    </details>)}
  </aside>;
}
