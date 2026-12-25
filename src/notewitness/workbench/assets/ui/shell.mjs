import {
  encodeId,
  escapeHTML,
  humanActor,
  humanActors,
  list,
  sourceName,
} from "/assets/ui/value_utils.mjs";
import { formatTime } from "/assets/ui/timeline_utils.mjs";
import { renderActorAttributionOptionsHTML } from "/assets/ui/render_utils.mjs";
import { jobIndicator, renderProcessing } from "/assets/ui/processing.mjs";
import { renderTimeline } from "/assets/ui/timeline.mjs";
import { renderImport, renderPanel } from "/assets/ui/panels.mjs";
import { renderContextInspector } from "/assets/ui/context.mjs";
import { renderTransport } from "/assets/ui/transport.mjs";

export function renderWorkbench(state) {
  const lesson = state.data?.lesson || {};
  const toolsOpen = Boolean(state.toolsOpen);
  return `
    <div class="app-shell ${toolsOpen ? "has-tools" : ""}" data-app-shell>
      ${renderHeader(state, lesson)}
      <div class="notice-region" data-notice-region aria-live="polite">
        ${renderNotice(state.notice)}
      </div>
      <div class="deck">
        <div data-timeline-root>${renderTimeline(state)}</div>
        ${renderTransport(state)}
      </div>
      <div class="workbench-layout">
        <aside class="tool-rail" id="tools" aria-label="Recording and tools" ${toolsOpen ? "" : "hidden"}>
          ${renderSources(state)}
          ${renderProcessing(state)}
          ${renderUtilities(state)}
        </aside>
        <main class="workspace" id="workbench-main" tabindex="-1">
          ${renderWorkspaceTabs(state)}
          <div data-workspace-panel>${renderPanel(state)}</div>
        </main>
        <aside class="context-rail" data-context-inspector aria-label="Details">
          ${renderContextInspector(state)}
        </aside>
      </div>
      ${renderDialog(state)}
    </div>`;
}

function renderHeader(state, lesson) {
  const project = state.data?.project || {};
  const dark = state.theme === "dark";
  return `
    <header class="app-header">
      <p class="brand">
        <svg class="brand-mark" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><use href="/assets/notewitness-mark.svg#mark"/></svg>
        <span class="brand-name">NoteWitness</span>
      </p>
      <div class="project-heading">
        <h1 class="project-title">${escapeHTML(lesson.title, "Untitled lesson")}</h1>
        ${renderSourcePicker(state)}
        <p class="privacy-state">${project.saved ? "" : '<span class="unsaved">Changes not saved yet.</span> '}<span class="privacy-mode">${escapeHTML(project.network_mode, "offline")}</span>, files stay on this device</p>
      </div>
      <div class="header-actions">
        ${humanActors(state).length ? `<label class="reviewer-picker"><span>Reviewing as</span>
          <select data-author>${renderAuthorOptions(state)}</select></label>`
          : '<button class="primary-button" data-action="open-reviewer-setup">Set up reviewer</button>'}
        <button class="secondary-button tools-toggle" data-action="toggle-tools" aria-expanded="${Boolean(state.toolsOpen)}" aria-controls="tools">Tools <span class="job-indicator" data-job-indicator>${escapeHTML(jobIndicator(state))}</span></button>
        <button class="theme-toggle" type="button" data-action="toggle-theme" aria-label="Dark theme" aria-pressed="${dark}" title="Dark theme">
          <svg viewBox="0 0 20 20" aria-hidden="true" focusable="false"><circle cx="10" cy="10" r="7" fill="none" stroke="currentColor" stroke-width="2"/><path d="M10 3a7 7 0 0 1 0 14z" fill="currentColor"/></svg>
        </button>
      </div>
    </header>`;
}

function renderSourcePicker(state) {
  const media = list(state.data?.media);
  const name = sourceName(state, state.activeSourceId);
  const picker = (attributes) => `<select ${attributes} data-source-select>${media.map((item, index) => `<option value="${escapeHTML(item.source_id)}"
    ${item.source_id === state.activeSourceId ? "selected" : ""}>${escapeHTML(sourceName(state, item.source_id), `Recording ${index + 1}`)}</option>`).join("")}</select>`;
  if (media.length > 1) return picker('class="source-picker" aria-label="Recording"');
  return `${media.length ? `<p class="source-title">${escapeHTML(name)}</p>` : ""}${picker('class="is-hidden" aria-hidden="true" tabindex="-1"')}`;
}

function renderAuthorOptions(state) {
  const options = humanActors(state).map((actor) => {
    const selected = actor.id === state.authorId ? "selected" : "";
    const label = actor.instrument_role ? `${actor.role}, ${actor.instrument_role}` : actor.role;
    return `<option value="${escapeHTML(actor.id)}" ${selected}>${escapeHTML(label)}</option>`;
  }).join("");
  return `<option value="" ${humanActor(state) ? "" : "selected"} disabled>Choose…</option>${options}`;
}

function renderWorkspaceTabs(state) {
  const pending = list(state.data?.lesson?.transcript_suggestions).length;
  const accepted = list(state.data?.lesson?.full_transcript).length;
  const tabs = [
    ["review", "To review", pending],
    ["transcript", "Transcript", accepted],
    ["lesson", "Lesson notes", null],
  ];
  return `<div class="workspace-tabs">
    <div class="workspace-tabset" role="tablist" aria-label="Views">
      ${tabs.map(([key, label, count]) => `<button id="tab-${key}" class="workspace-tab"
      role="tab" aria-controls="panel-${key}" aria-selected="${state.activePanel === key}"
      tabindex="${state.activePanel === key ? "0" : "-1"}" data-tab="${key}">${escapeHTML(label)}${count === null ? "" : ` <span class="n">${count}</span>`}</button>`).join("")}
    </div>
  </div>`;
}

function renderSources(state) {
  const recordings = list(state.data?.media).length;
  return `<section class="rail-section source-section" id="sources-panel">
    <h2 class="side-label">Recordings</h2>
    <p class="supporting">${recordings ? `${recordings} in this project. ` : ""}Imported files are copied into the project and stay on this device.</p>
    <div class="row-actions full-button">${renderImport(state)}</div>
  </section>`;
}

export function renderUtilities(state) {
  const tunerRunning = Boolean(state.tuner);
  const metroRunning = Boolean(state.metronome);
  return `<section class="rail-section utilities-section">
    <h2 class="visually-hidden">Practice tools</h2>
    <div class="utility-block">
      <div class="utility-heading"><h3>Tuner</h3>
        <button class="text-button" data-action="tuner" aria-pressed="${tunerRunning}">${tunerRunning ? "Stop" : "Start"}</button></div>
      <div class="tuner-reading"><strong data-tuner-note>–</strong><span data-tuner-hz>${tunerRunning ? "Listening…" : "Microphone off"}</span></div>
      <div class="tuner-meter" role="meter" aria-label="Tuning offset in cents" aria-valuemin="-50" aria-valuemax="50" aria-valuenow="0">
        <span class="tuner-center" aria-hidden="true"></span><i data-tuner-meter></i></div>
    </div>
    <div class="utility-block">
      <div class="utility-heading"><h3>Metronome</h3>
        <button class="text-button" data-action="metronome" aria-pressed="${metroRunning}">${metroRunning ? "Stop" : "Start"}</button></div>
      <div class="tempo-control"><button data-action="tempo-down" aria-label="Decrease tempo">−</button>
        <input type="number" min="20" max="300" step="1" value="${escapeHTML(state.tempo)}" data-tempo aria-label="Beats per minute"><span>beats per minute</span>
        <button data-action="tempo-up" aria-label="Increase tempo">+</button></div>
    </div>
  </section>`;
}

export function renderNotice(notice) {
  if (!notice?.message) return "";
  const role = notice.kind === "error" ? "alert" : "status";
  return `<div class="notice" data-kind="${escapeHTML(notice.kind || "info")}" role="${role}">
    <span>${escapeHTML(notice.message)}</span>${notice.undo ? `<button class="text-button" data-withdraw="${encodeId(notice.undo)}">Undo</button>` : ""}<button class="text-button" data-action="dismiss-notice" aria-label="Dismiss message">Dismiss</button></div>`;
}

export function renderDialog(state) {
  const dialog = state.dialog;
  if (!dialog) return '<dialog class="editor-dialog" data-editor-dialog></dialog>';
  if (dialog.mode === "discard-take") {
    return renderDialogFrame(dialog, "Discard this recording?", "Discard recording",
      "<p>It is not saved in the project. Once discarded it cannot be brought back.</p>");
  }
  if (dialog.mode === "bookmark") {
    return renderDialogFrame(dialog, "Add bookmark", "Save bookmark", `<p>${formatTime(dialog.timeSeconds)} in ${escapeHTML(dialog.sourceName)}</p>
      <label>Name<input ${field(dialog, "label")} maxlength="1000" required autofocus></label>`);
  }
  if (dialog.mode === "reviewer-setup") {
    return renderDialogFrame(dialog, "Set up reviewer", "Create reviewer", `<p>Decisions are saved under this role. It exists only in this project and is not an account.</p>
      <label>Role<input ${field(dialog, "role")} maxlength="256" required autofocus placeholder="For example teacher, researcher, student"></label>`);
  }
  return renderRevisionDialog(state, dialog);
}

function renderRevisionDialog(state, dialog) {
  const suggestion = dialog.mode === "revise-suggestion";
  const { values } = dialog;
  const text = dialog.hasText ? `<label>Your version<textarea data-dialog-field="replacement_text" maxlength="20000" rows="4" required autofocus>${escapeHTML(values.replacement_text, "")}</textarea></label>` : "";
  return renderDialogFrame(dialog, suggestion ? "Revise suggestion" : "Edit evidence", suggestion ? "Accept revision" : "Save revision", `
    <p class="original-evidence"><span>${suggestion ? "Suggested" : "Current"}</span>${escapeHTML(dialog.originalText)}</p>
    ${text}
    <label>Who is speaking or playing?<select data-dialog-field="actor_id" required>${renderActorAttributionOptionsHTML(state, values.actor_id, dialog.suggestedActorId)}</select></label>
    <label>Reason<textarea data-dialog-field="reason" maxlength="4000" rows="2" required>${escapeHTML(values.reason, "")}</textarea></label>`);
}

function field(dialog, name) {
  return `data-dialog-field="${name}" value="${escapeHTML(dialog.values[name], "")}"`;
}

function renderDialogFrame(dialog, title, submit, body) {
  return `<dialog class="editor-dialog" data-editor-dialog aria-labelledby="dialog-title">
    <form data-dialog-form>
      <h2 id="dialog-title">${title}</h2>
      ${body}
      <p class="dialog-error" data-dialog-error role="alert" ${dialog.error ? "" : "hidden"}>${escapeHTML(dialog.error, "")}</p>
      <div class="dialog-actions"><button type="button" class="secondary-button" data-action="close-dialog">Cancel</button>
        <button class="primary-button" type="submit">${submit}</button></div>
    </form></dialog>`;
}
