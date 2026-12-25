"""Append-only acceptance of machine transcript suggestions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from notewitness.lessons.actors import (
    MAX_ACTOR_FIELD_CHARS,
    TranscriptReviewError,
)
from notewitness.lessons.evidence_review import (
    AcceptedSuggestion,
    append_acceptances,
)
from notewitness.lessons.review_rules import (
    MAX_REPLACEMENT_TEXT_CHARS,
    MAX_REVIEW_REASON_CHARS,
    ReviewError,
    index,
)
from notewitness.projects.store import ProjectStore


@dataclass(frozen=True, slots=True)
class TranscriptReviewDecision:
    event_id: str
    replacement_text: str | None = None
    actor_id: str | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.event_id, str)
            or not self.event_id
            or len(self.event_id) > MAX_ACTOR_FIELD_CHARS
        ):
            raise ValueError("Review decisions require a machine event ID.")
        if self.actor_id is not None and (
            not isinstance(self.actor_id, str)
            or not self.actor_id
            or len(self.actor_id) > MAX_ACTOR_FIELD_CHARS
        ):
            raise ValueError("Review speaker IDs must be bounded non-empty strings.")
        if self.replacement_text is not None:
            if (
                not isinstance(self.replacement_text, str)
                or not self.replacement_text.strip()
                or "\x00" in self.replacement_text
            ):
                raise ValueError("Replacement transcript text must be non-empty and NUL-free.")
            if len(self.replacement_text) > MAX_REPLACEMENT_TEXT_CHARS:
                raise ValueError(
                    f"Replacement transcript text exceeds {MAX_REPLACEMENT_TEXT_CHARS} characters."
                )


@dataclass(frozen=True, slots=True)
class TranscriptReviewResult:
    accepted_event_ids: tuple[str, ...]
    revision_ids: tuple[str, ...]
    project_sha256: str


def accept_transcript_events(
    project_root: str,
    *,
    decisions: tuple[TranscriptReviewDecision, ...],
    author_id: str,
    reason: str,
) -> TranscriptReviewResult:
    if not decisions or len({item.event_id for item in decisions}) != len(decisions):
        raise TranscriptReviewError("Review decisions must be non-empty and unique.")
    if not isinstance(author_id, str) or not isinstance(reason, str):
        raise TranscriptReviewError("Review acceptance requires author and reason.")
    normalized_reason = reason.strip()
    if (
        not author_id
        or len(author_id) > MAX_ACTOR_FIELD_CHARS
        or not normalized_reason
    ):
        raise TranscriptReviewError("Review acceptance requires author and reason.")
    if len(normalized_reason) > MAX_REVIEW_REASON_CHARS:
        raise TranscriptReviewError(
            f"Review reason exceeds {MAX_REVIEW_REASON_CHARS} characters."
        )
    appended: list[tuple[str, str]] = []

    def append(payload: dict[str, Any]) -> None:
        events = index(payload, "events")
        for decision in decisions:
            source = events.get(decision.event_id)
            if source is None:
                raise TranscriptReviewError(
                    f"Machine transcript event {decision.event_id!r} was not found."
                )
            if source.get("type") not in {"speech", "speech_over_music"}:
                raise TranscriptReviewError(
                    "Only normalized machine speech suggestions can be accepted."
                )
        appended.extend(
            append_acceptances(
                payload,
                tuple(
                    AcceptedSuggestion(
                        item.event_id,
                        item.actor_id,
                        item.replacement_text and item.replacement_text.strip(),
                    )
                    for item in decisions
                ),
                author_id=author_id,
                reason=normalized_reason,
            )
        )

    try:
        snapshot = ProjectStore(project_root).mutate(append)
    except ReviewError as exc:
        raise TranscriptReviewError(str(exc)) from exc
    return TranscriptReviewResult(
        accepted_event_ids=tuple(event_id for event_id, _revision_id in appended),
        revision_ids=tuple(revision_id for _event_id, revision_id in appended),
        project_sha256=snapshot.sha256,
    )
