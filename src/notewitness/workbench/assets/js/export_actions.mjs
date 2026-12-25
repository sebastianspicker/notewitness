/** Files written to the project's exports folder. */

import { list } from "/assets/ui/value_utils.mjs";

/** What a format cannot hold, in the words of a musician. */
const LOSSES = new Map([
  ["amplitude", "loudness"],
  ["frequency_hz", "measured frequencies"],
  ["midi_channels", "a channel for every track"],
  ["midi_pitch", "fractions of a pitch"],
  ["overlapping_same_pitch", "overlapping equal notes"],
  ["pitch_bends", "pitch bends"],
  ["source_span_provenance", "links to the evidence"],
  ["timing", "times below one millisecond"],
  ["velocity", "notes with velocity 0"],
]);
const EXTENSIONS = { html: "html", text: "txt", webvtt: "vtt", csv: "csv", midi: "mid" };

export function createExportActions(c) {
  const { state } = c;

  const fileName = (kind, format) => {
    return `notewitness-${kind}-${new Date().toISOString().replaceAll(":", "-")}.${EXTENSIONS[format]}`;
  };

  function confirmed(kind) {
    const { consent } = state.exportOptions;
    if (consent[`${kind}-rights`] && consent[`${kind}-losses`]) return true;
    c.setNotice("Tick both boxes above the export button first.", "warning");
    return false;
  }

  async function exportMusic(format) {
    if (!confirmed("music")) return;
    // Fixed now: the request may wait behind another one while the person moves on.
    const body = {
      format,
      filename: fileName("notes", format),
      source_id: state.activeSourceId,
      evidence_layer: state.exportOptions.musicLayer,
      authorize_local_export: true,
      acknowledge_export_losses: true,
    };
    let result = null;
    const saved = await c.runMutation("music-export", "Exporting", async () => {
      result = await c.post("/api/exports/music", body);
    });
    if (!saved) return;
    const fields = list(result?.documented_losses).map((loss) => loss.field);
    const losses = fields.map((field) => LOSSES.get(field)).filter(Boolean);
    const unreviewed = fields.includes("unreviewed") ? " Unreviewed notes are on tracks of their own." : "";
    c.setNotice(`${result.filename} is in the exports folder of the project, with ${result.record_count} ${result.record_count === 1 ? "note" : "notes"}.${unreviewed}${losses.length ? ` Not kept in the file: ${losses.join(", ")}.` : ""}`, "success");
  }

  async function exportTranscript() {
    if (!confirmed("transcript")) return;
    const options = state.exportOptions;
    const subtitles = options.format === "webvtt";
    const body = {
      format: options.format,
      filename: fileName("transcript", options.format),
      source_id: state.activeSourceId,
      evidence_layer: options.layer,
      authorize_local_export: true,
      acknowledge_export_losses: true,
      visible_timestamps: !subtitles && options.timestamps,
      timestamp_interval_ms: Math.max(1, Math.round(options.intervalSeconds * 1000)) || 60_000,
      pause_threshold_ms: subtitles || !options.pauseMs ? null : Number(options.pauseMs),
    };
    let result = null;
    const saved = await c.runMutation("transcript-export", "Exporting", async () => {
      result = await c.post("/api/exports/transcript", body);
    });
    if (saved) c.setNotice(`${result.filename} is in the exports folder of the project.`, "success");
  }

  return { exportMusic, exportTranscript };
}
