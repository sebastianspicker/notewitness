import {
  ACTIVE_JOB_STATES,
  escapeHTML,
  list,
  modalityLabel,
} from "/assets/ui/value_utils.mjs";
import { renderSigil } from "/assets/ui/render_utils.mjs";

export function renderProcessing(state) {
  const runtime = state.processing?.runtime || {};
  const jobs = list(state.processing?.jobs);
  const activeJob = jobs.find((job) => ACTIVE_JOB_STATES.includes(job.state));
  const modalities = runtime.modalities || {};
  const speechReady = modalities.speech_transcription === true || runtime.transcription_ready === true;
  const activityReady = modalities.activity_segmentation === true;
  const speakerReady = modalities.anonymous_diarization === true;
  const notesReady = modalities.note_transcription === true;
  const instrumentsReady = modalities.instrument_detection === true;
  const instrumentSpeakersReady = modalities.instrument_diarization === true;
  const analysisReady = runtime.analysis_ready === true;
  const completeReady = runtime.complete_ready === true;
  const available = speechReady || analysisReady;
  const missingComplete = list(runtime.missing_complete_modalities).length
    ? list(runtime.missing_complete_modalities)
    : ["speech_transcription", "activity_segmentation", "anonymous_diarization", "note_transcription", "instrument_diarization"]
      .filter((name) => !new Map([
        ["speech_transcription", speechReady],
        ["activity_segmentation", activityReady],
        ["anonymous_diarization", speakerReady],
        ["note_transcription", notesReady],
        ["instrument_diarization", instrumentSpeakersReady],
      ]).get(name));
  const kinds = [["complete", "Everything", completeReady], ["transcription", "Speech transcription", speechReady], ["analysis", "Analysis tools only", analysisReady]];
  const usable = kinds.filter(([, , ready]) => ready).map(([kind]) => kind);
  const chosen = usable.includes(state.runKind) ? state.runKind : usable[0];
  return `<section class="rail-section processing-section" id="processing-panel">
    <h2 class="side-label">Process recording</h2>
    <ul class="engine-status" aria-label="Local tools">
      ${renderEngineStatus("Speech transcription", speechReady)}
      ${renderEngineStatus("Speech/music activity", activityReady)}
      ${renderEngineStatus("Anonymous speaker diarization", speakerReady)}
      ${renderEngineStatus("Note transcription", notesReady)}
      ${renderEngineStatus("Instrument detection", instrumentsReady)}
      ${renderEngineStatus("Instrument diarization", instrumentSpeakersReady)}
    </ul>
    <label class="visually-hidden" for="run-kind">What to run</label>
    <select id="run-kind" class="full-select" data-run-kind ${activeJob ? "disabled" : ""}>
      ${usable.length ? "" : '<option value="" selected disabled>Nothing set up yet</option>'}
      ${kinds.map(([kind, label, ready]) => `<option value="${kind}" ${ready ? "" : "disabled"} ${kind === chosen ? "selected" : ""}>${label}</option>`).join("")}
    </select>
    <button class="primary-button full-button" data-action="enqueue-job"
      ${available && state.activeSourceId && !activeJob ? "" : "disabled"}>Start processing</button>
    ${available ? (completeReady ? "" : `<p class="setup-copy">To run everything, also set up: ${missingComplete.map(modalityLabel).map(escapeHTML).join(", ")}.</p>`) : `<p class="setup-copy">No local tools are set up. Start the workbench with <code>--runtime-config</code> to use them.</p>`}
    ${state.processing?.error ? `<p class="processing-error" role="status">${escapeHTML(state.processing.error)}</p>` : ""}
    ${renderJobs(jobs)}
  </section>`;
}

function renderEngineStatus(label, ready) {
  return `<li class="engine-row">
    ${renderSigil(ready ? "accepted" : "suggested")}
    <span class="engine-label">${escapeHTML(label)}</span>
    <span class="engine-state ${ready ? "ready" : ""}">${ready ? "Ready" : "Not set up"}</span>
  </li>`;
}

function renderJobs(jobs) {
  if (!jobs.length) return '<p class="supporting jobs-empty">Nothing processed yet.</p>';
  return `<ol class="job-list">${jobs.slice(0, 5).map((job) => {
    const running = ACTIVE_JOB_STATES.includes(job.state);
    const resumable = Boolean(job.retryable)
      && ["failed", "interrupted", "cancelled"].includes(job.state);
    return `<li data-job-card="${escapeHTML(job.job_id)}">
      <div><strong>${escapeHTML(job.label || job.kind)}</strong>
        <span class="job-state" data-state="${escapeHTML(job.state)}">${escapeHTML(job.state)}</span></div>
      <p>${escapeHTML(job.status_message, "Waiting for a local worker")}</p>
      ${Number.isFinite(Number(job.progress_percent)) ? `<progress max="100" value="${Number(job.progress_percent)}">${Number(job.progress_percent)}%</progress>` : ""}
      <div class="row-actions">
        ${running ? `<button class="text-button" data-cancel-job="${escapeHTML(job.job_id)}">Cancel</button>` : ""}
        ${resumable ? `<button class="text-button" data-retry-job="${escapeHTML(job.job_id)}">${job.state === "cancelled" ? "Resume" : "Retry"}</button>` : ""}
      </div>
    </li>`;
  }).join("")}</ol>`;
}

/** Progress of the current run, short enough for the Tools button. */
export function jobIndicator(state) {
  const job = list(state.processing?.jobs).find((item) => ACTIVE_JOB_STATES.includes(item.state));
  if (!job) return "";
  const percent = Number(job.progress_percent);
  return Number.isFinite(percent) && percent > 0 ? `${Math.round(percent)}%` : "running";
}

/** What just ended: "completed", "partial" (some results are saved), "failed", or null. */
export function processingTerminalTransition(previousJobs, nextJobs) {
  const previous = new Map(list(previousJobs).map((job) => [job.job_id, job.state]));
  const changed = list(nextJobs).filter((job) => {
    return ["completed", "failed", "cancelled", "interrupted"].includes(job.state)
      && previous.get(job.job_id) !== job.state;
  });
  if (changed.some((job) => job.state === "completed")) return "completed";
  if (changed.some((job) => list(job.completed_steps).length > 0)) return "partial";
  return changed.some((job) => job.state === "failed") ? "failed" : null;
}
