/** Names used in data-action, and what they do. */

import { createAudioActions } from "/assets/js/audio_actions.mjs";
import { createCaptureActions } from "/assets/js/capture_actions.mjs";
import { createExportActions } from "/assets/js/export_actions.mjs";
import { createReviewActions } from "/assets/js/review_actions.mjs";
import { LIST_PAGE } from "/assets/ui/filter_utils.mjs";

const SKIP_SECONDS = 5;

export function createActions(c) {
  const { app, state } = c;
  const review = createReviewActions(c);
  const capture = createCaptureActions(c);
  const audio = createAudioActions(c);
  const exports = createExportActions(c);

  function toggleTheme() {
    state.theme = state.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = state.theme;
    try {
      globalThis.localStorage?.setItem("notewitness-theme", state.theme);
    } catch {
      // Without storage the choice lasts until the tab is closed.
    }
    app.querySelector('[data-action="toggle-theme"]')?.setAttribute("aria-pressed", String(state.theme === "dark"));
    c.drawWaveform();
  }

  function toggleTools() {
    state.toolsOpen = !state.toolsOpen;
    app.querySelector("[data-app-shell]")?.classList.toggle("has-tools", state.toolsOpen);
    const tools = app.querySelector("#tools");
    if (tools) tools.hidden = !state.toolsOpen;
    app.querySelector('[data-action="toggle-tools"]')?.setAttribute("aria-expanded", String(state.toolsOpen));
  }

  function showMore() {
    state.listLimit += LIST_PAGE;
    c.refreshList();
  }

  const handlers = {
    "play": c.togglePlayback,
    "seek-back": () => c.seek(state.media.currentTime - SKIP_SECONDS),
    "seek-forward": () => c.seek(state.media.currentTime + SKIP_SECONDS),
    "toggle-loop": c.toggleLoop,
    "zoom-in": () => c.zoomBy(2),
    "zoom-out": () => c.zoomBy(0.5),
    "zoom-fit": () => c.setZoom(1, 0),
    "zoom-span": c.zoomToSelection,
    "show-more": showMore,
    "open-reviewer-setup": review.openReviewerSetup,
    "open-bookmark": review.openBookmarkDialog,
    "close-dialog": c.closeDialog,
    "dismiss-notice": () => c.setNotice(""),
    "record": capture.toggleRecording,
    "save-take": capture.saveTake,
    "download-take": capture.downloadTake,
    "discard-take": capture.askToDiscardTake,
    "tuner": audio.toggleTuner,
    "metronome": audio.toggleMetronome,
    "tempo-down": () => audio.setTempo(state.tempo - 1),
    "tempo-up": () => audio.setTempo(state.tempo + 1),
    "enqueue-job": c.enqueueJob,
    "export-csv": () => exports.exportMusic("csv"),
    "export-midi": () => exports.exportMusic("midi"),
    "export-transcript": exports.exportTranscript,
    "reload": () => c.load(),
    "toggle-theme": toggleTheme,
    "toggle-tools": toggleTools,
  };

  async function action(name) {
    try {
      await handlers[name]?.();
    } catch (error) {
      c.setNotice(`That did not work: ${error.message}`, "error");
    }
  }

  return { ...review, ...capture, ...audio, ...exports, action };
}
