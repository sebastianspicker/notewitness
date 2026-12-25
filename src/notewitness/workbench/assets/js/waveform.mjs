/**
 * Loudness over time, read from the recording itself.
 *
 * WAV files are read as a stream and reduced to one value per bucket, so memory
 * use does not grow with the recording. Compressed files have to be decoded as a
 * whole and are therefore only drawn up to a fixed length.
 */

export const MAX_DECODED_SECONDS = 20 * 60;
const MAX_DECODED_BYTES = 200 * 1024 * 1024;
// About 20 minutes at 256 kbit/s, for files that do not state their length.
const MAX_BYTES_OF_UNKNOWN_LENGTH = 40 * 1024 * 1024;
const DECODE_RATE = 8000;
const BUCKET_SECONDS = 0.02;
const MAX_BUCKETS = 400_000;
const MAX_HEADER_BYTES = 1024 * 1024;
const PROGRESS_MILLISECONDS = 400;

/** The recording cannot be drawn; the message says why in plain words. */
export class WaveformUnavailable extends Error {}

/** Returns { peaks: Uint8Array, bucketSeconds }, loudest value 255. */
export async function loadPeaks(url, { durationSeconds, signal, onProgress } = {}) {
  const response = await fetch(url, { credentials: "omit", signal });
  if (!response.ok || !response.body) throw new WaveformUnavailable("The waveform could not be read.");
  const reader = response.body.getReader();
  let head = new Uint8Array(0);
  let layout = null;
  while (!layout) {
    const { done, value } = await reader.read();
    if (done) throw new WaveformUnavailable("The waveform could not be read.");
    head = joined(head, value);
    if (head.length < 12) continue;
    if (!isWave(head)) return decodeWhole(reader, head, response, durationSeconds);
    layout = waveLayout(head);
    if (!layout && head.length > MAX_HEADER_BYTES) throw unsupported();
  }
  // Recorders that stream leave the length at 0 or at its maximum.
  const available = Number(response.headers.get("Content-Length")) - layout.dataOffset;
  if (available > 0 && (!layout.dataBytes || layout.dataBytes > available)) layout.dataBytes = available;
  return streamWave(reader, head.subarray(layout.dataOffset), layout, onProgress);
}

function unsupported() {
  return new WaveformUnavailable("No waveform for this file format.");
}

function joined(first, second) {
  if (!first.length) return second;
  const result = new Uint8Array(first.length + second.length);
  result.set(first);
  result.set(second, first.length);
  return result;
}

function text(bytes, offset) {
  return String.fromCharCode(...bytes.subarray(offset, offset + 4));
}

function isWave(bytes) {
  return text(bytes, 0) === "RIFF" && text(bytes, 8) === "WAVE";
}

/** Find the sample format and the start of the samples; null while the header is incomplete. */
export function waveLayout(bytes) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
  let format = null;
  let offset = 12;
  while (offset + 8 <= bytes.length) {
    const name = text(bytes, offset);
    const size = view.getUint32(offset + 4, true);
    const body = offset + 8;
    if (name === "data") {
      if (!format) throw unsupported();
      return { ...format, dataOffset: body, dataBytes: size };
    }
    if (name === "fmt ") {
      if (body + size > bytes.length) return null;
      format = sampleFormat(view, body, size);
    }
    offset = body + size + (size % 2);
  }
  return null;
}

function sampleFormat(view, offset, size) {
  let kind = view.getUint16(offset, true);
  if (kind === 0xfffe && size >= 26) kind = view.getUint16(offset + 24, true);
  const channels = view.getUint16(offset + 2, true);
  const rate = view.getUint32(offset + 4, true);
  const sampleBytes = view.getUint16(offset + 14, true) / 8;
  const supported = (kind === 1 && [1, 2, 3, 4].includes(sampleBytes)) || (kind === 3 && sampleBytes === 4);
  if (!supported || !channels || !rate) throw unsupported();
  return { float: kind === 3, channels, rate, sampleBytes };
}

async function streamWave(reader, first, layout, onProgress) {
  const frameBytes = layout.channels * layout.sampleBytes;
  const collector = createPeakCollector(layout, layout.dataBytes / frameBytes / layout.rate);
  let remaining = layout.dataBytes;
  let rest = new Uint8Array(0);
  let chunk = first;
  let reported = performance.now();
  while (remaining > 0) {
    const bytes = joined(rest, chunk.subarray(0, remaining));
    remaining -= Math.min(chunk.length, remaining);
    const whole = bytes.length - (bytes.length % frameBytes);
    collector.add(bytes.subarray(0, whole));
    rest = bytes.slice(whole);
    if (onProgress && performance.now() - reported > PROGRESS_MILLISECONDS) {
      reported = performance.now();
      onProgress(collector.result());
    }
    const next = await reader.read();
    if (next.done) break;
    chunk = next.value;
  }
  reader.cancel().catch(() => undefined);
  return collector.result();
}

/** Keeps the loudest sample of every bucket over all channels. */
export function createPeakCollector({ float, channels, rate, sampleBytes }, seconds) {
  const bucketSeconds = Math.max(BUCKET_SECONDS, seconds / MAX_BUCKETS);
  const bucketFrames = Math.max(1, Math.round(rate * bucketSeconds));
  const levels = new Float32Array(Math.ceil(seconds * rate / bucketFrames) + 1);
  let frame = 0;

  function add(bytes) {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
    const last = bytes.length - sampleBytes;
    let channel = 0;
    let bucket = Math.floor(frame / bucketFrames);
    for (let offset = 0; offset <= last; offset += sampleBytes) {
      let level;
      if (float) level = Math.abs(view.getFloat32(offset, true));
      else if (sampleBytes === 1) level = Math.abs(bytes[offset] - 128) / 128;
      // The top two bytes are enough for drawing 16, 24 and 32 bit samples.
      else level = Math.abs(view.getInt16(offset + sampleBytes - 2, true)) / 32768;
      if (level > levels[bucket]) levels[bucket] = level;
      channel += 1;
      if (channel === channels) {
        channel = 0;
        frame += 1;
        if (frame % bucketFrames === 0) bucket += 1;
      }
    }
  }

  return { add, result: () => ({ peaks: scaled(levels), bucketSeconds: bucketFrames / rate }) };
}

/** Quiet recordings are scaled up; near silence stays flat. */
function scaled(levels) {
  let loudest = 0.02;
  for (const level of levels) if (level > loudest) loudest = level;
  return Uint8Array.from(levels, (level) => Math.round(level / loudest * 255));
}

async function decodeWhole(reader, head, response, durationSeconds) {
  const size = Number(response.headers.get("Content-Length")) || 0;
  const short = durationSeconds ? durationSeconds <= MAX_DECODED_SECONDS : size <= MAX_BYTES_OF_UNKNOWN_LENGTH;
  if (!short || size > MAX_DECODED_BYTES) {
    reader.cancel().catch(() => undefined);
    throw new WaveformUnavailable("No waveform for compressed recordings over 20 minutes. A WAV file of any length works.");
  }
  const parts = [head];
  for (let next = await reader.read(); !next.done; next = await reader.read()) parts.push(next.value);
  const file = await new Blob(parts).arrayBuffer();
  let audio;
  try {
    audio = await new OfflineAudioContext(1, 1, DECODE_RATE).decodeAudioData(file);
  } catch {
    throw unsupported();
  }
  return decodedPeaks(audio);
}

function decodedPeaks(audio) {
  const bucketFrames = Math.round(audio.sampleRate * BUCKET_SECONDS);
  const levels = new Float32Array(Math.ceil(audio.length / bucketFrames));
  for (let channel = 0; channel < audio.numberOfChannels; channel += 1) {
    const samples = audio.getChannelData(channel);
    for (let index = 0; index < samples.length; index += 1) {
      const level = Math.abs(samples[index]);
      const bucket = Math.floor(index / bucketFrames);
      if (level > levels[bucket]) levels[bucket] = level;
    }
  }
  return { peaks: scaled(levels), bucketSeconds: bucketFrames / audio.sampleRate, seconds: audio.duration };
}

/** Draw the part between two times, mirrored around the middle line. ``marked`` lies on the marker colour. */
export function drawPeaks(canvas, { peaks, bucketSeconds }, from, to, marked = null) {
  const ratio = globalThis.devicePixelRatio || 1;
  const width = Math.round(canvas.clientWidth * ratio);
  const height = Math.round(canvas.clientHeight * ratio);
  if (!width || !height || !(to > from)) return;
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  const style = getComputedStyle(canvas);
  const plain = style.color;
  const onMarker = style.getPropertyValue("--on-marker") || plain;
  const perPixel = (to - from) / bucketSeconds / width;
  const middle = height / 2;
  for (let x = 0; x < width; x += 1) {
    const start = Math.floor(from / bucketSeconds + x * perPixel);
    const end = Math.max(start + 1, Math.floor(from / bucketSeconds + (x + 1) * perPixel));
    let level = 0;
    for (let index = start; index < end && index < peaks.length; index += 1) {
      if (peaks[index] > level) level = peaks[index];
    }
    const time = from + (x + 0.5) / width * (to - from);
    context.fillStyle = marked && time >= marked.start && time < marked.end ? onMarker : plain;
    const size = Math.max(ratio, level / 255 * (height - 2 * ratio));
    context.fillRect(x, middle - size / 2, 1, size);
  }
}
