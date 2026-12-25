"""Map a locally installed Basic Pitch runtime to analysis-suite JSON v1."""

from __future__ import annotations

import json
import math
import sys


try:
    from ._protocol import (
        MAX_ITEMS,
        BridgeError,
        SpanLimiter,
        confidence,
        fail,
        integer,
        main_request,
        media_path,
        model_path,
        provider_error,
        provider_output_suppressed,
        response,
        seconds_to_us,
    )
except ImportError:  # direct execution before package installation
    from _protocol import (
        MAX_ITEMS,
        BridgeError,
        SpanLimiter,
        confidence,
        fail,
        integer,
        main_request,
        media_path,
        model_path,
        provider_error,
        provider_output_suppressed,
        response,
        seconds_to_us,
    )


def run(argv: list[str]) -> None:
    request = main_request(argv, {"note_transcription"})
    if request["parameters"]:
        raise BridgeError("Basic Pitch bridge accepts no stage parameters")
    # predict() prints a progress line to stdout, which carries the response here.
    with provider_output_suppressed():
        events = _predict(media_path(request), model_path(request))
    limiter = SpanLimiter(request)
    hypotheses = []
    for index, event in enumerate(events):
        if not isinstance(event, (tuple, list)) or len(event) != 5:
            raise BridgeError("Basic Pitch emitted an unsupported note event")
        start_us = seconds_to_us(event[0], "note start")
        end_us = seconds_to_us(event[1], "note end")
        pitch = integer(event[2])
        if pitch is None or not 0 <= pitch <= 127:
            raise BridgeError("Basic Pitch emitted an invalid MIDI pitch")
        span = limiter.fit(start_us, end_us)
        if span is None:
            continue
        bends = _pitch_bends(event[4])
        item = {"hypothesis_id": f"basic-pitch:note:{index:06d}",
                "span": span, "state": "ready",
                # Basic Pitch amplitude is not a calibrated confidence score.
                "confidence": None, "midi_pitch": pitch, "frequency_hz": None,
                "amplitude": confidence(event[3]), "pitch_bend_values": bends}
        if bends:
            # Semitones relative to the note's MIDI pitch.
            item["pitch_bend_unit"] = "basic-pitch:semitone-offset"
        hypotheses.append(item)
    response(hypotheses, limiter.diagnostics())


def _predict(media: str, model: str) -> object:
    try:
        from basic_pitch.inference import predict
    except ImportError as exc:
        raise BridgeError("Basic Pitch is not installed in this local runtime") from exc
    except Exception as exc:
        raise provider_error("local Basic Pitch provider could not run", exc) from exc
    try:
        try:
            _model_output, _midi_data, events = predict(media, model_or_model_path=model)
        except TypeError:
            # Some local Basic Pitch releases use the positional model argument.
            _model_output, _midi_data, events = predict(media, model)
    except Exception as exc:
        raise provider_error("local Basic Pitch provider could not run", exc) from exc
    return events


def _pitch_bends(value: object) -> list[float]:
    if value is None:  # upstream leaves bends out of overlapping notes
        return []
    if isinstance(value, (str, bytes)):
        raise BridgeError("Basic Pitch emitted unsupported pitch bends")
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        value = tolist()
    if not isinstance(value, (list, tuple)) or len(value) > MAX_ITEMS:
        raise BridgeError("Basic Pitch emitted unsupported pitch bends")
    bends: list[float] = []
    for bend in value:
        if isinstance(bend, bool):
            raise BridgeError("Basic Pitch pitch bends must be finite numbers")
        try:
            numeric = float(bend)
        except (TypeError, ValueError) as exc:
            raise BridgeError("Basic Pitch pitch bends must be finite numbers") from exc
        if not math.isfinite(numeric):
            raise BridgeError("Basic Pitch pitch bends must be finite numbers")
        # Upstream counts contour bins, three to a semitone.
        bends.append(numeric / 3)
    return bends


if __name__ == "__main__":
    try:
        run(sys.argv[1:])
    except BridgeError as exc:
        fail(exc)
    except (RuntimeError, UnicodeError, json.JSONDecodeError):
        fail(BridgeError("local Basic Pitch provider could not run"))
