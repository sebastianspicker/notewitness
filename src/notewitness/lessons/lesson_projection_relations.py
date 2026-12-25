"""Project graph relations into evidence-backed summaries and tasks."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from notewitness.core.evidence.decisions import ReviewDecisions
from notewitness.core.lesson.model import (
    EvidenceExcerpt,
    EvidenceTopic,
    PedagogicalMoment,
    PracticeTask,
    text_body,
)
from notewitness.core.time import EvidenceAnchor
from notewitness.lessons.lesson_projection_events import (
    anchor_from_target,
    is_accepted_record,
    unique_anchors,
)
from notewitness.lessons.review_rules import reviewed_record_ids


@dataclass(frozen=True, slots=True)
class RelationProjection:
    moments: tuple[PedagogicalMoment, ...]
    suggestions: tuple[PedagogicalMoment, ...]
    feedback: tuple[EvidenceExcerpt, ...]
    practice_tasks: tuple[PracticeTask, ...]
    topics: tuple[EvidenceTopic, ...]
    revised_relation_ids: tuple[str, ...]


def project_relations(
    relations: Iterable[Mapping[str, Any]],
    events: Mapping[str, Mapping[str, Any]],
    targets: Mapping[str, Mapping[str, Any]],
    actors: Mapping[str, Mapping[str, Any]],
    anchors_by_event: Mapping[str, tuple[EvidenceAnchor, ...]],
    revisions: Iterable[Mapping[str, Any]],
    decisions: ReviewDecisions,
    speaker_roles_by_event: Mapping[str, str],
) -> RelationProjection:
    relation_records = tuple(relations)
    reviewed_suggestion_ids = reviewed_record_ids(revisions, "supersede", "reject")
    # A link whose evidence was rejected or withdrawn has nothing to stand on.
    relation_records = tuple(
        relation for relation in relation_records if _is_supported(relation, decisions)
    )
    accepted_relations = tuple(
        relation
        for relation in relation_records
        if is_accepted_record(relation) and _has_accepted_evidence(relation, events, decisions)
    )
    other_relations = tuple(
        relation
        for relation in relation_records
        if not is_accepted_record(relation)
        and str(relation["id"]) not in reviewed_suggestion_ids
    )
    moments = tuple(
        sorted(
            (
                relation_moment(relation, events, targets, anchors_by_event, decisions)
                for relation in accepted_relations
            ),
            key=moment_sort_key,
        )
    )
    return RelationProjection(
        moments=moments,
        suggestions=tuple(
            sorted(
                (
                    relation_moment(relation, events, targets, anchors_by_event, decisions)
                    for relation in other_relations
                ),
                key=moment_sort_key,
            )
        ),
        feedback=feedback_excerpts(
            accepted_relations, events, actors, anchors_by_event, decisions,
            speaker_roles_by_event,
        ),
        practice_tasks=practice_tasks(
            accepted_relations, events, anchors_by_event, decisions
        ),
        topics=score_topics(targets.values()),
        revised_relation_ids=tuple(
            str(relation["id"])
            for relation in accepted_relations
            if relation.get("type") in {"repeats", "revises"}
        ),
    )


def _event_references(relation: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    return tuple(
        (str(argument.get("role")), str(argument.get("ref_id")))
        for argument in relation.get("arguments", [])
        if isinstance(argument, Mapping) and argument.get("ref_kind") == "event"
    )


def _is_supported(relation: Mapping[str, Any], decisions: ReviewDecisions) -> bool:
    return all(
        decisions.current(event_id) is not None
        for _role, event_id in _event_references(relation)
    )


def _has_accepted_evidence(
    relation: Mapping[str, Any],
    events: Mapping[str, Mapping[str, Any]],
    decisions: ReviewDecisions,
) -> bool:
    """An accepted link must not carry unreviewed text into the notes."""
    return all(
        events.get(current, {}).get("review_status") != "machine_suggested"
        for _role, event_id in _event_references(relation)
        if (current := decisions.current(event_id)) is not None
    )


def relation_moment(
    relation: Mapping[str, Any],
    events: Mapping[str, Mapping[str, Any]],
    targets: Mapping[str, Mapping[str, Any]],
    anchors_by_event: Mapping[str, tuple[EvidenceAnchor, ...]],
    decisions: ReviewDecisions,
) -> PedagogicalMoment:
    event_ids: list[str] = []
    target_ids: list[str] = []
    labels: list[str] = []
    anchors: list[EvidenceAnchor] = []
    for argument in relation.get("arguments", []):
        if not isinstance(argument, Mapping):
            continue
        ref_id = str(argument.get("ref_id", ""))
        if argument.get("ref_kind") == "event":
            ref_id = decisions.current(ref_id) or ref_id
        if argument.get("ref_kind") == "event" and ref_id in events:
            event_ids.append(ref_id)
            labels.append(text_body(events[ref_id]) or ref_id)
            anchors.extend(anchors_by_event[ref_id])
        elif argument.get("ref_kind") == "target" and ref_id in targets:
            target_ids.append(ref_id)
            anchors.append(anchor_from_target(targets[ref_id]))
    relation_type = str(relation["type"])
    confidence = relation.get("confidence")
    # Several roles may name the same event; its text is shown once.
    detail = " → ".join(dict.fromkeys(labels)) or "linked evidence"
    return PedagogicalMoment(
        relation_id=str(relation["id"]),
        relation_type=relation_type,
        label=f"{relation_type.replace('_', ' ')}: {detail}",
        event_ids=tuple(dict.fromkeys(event_ids)),
        target_ids=tuple(dict.fromkeys(target_ids)),
        anchors=unique_anchors(anchors),
        review_status=str(relation["review_status"]),
        layer=str(relation["layer"]),
        generator_id=str(relation["generator_id"]),
        annotator_id=str(relation["annotator_id"]),
        rights_id=str(relation["rights_id"]),
        confidence=dict(confidence) if isinstance(confidence, Mapping) else {},
    )


def moment_sort_key(moment: PedagogicalMoment) -> tuple[int, str]:
    start = min(
        (anchor.span.start_us for anchor in moment.anchors), default=2**63 - 1
    )
    return (start, moment.relation_id)


def event_ids_for_role(
    relations: Iterable[Mapping[str, Any]], relation_type: str, role: str
) -> tuple[str, ...]:
    """Return the event IDs as the relations name them, not their newest versions."""

    return tuple(
        dict.fromkeys(
            event_id
            for relation in relations
            if relation.get("type") == relation_type
            for reference_role, event_id in _event_references(relation)
            if reference_role == role
        )
    )


def feedback_excerpts(
    relations: Iterable[Mapping[str, Any]],
    events: Mapping[str, Mapping[str, Any]],
    actors: Mapping[str, Mapping[str, Any]],
    anchors_by_event: Mapping[str, tuple[EvidenceAnchor, ...]],
    decisions: ReviewDecisions,
    speaker_roles_by_event: Mapping[str, str],
) -> tuple[EvidenceExcerpt, ...]:
    feedback_ids = dict.fromkeys(
        decisions.current(event_id) or event_id
        for event_id in event_ids_for_role(relations, "feedback_on", "feedback")
    )
    excerpts = []
    for event_id in feedback_ids:
        event = events[event_id]
        actor_id = str(event["actor_id"])
        actor_role = str(actors.get(actor_id, {}).get("role", "unknown"))
        if actor_role == "unknown":
            actor_role = speaker_roles_by_event.get(event_id, actor_role)
        excerpts.append(
            EvidenceExcerpt(
                event_id=event_id,
                text=text_body(event),
                actor_role=actor_role,
                anchors=anchors_by_event[event_id],
                review_status=str(event["review_status"]),
                layer=str(event["layer"]),
                generator_id=str(event["generator_id"]),
                rights_id=str(event["rights_id"]),
                confidence=(
                    dict(event["confidence"])
                    if isinstance(event.get("confidence"), Mapping)
                    else {}
                ),
            )
        )
    return tuple(excerpts)


def practice_tasks(
    relations: Iterable[Mapping[str, Any]],
    events: Mapping[str, Mapping[str, Any]],
    anchors_by_event: Mapping[str, tuple[EvidenceAnchor, ...]],
    decisions: ReviewDecisions,
) -> tuple[PracticeTask, ...]:
    tasks: list[PracticeTask] = []
    completion_state = _practice_completion_state(events.values())
    for relation in relations:
        if relation.get("type") != "local:assigned_for_practice":
            continue
        # The task ID stays on the assigned event so completion survives revisions;
        # text and anchors come from its latest revision.
        assignment_ids = event_ids_for_role(
            (relation,), relation["type"], "assignment"
        )
        for assigned_id in assignment_ids:
            event_id = decisions.current(assigned_id) or assigned_id
            event = events[event_id]
            if not is_accepted_record(event):
                continue
            tasks.append(
                PracticeTask(
                    task_id=f"practice:{relation['id']}:{assigned_id}",
                    text=text_body(event) or event_id,
                    source_event_ids=(event_id,),
                    source_relation_ids=(str(relation["id"]),),
                    anchors=anchors_by_event[event_id],
                    review_status=str(event["review_status"]),
                    layer=str(event["layer"]),
                    generator_ids=tuple(
                        dict.fromkeys(
                            (
                                str(event["generator_id"]),
                                str(relation["generator_id"]),
                            )
                        )
                    ),
                    rights_ids=tuple(
                        dict.fromkeys(
                            (
                                str(event["rights_id"]),
                                str(relation["rights_id"]),
                            )
                        )
                    ),
                    completed=completion_state.get(
                        f"practice:{relation['id']}:{assigned_id}",
                        False,
                    ),
                )
            )
    return tuple(tasks)


def _practice_completion_state(
    events: Iterable[Mapping[str, Any]],
) -> dict[str, bool]:
    state: dict[str, bool] = {}
    for event in events:
        if event.get("type") != "local:practice_completion":
            continue
        body = event.get("body")
        value = body.get("value") if isinstance(body, Mapping) else None
        if not isinstance(value, Mapping):
            continue
        task_id = value.get("task_id")
        completed = value.get("completed")
        if isinstance(task_id, str) and isinstance(completed, bool):
            state[task_id] = completed
    return state


def score_topics(
    targets: Iterable[Mapping[str, Any]],
) -> tuple[EvidenceTopic, ...]:
    target_ids_by_label: dict[str, list[str]] = defaultdict(list)
    for target in targets:
        selector = target.get("musical_selector")
        if not isinstance(selector, Mapping) or selector.get("kind") != "score_span":
            continue
        score_id = str(selector.get("score_id", "score"))
        start = selector.get("bar_start")
        end = selector.get("bar_end")
        if start is None or end is None:
            label = f"Score span in {score_id}"
        elif start == end:
            label = f"{score_id}, bar {start}"
        else:
            label = f"{score_id}, bars {start}\N{EN DASH}{end}"
        target_ids_by_label[label].append(str(target["id"]))
    return tuple(
        EvidenceTopic(label=label, target_ids=tuple(target_ids))
        for label, target_ids in sorted(target_ids_by_label.items())
    )
