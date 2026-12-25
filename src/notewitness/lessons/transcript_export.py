"""Owner-private transcript projections from evidence-graph records."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Any

from notewitness.core.evidence.decisions import ReviewDecisions, is_accepted_annotation
from notewitness.core.evidence.graph import EvidenceGraph
from notewitness.core.exports import (
    ExportFormat,
    ExportPreflight,
    LossSeverity,
    ProjectionLoss,
)
from notewitness.core.time import MediaSpan
from notewitness.core.transcription.document import (
    MAX_TEXT_CHARS,
    TranscriptDocument,
    TranscriptSegment,
)
from notewitness.core.transcription.export import transcript_export_losses
from notewitness.core.transcription.options import (
    DiarizationMode,
    DisfluencyPolicy,
    LanguageMode,
    TranscriptExportFormat,
    TranscriptionJobSpec,
)
from notewitness.core.transcription.renderers import (
    render_html,
    render_txt,
    render_webvtt,
)
from notewitness.lessons.lesson_notes import LessonNotesProjector
from notewitness.lessons.review_rules import EvidenceLayer, review_decisions
from notewitness.projects.artifacts import publish_new_private_text
from notewitness.projects.store import ProjectStore


MAX_EXPORT_FILENAME_CHARS = 128
_UNREVIEWED_PREFIX = "[UNREVIEWED MACHINE SUGGESTION]"
_FORMAT_SUFFIX = {
    TranscriptExportFormat.HTML: ".html",
    TranscriptExportFormat.TEXT: ".txt",
    TranscriptExportFormat.WEBVTT: ".vtt",
}
_INTEROP_FORMAT = {
    TranscriptExportFormat.HTML: ExportFormat.HTML,
    TranscriptExportFormat.TEXT: ExportFormat.TEXT,
    TranscriptExportFormat.WEBVTT: ExportFormat.WEBVTT,
}
_RENDERER = {
    TranscriptExportFormat.HTML: render_html,
    TranscriptExportFormat.TEXT: render_txt,
    TranscriptExportFormat.WEBVTT: render_webvtt,
}


class TranscriptExportError(RuntimeError):
    """A graph transcript cannot be projected without violating its contract."""


@dataclass(frozen=True, slots=True)
class TranscriptExportResult:
    export_format: TranscriptExportFormat
    path: str
    record_count: int
    source_id: str
    evidence_layer: EvidenceLayer
    checksum_sha256: str
    documented_losses: tuple[ProjectionLoss, ...]


@dataclass(frozen=True, slots=True)
class _ExportRequest:
    export_format: TranscriptExportFormat
    filename: str
    source_id: str
    evidence_layer: EvidenceLayer
    rights_authorized: bool
    loss_acknowledged: bool
    visible_timestamps: bool
    timestamp_interval_ms: int
    pause_threshold_ms: int | None


@dataclass(frozen=True, slots=True)
class _EventSelection:
    targets: Mapping[object, Mapping[str, Any]]
    source_id: str
    evidence_layer: EvidenceLayer
    decisions: ReviewDecisions


@dataclass(frozen=True, slots=True)
class _SegmentProjection:
    source_id: str
    stream_id: str
    speakers: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class _PublishedTranscript:
    path: Path
    record_ids: tuple[str, ...]
    contents: str
    preflight: ExportPreflight


class TranscriptEvidenceExportService:
    """Render accepted evidence, or explicitly selected suggestions, locally."""

    def __init__(self, store: ProjectStore) -> None:
        self._store = store

    @classmethod
    def for_project(
        cls,
        project_root: str | Path,
    ) -> TranscriptEvidenceExportService:
        return cls(ProjectStore(project_root))

    def export(
        self,
        *,
        export_format: TranscriptExportFormat | str,
        filename: str,
        source_id: str,
        evidence_layer: EvidenceLayer | str,
        rights_authorized: bool,
        loss_preview_acknowledged: bool,
        visible_timestamps: bool = True,
        timestamp_interval_ms: int = 60_000,
        pause_threshold_ms: int | None = None,
    ) -> TranscriptExportResult:
        format_value, layer = _export_selection(export_format, evidence_layer)
        request = _ExportRequest(
            format_value,
            filename,
            source_id,
            layer,
            rights_authorized,
            loss_preview_acknowledged,
            visible_timestamps,
            timestamp_interval_ms,
            pause_threshold_ms,
        )
        _validate_export_request(request)
        document, record_ids = _document(self._store.load().payload, request)
        job = _job(document, request)
        preflight = _preflight(request, record_ids, job)
        _require_executable_preflight(preflight)
        contents = _render(document, request)
        published = publish_new_private_text(
            self._store.ensure_private_directory("exports") / request.filename,
            contents,
        )
        return _export_result(
            request,
            _PublishedTranscript(published, record_ids, contents, preflight),
        )


def _export_selection(
    export_format: TranscriptExportFormat | str, evidence_layer: EvidenceLayer | str
) -> tuple[TranscriptExportFormat, EvidenceLayer]:
    try:
        return TranscriptExportFormat(export_format), EvidenceLayer(evidence_layer)
    except ValueError as exc:
        raise TranscriptExportError("Transcript format or evidence layer is invalid.") from exc


def _validate_export_request(request: _ExportRequest) -> None:
    if not isinstance(request.rights_authorized, bool) or not isinstance(
        request.loss_acknowledged, bool
    ):
        raise TranscriptExportError("Transcript export decisions must be explicit booleans.")
    suffix = _FORMAT_SUFFIX[request.export_format]
    if not _safe_export_filename(request.filename, suffix):
        raise TranscriptExportError(f"Transcript export filename must be a safe {suffix} basename.")


def _safe_export_filename(filename: str, suffix: str) -> bool:
    return (
        isinstance(filename, str) and bool(filename) and len(filename) <= MAX_EXPORT_FILENAME_CHARS
        and Path(filename).name == filename and filename.casefold().endswith(suffix)
    )


def _preflight(
    request: _ExportRequest,
    record_ids: tuple[str, ...],
    job: TranscriptionJobSpec,
) -> ExportPreflight:
    losses = (*transcript_export_losses(job, selected_record_ids=record_ids), _graph_projection_loss(record_ids))
    return ExportPreflight(
        _INTEROP_FORMAT[request.export_format],
        f"exports/{request.filename}",
        record_ids,
        request.rights_authorized,
        losses,
        request.loss_acknowledged,
    )


def _require_executable_preflight(preflight: ExportPreflight) -> None:
    if not preflight.executable:
        raise TranscriptExportError("Transcript export requires rights authorization and loss acknowledgement.")


def _render(document: TranscriptDocument, request: _ExportRequest) -> str:
    return _RENDERER[request.export_format](
        document,
        visible_timestamps=request.visible_timestamps,
        timestamp_interval_ms=request.timestamp_interval_ms,
        pause_threshold_ms=request.pause_threshold_ms,
    )


def _export_result(
    request: _ExportRequest,
    published: _PublishedTranscript,
) -> TranscriptExportResult:
    return TranscriptExportResult(
        request.export_format,
        str(published.path),
        len(published.record_ids),
        request.source_id,
        request.evidence_layer,
        hashlib.sha256(published.contents.encode("utf-8")).hexdigest(),
        published.preflight.losses,
    )


def _document(
    payload: Mapping[str, Any],
    request: _ExportRequest,
) -> tuple[TranscriptDocument, tuple[str, ...]]:
    _require_source(payload, request.source_id)
    targets = {item.get("id"): item for item in payload.get("targets", ()) if isinstance(item, Mapping)}
    events = tuple(item for item in payload.get("events", ()) if isinstance(item, Mapping))
    selection = _EventSelection(
        targets,
        request.source_id,
        request.evidence_layer,
        review_decisions(payload),
    )
    entries = _selected_entries(events, selection)
    _require_entries(entries, request.evidence_layer)
    stream_id = _single_stream(entries)
    record_ids = tuple(str(event["id"]) for event, _ in entries)
    projection = _SegmentProjection(
        request.source_id, stream_id, _speaker_names(payload)
    )
    segments = tuple(
        _segment(index, event, target, projection)
        for index, (event, target) in enumerate(entries, start=1)
    )
    digest = hashlib.sha256("\0".join(record_ids).encode("utf-8")).hexdigest()[:24]
    return (
        TranscriptDocument(
            f"document:workbench-export-{digest}", request.source_id, stream_id,
            "artifact:workbench-evidence", f"run:workbench-export-{digest}",
            "mul", segments, (),
        ),
        record_ids,
    )


def _require_source(payload: Mapping[str, Any], source_id: str) -> None:
    if not any(isinstance(source, Mapping) and source.get("id") == source_id for source in payload.get("sources", ())):
        raise TranscriptExportError("The selected transcript export source does not exist.")


def _selected_entries(
    events: tuple[Mapping[str, Any], ...],
    selection: _EventSelection,
) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    entries = [
        entry
        for event in events
        if (entry := _entry_for_event(event, selection)) is not None
    ]
    return sorted(entries, key=lambda pair: (pair[1]["selector"]["start_us"], str(pair[0]["id"])))


def _entry_for_event(
    event: Mapping[str, Any],
    selection: _EventSelection,
) -> tuple[Mapping[str, Any], Mapping[str, Any]] | None:
    if not _eligible_event(event, selection):
        return None
    matches = _source_targets(event, selection.targets, selection.source_id)
    if len(matches) > 1:
        raise TranscriptExportError("Speech evidence has multiple time anchors for the selected source.")
    return (event, matches[0]) if matches else None


def _eligible_event(event: Mapping[str, Any], selection: _EventSelection) -> bool:
    return all(
        (
            _eligible_speech_type(event.get("type")),
            _eligible_review_status(event, selection),
            _has_transcript_text(event.get("body")),
        )
    )


def _eligible_speech_type(value: object) -> bool:
    return value in {"speech", "speech_over_music"}


def _eligible_review_status(
    event: Mapping[str, Any],
    selection: _EventSelection,
) -> bool:
    suggested = (
        event.get("review_status") == "machine_suggested"
        and selection.evidence_layer is not EvidenceLayer.ACCEPTED_ONLY
    )
    return (suggested or is_accepted_annotation(event)) and selection.decisions.is_current(
        str(event.get("id"))
    )


def _has_transcript_text(body: object) -> bool:
    if not isinstance(body, Mapping):
        return False
    value = body.get("value")
    return isinstance(value, str) and bool(value.strip())


def _require_entries(entries: list[tuple[Mapping[str, Any], Mapping[str, Any]]], layer: EvidenceLayer) -> None:
    if entries:
        return
    label = "accepted" if layer is EvidenceLayer.ACCEPTED_ONLY else "accepted or machine-suggested"
    raise TranscriptExportError(f"No {label} speech evidence is available for this source.")


def _single_stream(entries: list[tuple[Mapping[str, Any], Mapping[str, Any]]]) -> str:
    streams = {str(target["selector"].get("stream_id") or "audio") for _, target in entries}
    if len(streams) != 1:
        raise TranscriptExportError("Transcript export requires one source stream; select a narrower projection.")
    return next(iter(streams))


def _speaker_names(payload: Mapping[str, Any]) -> dict[str, str]:
    """Name each event's speaker by role, or by the anonymous label shown in the notes."""

    actors = [item for item in payload.get("actors", ()) if isinstance(item, Mapping)]
    names: dict[str, str] = {}
    for actor in actors:
        role = str(actor.get("role"))
        same_role = [item.get("id") for item in actors if str(item.get("role")) == role]
        number = same_role.index(actor.get("id")) + 1
        names[str(actor.get("id"))] = role if len(same_role) == 1 else f"{role} {number}"
    notes = LessonNotesProjector.project(EvidenceGraph(payload))
    roles = {str(actor.get("id")): str(actor.get("role")) for actor in actors}
    return {
        entry.event_id: (
            names.get(entry.actor_id, entry.actor_role)
            if entry.actor_role == roles.get(entry.actor_id) and entry.actor_role != "unknown"
            else entry.actor_role
        )
        for entry in (*notes.full_transcript, *notes.transcript_suggestions)
    }


def _source_targets(
    event: Mapping[str, Any],
    targets: Mapping[object, Mapping[str, Any]],
    source_id: str,
) -> tuple[Mapping[str, Any], ...]:
    matches = []
    for target_id in event.get("target_ids", ()):
        target = targets.get(target_id)
        if _is_usable_source_target(target, source_id):
            matches.append(target)
    return tuple(matches)


def _is_usable_source_target(target: object, source_id: str) -> bool:
    if not isinstance(target, Mapping):
        return False
    if target.get("source_id") != source_id:
        return False
    selector = target.get("selector")
    if not isinstance(selector, Mapping):
        return False
    return _has_usable_source_target_timing(selector)


def _has_usable_source_target_timing(selector: Mapping[object, object]) -> bool:
    if not _has_non_boolean_start(selector):
        return False
    if not _has_non_boolean_duration(selector):
        return False
    return selector["start_us"] >= 0 and selector["duration_us"] >= 0


def _has_non_boolean_start(selector: Mapping[object, object]) -> bool:
    if not isinstance(selector.get("start_us"), int):
        return False
    return not isinstance(selector["start_us"], bool)


def _has_non_boolean_duration(selector: Mapping[object, object]) -> bool:
    if not isinstance(selector.get("duration_us"), int):
        return False
    return not isinstance(selector["duration_us"], bool)


def _segment(
    index: int,
    event: Mapping[str, Any],
    target: Mapping[str, Any],
    projection: _SegmentProjection,
) -> TranscriptSegment:
    selector = target["selector"]
    start_us = selector["start_us"]
    text = str(event["body"]["value"])
    if event.get("review_status") == "machine_suggested":
        text = f"{_UNREVIEWED_PREFIX} {text}"
    confidence = event.get("confidence")
    value = confidence.get("value") if isinstance(confidence, Mapping) else None
    numeric_confidence = (
        float(value)
        if isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value <= 1
        else 1.0
    )
    speaker = " ".join(projection.speakers.get(str(event.get("id")), "").split()) or None
    if len(text) > MAX_TEXT_CHARS or "\x00" in text:
        raise TranscriptExportError(
            f"Transcript event {event.get('id')!r} has text that cannot be exported."
        )
    return TranscriptSegment(
        f"segment:workbench-export-{index}",
        projection.source_id,
        projection.stream_id,
        start_us,
        # Transcript formats need a length; a point in time gets the shortest one.
        start_us + max(1, selector["duration_us"]),
        text,
        "mul",
        numeric_confidence,
        (),
        speaker,
    )


def _job(
    document: TranscriptDocument,
    request: _ExportRequest,
) -> TranscriptionJobSpec:
    start = min(item.start_us for item in document.segments)
    end = max(item.end_us for item in document.segments)
    return TranscriptionJobSpec(
        "job:workbench-evidence-export",
        (MediaSpan(document.source_id, document.stream_id, start, end - start),),
        "profile:workbench-evidence",
        LanguageMode.AUTO,
        None,
        DiarizationMode.OFF,
        None,
        False,
        DisfluencyPolicy.INCLUDE,
        request.pause_threshold_ms,
        request.visible_timestamps,
        request.timestamp_interval_ms,
        request.export_format,
    )


def _graph_projection_loss(record_ids: tuple[str, ...]) -> ProjectionLoss:
    return ProjectionLoss(
        field="evidence_graph_metadata",
        reason=(
            "Transcript formats retain text, source timing, and project-local speaker labels "
            "but not the full evidence graph, confidence, alternatives, or review history."
        ),
        severity=LossSeverity.LOSSY,
        affected_record_ids=record_ids,
    )
