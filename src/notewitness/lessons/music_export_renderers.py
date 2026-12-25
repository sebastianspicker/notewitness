"""Byte renderers for deterministic symbolic-note exports."""

from __future__ import annotations

from collections.abc import Iterable
import csv
import io
import json
import math
import struct
from typing import Protocol


_TICKS_PER_QUARTER = 1_000
_US_PER_QUARTER = 1_000_000


# Channel 10 is reserved for percussion.
MIDI_CHANNELS = tuple(channel for channel in range(16) if channel != 9)


class MusicExportError(RuntimeError):
    """A requested symbolic export is unsafe or cannot be projected faithfully."""


class _SymbolicNote(Protocol):
    event_id: str
    target_id: str
    source_id: str
    stream_id: str
    start_us: int
    duration_us: int
    midi_pitch: float
    frequency_hz: float | None
    amplitude: float | None
    velocity: int | None
    pitch_bend_values: tuple[float, ...]
    pitch_bend_unit: str | None
    instrument_track_id: str | None
    review_status: str


def csv_bytes(notes: tuple[_SymbolicNote, ...]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(
        (
            "event_id",
            "target_id",
            "source_id",
            "stream_id",
            "start_us",
            "duration_us",
            "midi_pitch",
            "frequency_hz",
            "amplitude",
            "velocity",
            "pitch_bend_unit",
            "pitch_bend_values",
            "instrument_track_id",
            "review_status",
        )
    )
    for note in notes:
        writer.writerow(
            (
                _spreadsheet_safe_text(note.event_id),
                _spreadsheet_safe_text(note.target_id),
                _spreadsheet_safe_text(note.source_id),
                _spreadsheet_safe_text(note.stream_id),
                note.start_us,
                note.duration_us,
                _pitch_text(note.midi_pitch),
                _optional_number_text(note.frequency_hz),
                _optional_number_text(note.amplitude),
                "" if note.velocity is None else note.velocity,
                _spreadsheet_safe_text(note.pitch_bend_unit or ""),
                json.dumps(note.pitch_bend_values, separators=(",", ":"))
                if note.pitch_bend_values
                else "",
                _spreadsheet_safe_text(note.instrument_track_id or ""),
                _spreadsheet_safe_text(note.review_status),
            )
        )
    return output.getvalue().encode("utf-8")


def _spreadsheet_safe_text(value: str) -> str:
    candidate = value.lstrip()
    if candidate.startswith((
        "=", "+", "-", "@",
        "\N{FULLWIDTH EQUALS SIGN}", "\N{FULLWIDTH PLUS SIGN}",
        "\N{FULLWIDTH HYPHEN-MINUS}", "\N{FULLWIDTH COMMERCIAL AT}",
    )):
        raise MusicExportError("CSV text fields must not contain spreadsheet formulas.")
    return value


def _pitch_text(pitch: float) -> str:
    return str(int(pitch)) if pitch.is_integer() else format(pitch, ".12g")


def _optional_number_text(value: float | None) -> str:
    return "" if value is None else _pitch_text(value)


def midi_groups(
    notes: Iterable[_SymbolicNote],
) -> dict[tuple[str, str], list[_SymbolicNote]]:
    """Group notes into MIDI tracks; unreviewed notes never share one with accepted notes."""

    groups: dict[tuple[str, str], list[_SymbolicNote]] = {}
    for note in notes:
        groups.setdefault(_midi_group_key(note), []).append(note)
    return dict(sorted(groups.items()))


def midi_bytes(notes: tuple[_SymbolicNote, ...]) -> bytes:
    groups = midi_groups(notes)
    tempo = (
        b"\x00\xff\x51\x03"
        + _US_PER_QUARTER.to_bytes(3, "big")
        + b"\x00\xff\x2f\x00"
    )
    tracks = [tempo] + [
        _midi_track(
            f"{key[0]} | {key[1]}", group, MIDI_CHANNELS[position % len(MIDI_CHANNELS)]
        )
        for position, (key, group) in enumerate(groups.items())
    ]
    header = b"MThd" + struct.pack(
        ">IHHH", 6, 1, len(tracks), _TICKS_PER_QUARTER
    )
    return header + b"".join(
        b"MTrk" + struct.pack(">I", len(track)) + track for track in tracks
    )


def _midi_track(track_id: str, notes: list[_SymbolicNote], channel: int) -> bytes:
    events: list[tuple[int, int, int, int, bool]] = []
    for start, end, pitch, velocity in merged_midi_notes(notes):
        events.extend(
            ((start, 1, pitch, velocity, True), (end, 0, pitch, 0, False))
        )
    previous = 0
    raw = bytearray()
    track_name = track_id.encode("utf-8")
    raw.extend(b"\x00\xff\x03" + _vlq(len(track_name)) + track_name)
    for moment, _order, pitch, velocity, on in sorted(events):
        raw.extend(_vlq(moment - previous))
        raw.extend(((0x90 if on else 0x80) | channel, pitch, velocity))
        previous = moment
    raw.extend(b"\x00\xff\x2f\x00")
    return bytes(raw)


def _midi_group_key(note: _SymbolicNote) -> tuple[str, str]:
    track = note.instrument_track_id or "track:unassigned"
    if note.review_status == "machine_suggested":
        track += " (unreviewed)"
    return (note.source_id, track)


def _rounded_midi_pitch(note: _SymbolicNote) -> int:
    return math.floor(note.midi_pitch + 0.5)


def merged_midi_notes(
    notes: Iterable[_SymbolicNote],
) -> tuple[tuple[int, int, int, int], ...]:
    merged = [
        interval
        for pitch, intervals in _midi_intervals_by_pitch(notes).items()
        for interval in _merge_pitch_intervals(pitch, intervals)
    ]
    return tuple(sorted(merged))


def _midi_intervals_by_pitch(
    notes: Iterable[_SymbolicNote],
) -> dict[int, list[tuple[int, int, int]]]:
    by_pitch: dict[int, list[tuple[int, int, int]]] = {}
    for note in notes:
        start, end = _tick_interval(note)
        # A note-on with velocity 0 is a note-off in MIDI, so clamp to 1.
        velocity = 96 if note.velocity is None else max(1, note.velocity)
        by_pitch.setdefault(_rounded_midi_pitch(note), []).append(
            (start, end, velocity)
        )
    return by_pitch


def _tick_interval(note: _SymbolicNote) -> tuple[int, int]:
    start = _rounded_tick(note.start_us)
    return start, max(start + 1, _rounded_tick(note.start_us + note.duration_us))


def _merge_pitch_intervals(
    pitch: int,
    intervals: Iterable[tuple[int, int, int]],
) -> tuple[tuple[int, int, int, int], ...]:
    merged: list[tuple[int, int, int, int]] = []
    current: list[int] | None = None
    for start, end, velocity in sorted(intervals):
        if current is None:
            current = [start, end, velocity]
            continue
        if start < current[1]:
            current[1] = max(current[1], end)
            current[2] = max(current[2], velocity)
            continue
        merged.append((current[0], current[1], pitch, current[2]))
        current = [start, end, velocity]
    if current is not None:
        merged.append((current[0], current[1], pitch, current[2]))
    return tuple(merged)


def overlapping_same_pitch_ids(
    notes: Iterable[_SymbolicNote],
) -> tuple[str, ...]:
    grouped: dict[tuple[str, str, int], list[_SymbolicNote]] = {}
    for note in notes:
        source_id, track_id = _midi_group_key(note)
        grouped.setdefault(
            (source_id, track_id, _rounded_midi_pitch(note)), []
        ).append(note)
    affected: list[str] = []
    for candidates in grouped.values():
        active_end = -1
        active_ids: list[str] = []
        for note in sorted(
            candidates,
            key=lambda item: (*_tick_interval(item), item.event_id),
        ):
            start, end = _tick_interval(note)
            if start < active_end:
                affected.extend(active_ids)
                affected.append(note.event_id)
                active_ids.append(note.event_id)
                active_end = max(active_end, end)
            else:
                active_ids = [note.event_id]
                active_end = end
    return tuple(dict.fromkeys(affected))


def _rounded_tick(value_us: int) -> int:
    return (value_us + 500) // 1_000


def _vlq(value: int) -> bytes:
    if value < 0:
        raise MusicExportError("MIDI events must be ordered by non-negative time.")
    if value > 0x0FFFFFFF:
        raise MusicExportError("Standard MIDI files cannot encode a gap this long (about 74 hours).")
    chunks = [value & 0x7F]
    while value > 0x7F:
        value >>= 7
        chunks.append(0x80 | (value & 0x7F))
    return bytes(reversed(chunks))
