import {
  chosenActorId,
  encodeId,
  escapeHTML,
  humanActor,
  itemDuration,
  itemSource,
  itemTime,
  list,
} from "/assets/ui/value_utils.mjs";
import { formatTime } from "/assets/ui/timeline_utils.mjs";
import {
  renderActorAttributionOptionsHTML,
  renderConfidence,
  renderSigil,
} from "/assets/ui/render_utils.mjs";
import { selectedReviewItem } from "/assets/ui/filter_utils.mjs";

export function renderContextInspector(state) {
  const lesson = state.data?.lesson || {};
  if (state.activePanel === "review") return renderDecision(state);
  const music = state.activePanel === "lesson" ? renderMusicExport(state, lesson) : "";
  return `${renderTranscriptExport(state, lesson)}${music}${renderEvidenceState(lesson)}`;
}

function renderDecision(state) {
  const item = selectedReviewItem(state);
  if (!item) {
    return `<section class="rail-section inspector-empty">
      <h2>Nothing selected</h2>
      <p class="supporting">No suggestion is waiting in this view. Earlier decisions stay in the revision record.</p>
    </section>`;
  }
  const blocked = humanActor(state) ? "" : "disabled";
  const eventId = encodeId(item.event_id);
  const canRevise = typeof item.body_value === "string";
  return `<section class="rail-section evidence-inspector" aria-labelledby="decision-title">
    <h2 id="decision-title" class="visually-hidden">Selected suggestion</h2>
    <ol class="decision-steps">
      <li>${renderListenStep(state, item)}</li>
      <li class="inspector-claim">
        <h3 class="step-label">2. Read</h3>
        <blockquote><span class="marked">${escapeHTML(item.display_text)}</span></blockquote>
        <p class="supporting">Suggested by software. Not evidence yet.</p>
      </li>
      <li>
        <h3 class="step-label">3. Decide</h3>
        <label class="field-label">Who is speaking or playing?
          <select data-attribution="${eventId}">${renderActorAttributionOptionsHTML(state, chosenActorId(state, item), item.actor_id)}</select>
        </label>
        <div class="inspector-actions">
          <button class="primary-button" data-accept="${eventId}" data-busy-key="review-${eventId}" aria-keyshortcuts="A" ${blocked}>Accept as evidence <kbd aria-hidden="true">A</kbd></button>
          <div class="split-actions">
            ${canRevise ? `<button class="secondary-button" data-revise="${eventId}" aria-keyshortcuts="R" ${blocked}>Revise <kbd aria-hidden="true">R</kbd></button>` : ""}
            <button class="secondary-button" data-reject="${eventId}" data-busy-key="review-${eventId}" aria-keyshortcuts="X" ${blocked}>Reject <kbd aria-hidden="true">X</kbd></button>
          </div>
        </div>
        ${blocked ? '<p class="supporting decision-blocked">Choose who is reviewing before you decide.</p>' : ""}
      </li>
    </ol>
    <dl class="definition-grid inspector-provenance">
      <dt>Kind</dt><dd>${escapeHTML(String(item.content_kind || "evidence").replaceAll("_", " "))}</dd>
      <dt>Confidence</dt><dd>${renderConfidence(item.confidence).replace(/\s*confidence\s*/, "")}</dd>
      <dt>Suggested by</dt><dd>${escapeHTML(item.generator_id, "Not recorded")}</dd>
      <dt>Rights record</dt><dd>${escapeHTML(item.rights_id, "Not recorded")}</dd>
    </dl>
    <p class="supporting inspector-audit">Every decision is added to the revision record. The original suggestion is kept.</p>
    <div class="keyboard-hint" role="note" aria-label="Keyboard shortcuts">
      <div><kbd>J</kbd><kbd>K</kbd> next, previous</div>
      <div><kbd>Space</kbd> play, pause</div>
    </div>
  </section>`;
}

function renderListenStep(state, item) {
  const start = itemTime(item);
  const end = start + itemDuration(item);
  const source = escapeHTML(itemSource(item));
  return `<h3 class="step-label">1. Listen</h3>
    <p class="span-times"><b>${formatTime(start, false)}–${formatTime(end, false)}</b><span>${formatSpan(end - start)}</span></p>
    <canvas class="span-wave" data-span-wave data-start="${start}" data-end="${end}" aria-hidden="true" hidden></canvas>
    <div class="span-actions">
      <button class="secondary-button" data-play-span data-start="${start}" data-end="${end}" data-source="${source}" aria-keyshortcuts="S">Play span <kbd aria-hidden="true">S</kbd></button>
      <button class="secondary-button" data-action="toggle-loop" aria-pressed="${Boolean(state.loop)}" aria-keyshortcuts="L">Loop <kbd aria-hidden="true">L</kbd></button>
    </div>`;
}

function formatSpan(seconds) {
  return seconds < 60 ? `${Number(seconds.toFixed(1))} seconds` : `${formatTime(seconds, false)} long`;
}

function sourceEvents(state, lesson, kinds) {
  return [...list(lesson.transcript_suggestions), ...list(lesson.full_transcript)]
    .filter((item) => kinds.includes(item.content_kind) && state.activeSourceId && itemSource(item) === state.activeSourceId);
}

export function defaultExportOptions() {
  return {
    format: "html",
    layer: "accepted_only",
    timestamps: true,
    intervalSeconds: 60,
    pauseMs: "",
    musicLayer: "accepted_only",
    consent: {},
  };
}

function renderConsent(kind, options) {
  const box = (name, label) => `<label class="consent-check"><input type="checkbox" data-consent="${kind}-${name}" ${options.consent[`${kind}-${name}`] ? "checked" : ""}><span>${label}</span></label>`;
  return box("rights", "I am allowed to export this material.")
    + box("losses", "I know that the file holds less than the project: links, history and provenance are missing.");
}

function renderOptions(options, name, choices) {
  return choices.map(([value, label]) => {
    return `<option value="${value}" ${options[name] === value ? "selected" : ""}>${label}</option>`;
  }).join("");
}

const LAYERS = [
  ["accepted_only", "Accepted evidence only"],
  ["include_machine_suggestions", "Also suggestions, marked as unreviewed"],
];

function countForLayer(items, layer) {
  return layer === "accepted_only"
    ? items.filter((item) => item.review_status !== "machine_suggested").length : items.length;
}

export function renderMusicExport(state, lesson) {
  const options = state.exportOptions || defaultExportOptions();
  const notes = sourceEvents(state, lesson, ["note"]);
  const count = countForLayer(notes, options.musicLayer);
  const disabled = count && !state.busy?.has("music-export") ? "" : "disabled";
  let hint = "Timed notes as a CSV table or a MIDI file.";
  if (!notes.length) hint = "No notes in this recording yet. Run note transcription first.";
  else if (!count) hint = "No suggested note is accepted yet.";
  return `<section class="rail-section export-section" id="exports-panel">
    <div class="section-heading"><h2>Export notes</h2><span class="count-label">${count} ${count === 1 ? "note" : "notes"}</span></div>
    <p class="supporting">${hint}</p>
    <label>Content <select data-export="musicLayer">${renderOptions(options, "musicLayer", LAYERS)}</select></label>
    ${renderConsent("music", options)}
    <div class="dialog-actions">
      <button class="secondary-button" data-action="export-csv" data-busy-key="music-export" ${disabled}>Export CSV</button>
      <button class="secondary-button" data-action="export-midi" data-busy-key="music-export" ${disabled}>Export MIDI</button>
    </div>
  </section>`;
}

export function renderTranscriptExport(state, lesson) {
  const options = state.exportOptions || defaultExportOptions();
  const speech = sourceEvents(state, lesson, ["speech", "speech_over_music"]);
  const count = countForLayer(speech, options.layer);
  const ready = count > 0 && !state.busy?.has("transcript-export");
  return `<section class="rail-section export-section">
    <h2>Export transcript</h2>
    ${count ? "" : `<p class="supporting">${speech.length ? "No spoken passage is accepted yet." : "No speech in this recording yet."}</p>`}
    <label>Format <select data-export="format">${renderOptions(options, "format", [["html", "HTML"], ["text", "Text"], ["webvtt", "WebVTT subtitles"]])}</select></label>
    <label>Content <select data-export="layer">${renderOptions(options, "layer", LAYERS)}</select></label>
    <div data-inline-options ${options.format === "webvtt" ? "hidden" : ""}>
      <label class="consent-check"><input type="checkbox" data-export="timestamps" ${options.timestamps ? "checked" : ""}><span>Show times in the text</span></label>
      <label>Seconds between times<input type="number" min="1" step="1" value="${escapeHTML(options.intervalSeconds)}" data-export="intervalSeconds"></label>
      <label>Mark pauses from <select data-export="pauseMs">${renderOptions(options, "pauseMs", [["", "Off"], ["1000", "1 second"], ["2000", "2 seconds"], ["3000", "3 seconds"]])}</select></label>
    </div>
    ${renderConsent("transcript", options)}
    <div class="dialog-actions"><button class="secondary-button" data-action="export-transcript" data-busy-key="transcript-export" ${ready ? "" : "disabled"}>Export transcript</button></div>
  </section>`;
}

export function renderEvidenceState(lesson) {
  const remote = lesson.contains_remote_derived_evidence;
  const origin = remote === true ? "Some evidence came from a remote service"
    : remote === false ? "All on this device" : "Not fully recorded";
  return `<section class="rail-section integrity-section">
    <h2>About this evidence</h2>
    <dl class="definition-grid">
      <dt>Processing</dt><dd>${origin}</dd>
      <dt>Assessment</dt><dd>${lesson.statistics?.assessment_free ? "Describes, does not grade" : "Needs review"}</dd>
      <dt>Schema</dt><dd>${escapeHTML(lesson.schema_version)}</dd>
    </dl>
  </section>`;
}
