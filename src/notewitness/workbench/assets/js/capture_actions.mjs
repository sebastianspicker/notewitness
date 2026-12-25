/** Importing files and recording with the microphone. A take is kept until the server has it. */

import { sourceName, encodeId, humanActor } from "/assets/ui/value_utils.mjs";
import { formatTime } from "/assets/ui/timeline_utils.mjs";

const MAX_CAPTURE_BYTES = 512 * 1024 * 1024;
const MAX_CAPTURE_MILLISECONDS = 2 * 60 * 60 * 1000;
// Stop early enough that the finished take is inside the limit the server checks.
const STOP_AFTER_MILLISECONDS = MAX_CAPTURE_MILLISECONDS - 5000;
/** Voice processing in the browser would cut held notes and level out dynamics. */
export const MUSIC_INPUT = { audio: { autoGainControl: false, echoCancellation: false, noiseSuppression: false } };

export function createCaptureActions(c) {
  const { app, state } = c;

  async function importMedia(file) {
    if (!file || state.importing) return;
    const place = () => [
      state.activeSourceId, state.activeReviewId, state.activePanel, state.query, state.data?.project?.sha256,
    ].join("\n");
    const before = place();
    state.importing = true;
    c.render();
    c.setNotice(`Importing ${file.name || "the recording"}. Large files take a while.`);
    try {
      const result = await c.request("/api/imports", {
        method: "POST",
        headers: {
          ...c.actionHeaders(file.type || "application/octet-stream"),
          "X-Media-Name": encodeId(file.name || "lesson-recording"),
        },
        body: file,
      });
      state.importing = false;
      // Leave the person where they are if they went on working during a long import.
      const open = !state.dialog && state.media.paused && place() === before;
      await c.load({ quiet: true });
      if (open) c.switchSource(result.source_id);
      c.setNotice(open ? "Recording imported." : `Recording imported. Choose “${sourceName(state, result.source_id)}” at the top to open it.`, "success");
    } catch (error) {
      state.importing = false;
      if (error.status === 401) c.sessionLost(error);
      else {
        c.render();
        c.setNotice(`The recording was not imported: ${error.message}`, "error");
      }
    }
  }

  function setCapture(captureState) {
    state.captureState = captureState;
    c.refreshRecorder();
  }

  function toggleRecording() {
    if (state.captureState === "recording") state.take.recorder.stop();
    else if (state.captureState === "idle") return startRecording();
    return undefined;
  }

  async function startRecording() {
    const author = humanActor(state);
    if (!author) return;
    setCapture("starting");
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia(MUSIC_INPUT);
      const recorder = new MediaRecorder(stream);
      const take = {
        authorId: author.id, recorder, stream, chunks: [], bytes: 0, blob: null, durationMs: 0,
        startedAt: new Date(), started: performance.now(), stopped: "", error: "", timers: [],
      };
      recorder.ondataavailable = (event) => keepChunk(take, event.data);
      recorder.onstop = () => finishTake(take);
      recorder.start(1000);
      take.timers = [
        window.setTimeout(() => stopEarly(take, "Recording stopped at the two-hour limit."), STOP_AFTER_MILLISECONDS),
        window.setInterval(() => showDuration(take), 250),
      ];
      state.take = take;
      setCapture("recording");
    } catch (error) {
      stream?.getTracks().forEach((track) => track.stop());
      setCapture("idle");
      c.setNotice(error.name === "NotAllowedError"
        ? "The microphone is blocked. Allow it for this page in the browser, then record again."
        : `Recording did not start: ${error.message}`, "error");
    }
  }

  function keepChunk(take, data) {
    if (!data.size) return;
    if (take.bytes + data.size > MAX_CAPTURE_BYTES) {
      stopEarly(take, "Recording stopped at the size limit of 512 MB.");
      return;
    }
    take.bytes += data.size;
    take.chunks.push(data);
  }

  function stopEarly(take, message) {
    if (take.recorder.state !== "recording") return;
    take.stopped = message;
    take.recorder.stop();
  }

  const elapsed = (take) => Math.min(MAX_CAPTURE_MILLISECONDS, Math.round(performance.now() - take.started));

  function showDuration(take) {
    const label = app.querySelector("[data-record-duration]");
    if (label) label.textContent = formatTime(elapsed(take) / 1000, false);
  }

  function finishTake(take) {
    window.clearTimeout(take.timers[0]);
    window.clearInterval(take.timers[1]);
    take.stream.getTracks().forEach((track) => track.stop());
    if (state.take !== take) return; // discarded
    take.durationMs = elapsed(take);
    take.blob = new Blob(take.chunks, { type: take.recorder.mimeType || "audio/webm" });
    take.chunks = [];
    if (!take.blob.size) {
      state.take = null;
      setCapture("idle");
      c.setNotice("The microphone sent no sound, so there is nothing to save.", "error");
      return;
    }
    saveTake();
  }

  async function saveTake() {
    const { take } = state;
    if (!take?.blob || state.captureState === "saving") return;
    setCapture("saving");
    let result;
    try {
      result = await c.request("/api/captures", {
        method: "POST",
        headers: {
          ...c.actionHeaders(take.blob.type),
          "X-Capture-Author": take.authorId,
          "X-Capture-Duration-Ms": String(take.durationMs),
          "X-Capture-Name": encodeURIComponent(`Take ${take.startedAt.toLocaleString()}`),
          "X-Capture-Started-At": take.startedAt.toISOString(),
        },
        body: take.blob,
      });
    } catch (error) {
      take.error = error.status === 401 ? "The workbench was restarted." : error.message;
      setCapture("failed");
      c.setNotice(`Your recording is not saved yet: ${take.error} It is still in this tab. Save it again or download it.`, "error");
      return;
    }
    state.take = null;
    setCapture("idle");
    try {
      await c.load({ quiet: true });
      if (!state.dialog) c.switchSource(result.source_id);
      c.setNotice(`${take.stopped ? `${take.stopped} ` : ""}Recording saved.`, "success");
    } catch (error) {
      c.setNotice(`Recording saved, but the page could not be updated: ${error.message}`, "warning");
    }
  }

  function downloadTake() {
    const { take } = state;
    if (!take?.blob) return;
    const link = document.createElement("a");
    const extension = take.blob.type.includes("mp4") ? "m4a" : take.blob.type.includes("ogg") ? "ogg" : "webm";
    link.href = URL.createObjectURL(take.blob);
    link.download = `recording-${take.startedAt.toISOString().slice(0, 19).replaceAll(":", "-")}.${extension}`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
  }

  function askToDiscardTake() {
    if (state.take) c.openDialog({ mode: "discard-take", values: {} });
  }

  function discardTake() {
    const { take } = state;
    c.closeDialog();
    if (!take || state.captureState === "saving") return;
    state.take = null;
    setCapture("idle");
    if (take.recorder.state === "recording") take.recorder.stop();
    c.setNotice("Recording discarded.");
  }

  return {
    importMedia,
    toggleRecording,
    saveTake,
    downloadTake,
    askToDiscardTake,
    discardTake,
  };
}
