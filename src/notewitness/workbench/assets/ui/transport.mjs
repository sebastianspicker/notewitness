import {
  escapeHTML,
  humanActor,
  list,
} from "/assets/ui/value_utils.mjs";
import {
  formatTime,
  hasMusicalTime,
  musicalTimeAt,
} from "/assets/ui/timeline_utils.mjs";

export function renderTransport(state) {
  const current = Number(state.media?.currentTime || 0);
  const musical = hasMusicalTime(state) ? (musicalTimeAt(state, current) || "unmetered") : "";
  const ready = state.activeSourceId ? "" : "disabled";
  return `<div class="transport" role="group" aria-label="Playback and recording">
    <div class="playback-controls">
      <button class="transport-button" data-action="seek-back" aria-label="Back five seconds" ${ready}>−5 s</button>
      <button class="play-button" data-action="play" aria-label="Play recording" ${ready}><span data-play-icon>Play</span></button>
      <button class="transport-button" data-action="seek-forward" aria-label="Forward five seconds" ${ready}>+5 s</button>
    </div>
    <div class="playback-clock">
      <output data-clock aria-live="off" aria-label="Position in the recording">${formatTime(current)}</output>
      ${musical ? `<span class="clock-musical-line" data-clock-musical>${escapeHTML(musical)}</span>` : ""}
    </div>
    <div class="view-controls" role="group" aria-label="Zoom and tracks">
      <span class="view-label">Zoom</span>
      <button class="transport-button" data-action="zoom-out" aria-label="Zoom out">−</button>
      <button class="transport-button" data-action="zoom-in" aria-label="Zoom in">+</button>
      <button class="transport-button" data-action="zoom-fit">Whole recording</button>
      <button class="transport-button" data-action="zoom-span">Selection</button>
      ${renderTrackPicker(state)}
    </div>
    <button class="transport-button bookmark-action" data-action="open-bookmark"
      ${humanActor(state) && state.activeSourceId ? "" : "disabled"}>Bookmark</button>
    ${renderRecorder(state)}
  </div>`;
}

function renderTrackPicker(state) {
  const lanes = list(state.data?.timeline?.lanes);
  if (!lanes.length) return "";
  return `<details class="lane-picker"><summary>Tracks</summary>
    <fieldset><legend>Visible tracks</legend>${lanes.map((lane) => `<label>
      <input type="checkbox" data-lane-kind="${escapeHTML(lane.kind)}" ${state.visibleLaneKinds.has(lane.kind) ? "checked" : ""}>
      ${escapeHTML(lane.label)}</label>`).join("")}</fieldset></details>`;
}

const RECORD_LABELS = new Map([
  ["starting", "Starting…"],
  ["recording", "Stop and save"],
  ["saving", "Saving…"],
]);

export function renderRecorder(state) {
  const phase = state.captureState || "idle";
  if (phase === "failed") {
    return `<div class="record-group is-failed" role="group" aria-label="Recording that is not saved yet">
      <span class="record-unsaved" title="${escapeHTML(state.take?.error, "")}">Recording not saved</span>
      <button class="transport-button" data-action="save-take">Save again</button>
      <button class="transport-button" data-action="download-take">Download</button>
      <button class="text-button" data-action="discard-take">Discard</button>
    </div>`;
  }
  const recording = phase === "recording";
  // While it starts or saves, the button keeps the focus and ignores clicks.
  const waiting = phase === "starting" || phase === "saving";
  const unavailable = waiting ? 'aria-disabled="true"' : recording || humanActor(state) ? "" : "disabled";
  return `<div class="record-group">
    <button class="record-button ${recording ? "is-recording" : ""}" data-action="record" ${unavailable}><i aria-hidden="true"></i><span>${RECORD_LABELS.get(phase) || "Record"}</span></button>
    <span data-record-duration></span>
    ${recording ? '<button class="text-button" data-action="discard-take">Discard</button>' : ""}
  </div>`;
}
