/** Zoom, scrolling, scrubbing and the marks drawn over the timeline. */

import { renderTicks, spanPercent } from "/assets/ui/timeline.mjs";
import { selectedReviewItem } from "/assets/ui/filter_utils.mjs";
import { knownDurationSeconds, sourceDurationSeconds } from "/assets/ui/timeline_utils.mjs";
import { itemDuration, itemTime } from "/assets/ui/value_utils.mjs";
import { drawPeaks, loadPeaks, WaveformUnavailable } from "/assets/js/waveform.mjs";

const SHORTEST_VIEW_SECONDS = 2;

export function createTimelineView(c) {
  const { app, state } = c;
  let loading = null;
  let scheduled = 0;
  let scrubbing = false;
  let shownSelection = "";

  function geometry() {
    const scroller = app.querySelector("[data-timeline-scroll]");
    const scale = scroller?.querySelector("[data-tick-scale]");
    if (!scale?.clientWidth) return null;
    const duration = sourceDurationSeconds(state);
    const width = scale.clientWidth;
    const visible = Math.min(width, scroller.clientWidth - scale.offsetLeft);
    const from = scroller.scrollLeft / width * duration;
    return { scroller, scale, duration, width, visible, from, to: from + visible / width * duration };
  }

  /** Bring ticks, waveform and buttons in line with what is scrolled into view. */
  function syncTimelineView() {
    const view = geometry();
    if (!view) return;
    view.scale.innerHTML = renderTicks(view.duration, view.from, view.to);
    const canvas = app.querySelector("[data-waveform]");
    if (canvas) canvas.style.width = `${view.visible}px`;
    drawWaveform(view);
    setDisabled("zoom-out", state.zoom <= 1);
    setDisabled("zoom-fit", state.zoom <= 1);
    setDisabled("zoom-in", state.zoom >= largestZoom(view.duration));
    setDisabled("zoom-span", !selectedSpan());
  }

  function setDisabled(action, disabled) {
    const button = app.querySelector(`[data-action="${action}"]`);
    if (button) button.disabled = disabled;
  }

  function scheduleSync() {
    if (scheduled) return;
    scheduled = requestAnimationFrame(() => {
      scheduled = 0;
      syncTimelineView();
    });
  }

  const largestZoom = (duration) => Math.max(1, duration / SHORTEST_VIEW_SECONDS);

  function setZoom(zoom, center) {
    const before = geometry();
    if (!before) return;
    state.zoom = Math.max(1, Math.min(largestZoom(before.duration), zoom));
    before.scroller.style.setProperty("--zoom", String(state.zoom));
    const after = geometry();
    after.scroller.scrollLeft = center / after.duration * after.width - after.visible / 2;
    syncTimelineView();
  }

  function zoomBy(factor) {
    const view = geometry();
    if (!view) return;
    const current = state.media.currentTime;
    const visible = current >= view.from && current <= view.to;
    setZoom(state.zoom * factor, visible ? current : (view.from + view.to) / 2);
  }

  function selectedSpan() {
    const item = state.activePanel === "review" ? selectedReviewItem(state) : null;
    return item ? { start: itemTime(item), length: itemDuration(item) } : null;
  }

  /** Show the selected suggestion with the same amount of time on either side. */
  function zoomToSelection() {
    const span = selectedSpan();
    if (!span) return;
    const shown = Math.max(SHORTEST_VIEW_SECONDS, span.length * 3);
    setZoom(sourceDurationSeconds(state) / shown, span.start + span.length / 2);
  }

  /** Mark the selected suggestion through all rows and bring it into view. */
  function markSelection() {
    const band = app.querySelector("[data-marker-band]");
    const span = selectedSpan();
    if (band) {
      band.hidden = !span;
      if (span) {
        const { left, width } = spanPercent(span.start, span.length, sourceDurationSeconds(state));
        band.style.left = `${left}%`;
        band.style.width = `${width}%`;
      }
    }
    app.querySelectorAll("[data-review]").forEach((item) => {
      item.classList.toggle("is-marked", Boolean(span) && item.dataset.review === state.activeReviewId);
    });
    setDisabled("zoom-span", !span);
    // Only a new selection moves the view; a refresh leaves it where the person scrolled.
    const selection = span ? state.activeReviewId : "";
    const view = geometry();
    if (span && view && selection !== shownSelection && (span.start < view.from || span.start > view.to)) {
      scrollTo(view, span.start + span.length / 2);
    }
    shownSelection = selection;
    drawWaveform(view);
  }

  function scrollTo(view, seconds) {
    view.scroller.scrollLeft = seconds / view.duration * view.width - view.visible / 2;
  }

  function keepPlayheadVisible(seconds) {
    if (state.zoom <= 1 || scrubbing) return;
    const view = geometry();
    if (view && (seconds < view.from || seconds > view.to)) {
      view.scroller.scrollLeft = seconds / view.duration * view.width - view.visible * 0.1;
    }
  }

  function handlePointer(event) {
    if (event.type === "pointerdown") {
      if (event.button !== 0 || !event.target.closest("[data-scrub]")) return;
      scrubbing = true;
      event.preventDefault();
    }
    if (!scrubbing) return;
    if (event.type === "pointercancel") {
      // The browser took over the touch; its position here means nothing.
      scrubbing = false;
      return;
    }
    const view = geometry();
    if (view) {
      const box = view.scale.getBoundingClientRect();
      c.seek((event.clientX - box.left) / box.width * view.duration);
    }
    if (event.type === "pointerup") scrubbing = false;
  }

  /** Pinching on a trackpad arrives as a wheel event with the control key. */
  function handleWheel(event) {
    if (!event.ctrlKey || !event.target.closest("[data-timeline-scroll]")) return;
    event.preventDefault();
    zoomBy(Math.exp(-event.deltaY / 100));
  }

  /** Read the waveform once per recording; leaving the recording stops the reading. */
  async function loadWaveform() {
    const sourceId = state.activeSourceId;
    loading?.abort();
    const url = c.selectedMedia()?.url;
    if (!url) return;
    if (state.waveforms.get(sourceId)?.done) {
      drawWaveform();
      return;
    }
    loading = new AbortController();
    const { signal } = loading;
    const show = (waveform) => {
      if (signal.aborted) return;
      state.waveforms.set(sourceId, waveform);
      drawWaveform();
    };
    show({ note: "Reading the waveform…" });
    try {
      const peaks = await loadPeaks(url, {
        durationSeconds: knownDurationSeconds(state, sourceId),
        signal,
        onProgress: (partial) => show(partial),
      });
      show({ ...peaks, done: true });
      if (peaks.seconds && !knownDurationSeconds(state, sourceId)) c.setDuration(sourceId, peaks.seconds);
    } catch (error) {
      const known = error instanceof WaveformUnavailable;
      show({ note: known ? error.message : "The waveform could not be read.", done: known });
    }
  }

  function drawWaveform(view = geometry()) {
    const waveform = state.waveforms.get(state.activeSourceId);
    const note = app.querySelector("[data-wave-note]");
    if (note) note.textContent = waveform?.peaks ? "" : waveform?.note || "";
    const canvas = app.querySelector("[data-waveform]");
    const span = selectedSpan();
    const marked = span && { start: span.start, end: span.start + span.length };
    if (canvas && view && waveform?.peaks) drawPeaks(canvas, waveform, view.from, view.to, marked);
    const detail = app.querySelector("[data-span-wave]");
    if (!detail) return;
    detail.hidden = !waveform?.peaks;
    if (waveform?.peaks) drawPeaks(detail, waveform, Number(detail.dataset.start), Number(detail.dataset.end));
  }

  return {
    syncTimelineView,
    scheduleSync,
    setZoom,
    zoomBy,
    zoomToSelection,
    markSelection,
    keepPlayheadVisible,
    handlePointer,
    handleWheel,
    loadWaveform,
    drawWaveform,
  };
}
