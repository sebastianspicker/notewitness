import { itemDuration, itemSource, itemTime, list } from "/assets/ui/value_utils.mjs";

export function formatTime(seconds, precision = true) {
  const numeric = Number(seconds);
  const safe = Number.isFinite(numeric) && numeric > 0 ? numeric : 0;
  const total = Math.round(safe * 1000);
  const hours = Math.floor(total / 3600000);
  const minutes = Math.floor((total % 3600000) / 60000);
  const wholeSeconds = Math.floor((total % 60000) / 1000);
  const milliseconds = total % 1000;
  const prefix = hours > 0 ? `${hours}:${String(minutes).padStart(2, "0")}`
    : String(minutes).padStart(2, "0");
  return precision
    ? `${prefix}:${String(wholeSeconds).padStart(2, "0")}.${String(milliseconds).padStart(3, "0")}`
    : `${prefix}:${String(wholeSeconds).padStart(2, "0")}`;
}

/** The length of the recording itself, or 0 while nobody knows it. */
export function knownDurationSeconds(state, sourceId = state.activeSourceId) {
  const measured = Number(Object.entries(state.mediaDurations || {}).find(([id]) => id === sourceId)?.[1]);
  if (Number.isFinite(measured) && measured > 0) return measured;
  const projected = Number(list(state.data?.media).find((item) => item.source_id === sourceId)?.duration_us) / 1e6;
  return Number.isFinite(projected) && projected > 0 ? projected : 0;
}

export function sourceDurationSeconds(state, sourceId = state.activeSourceId) {
  const known = knownDurationSeconds(state, sourceId);
  if (known) return known;
  const extents = list(state.data?.lesson?.statistics?.timeline_extents).filter((extent) => extent.source_id === sourceId);
  const extentEnd = Math.max(0, ...extents.map((extent) => (
    Number(extent.start_us || 0) + Number(extent.duration_us || 0)
  ) / 1e6));
  if (extentEnd > 0) return extentEnd;
  const laneEnd = Math.max(0, ...list(state.data?.timeline?.lanes).flatMap((lane) => (
    list(lane.items).filter((item) => itemSource(item) === sourceId)
      .map((item) => itemTime(item) + itemDuration(item))
  )));
  if (laneEnd > 0) return laneEnd;
  if (sourceId) return 1;
  const aggregate = Number(state.data?.lesson?.statistics?.timeline_duration_us || 0) / 1e6;
  return aggregate > 0 ? aggregate : 1;
}

const TICK_STEPS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200];

/** Round clock positions between two times: 5 s, 30 s, 5 min, never 16:40. */
export function timelineTicks(from, to, targetCount = 8) {
  const span = to - from;
  if (!Number.isFinite(span) || span <= 0) return [0];
  const step = TICK_STEPS.find((value) => span / value <= targetCount) || Math.ceil(span / targetCount / 3600) * 3600;
  const ticks = [];
  for (let index = Math.ceil(from / step); index * step < to; index += 1) ticks.push(index * step);
  return ticks;
}

export function formatTick(seconds, visibleSpan) {
  const text = formatTime(seconds, visibleSpan < 4);
  return visibleSpan < 4 ? text.slice(0, -2) : text;
}

export function formatMusicalSelector(selector) {
  if (!selector || typeof selector !== "object") return "";
  return formatBarAndBeat(selector) || firstText(selector.phrase, selector.label);
}

function formatBarAndBeat(selector) {
  const bar = formatBarRange(selector.bar_start ?? selector.bar ?? selector.measure,
    selector.bar_end ?? selector.measure_end);
  return [bar, finiteLabel("beat", selector.beat ?? selector.beat_start)].filter(Boolean).join(" · ");
}

function formatBarRange(start, end) {
  if (!Number.isFinite(Number(start))) return "";
  if (Number.isFinite(Number(end)) && Number(end) !== Number(start)) return `bars ${Number(start)}–${Number(end)}`;
  return finiteLabel("bar", start);
}

function finiteLabel(label, value) {
  return Number.isFinite(Number(value)) ? `${label} ${Number(value)}` : "";
}

function firstText(...values) {
  return values.find((value) => typeof value === "string" && value.trim())?.trim() || "";
}

function collectMusicalMarkers(state, sourceId = state.activeSourceId) {
  return musicalRecords(state).flatMap((record) => musicalPoints(record)
    .map((point) => markerForPoint(point, sourceId)).filter(Boolean))
    .sort((a, b) => a.start - b.start || a.end - b.end);
}

function musicalRecords(state) {
  const lesson = state.data?.lesson || {};
  return [lesson.activity, lesson.full_transcript, lesson.transcript_suggestions,
    lesson.summary?.key_moments, lesson.relation_suggestions].flatMap(list);
}

function musicalPoints(record) {
  const anchors = list(record?.anchors);
  return anchors.length ? anchors : [record];
}

function markerForPoint(point, sourceId) {
  const span = point?.span || point?.playback || point;
  const label = formatMusicalSelector(point?.musical_selector);
  const pointSource = String(span?.source_id || point?.source_id || "");
  const start = Number(span?.start_us ?? 0) / 1e6;
  if (!isDisplayableMarker(label, sourceId, pointSource, start)) return null;
  const duration = Number(span?.duration_us ?? 0) / 1e6;
  return { start, end: start + (Number.isFinite(duration) && duration > 0 ? duration : 0), label,
    alignment: String(point?.alignment_state || "") };
}

function isDisplayableMarker(label, selectedSource, pointSource, start) {
  const belongsToSelectedSource = !selectedSource || !pointSource || pointSource === selectedSource;
  return Boolean(label) && belongsToSelectedSource && Number.isFinite(start);
}

export function hasMusicalTime(state, sourceId = state.activeSourceId) {
  return collectMusicalMarkers(state, sourceId).length > 0;
}

export function musicalTimeAt(state, seconds, sourceId = state.activeSourceId) {
  const markers = collectMusicalMarkers(state, sourceId);
  if (!markers.length) return "";
  const time = Number.isFinite(Number(seconds)) && Number(seconds) > 0 ? Number(seconds) : 0;
  const covering = markers.filter((item) => time >= item.start && time < markerEnd(item));
  if (covering.length) return covering.sort((a, b) => (a.end - a.start) - (b.end - b.start))[0].label;
  return markers.filter((item) => item.start <= time).at(-1)?.label || "unmetered";
}

function markerEnd(marker) {
  return marker.end > marker.start ? marker.end : marker.start + 0.001;
}
