"""Deterministically link ASR segments to anonymous diarization evidence."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Any

from notewitness.analysis.runs.publication import append_or_require_equal
from notewitness.core.evidence.decisions import resolve_decisions
from notewitness.projects.store import (
    REVIEW_RESERVE_BYTES,
    ProjectNearlyFullError,
    ProjectStore,
)


class SpeakerAlignmentError(RuntimeError):
    """Speech and diarization evidence cannot be linked without ambiguity loss."""


@dataclass(frozen=True, slots=True)
class SpeakerAlignmentResult:
    relation_ids: tuple[str, ...]
    added_relation_ids: tuple[str, ...]
    project_sha256: str
    # Set when the links did not fit; the evidence itself is already saved.
    skipped_reason: str | None = None


_GENERATOR = {
    "id": "generator:speaker-alignment-v1",
    "kind": "machine",
    "name": "Deterministic anonymous speaker overlap alignment",
    "version": "1",
    "model": "temporal-overlap",
    "weight_hash_state": "not_applicable:deterministic-v1",
    "parameters": {
        "assignment": "maximum_positive_temporal_overlap",
        "ties": "preserve_all",
        "persistent_identity": False,
        "processing_location": "local",
    },
}
_ANNOTATOR = {
    "id": "actor:speaker-alignment-unknown",
    "role": "unknown",
    "visibility": "restricted",
}


def align_speech_to_anonymous_speakers(
    project_root: str | Path,
) -> SpeakerAlignmentResult:
    """Append idempotent machine-suggested overlap relations.

    Ties are intentionally retained as multiple relations.  The operation
    never writes a human actor identity, voiceprint, or replacement ASR text.
    """

    store = ProjectStore(project_root)
    snapshot = store.load()
    planned = _open_relations(snapshot.payload)
    if not planned:
        return SpeakerAlignmentResult((), (), snapshot.sha256)
    existing = {
        str(item.get("id")): item
        for item in snapshot.payload["relations"]
        if isinstance(item, Mapping)
    }
    for relation in planned:
        current = existing.get(relation["id"])
        if current is not None and current != relation:
            raise SpeakerAlignmentError(
                f"Existing speaker alignment {relation['id']!r} conflicts."
            )
    if all(relation["id"] in existing for relation in planned):
        return SpeakerAlignmentResult(
            tuple(relation["id"] for relation in planned),
            (),
            snapshot.sha256,
        )
    added: list[str] = []

    def append(payload: dict[str, Any]) -> None:
        # Re-plan under the project lock so concurrent edits never fail the call.
        nonlocal planned
        planned = _open_relations(payload)
        present = {
            item.get("id") for item in payload["relations"] if isinstance(item, Mapping)
        }
        added[:] = [item["id"] for item in planned if item["id"] not in present]
        if not planned:
            return
        for collection, records in (
            ("actors", (_ANNOTATOR,)),
            ("generators", (_GENERATOR,)),
            ("relations", planned),
        ):
            append_or_require_equal(
                payload[collection],
                records,
                error_type=SpeakerAlignmentError,
                collection=collection,
            )

    try:
        updated = store.mutate(append, reserve_bytes=REVIEW_RESERVE_BYTES)
    except ProjectNearlyFullError as exc:
        return SpeakerAlignmentResult((), (), snapshot.sha256, f"No speaker links: {exc}")
    return SpeakerAlignmentResult(
        tuple(relation["id"] for relation in planned),
        tuple(added),
        updated.sha256,
    )


def _open_relations(payload: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    """The planned links, without second thoughts about speech linked earlier.

    A stored link of the same diarization run stands: an older version may have
    chosen by another rule, or a person may have rejected it. Only a rejected
    speaker turn opens the choice again.
    """
    relations = payload["relations"]
    events = {
        str(item.get("id")): item
        for item in payload["events"]
        if isinstance(item, Mapping)
    }
    rejected = resolve_decisions(events.values(), payload.get("revisions", ())).rejected
    linked: set[tuple[str, str]] = set()
    stored: set[object] = set()
    for relation in relations:
        if not isinstance(relation, Mapping) or relation.get("type") != "local:speaker_alignment":
            continue
        stored.add(relation.get("id"))
        speech_id, turn_id = _linked_events(relation)
        if turn_id in events and turn_id not in rejected:
            linked.add((speech_id, diarization_run_id(events[turn_id])))
    planned = []
    for relation in _planned_relations(payload):
        speech_id, turn_id = _linked_events(relation)
        if (
            relation["id"] in stored
            or (speech_id, diarization_run_id(events[turn_id])) not in linked
        ):
            planned.append(relation)
    return _keep_existing(tuple(planned), relations)


def _linked_events(relation: Mapping[str, Any]) -> tuple[str, str]:
    references = {
        str(argument.get("role")): str(argument.get("ref_id"))
        for argument in relation.get("arguments") or ()
        if isinstance(argument, Mapping)
    }
    return references.get("speech", ""), references.get("speaker_segment", "")


def _keep_existing(
    planned: tuple[dict[str, Any], ...], relations: Iterable[object]
) -> tuple[dict[str, Any], ...]:
    """Keep a stored relation that differs only in how its confidence was computed."""
    existing = {
        item.get("id"): item for item in relations if isinstance(item, Mapping)
    }
    return tuple(
        dict(current)
        if (current := existing.get(relation["id"])) is not None
        and {**current, "confidence": None} == {**relation, "confidence": None}
        else relation
        for relation in planned
    )


def _planned_relations(payload: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    event_records = tuple(
        item
        for item in payload.get("events", ())
        if isinstance(item, Mapping) and isinstance(item.get("id"), str)
    )
    events = {
        str(item["id"]): item
        for item in event_records
    }
    rejected = resolve_decisions(event_records, payload.get("revisions", ())).rejected
    targets = {
        str(item["id"]): item
        for item in payload.get("targets", ())
        if isinstance(item, Mapping) and isinstance(item.get("id"), str)
    }
    speech = tuple(
        event
        for event in events.values()
        if event.get("type") in {"speech", "speech_over_music"}
        and event.get("layer") == "normalized_hypothesis"
        and event.get("review_status") == "machine_suggested"
        and event["id"] not in rejected
    )
    diarization = tuple(
        event
        for event in events.values()
        if event.get("type") == "local:diarization"
        and event.get("layer") == "normalized_hypothesis"
        and event.get("review_status") == "machine_suggested"
        and _anonymous_cluster(event) is not None
        and event["id"] not in rejected
    )
    turns = _latest_run_turns(diarization, targets)
    speech_spans = [
        (spans, event)
        for event in speech
        if (spans := _event_spans(event, targets))
    ]
    # Speech is visited by start time, so turns that ended before one segment
    # have also ended before every later one and can be skipped for good.
    speech_spans.sort(key=lambda item: min(start for _, _, start, _ in item[0]))
    first_open: dict[tuple[str, str], int] = {}
    winners: dict[str, tuple[Mapping[str, Any], float, list[str]]] = {}
    for spans, speech_event in speech_spans:
        speech_start = min(start for _, _, start, _ in spans)
        speech_end = max(end for _, _, _, end in spans)
        overlaps: dict[str, int] = {}
        for key in {(source, stream) for source, stream, _, _ in spans}:
            entries = turns.get(key, ())
            index = first_open.get(key, 0)
            while index < len(entries) and entries[index][1] <= speech_start:
                index += 1
            first_open[key] = index
            while index < len(entries) and entries[index][0] < speech_end:
                turn_start, turn_end, speaker_id = entries[index]
                overlap = sum(
                    max(0, min(end, turn_end) - max(start, turn_start))
                    for source, stream, start, end in spans
                    if (source, stream) == key
                )
                if overlap > 0:
                    overlaps[speaker_id] = overlaps.get(speaker_id, 0) + overlap
                index += 1
        if not overlaps:
            continue
        clusters: dict[tuple[str, str | None], int] = {}
        members: dict[tuple[str, str | None], list[str]] = {}
        for speaker_id, overlap in overlaps.items():
            speaker_event = events[speaker_id]
            cluster = (diarization_run_id(speaker_event), _anonymous_cluster(speaker_event))
            clusters[cluster] = clusters.get(cluster, 0) + overlap
            members.setdefault(cluster, []).append(speaker_id)
        best = max(clusters.values())
        duration = sum(end - start for _, _, start, end in spans)
        winners[str(speech_event["id"])] = (
            speech_event,
            min(1.0, best / duration),
            sorted(
                speaker_id
                for cluster, total in clusters.items()
                if total == best
                for speaker_id in members[cluster]
            ),
        )
    planned: list[dict[str, Any]] = []
    for speech_id, (speech_event, ratio, speaker_ids) in sorted(winners.items()):
        for speaker_id in speaker_ids:
            token = hashlib.sha256(
                f"speaker-alignment-v1\0{speech_id}\0{speaker_id}".encode()
            ).hexdigest()[:32]
            planned.append(
                {
                    "id": f"relation:speaker-alignment-{token}",
                    "type": "local:speaker_alignment",
                    "arguments": [
                        {
                            "role": "speech",
                            "ref_kind": "event",
                            "ref_id": speech_id,
                        },
                        {
                            "role": "speaker_segment",
                            "ref_kind": "event",
                            "ref_id": speaker_id,
                        },
                    ],
                    "generator_id": _GENERATOR["id"],
                    "annotator_id": _ANNOTATOR["id"],
                    "rights_id": str(speech_event["rights_id"]),
                    "layer": "normalized_hypothesis",
                    "confidence": {
                        "kind": "temporal_overlap_ratio",
                        "value": ratio,
                    },
                    "review_status": "machine_suggested",
                }
            )
    return tuple(planned)


def _latest_run_turns(
    diarization: tuple[Mapping[str, Any], ...],
    targets: Mapping[str, Mapping[str, Any]],
) -> dict[tuple[str, str], list[tuple[int, int, str]]]:
    """Turns of the newest diarization run of each source stream, sorted by start.

    Cluster letters are arbitrary per run, so runs must never be mixed.
    """
    latest: dict[tuple[str, str], str] = {}
    spans: list[tuple[tuple[str, str], int, int, str, str]] = []
    # ``diarization`` is in document order; later runs replace earlier ones.
    for event in diarization:
        run = diarization_run_id(event)
        for source, stream, start, end in _event_spans(event, targets):
            latest[(source, stream)] = run
            spans.append(((source, stream), start, end, str(event["id"]), run))
    turns: dict[tuple[str, str], list[tuple[int, int, str]]] = {}
    for key, start, end, event_id, run in spans:
        if latest[key] == run:
            turns.setdefault(key, []).append((start, end, event_id))
    for entries in turns.values():
        entries.sort()
    return turns


def diarization_run_id(event: Mapping[str, Any]) -> str:
    """Return the stable run boundary used to keep diarization reruns separate."""

    body = event.get("body")
    if isinstance(body, Mapping):
        explicit = body.get("analysis_run_id")
        if isinstance(explicit, str) and explicit:
            return f"run:{explicit}"
        raw_artifact_id = body.get("raw_artifact_id")
        if isinstance(raw_artifact_id, str) and raw_artifact_id:
            marker = "-anonymous_diarization"
            prefix, found, _suffix = raw_artifact_id.partition(marker)
            return f"artifact:{prefix if found else raw_artifact_id}"
    actor_id = event.get("actor_id")
    if isinstance(actor_id, str) and actor_id:
        return f"actor:{actor_id}"
    generator_id = event.get("generator_id")
    if isinstance(generator_id, str) and generator_id:
        return f"generator:{generator_id}"
    return f"event:{event.get('id', 'unknown')}"


def _anonymous_cluster(event: Mapping[str, Any]) -> str | None:
    body = event.get("body")
    value = body.get("value") if isinstance(body, Mapping) else None
    cluster = value.get("anonymous_cluster_id") if isinstance(value, Mapping) else None
    return cluster if isinstance(cluster, str) and cluster else None


def _event_spans(
    event: Mapping[str, Any],
    targets: Mapping[str, Mapping[str, Any]],
) -> tuple[tuple[str, str, int, int], ...]:
    result: list[tuple[str, str, int, int]] = []
    for target_id in event.get("target_ids", ()):
        target = targets.get(str(target_id))
        span = _valid_event_span(target)
        if span is not None:
            result.append(span)
    return tuple(result)


def _valid_event_span(target: object) -> tuple[str, str, int, int] | None:
    if not isinstance(target, Mapping):
        return None
    selector = target.get("selector")
    if not isinstance(selector, Mapping):
        return None
    source_id = target.get("source_id")
    stream_id = selector.get("stream_id")
    start = selector.get("start_us")
    duration = selector.get("duration_us")
    if not _has_valid_span_values(source_id, stream_id, start, duration):
        return None
    return source_id, stream_id, start, start + duration


def _has_valid_span_values(
    source_id: object,
    stream_id: object,
    start: object,
    duration: object,
) -> bool:
    if not isinstance(source_id, str):
        return False
    if not isinstance(stream_id, str):
        return False
    if not _is_non_boolean_int(start):
        return False
    if not _is_non_boolean_int(duration):
        return False
    return start >= 0 and duration > 0


def _is_non_boolean_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
