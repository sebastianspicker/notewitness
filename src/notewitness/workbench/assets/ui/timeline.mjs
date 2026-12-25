import {
  encodeId,
  escapeHTML,
  itemDuration,
  itemSource,
  itemTime,
  list,
  sourceName,
} from "/assets/ui/value_utils.mjs";
import {
  formatTick,
  formatTime,
  sourceDurationSeconds,
  timelineTicks,
} from "/assets/ui/timeline_utils.mjs";
import { selectedReviewItem } from "/assets/ui/filter_utils.mjs";

export function renderTimeline(state) {
  const sourceId = state.activeSourceId;
  const duration = sourceDurationSeconds(state, sourceId);
  const lanes = list(state.data?.timeline?.lanes).filter((lane) => {
    return state.visibleLaneKinds.has(lane.kind)
      && list(lane.items).some((item) => itemSource(item) === sourceId);
  });
  return `<section class="timeline-section" aria-labelledby="timeline-heading">
    <h2 id="timeline-heading" class="visually-hidden">Timeline</h2>
    <div class="timeline-scroll" tabindex="0" data-timeline-scroll role="group"
      aria-label="Timeline, scrollable" style="--zoom:${Number(state.zoom) || 1}">
      <div class="timeline-canvas">
        <div class="track-overlay is-under" aria-hidden="true">${renderMarkerBand(state, duration)}</div>
        <div class="time-ruler">
          <div class="track-label"><span>Time</span></div>
          <div class="tick-scale" data-tick-scale data-scrub aria-hidden="true">${renderTicks(duration, 0, duration)}</div>
        </div>
        ${renderWaveRow(state)}
        ${lanes.length ? lanes.map((lane) => renderLane(state, lane, duration)).join("")
          : '<div class="timeline-empty"><strong>No evidence on the visible tracks.</strong> Choose more tracks, or process this recording.</div>'}
        <div class="track-overlay is-over" aria-hidden="true"><i class="playhead" style="left:0" data-playhead></i></div>
      </div>
    </div>
  </section>`;
}

export function renderTicks(duration, from, to) {
  return timelineTicks(from, to)
    .map((tick) => `<span style="left:${tick / duration * 100}%">${formatTick(tick, to - from)}</span>`)
    .join("");
}

/** The selected suggestion, shown as one stroke through all rows. */
function renderMarkerBand(state, duration) {
  const item = state.activePanel === "review" ? selectedReviewItem(state) : null;
  if (!item) return '<i class="marker-band" data-marker-band hidden></i>';
  const { left, width } = spanPercent(itemTime(item), itemDuration(item), duration);
  return `<i class="marker-band" data-marker-band style="left:${left}%;width:${width}%"></i>`;
}

export function spanPercent(start, length, duration) {
  const left = Math.max(0, Math.min(100, start / duration * 100));
  return { left, width: Math.max(0, Math.min(100 - left, length / duration * 100)) };
}

function renderWaveRow(state) {
  const media = list(state.data?.media).find((item) => item.source_id === state.activeSourceId);
  if (!media?.url) return "";
  return `<div class="wave-row">
    <div class="track-label"><span title="${escapeHTML(sourceName(state, state.activeSourceId))}">Sound</span></div>
    <div class="wave-track" data-scrub><canvas data-waveform aria-hidden="true"></canvas><p class="wave-note" data-wave-note></p></div>
  </div>`;
}

function renderLane(state, lane, duration) {
  const items = list(lane.items).filter((item) => itemSource(item) === state.activeSourceId);
  return `<div class="timeline-lane" data-lane="${escapeHTML(lane.kind)}">
    <div class="track-label" title="${escapeHTML(lane.label)}"><span>${escapeHTML(lane.label)}</span>
      ${lane.keyboard_shortcut ? `<kbd>${escapeHTML(lane.keyboard_shortcut)}</kbd>` : ""}</div>
    <div class="lane-track">${items.map((item, index) => {
      const { left, width } = spanPercent(itemTime(item), itemDuration(item), duration);
      return `<button class="lane-item${item.review_event_id && encodeId(item.review_event_id) === state.activeReviewId && state.activePanel === "review" ? " is-marked" : ""}" style="left:${left}%;width:max(4px, calc(${width}% - 2px))"
        tabindex="${index ? "-1" : "0"}" data-seek="${itemTime(item)}" data-source="${escapeHTML(itemSource(item))}"
        ${item.review_event_id ? `data-review="${encodeId(item.review_event_id)}" data-start="${itemTime(item)}" data-end="${itemTime(item) + itemDuration(item)}"` : ""}
        data-kind="${escapeHTML(lane.kind)}" data-status="${escapeHTML(item.review_status)}"
        title="${escapeHTML(item.label)}" aria-label="Play from ${formatTime(itemTime(item), false)}: ${escapeHTML(item.accessibility_label || item.label)}">${escapeHTML(item.label)}</button>`;
    }).join("")}</div>
  </div>`;
}
