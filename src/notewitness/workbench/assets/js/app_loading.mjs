/** Loads the project snapshot and keeps the selection on the record the person was working on. */

import { encodeId, humanActors, list } from "/assets/ui/value_utils.mjs";
import { reviewItems } from "/assets/ui/filter_utils.mjs";

export function createLoading(c) {
  const { state } = c;
  let newest = 0;
  let latest = Promise.resolve();

  function showLoadingState() {
    const loading = document.createElement("p");
    loading.className = "loading-state";
    loading.setAttribute("role", "status");
    loading.textContent = "Opening the project…";
    c.app.replaceChildren(loading);
  }

  function applyLoadedState(data, processing) {
    const before = reviewItems(state).map((item) => encodeId(item.event_id));
    state.data = data;
    state.processing = processing;
    if (!humanActors(state).some((actor) => actor.id === state.authorId)) state.authorId = "";
    const media = list(data?.media);
    if (!media.some((item) => item.source_id === state.activeSourceId)) {
      state.activeSourceId = media[0]?.source_id || "";
    }
    state.visibleLaneKinds ??= new Set(
      list(data?.timeline?.lanes).map((lane) => lane.kind).filter((kind) => kind !== "source"),
    );
    keepReviewSelection(before);
  }

  /** After a decision continue with the next record in the old order, never with the first one. */
  function keepReviewSelection(before) {
    const kinds = new Set(list(state.data?.lesson?.transcript_suggestions).map((item) => String(item.content_kind || "other")));
    if (state.reviewKind !== "all" && !kinds.has(state.reviewKind)) state.reviewKind = "all";
    const open = new Set(reviewItems(state).map((item) => encodeId(item.event_id)));
    if (open.has(state.activeReviewId)) return;
    const position = before.indexOf(state.activeReviewId);
    state.activeReviewId = before.slice(position + 1).find((id) => open.has(id))
      || before.slice(0, Math.max(0, position)).findLast((id) => open.has(id))
      || [...open][0]
      || "";
    c.leaveSpan();
  }

  async function loadProcessing() {
    try {
      return { runtime: {}, jobs: [], error: "", ...await c.request("/api/jobs") };
    } catch (error) {
      if (error.status === 401) throw error;
      return { runtime: {}, jobs: [], ...state.processing, error: `The status could not be read: ${error.message}` };
    }
  }

  /** Resolves when the newest state is shown, also if another load took over meanwhile. */
  async function load(options) {
    let run = readProject(options);
    latest = run;
    await run;
    while (run !== latest) {
      run = latest;
      await run;
    }
  }

  async function readProject({ quiet = false, skipProcessing = false } = {}) {
    const current = ++newest;
    if (!quiet && !state.data) showLoadingState();
    try {
      const [data, processing] = await Promise.all([
        c.request("/api/workbench"),
        skipProcessing ? state.processing : loadProcessing(),
      ]);
      if (current !== newest) return;
      applyLoadedState(data, processing);
      c.render();
      c.startJobPolling();
    } catch (error) {
      if (current !== newest) return;
      if (state.data && error.status !== 401) throw error;
      if (state.data) c.sessionLost(error);
      else c.renderFatalState(error);
    }
  }

  return { load };
}
