"""Append-only evidence and relation review operations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from notewitness.core.evidence.decisions import ReviewDecisions, is_accepted_annotation
from notewitness.core.evidence.graph import ACCESS_RANK, EvidenceGraph
from notewitness.lessons.lesson_notes import LessonNotesProjector
from notewitness.lessons.review_rules import (
    MAX_BOOKMARK_LABEL_CHARS,
    MAX_REPLACEMENT_TEXT_CHARS,
    MAX_REVIEW_REASON_CHARS,
    ReviewError,
    ReviewMutation,
    bounded_text,
    ensure_human_generator,
    identifier,
    index,
    is_normalized_machine_suggestion,
    now,
    require_human_author,
    review_decisions,
)
from notewitness.projects.store import ProjectConflictError, ProjectStore


def accept_evidence_suggestion(
    project_root: str,
    *,
    event_id: str,
    author_id: str,
    actor_id: str,
    reason: str,
    expected_sha256: str,
    replacement_text: str | None = None,
) -> ReviewMutation:
    """Append a human-reviewed event without replacing machine evidence."""

    identifier(event_id, "event_id")
    identifier(author_id, "author_id")
    identifier(actor_id, "actor_id")
    normalized_reason = bounded_text(reason, "reason", MAX_REVIEW_REASON_CHARS)
    replacement = (
        bounded_text(
            replacement_text,
            "replacement_text",
            MAX_REPLACEMENT_TEXT_CHARS,
        )
        if replacement_text is not None
        else None
    )
    accepted: list[tuple[str, str]] = []

    def append(payload: dict[str, Any]) -> None:
        accepted.extend(
            append_acceptances(
                payload,
                (AcceptedSuggestion(event_id, actor_id, replacement),),
                author_id=author_id,
                reason=normalized_reason,
            )
        )

    updated = ProjectStore(project_root).mutate(
        append,
        expected_sha256=expected_sha256,
    )
    ((accepted_id, revision_id),) = accepted
    return ReviewMutation((accepted_id,), (revision_id,), updated.sha256)


@dataclass(frozen=True, slots=True)
class AcceptedSuggestion:
    """One suggestion to accept; without an actor it keeps the suggested one."""

    event_id: str
    actor_id: str | None = None
    replacement_text: str | None = None


def append_acceptances(
    payload: dict[str, Any],
    suggestions: tuple[AcceptedSuggestion, ...],
    *,
    author_id: str,
    reason: str,
) -> list[tuple[str, str]]:
    """Append accepted copies and return their event and revision IDs."""

    actors = index(payload, "actors")
    events = index(payload, "events")
    generators = index(payload, "generators")
    decisions = review_decisions(payload)
    require_human_author(actors, author_id, "Review")
    appended: list[tuple[str, str]] = []
    for suggestion in suggestions:
        source = events.get(suggestion.event_id)
        if source is None:
            raise ReviewError("The selected evidence suggestion does not exist.")
        if not is_normalized_machine_suggestion(source, generators):
            raise ReviewError("Only normalized machine suggestions may be accepted.")
        if decisions.is_decided(suggestion.event_id):
            raise ReviewError("The selected evidence suggestion was already reviewed.")
        actor_id = suggestion.actor_id or str(source.get("actor_id"))
        if actor_id not in actors:
            raise ReviewError("Attributed actor must exist.")
        token = uuid4().hex
        accepted_id = f"event:accepted-{token}"
        revision_id = f"revision:adjudicate-{token}"
        payload["events"].append(
            {
                **source,
                "actor_id": actor_id,
                "body": _accepted_body(source, suggestion),
                "confidence": {"kind": "human_review"},
                "generator_id": ensure_human_generator(payload, author_id),
                "id": accepted_id,
                "layer": "accepted_annotation",
                "review_status": "human_accepted",
            }
        )
        _append_adjudication_revision(
            payload, author_id, revision_id, reason, accepted_id
        )
        appended.append((accepted_id, revision_id))
    return appended


# Stays readable on the suggestion; a copy per decision would fill the project file.
_SUGGESTION_ONLY_FIELDS = frozenset(
    {
        "normalized_artifact_sha256",
        "raw_artifact_id",
        "raw_artifact_sha256",
        "raw_artifact_size_bytes",
        "word_ids",
    }
)


def _accepted_body(
    source: Mapping[str, Any], suggestion: AcceptedSuggestion
) -> dict[str, Any]:
    body = source.get("body")
    if not isinstance(body, Mapping):
        raise ReviewError("The selected suggestion body is malformed.")
    accepted = {
        key: value for key, value in body.items() if key not in _SUGGESTION_ONLY_FIELDS
    }
    accepted["source_suggestion_id"] = suggestion.event_id
    if suggestion.replacement_text is not None:
        if not isinstance(accepted.get("value"), str):
            raise ReviewError("Text replacement is only valid for textual evidence.")
        accepted["value"] = suggestion.replacement_text
    return accepted


def withdraw_evidence_decision(
    project_root: str,
    *,
    event_id: str,
    author_id: str,
    reason: str,
    expected_sha256: str,
) -> ReviewMutation:
    """Make a decided suggestion undecided again without removing any record.

    ``event_id`` names the suggestion or an accepted version of it. The result
    names the suggestion.
    """

    identifier(event_id, "event_id")
    identifier(author_id, "author_id")
    normalized_reason = bounded_text(reason, "reason", MAX_REVIEW_REASON_CHARS)
    revision_id = f"revision:withdraw-{uuid4().hex}"
    reopened: list[str] = []

    def append(payload: dict[str, Any]) -> None:
        require_human_author(index(payload, "actors"), author_id, "Evidence review")
        event = index(payload, "events").get(event_id)
        if event is None:
            raise ReviewError("The selected evidence does not exist.")
        decisions = review_decisions(payload)
        suggestion_id = event_id
        if is_accepted_annotation(event):
            body = event.get("body")
            suggestion_id = (
                body.get("source_suggestion_id") if isinstance(body, Mapping) else None
            )
            if not isinstance(suggestion_id, str):
                raise ReviewError("Only decisions about suggestions can be withdrawn.")
        if not decisions.is_decided(suggestion_id):
            raise ReviewError("This suggestion has no decision to withdraw.")
        record_id = decisions.current(suggestion_id) or suggestion_id
        payload["revisions"].append(
            {
                "author_id": author_id,
                "id": revision_id,
                "operation": "supersede",
                "parent_revision_ids": _revision_ids_of(payload, record_id),
                "reason": normalized_reason,
                "record_id": record_id,
                "timestamp": now(),
            }
        )
        reopened.append(suggestion_id)

    updated = ProjectStore(project_root).mutate(
        append,
        expected_sha256=expected_sha256,
    )
    return ReviewMutation(tuple(reopened), (revision_id,), updated.sha256)


def _revision_ids_of(payload: Mapping[str, Any], record_id: str) -> list[str]:
    return [
        str(item["id"])
        for item in payload["revisions"]
        if item.get("record_id") == record_id
    ]


def reject_evidence_suggestion(
    project_root: str,
    *,
    event_id: str,
    author_id: str,
    reason: str,
    expected_sha256: str,
) -> ReviewMutation:
    """Append a human rejection revision without mutating machine evidence."""

    identifier(event_id, "event_id")
    identifier(author_id, "author_id")
    normalized_reason = bounded_text(reason, "reason", MAX_REVIEW_REASON_CHARS)
    revision_id = f"revision:reject-{uuid4().hex}"

    def append(payload: dict[str, Any]) -> None:
        actors = index(payload, "actors")
        events = index(payload, "events")
        generators = index(payload, "generators")
        require_human_author(actors, author_id, "Evidence review")
        source = events.get(event_id)
        if source is None:
            raise ReviewError("The selected evidence suggestion does not exist.")
        if not is_normalized_machine_suggestion(source, generators):
            raise ReviewError(
                "Only normalized machine evidence suggestions may be rejected."
            )
        if review_decisions(payload).is_decided(event_id):
            raise ReviewError("The selected evidence suggestion was already reviewed.")
        payload["revisions"].append(
            {
                "author_id": author_id,
                "id": revision_id,
                "operation": "reject",
                "parent_revision_ids": [],
                "reason": normalized_reason,
                "record_id": event_id,
                "timestamp": now(),
            }
        )

    updated = ProjectStore(project_root).mutate(
        append,
        expected_sha256=expected_sha256,
    )
    return ReviewMutation((), (revision_id,), updated.sha256)


def accept_relation_suggestion(
    project_root: str,
    *,
    relation_id: str,
    author_id: str,
    reason: str,
    expected_sha256: str,
) -> ReviewMutation:
    """Append a human-accepted relation using already reviewed event anchors."""

    identifier(relation_id, "relation_id")
    identifier(author_id, "author_id")
    normalized_reason = bounded_text(reason, "reason", MAX_REVIEW_REASON_CHARS)
    token = uuid4().hex
    accepted_id = f"relation:accepted-{token}"
    source_revision_id = f"revision:supersede-{token}"
    accepted_revision_id = f"revision:adjudicate-{token}"

    def append(payload: dict[str, Any]) -> None:
        actors = index(payload, "actors")
        relations = index(payload, "relations")
        decisions = review_decisions(payload)
        events = index(payload, "events")
        require_human_author(actors, author_id, "Relation review")
        source = relations.get(relation_id)
        if source is None:
            raise ReviewError("The selected relation suggestion does not exist.")
        if not is_normalized_machine_suggestion(
            source,
            index(payload, "generators"),
        ):
            raise ReviewError(
                "Only normalized machine relation suggestions may be accepted."
            )
        _require_relation_not_decided(payload, relation_id)
        arguments = source.get("arguments")
        if not isinstance(arguments, list):
            raise ReviewError("The selected relation arguments are malformed.")
        accepted_arguments = []
        for argument in arguments:
            if not isinstance(argument, Mapping):
                raise ReviewError(
                    "The selected relation arguments are malformed."
                )
            accepted_argument = dict(argument)
            if accepted_argument.get("ref_kind") == "event":
                event_id = accepted_argument.get("ref_id")
                if not isinstance(event_id, str):
                    raise ReviewError(
                        "The selected relation arguments are malformed."
                    )
                accepted_argument["ref_id"] = _accepted_event_id(
                    events, decisions, event_id
                )
            accepted_arguments.append(accepted_argument)
        generator_id = ensure_human_generator(payload, author_id)
        payload["relations"].append(
            {
                **source,
                "arguments": accepted_arguments,
                "annotator_id": author_id,
                "confidence": {"kind": "human_review"},
                "generator_id": generator_id,
                "id": accepted_id,
                "layer": "accepted_annotation",
                "review_status": "human_accepted",
            }
        )
        payload["revisions"].append(
            {
                "author_id": author_id,
                "id": source_revision_id,
                "operation": "supersede",
                "parent_revision_ids": [],
                "reason": normalized_reason,
                "record_id": relation_id,
                "timestamp": now(),
            }
        )
        _append_adjudication_revision(
            payload,
            author_id,
            accepted_revision_id,
            normalized_reason,
            accepted_id,
        )

    updated = ProjectStore(project_root).mutate(
        append,
        expected_sha256=expected_sha256,
    )
    return ReviewMutation(
        (accepted_id,),
        (source_revision_id, accepted_revision_id),
        updated.sha256,
    )


def reject_relation_suggestion(
    project_root: str,
    *,
    relation_id: str,
    author_id: str,
    reason: str,
    expected_sha256: str,
) -> ReviewMutation:
    """Append a human rejection revision without mutating machine evidence."""

    identifier(relation_id, "relation_id")
    identifier(author_id, "author_id")
    normalized_reason = bounded_text(reason, "reason", MAX_REVIEW_REASON_CHARS)
    token = uuid4().hex
    revision_id = f"revision:reject-{token}"

    def append(payload: dict[str, Any]) -> None:
        actors = index(payload, "actors")
        relations = index(payload, "relations")
        require_human_author(actors, author_id, "Relation review")
        source = relations.get(relation_id)
        if source is None:
            raise ReviewError("The selected relation suggestion does not exist.")
        if source.get("review_status") != "machine_suggested":
            raise ReviewError("Only machine relation suggestions may be rejected.")
        _require_relation_not_decided(payload, relation_id)
        payload["revisions"].append(
            {
                "author_id": author_id,
                "id": revision_id,
                "operation": "reject",
                "parent_revision_ids": [],
                "reason": normalized_reason,
                "record_id": relation_id,
                "timestamp": now(),
            }
        )

    updated = ProjectStore(project_root).mutate(
        append,
        expected_sha256=expected_sha256,
    )
    return ReviewMutation((), (revision_id,), updated.sha256)


def revise_evidence_annotation(
    project_root: str,
    *,
    event_id: str,
    author_id: str,
    actor_id: str,
    reason: str,
    expected_sha256: str,
    replacement_text: str | None = None,
) -> ReviewMutation:
    """Append a new version with other text, another person, or both."""

    identifier(event_id, "event_id")
    identifier(author_id, "author_id")
    identifier(actor_id, "actor_id")
    normalized_reason = bounded_text(reason, "reason", MAX_REVIEW_REASON_CHARS)
    replacement = (
        bounded_text(
            replacement_text,
            "replacement_text",
            MAX_REPLACEMENT_TEXT_CHARS,
        )
        if replacement_text is not None
        else None
    )
    token = uuid4().hex
    revised_id = f"event:revised-{token}"
    revision_id = f"revision:replace-{token}"

    def append(payload: dict[str, Any]) -> None:
        actors = index(payload, "actors")
        events = index(payload, "events")
        require_human_author(actors, author_id, "Revision")
        if actor_id not in actors:
            raise ReviewError("Attributed actor must exist.")
        source = events.get(event_id)
        if source is None:
            raise ReviewError("The selected annotation does not exist.")
        if not is_accepted_annotation(source):
            raise ReviewError("Only accepted annotations may be revised.")
        if not review_decisions(payload).is_current(event_id):
            raise ReviewError("The selected annotation was already superseded.")
        body = source.get("body")
        if not isinstance(body, Mapping):
            raise ReviewError("The selected annotation body is malformed.")
        revised_body = dict(body)
        revised_body["source_annotation_id"] = event_id
        if replacement is not None:
            if not isinstance(body.get("value"), str):
                raise ReviewError("Text replacement is only valid for textual evidence.")
            revised_body["value"] = replacement
        if actor_id == source.get("actor_id") and revised_body.get("value") == body.get("value"):
            raise ReviewError("Nothing was changed.")
        generator_id = ensure_human_generator(payload, author_id)
        payload["events"].append(
            {
                **source,
                "actor_id": actor_id,
                "body": revised_body,
                "confidence": {"kind": "human_revision"},
                "generator_id": generator_id,
                "id": revised_id,
                "layer": "accepted_annotation",
                "review_status": "human_created",
            }
        )
        parent_revisions = _revision_ids_of(payload, event_id)
        payload["revisions"].append(
            {
                "author_id": author_id,
                "id": revision_id,
                "operation": "replace",
                "parent_revision_ids": parent_revisions,
                "reason": normalized_reason,
                "record_id": revised_id,
                "timestamp": now(),
            }
        )

    updated = ProjectStore(project_root).mutate(
        append,
        expected_sha256=expected_sha256,
    )
    return ReviewMutation((revised_id,), (revision_id,), updated.sha256)


def create_exact_time_bookmark(
    project_root: str,
    *,
    source_id: str,
    start_us: int,
    duration_us: int,
    label: str,
    author_id: str,
    expected_sha256: str,
) -> ReviewMutation:
    """Append one human-created exact-time bookmark to the evidence graph."""

    identifier(source_id, "source_id")
    identifier(author_id, "author_id")
    normalized_label = bounded_text(label, "label", MAX_BOOKMARK_LABEL_CHARS)
    for value, name in ((start_us, "start_us"), (duration_us, "duration_us")):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ReviewError(f"{name} must be a non-negative integer.")
    token = uuid4().hex
    target_id = f"target:bookmark-{token}"
    event_id = f"event:bookmark-{token}"
    revision_id = f"revision:create-bookmark-{token}"

    def append(payload: dict[str, Any]) -> None:
        actors = index(payload, "actors")
        sources = index(payload, "sources")
        require_human_author(actors, author_id, "Bookmark")
        source = sources.get(source_id)
        if source is None:
            raise ReviewError("Bookmark source does not exist.")
        generator_id = ensure_human_generator(payload, author_id)
        payload["targets"].append(
            {
                "alignment_state": "unknown",
                "id": target_id,
                "musical_selector": None,
                "selector": {
                    "duration_us": duration_us,
                    "start_us": start_us,
                    "stream_id": "audio",
                },
                "source_id": source_id,
            }
        )
        payload["events"].append(
            {
                "actor_id": author_id,
                "alternatives": [],
                "body": {
                    "format": "notewitness.bookmark.v1",
                    "value": normalized_label,
                },
                "confidence": {"kind": "human_annotation"},
                "generator_id": generator_id,
                "id": event_id,
                "layer": "accepted_annotation",
                "review_status": "human_created",
                "rights_id": str(source["rights_id"]),
                "scope": "evidence",
                "target_ids": [target_id],
                "type": "local:bookmark",
            }
        )
        payload["revisions"].append(
            {
                "author_id": author_id,
                "id": revision_id,
                "operation": "create",
                "parent_revision_ids": [],
                "reason": "Created exact-time bookmark in the local workbench.",
                "record_id": event_id,
                "timestamp": now(),
            }
        )

    updated = ProjectStore(project_root).mutate(
        append,
        expected_sha256=expected_sha256,
    )
    return ReviewMutation(
        (target_id, event_id),
        (revision_id,),
        updated.sha256,
    )


def set_practice_task_completed(
    project_root: str,
    *,
    task_id: str,
    completed: bool,
    author_id: str,
    expected_sha256: str,
) -> ReviewMutation:
    """Append a local completion-state event for one evidence-backed task."""

    identifier(task_id, "task_id")
    identifier(author_id, "author_id")
    if not isinstance(completed, bool):
        raise ReviewError("completed must be a boolean.")
    store = ProjectStore(project_root)
    snapshot = store.load()
    if snapshot.sha256 != expected_sha256:
        raise ProjectConflictError("Project changed before practice update.")
    notes = LessonNotesProjector.project(EvidenceGraph(snapshot.payload))
    matches = [task for task in notes.practice_tasks if task.task_id == task_id]
    if len(matches) != 1:
        raise ReviewError("Practice task does not exist or is ambiguous.")
    task = matches[0]
    if not task.rights_ids:
        raise ReviewError("Practice task has no rights provenance.")
    rights = index(snapshot.payload, "rights")
    effective_rights_id = min(
        task.rights_ids,
        key=lambda item: ACCESS_RANK.get(
            str(rights.get(item, {}).get("access")),
            -1,
        ),
    )
    token = uuid4().hex
    event_id = f"event:practice-state-{token}"
    revision_id = f"revision:create-practice-state-{token}"

    def append(payload: dict[str, Any]) -> None:
        require_human_author(
            index(payload, "actors"),
            author_id,
            "Practice update",
        )
        generator_id = ensure_human_generator(payload, author_id)
        payload["events"].append(
            {
                "actor_id": author_id,
                "alternatives": [],
                "body": {
                    "format": "notewitness.practice-state.v1",
                    "value": {
                        "completed": completed,
                        "task_id": task_id,
                    },
                },
                "confidence": {"kind": "human_annotation"},
                "generator_id": generator_id,
                "id": event_id,
                "layer": "accepted_annotation",
                "review_status": "human_created",
                "rights_id": effective_rights_id,
                "scope": "project",
                "target_ids": [],
                "type": "local:practice_completion",
            }
        )
        payload["revisions"].append(
            {
                "author_id": author_id,
                "id": revision_id,
                "operation": "create",
                "parent_revision_ids": [],
                "reason": "Updated local practice task completion state.",
                "record_id": event_id,
                "timestamp": now(),
            }
        )

    updated = store.mutate(append, expected_sha256=expected_sha256)
    return ReviewMutation((event_id,), (revision_id,), updated.sha256)


def _append_adjudication_revision(
    payload: dict[str, Any],
    author_id: str,
    revision_id: str,
    reason: str,
    record_id: str,
) -> None:
    payload["revisions"].append(
        {
            "author_id": author_id,
            "id": revision_id,
            "operation": "adjudicate",
            "parent_revision_ids": [],
            "reason": reason,
            "record_id": record_id,
            "timestamp": now(),
        }
    )


def _accepted_event_id(
    events: Mapping[str, Mapping[str, Any]],
    decisions: ReviewDecisions,
    event_id: str,
) -> str:
    current = decisions.current(event_id)
    if current is None or not is_accepted_annotation(events.get(current, {})):
        raise ReviewError(
            "Accept the transcript evidence for this relation before accepting "
            "the relation."
        )
    return current


def _require_relation_not_decided(
    payload: Mapping[str, Any],
    relation_id: str,
) -> None:
    revisions = payload.get("revisions")
    if not isinstance(revisions, list):
        raise ReviewError("Project revisions collection is malformed.")
    if any(
        isinstance(revision, Mapping)
        and revision.get("record_id") == relation_id
        and revision.get("operation") in {"supersede", "reject"}
        for revision in revisions
    ):
        raise ReviewError("The selected relation suggestion was already reviewed.")
