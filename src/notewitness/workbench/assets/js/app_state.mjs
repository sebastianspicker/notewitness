/** Interface state. Everything that must survive a re-render lives here, not in the DOM. */

import { defaultExportOptions } from "/assets/ui/context.mjs";
import { LIST_PAGE } from "/assets/ui/filter_utils.mjs";

function initialTheme() {
  try {
    const stored = globalThis.localStorage?.getItem("notewitness-theme");
    if (stored === "light" || stored === "dark") return stored;
    if (globalThis.matchMedia?.("(prefers-color-scheme: dark)").matches) return "dark";
  } catch {
    // Storage can be blocked; the light theme is the fallback.
  }
  return "light";
}

export function createWorkbenchState() {
  return {
    data: null,
    processing: { runtime: {}, jobs: [], error: "" },
    runKind: "",

    // Playback. The media element is created once and kept across renders.
    media: null,
    mediaDurations: {},
    stopAt: null,
    loop: false,
    waveforms: new Map(),

    // Selection and views.
    authorId: "",
    activeSourceId: "",
    activePanel: "review",
    activeReviewId: "",
    reviewKind: "all",
    query: "",
    listLimit: LIST_PAGE,
    visibleLaneKinds: null,
    zoom: 1,
    toolsOpen: false,
    theme: initialTheme(),

    // Choices made for one suggestion, and per suggested speaker for the next ones.
    attribution: new Map(),
    speakerAttribution: new Map(),
    exportOptions: defaultExportOptions(),

    dialog: null,
    notice: null,
    busy: new Set(),
    importing: false,

    // Recording: idle, starting, recording, saving, or failed with the take kept.
    captureState: "idle",
    take: null,

    tuner: null,
    metronome: null,
    tempo: 72,
  };
}
