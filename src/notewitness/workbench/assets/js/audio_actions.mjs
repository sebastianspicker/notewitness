/** Tuner and metronome. */

import { estimatePitch } from "/assets/pitch_estimator.mjs";
import { MUSIC_INPUT } from "/assets/js/capture_actions.mjs";
import { list } from "/assets/ui/value_utils.mjs";

const ANALYSIS_MILLISECONDS = 150;
const SCHEDULE_AHEAD_SECONDS = 0.1;

export function createAudioActions(c) {
  const { app, state } = c;

  async function toggleTuner() {
    if (state.tuner) {
      state.tuner.stop();
      state.tuner = null;
      c.refreshUtilities();
      return;
    }
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia(MUSIC_INPUT);
      if (state.tuner) {
        // A second click was faster.
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      state.tuner = startTuner(stream);
      c.refreshUtilities();
    } catch (error) {
      stream?.getTracks().forEach((track) => track.stop());
      c.setNotice(error.name === "NotAllowedError"
        ? "The microphone is blocked. Allow it for this page in the browser, then start the tuner again."
        : `The tuner did not start: ${error.message}`, "error");
    }
  }

  function startTuner(stream) {
    const context = new AudioContext();
    const analyser = context.createAnalyser();
    analyser.fftSize = 4096;
    try {
      context.createMediaStreamSource(stream).connect(analyser);
    } catch (error) {
      context.close();
      throw error;
    }
    const samples = new Float32Array(analyser.fftSize);
    const tuner = { inFlight: false, errorShown: false };
    const timer = window.setInterval(() => {
      if (tuner.inFlight) return;
      analyser.getFloatTimeDomainData(samples);
      const estimate = estimatePitch(samples, context.sampleRate);
      if (estimate) readTuner(estimate.frequencyHz, tuner);
    }, ANALYSIS_MILLISECONDS);
    tuner.stop = () => {
      window.clearInterval(timer);
      stream.getTracks().forEach((track) => track.stop());
      context.close();
    };
    return tuner;
  }

  async function readTuner(frequencyHz, tuner) {
    tuner.inFlight = true;
    try {
      const reading = await c.post("/api/tuner", { frequency_hz: frequencyHz });
      if (state.tuner !== tuner) return;
      tuner.errorShown = false;
      showReading(reading);
    } catch (error) {
      if (state.tuner !== tuner || tuner.errorShown) return;
      tuner.errorShown = true;
      c.setNotice(`The tuner has no reading: ${error.message}`, "error");
    } finally {
      tuner.inFlight = false;
    }
  }

  function showReading(reading) {
    const cents = Math.max(-50, Math.min(50, Number(reading.cents_offset) || 0));
    const note = app.querySelector("[data-tuner-note]");
    const detail = app.querySelector("[data-tuner-hz]");
    const needle = app.querySelector("[data-tuner-meter]");
    if (note) note.textContent = `${reading.note_name}${reading.octave}`;
    if (detail) detail.textContent = `${Number(reading.frequency_hz).toFixed(1)} Hz, ${cents >= 0 ? "+" : "−"}${Math.abs(cents).toFixed(0)} cents`;
    if (needle) {
      needle.style.left = `${50 + cents}%`;
      needle.closest("[role=meter]")?.setAttribute("aria-valuenow", String(Math.round(cents)));
    }
  }

  function setTempo(value) {
    const tempo = Math.round(Number(value));
    if (String(value).trim() && Number.isFinite(tempo)) state.tempo = Math.max(20, Math.min(300, tempo));
    app.querySelectorAll("[data-tempo]").forEach((node) => { node.value = state.tempo; });
    if (state.metronome) {
      stopMetronome();
      startMetronome();
    }
  }

  async function toggleMetronome() {
    if (state.metronome) stopMetronome();
    else await startMetronome();
    c.refreshUtilities();
  }

  async function startMetronome() {
    const context = new AudioContext();
    const metronome = { context, cycleSeconds: 0, cycleStart: 0, tickIndex: 0, ticks: [], timer: 0 };
    state.metronome = metronome;
    try {
      const plan = await c.post("/api/metronome", { bpm: state.tempo, bars: 1, beats_per_bar: 4, subdivisions: 1 });
      if (state.metronome !== metronome) return;
      metronome.ticks = list(plan?.ticks);
      metronome.cycleSeconds = Number(plan?.beats_per_bar) * 60 / Number(plan?.bpm);
      if (!metronome.ticks.length || !Number.isFinite(metronome.cycleSeconds)) throw new Error("The beat pattern was empty.");
      await context.resume();
      if (state.metronome !== metronome) return;
      metronome.cycleStart = context.currentTime + 0.05;
      metronome.timer = window.setInterval(() => scheduleClicks(metronome), 25);
      scheduleClicks(metronome);
    } catch (error) {
      if (state.metronome === metronome) stopMetronome();
      c.setNotice(`The metronome did not start: ${error.message}`, "error");
    }
  }

  function scheduleClicks(metronome) {
    const { context, cycleSeconds, ticks } = metronome;
    const lag = context.currentTime - metronome.cycleStart;
    if (lag >= cycleSeconds) {
      // The tab was asleep: skip whole bars instead of playing them all at once.
      metronome.cycleStart += Math.floor(lag / cycleSeconds) * cycleSeconds;
      metronome.tickIndex = 0;
    }
    while (ticks.length) {
      const tick = ticks[metronome.tickIndex];
      const at = metronome.cycleStart + Number(tick.at_us) / 1e6;
      if (at >= context.currentTime + SCHEDULE_AHEAD_SECONDS) return;
      if (at >= context.currentTime) click(context, at, tick.accent === "bar");
      metronome.tickIndex += 1;
      if (metronome.tickIndex === ticks.length) {
        metronome.tickIndex = 0;
        metronome.cycleStart += cycleSeconds;
      }
    }
  }

  function click(context, at, accent) {
    const oscillator = context.createOscillator();
    const gain = context.createGain();
    oscillator.frequency.value = accent ? 1100 : 880;
    gain.gain.setValueAtTime(accent ? 0.1 : 0.07, at);
    gain.gain.exponentialRampToValueAtTime(0.001, at + 0.04);
    oscillator.connect(gain).connect(context.destination);
    oscillator.start(at);
    oscillator.stop(at + 0.05);
  }

  function stopMetronome() {
    if (!state.metronome) return;
    window.clearInterval(state.metronome.timer);
    state.metronome.context.close();
    state.metronome = null;
  }

  return { toggleTuner, toggleMetronome, setTempo, stopMetronome };
}
