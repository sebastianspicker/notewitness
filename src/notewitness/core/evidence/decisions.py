"""Which human review decision currently counts for each event.

Decisions are append-only, and a person can still withdraw one. Withdrawing
appends a ``supersede`` revision: on the newest accepted version, or on the
rejected suggestion with the rejection as its parent. The suggestion is then
undecided again, and all earlier records stay in the graph.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any


_ACCEPTED_STATUSES = frozenset({"human_accepted", "human_created"})


@dataclass(frozen=True, slots=True)
class ReviewDecisions:
    """Resolved decisions over one set of events and revisions."""

    rejected: frozenset[str]
    accepted: frozenset[str]
    _current: Mapping[str, str | None]

    def current(self, event_id: str) -> str | None:
        """Return the event that counts for a reference.

        That is the newest accepted version, the suggestion itself while it is
        undecided, or None once it is rejected or withdrawn.
        """

        return self._current.get(event_id, event_id)

    def is_current(self, event_id: str) -> bool:
        return self.current(event_id) == event_id

    def is_decided(self, suggestion_id: str) -> bool:
        return suggestion_id in self.accepted or suggestion_id in self.rejected


def is_accepted_annotation(record: Mapping[str, Any]) -> bool:
    return (
        record.get("layer") == "accepted_annotation"
        and record.get("review_status") in _ACCEPTED_STATUSES
    )


def resolve_decisions(
    events: Iterable[Mapping[str, Any]], revisions: Iterable[Mapping[str, Any]]
) -> ReviewDecisions:
    rejected, superseded = _revision_effects(revisions)
    accepted = {
        str(event["id"]): event for event in events if is_accepted_annotation(event)
    }
    successor = {
        reference: event_id
        for event_id, event in accepted.items()
        if (reference := _body_reference(event, "source_annotation_id")) is not None
    }
    # Other tools may reject an accepted record directly.
    inactive = rejected | superseded
    newest = {event_id: _last_version(event_id, successor) for event_id in accepted}
    active_copy = {
        suggestion: newest[event_id]
        for event_id, event in accepted.items()
        if newest[event_id] not in inactive
        and (suggestion := _body_reference(event, "source_suggestion_id")) is not None
    }
    current: dict[str, str | None] = {**dict.fromkeys(rejected), **active_copy}
    for event_id, event in accepted.items():
        if newest[event_id] not in inactive:
            current[event_id] = newest[event_id]
        else:
            # Withdrawn or rejected, but the same suggestion may have been accepted again.
            suggestion = _body_reference(event, "source_suggestion_id")
            current[event_id] = active_copy.get(suggestion) if suggestion else None
    return ReviewDecisions(rejected, frozenset(active_copy), current)


def _revision_effects(
    revisions: Iterable[Mapping[str, Any]],
) -> tuple[frozenset[str], frozenset[str]]:
    rejections: dict[str, set[str]] = {}
    superseded: set[str] = set()
    withdrawn_revisions: set[str] = set()
    for revision in revisions:
        record_id = str(revision.get("record_id"))
        if revision.get("operation") == "reject":
            rejections.setdefault(record_id, set()).add(str(revision.get("id")))
        elif revision.get("operation") == "supersede":
            superseded.add(record_id)
            withdrawn_revisions.update(map(str, revision.get("parent_revision_ids") or ()))
    rejected = frozenset(
        record_id for record_id, ids in rejections.items() if ids - withdrawn_revisions
    )
    return rejected, frozenset(superseded)


def _last_version(event_id: str, successor: Mapping[str, str]) -> str:
    seen = {event_id}
    while (following := successor.get(event_id)) is not None and following not in seen:
        event_id = following
        seen.add(event_id)
    return event_id


def _body_reference(event: Mapping[str, Any], field: str) -> str | None:
    body = event.get("body")
    value = body.get(field) if isinstance(body, Mapping) else None
    return value if isinstance(value, str) else None
