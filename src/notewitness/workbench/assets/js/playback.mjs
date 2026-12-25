/** Playback, spans and loops, and switching between recordings. */

import { reviewItems, LIST_PAGE } from "/assets/ui/filter_utils.mjs";
import { formatTime, musicalTimeAt, sourceDurationSeconds } from "/assets/ui/timeline_utils.mjs";
import { encodeId, list } from "/assets/ui/value_utils.mjs";

const SHORTEST_SPAN_SECONDS = 0.3;

export function createPlayback(c) {
  const { app, state } = c;
  // Not part of the page, so that rendering never interrupts the sound.
  const media = new Audio();
  media.preload = "metadata";
  state.media = media;
  let boundUrl = "";
  let frame = 0;
  let measuring = false;

  media.addEventListener("loadedmetadata", () => {
    // Browser recordings state no length; jumping past the end makes the browser find it.
    measuring = media.duration === Infinity;
    if (measuring) media.currentTime = 1e9;
    c.loadWaveform();
  });
  media.addEventListener("durationchange", () => {
    const { duration } = media;
    if (!Number.isFinite(duration) || duration <= 0) return;
    if (measuring) media.currentTime = 0;
    measuring = false;
    setDuration(state.activeSourceId, duration);
  });
  media.addEventListener("timeupdate", followPlayback);
  media.addEventListener("seeked", syncPlayback);
  media.addEventListener("play", () => { syncPlaybackState(); followPlayback(); });
  media.addEventListener("pause", syncPlaybackState);
  media.addEventListener("ended", () => {
    if (state.stopAt && state.loop) playSpan(state.stopAt.start, state.stopAt.end);
    else state.stopAt = null;
    syncPlaybackState();
  });
  media.addEventListener("error", explainMediaError);

  function setDuration(sourceId, seconds) {
    if (state.mediaDurations[sourceId] === seconds) return;
    state.mediaDurations[sourceId] = seconds;
    if (sourceId === state.activeSourceId) c.refreshTimeline();
  }

  /** Leaving a span ends its playback; it would otherwise run on past its end. */
  function leaveSpan() {
    if (!state.stopAt) return;
    state.stopAt = null;
    media.pause();
  }

  function selectedMedia() {
    return list(state.data?.media).find((item) => item.source_id === state.activeSourceId) || null;
  }

  function syncSource() {
    const url = selectedMedia()?.url || "";
    if (url === boundUrl) return;
    boundUrl = url;
    measuring = false;
    state.stopAt = null;
    if (url) media.src = url;
    else media.removeAttribute("src");
    media.load();
  }

  async function explainMediaError() {
    if (!boundUrl) return;
    try {
      await c.request("/api/jobs");
      c.setNotice("This recording cannot be played. The file may have changed on disk, or this browser does not support its format.", "error");
    } catch (error) {
      if (error.status === 401) c.sessionLost(error);
      else c.setNotice(error.message, "error");
    }
  }

  function play() {
    return media.play().catch((error) => {
      if (error.name !== "AbortError") c.setNotice(`Playback did not start: ${error.message}`, "error");
    });
  }

  function togglePlayback() {
    if (!selectedMedia()?.url) return undefined;
    if (media.paused) return play();
    return media.pause();
  }

  function ensureSource(sourceId) {
    if (sourceId && sourceId !== state.activeSourceId && !switchSource(sourceId)) return false;
    if (selectedMedia()?.url) return true;
    c.setNotice("The recording for this evidence is not in the project, so there is nothing to play.", "error");
    return false;
  }

  function moveTo(seconds) {
    const upper = media.duration > 0 ? media.duration : sourceDurationSeconds(state);
    media.currentTime = Math.max(0, Math.min(upper, Number(seconds) || 0));
    syncPlayback();
  }

  function seek(seconds, sourceId = state.activeSourceId, start = false) {
    if (!ensureSource(sourceId)) return;
    state.stopAt = null;
    moveTo(seconds);
    if (start) play();
  }

  function playSpan(start, end, sourceId = state.activeSourceId) {
    if (!ensureSource(sourceId)) return;
    state.stopAt = { start, end: Math.max(end, start + SHORTEST_SPAN_SECONDS) };
    moveTo(start);
    play();
  }

  /** Runs on every frame while playing, and on timeupdate when the tab is in the background. */
  function followPlayback() {
    const span = state.stopAt;
    if (span && !media.paused && media.currentTime >= span.end) {
      if (state.loop) media.currentTime = span.start;
      else {
        state.stopAt = null;
        media.pause();
      }
    }
    syncPlayback();
    if (media.paused || frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      followPlayback();
    });
  }

  function toggleLoop() {
    state.loop = !state.loop;
    app.querySelectorAll('[data-action="toggle-loop"]').forEach((button) => {
      button.setAttribute("aria-pressed", String(state.loop));
    });
  }

  function switchSource(sourceId) {
    if (sourceId === state.activeSourceId) return true;
    if (!list(state.data?.media).some((item) => item.source_id === sourceId)) {
      c.setNotice("The recording for this evidence is not in the project, so there is nothing to play.", "error");
      return false;
    }
    Object.assign(state, { activeSourceId: sourceId, query: "", reviewKind: "all", listLimit: LIST_PAGE, zoom: 1 });
    state.exportOptions.consent = {};
    state.activeReviewId = encodeId(reviewItems(state)[0]?.event_id || "");
    c.render();
    app.querySelector(".content-panel")?.scrollTo(0, 0);
    return true;
  }

  function syncPlayback() {
    const current = measuring ? 0 : media.currentTime || 0;
    const position = Math.max(0, Math.min(100, current / sourceDurationSeconds(state) * 100));
    app.querySelectorAll("[data-playhead]").forEach((node) => { node.style.left = `${position}%`; });
    app.querySelectorAll("[data-clock]").forEach((node) => { node.textContent = formatTime(current); });
    app.querySelectorAll("[data-clock-musical]").forEach((node) => {
      node.textContent = musicalTimeAt(state, current) || "unmetered";
    });
    if (!media.paused) c.keepPlayheadVisible(current);
  }

  function syncPlaybackState() {
    const label = app.querySelector("[data-play-icon]");
    if (!label) return;
    label.textContent = media.paused ? "Play" : "Pause";
    label.closest("button").setAttribute("aria-label", media.paused ? "Play recording" : "Pause recording");
  }

  return {
    selectedMedia,
    setDuration,
    leaveSpan,
    syncSource,
    togglePlayback,
    seek,
    playSpan,
    toggleLoop,
    switchSource,
    syncPlayback,
    syncPlaybackState,
  };
}
