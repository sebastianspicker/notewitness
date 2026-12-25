"""Crash-resumable local CLI analysis with one atomic evidence publication."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any

from notewitness.analysis.local_tools.contracts import LocalToolError
from notewitness.analysis.suite.adapter import (
    AnalysisCLICancelled,
    AnalysisCLIError,
    AnalysisCLIExecutionError,
    LocalAnalysisCLIAdapter,
    analysis_generator_parameters,
    failure_reason,
)
from notewitness.analysis.suite.checkpoints import (
    MAX_RESUMABLE_CHUNKS_PER_STAGE,
    ResumableAnalysisArtifacts,
    ResumableAnalysisError,
    StageChunk,
    continuation_after,
    events_exist,
    next_continuation,
    read_private,
)
from notewitness.analysis.suite.evidence import (
    AnalysisEvidenceContext,
    AnalysisEvidenceError,
    append_analysis_batches,
    require_unique_hypothesis_ids,
)
from notewitness.analysis.suite.job_store import (
    JobConflictError,
    JobStoreError,
    SQLiteJobStore,
)
from notewitness.core.analysis.analysis import (
    AnalysisBatch,
    AnalysisRequest,
    AnalysisStage,
    JobState,
    NoteHypothesis,
    PitchPointHypothesis,
    ScoreAlignmentHypothesis,
)
from notewitness.core.analysis.jobs import AnalysisJobSpec, DurableJob
from notewitness.core.evidence.contract import MAX_PROJECT_BYTES
from notewitness.core.strict_json import is_sha256_hex
from notewitness.projects.artifacts import LocalArtifactError
from notewitness.projects.store import (
    REVIEW_RESERVE_BYTES,
    ProjectStore,
    ProjectStoreError,
)


MAX_RESUMABLE_STAGES = 16


class _IdentityMismatch(JobConflictError):
    """The caller's configuration differs from the job's; the job itself is intact."""


@dataclass(frozen=True, slots=True)
class ResumableAnalysisStep:
    """One explicit CLI adapter and the bounded request parameters for its stage."""

    adapter: LocalAnalysisCLIAdapter
    parameters: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.adapter, LocalAnalysisCLIAdapter):
            raise ValueError("Resumable analysis requires LocalAnalysisCLIAdapter instances.")
        if not isinstance(self.parameters, Mapping):
            raise ValueError("Resumable analysis parameters must be a mapping.")


class ResumableAnalysisCoordinator:
    """Execute one immutable job while retaining replayable raw stage output."""

    def __init__(
        self,
        store: SQLiteJobStore,
        project_root: Path,
        steps: tuple[ResumableAnalysisStep, ...],
        *,
        owner_id: str,
        lease_seconds: float,
        adapter_fingerprint_sha256: str,
        runtime_fingerprint_sha256: str,
        settings_fingerprint_sha256: str,
        model_sha256: str,
    ) -> None:
        if not isinstance(store, SQLiteJobStore):
            raise ValueError("store must be a SQLiteJobStore.")
        if not isinstance(project_root, Path):
            raise ValueError("project_root must be a Path.")
        if not steps or len(steps) > MAX_RESUMABLE_STAGES:
            raise ValueError(f"steps must contain 1-{MAX_RESUMABLE_STAGES} items.")
        if not isinstance(owner_id, str) or not owner_id or len(owner_id) > 256:
            raise ValueError("owner_id must be a bounded non-empty string.")
        if not isinstance(lease_seconds, (int, float)) or not 0 < lease_seconds <= 86_400:
            raise ValueError("lease_seconds must be finite and between 0 and 86400.")
        identities = (
            adapter_fingerprint_sha256,
            runtime_fingerprint_sha256,
            settings_fingerprint_sha256,
            model_sha256,
        )
        if any(not is_sha256_hex(value) for value in identities):
            raise ValueError("analysis identities must be lowercase SHA-256 digests.")
        stages = tuple(step.adapter.stage for step in steps)
        if len(stages) != len(set(stages)):
            raise ValueError("resumable analysis stages must be unique.")
        if any(step.adapter.settings.model.sha256 != model_sha256 for step in steps):
            raise ValueError("every analysis adapter must use the declared model identity.")
        executable_identities = {
            (step.adapter.tool.executable, step.adapter.tool.identity)
            for step in steps
        }
        if len(executable_identities) != 1:
            raise ValueError("every analysis stage must use the same executable identity.")
        self._store = store
        self._project = ProjectStore(project_root)
        self._runs_directory = self._project.ensure_private_directory("runs")
        self._artifacts = ResumableAnalysisArtifacts(self._runs_directory)
        self._steps = steps
        self._by_stage = {step.adapter.stage: step for step in steps}
        self._owner_id = owner_id
        self._claim_id = ""  # the name under which the store knows this run
        self._lease_seconds = float(lease_seconds)
        self._adapter_fingerprint_sha256 = adapter_fingerprint_sha256
        self._runtime_fingerprint_sha256 = runtime_fingerprint_sha256
        self._settings_fingerprint_sha256 = settings_fingerprint_sha256
        self._model_sha256 = model_sha256

    def enqueue(self, spec: AnalysisJobSpec) -> DurableJob:
        """Create the durable job and its immutable private identity manifest."""
        self._validate_spec(spec)
        # Identity first: a crash before the store row leaves no stranded job,
        # and re-enqueueing verifies the same manifest.
        self._artifacts.ensure_identity(spec.job_id, self._identity_payload(spec))
        return self._store.enqueue(spec)

    def run(self, job_id: str) -> DurableJob | None:
        """Claim, resume, and publish one job without re-running durable stages."""
        job = self._store.claim(
            job_id,
            owner_id=self._owner_id,
            lease_seconds=self._lease_seconds,
            source_sha256=self._source_sha256(job_id),
            adapter_fingerprint_sha256=self._adapter_fingerprint_sha256,
            runtime_fingerprint_sha256=self._runtime_fingerprint_sha256,
            settings_fingerprint_sha256=self._settings_fingerprint_sha256,
            score_sha256=self._score_sha256(job_id),
        )
        if job is None:
            return None
        self._claim_id = str(job.owner_id)
        try:
            self._verify_identity(job)
            # Replays read no inputs, so the sources are re-hashed once per run.
            for adapter in {step.adapter.settings: step.adapter for step in self._steps}.values():
                adapter.require_source_identities()
            chunks = self._completed_chunks(job)
            start = self._resume_stage_index(job)
            for index in range(start, len(job.spec.stages)):
                job = self._store.heartbeat(
                    job.spec.job_id,
                    owner_id=self._claim_id,
                    lease_seconds=self._lease_seconds,
                )
                if job.cancel_requested:
                    return self._store.complete(job.spec.job_id, owner_id=self._claim_id)
                stage = job.spec.stages[index]
                stage_chunks, job = self._resume_stage(job, stage, chunks)
                if job.state is JobState.CANCELLED:
                    return job
                current = self._store.get(job.spec.job_id)
                if current is not None and current.cancel_requested:
                    return self._store.complete(job.spec.job_id, owner_id=self._claim_id)
                chunks.extend(stage_chunks)
            if job.cancel_requested:
                return self._store.complete(job.spec.job_id, owner_id=self._claim_id)
            require_unique_hypothesis_ids(chunk.batch for chunk in chunks)
            self._publish_once(job, chunks)
            # The evidence is in the project now, so a late cancel cannot undo it.
            return self._store.complete(
                job.spec.job_id,
                owner_id=self._claim_id,
                last_artifact_id="artifact:analysis-publication",
                published=True,
            )
        except AnalysisCLICancelled:
            return self._store.complete(job_id, owner_id=self._claim_id)
        except _IdentityMismatch:
            self._store.release(job_id, owner_id=self._claim_id)
            raise
        except (
            AnalysisCLIError,
            AnalysisEvidenceError,
            JobStoreError,
            LocalArtifactError,
            LocalToolError,
            OSError,
            ProjectStoreError,
            RecursionError,
            ResumableAnalysisError,
            ValueError,
        ) as exc:
            try:
                return self._store.fail(
                    job_id,
                    owner_id=self._claim_id,
                    reason=failure_reason(exc),
                )
            except JobConflictError:
                # The lease is genuinely lost; its new owner or recovery decides.
                raise exc from None
        except BaseException as exc:
            if not isinstance(exc, Exception):
                # An interrupt must stay resumable without waiting out the lease.
                with suppress(JobStoreError, OSError, sqlite3.Error):
                    self._store.release(job_id, owner_id=self._claim_id)
            raise

    def _validate_spec(self, spec: AnalysisJobSpec) -> None:
        if not isinstance(spec, AnalysisJobSpec):
            raise ValueError("enqueue requires an AnalysisJobSpec.")
        if tuple(self._by_stage) != spec.stages:
            raise ValueError("job stages must exactly match configured analysis steps.")
        if spec.adapter_fingerprint_sha256 != self._adapter_fingerprint_sha256:
            raise JobConflictError("adapter fingerprint does not match coordinator.")
        if spec.runtime_fingerprint_sha256 != self._runtime_fingerprint_sha256:
            raise JobConflictError("runtime fingerprint does not match coordinator.")
        if spec.settings_fingerprint_sha256 != self._settings_fingerprint_sha256:
            raise JobConflictError("settings fingerprint does not match coordinator.")
        scores = {
            step.adapter.settings.score.sha256 if step.adapter.settings.score else None
            for step in self._steps
        }
        if scores != {spec.score_sha256}:
            raise JobConflictError("score identity does not match configured analysis steps.")
        if any(step.adapter.settings.media.sha256 != spec.source_sha256 for step in self._steps):
            raise JobConflictError("source identity does not match configured analysis steps.")

    def _execute_stage(
        self,
        job: DurableJob,
        stage: AnalysisStage,
        continuation_token: str | None,
    ) -> tuple[AnalysisBatch, bytes]:
        step = self._by_stage[stage]
        request = AnalysisRequest(
            job.spec.job_id,
            job.spec.source_id,
            job.spec.spans,
            step.parameters,
            continuation_token,
        )
        step.adapter.require_executable_identity()
        try:
            execution = step.adapter.execute(
                request,
                cancellation_requested=lambda: self._cancellation_requested(
                    job.spec.job_id
                ),
            )
        finally:
            step.adapter.require_executable_identity()
        return execution.batch, execution.raw_output

    def _cancellation_requested(self, job_id: str) -> bool:
        current = self._store.get(job_id)
        if current is None:
            raise ResumableAnalysisError("analysis job disappeared during execution")
        return current.cancel_requested

    def _replay_stage(
        self,
        job: DurableJob,
        stage: AnalysisStage,
        raw: bytes,
        continuation_token: str | None,
    ) -> AnalysisBatch:
        step = self._by_stage[stage]
        request = AnalysisRequest(
            job.spec.job_id,
            job.spec.source_id,
            job.spec.spans,
            step.parameters,
            continuation_token,
        )
        return step.adapter.replay(request, raw)

    def _execute_stage_with_lease(
        self,
        job: DurableJob,
        stage: AnalysisStage,
        continuation_token: str | None,
    ) -> tuple[AnalysisBatch, bytes]:
        """Keep an owned lease current while a bounded adapter call is in progress."""
        renewer = _LeaseRenewer(
            self._store,
            job.spec.job_id,
            self._claim_id,
            self._lease_seconds,
        )
        renewer.start()
        try:
            batch = self._execute_stage(job, stage, continuation_token)
        finally:
            renewer.stop()
        renewer.raise_if_lost()
        return batch

    def _resume_stage(
        self, job: DurableJob, stage: AnalysisStage, earlier: list[StageChunk]
    ) -> tuple[list[StageChunk], DurableJob]:
        """Replay persisted chunks, then execute bounded continuations to completion."""
        chunks = self._artifacts.stage_chunks(job, stage, self._replay_stage)
        continuation = continuation_after(chunks)
        checkpoint_index = 0
        if job.checkpoint_stage is stage:
            checkpoint_index = self._artifacts.checkpoint_chunk_index(job, stage, chunks)
            checkpoint_continuation = continuation_after(chunks[:checkpoint_index])
            if checkpoint_continuation != job.continuation_token:
                raise ResumableAnalysisError(
                    "checkpoint continuation does not match raw replay."
                )
        if chunks and checkpoint_index < len(chunks):
            job = self._checkpoint_chunk(job, chunks[-1], continuation)
        elif job.checkpoint_stage is stage and not chunks:
            raise ResumableAnalysisError("checkpointed stage has no durable raw response.")
        seen_tokens = {
            str(chunk.batch.result.continuation_token)
            for chunk in chunks
            if chunk.batch.result.continuation_token is not None
        }
        while continuation is not None or not chunks:
            if len(chunks) >= MAX_RESUMABLE_CHUNKS_PER_STAGE:
                raise ResumableAnalysisError(
                    "analysis stage exceeded its continuation chunk limit."
                )
            # Chunks shorter than the renewal interval never reach the renewer.
            job = self._store.heartbeat(
                job.spec.job_id,
                owner_id=self._claim_id,
                lease_seconds=self._lease_seconds,
            )
            try:
                batch, raw = self._execute_stage_with_lease(job, stage, continuation)
            except AnalysisCLIExecutionError as exc:
                self._artifacts.write_failed_raw(job.spec.job_id, stage, len(chunks) + 1, exc.raw_output)
                raise
            chunk_index = len(chunks) + 1
            path = self._artifacts.write_raw(job.spec.job_id, stage, chunk_index, raw, batch)
            chunk = StageChunk(stage, chunk_index, batch, path)
            chunks.append(chunk)
            next_token = next_continuation(batch, continuation, seen_tokens)
            job = self._checkpoint_chunk(job, chunk, next_token)
            current = self._store.get(job.spec.job_id)
            if current is not None and current.cancel_requested:
                return chunks, self._store.complete(job.spec.job_id, owner_id=self._claim_id)
            self._require_publishable_size(job, [*earlier, *chunks])
            continuation = next_token
        return chunks, job

    def _resume_stage_index(self, job: DurableJob) -> int:
        if job.checkpoint_stage is None:
            return 0
        index = job.spec.stages.index(job.checkpoint_stage)
        return index if job.continuation_token is not None else index + 1

    def _completed_chunks(self, job: DurableJob) -> list[StageChunk]:
        if job.checkpoint_stage is None:
            return []
        checkpoint_index = job.spec.stages.index(job.checkpoint_stage)
        end = checkpoint_index + (0 if job.continuation_token is not None else 1)
        chunks: list[StageChunk] = []
        for stage in job.spec.stages[:end]:
            stage_chunks = self._artifacts.stage_chunks(job, stage, self._replay_stage)
            if not stage_chunks:
                raise ResumableAnalysisError("completed stage has no durable raw response.")
            if continuation_after(stage_chunks) is not None:
                raise ResumableAnalysisError("completed stage remains incomplete on replay.")
            chunks.extend(stage_chunks)
        return chunks

    def _checkpoint_chunk(
        self,
        job: DurableJob,
        chunk: StageChunk,
        continuation_token: str | None,
    ) -> DurableJob:
        return self._store.checkpoint(
            job.spec.job_id,
            owner_id=self._claim_id,
            stage=chunk.stage,
            completed_span_count=(
                0 if continuation_token is not None else len(job.spec.spans)
            ),
            continuation_token=continuation_token,
            last_artifact_id=self._artifacts.raw_artifact_id(
                job.spec.job_id, chunk.stage, chunk.index, chunk.path
            ),
        )

    def _publish_once(self, job: DurableJob, chunks: list[StageChunk]) -> None:
        expected_events = tuple(
            f"event:analysis-{self._artifacts.chunk_run_token(job.spec.job_id, chunk)}-{index}"
            for chunk in chunks
            for index, _ in enumerate(chunk.batch.hypotheses, start=1)
        )
        if events_exist(self._project.load().payload, expected_events):
            return

        def publish(payload: dict[str, Any]) -> None:
            # Checked again under the project lock instead of a compare-and-swap.
            if events_exist(payload, expected_events):
                return
            self._append_chunks(payload, job, chunks, _note_or_pitch_ids(chunks))

        self._project.mutate(publish, reserve_bytes=REVIEW_RESERVE_BYTES)

    def _append_chunks(
        self,
        payload: dict[str, Any],
        job: DurableJob,
        chunks: list[StageChunk],
        known_note_or_pitch_ids: tuple[str, ...],
    ) -> None:
        for chunk in chunks:
            step = self._by_stage[chunk.stage]
            raw = read_private(chunk.path)
            append_analysis_batches(
                payload,
                source_id=job.spec.source_id,
                batches=(chunk.batch,),
                context=AnalysisEvidenceContext(
                    run_token=self._artifacts.chunk_run_token(job.spec.job_id, chunk),
                    generator_id=step.adapter.generator_id,
                    generator_name=step.adapter.name,
                    generator_version=step.adapter.version,
                    model_name=step.adapter.settings.model.source_id,
                    weight_hash_state=f"sha256:{self._model_sha256}",
                    raw_artifact_id=self._artifacts.raw_artifact_id(
                        job.spec.job_id, chunk.stage, chunk.index, chunk.path
                    ),
                    raw_artifact_sha256=hashlib.sha256(raw).hexdigest(),
                    raw_artifact_size_bytes=len(raw),
                    parameters=analysis_generator_parameters(
                        step.adapter.stage,
                        step.adapter.tool,
                        step.adapter.settings,
                        step.parameters,
                    ),
                    analysis_run_id=job.spec.job_id,
                ),
                known_note_or_pitch_ids=known_note_or_pitch_ids,
            )

    def _require_publishable_size(
        self, job: DurableJob, chunks: list[StageChunk]
    ) -> None:
        """Stop before more engine work once the results can no longer be published."""
        project = self._project.load().payload
        records: dict[str, Any] = {
            "actors": [],
            "events": [],
            "generators": [],
            "sources": project["sources"],
            "targets": [],
        }
        # Alignment may name notes from a stage that has not run yet.
        referenced = tuple(
            source_id
            for chunk in chunks
            for hypothesis in chunk.batch.hypotheses
            if isinstance(hypothesis, ScoreAlignmentHypothesis)
            for source_id in hypothesis.source_hypothesis_ids
        )
        self._append_chunks(
            records, job, chunks, _note_or_pitch_ids(chunks) + referenced
        )
        del records["sources"]
        # The layout ProjectStore writes; the current file may still be indented.
        size = sum(
            len(json.dumps(part, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            for part in (project, records)
        )
        limit = MAX_PROJECT_BYTES - REVIEW_RESERVE_BYTES
        if size > limit:
            results = sum(len(chunk.batch.hypotheses) for chunk in chunks)
            raise AnalysisEvidenceError(
                f"{results} analysis results would grow project.json to about "
                f"{size} bytes; imports may use up to {limit} bytes, the rest is kept "
                "for review decisions. Analyse a shorter span or fewer stages."
            )

    def _verify_identity(self, job: DurableJob) -> None:
        persisted = self._artifacts.identity(job.spec.job_id)
        current = self._identity_payload(job.spec)
        # The spec only repeats what was enqueued, so compare the configured media.
        media = self._steps[0].adapter.settings.media
        current |= {"source_id": media.source_id, "source_sha256": media.sha256}
        if persisted != current:
            raise _IdentityMismatch(
                "persisted model or job identity changed "
                f"({_identity_differences(persisted, current)}); refusing resume. "
                "Repeat the original options."
            )
        self._validate_spec(job.spec)

    def _identity_payload(self, spec: AnalysisJobSpec) -> dict[str, object]:
        first = self._steps[0].adapter.settings
        payload = {
            "adapter_fingerprint_sha256": spec.adapter_fingerprint_sha256,
            "executable": {
                "changed_ns": self._steps[0].adapter.tool.identity.changed_ns,
                "device": self._steps[0].adapter.tool.identity.device,
                "inode": self._steps[0].adapter.tool.identity.inode,
                "mode": self._steps[0].adapter.tool.identity.mode,
                "modified_ns": self._steps[0].adapter.tool.identity.modified_ns,
                "owner_uid": self._steps[0].adapter.tool.identity.owner_uid,
                "sha256": self._steps[0].adapter.tool.identity.sha256,
                "size_bytes": self._steps[0].adapter.tool.identity.size_bytes,
            },
            "job_id": spec.job_id,
            "model": {
                "license": first.model_license,
                "sha256": self._model_sha256,
                "size_bytes": first.model.size_bytes,
                "source_id": first.model.source_id,
            },
            "network_requirement": "none",
            "runtime_fingerprint_sha256": spec.runtime_fingerprint_sha256,
            "score": (
                {
                    "license": first.score_license,
                    "sha256": first.score.sha256,
                    "size_bytes": first.score.size_bytes,
                    "source_id": first.score.source_id,
                }
                if first.score is not None
                else None
            ),
            "score_sha256": spec.score_sha256,
            "settings_fingerprint_sha256": spec.settings_fingerprint_sha256,
            "source_id": spec.source_id,
            "source_sha256": spec.source_sha256,
            "spans": [
                {
                    "duration_us": span.duration_us,
                    "start_us": span.start_us,
                    "stream_id": span.stream_id,
                }
                for span in spec.spans
            ],
            "stages": [
                {
                    "adapter_license": step.adapter.settings.adapter_license,
                    "adapter_name": step.adapter.name,
                    "adapter_version": step.adapter.version,
                    "generator_id": step.adapter.generator_id,
                    "parameters": dict(step.parameters),
                    "stage": step.adapter.stage.value,
                    "timeout_seconds": step.adapter.settings.timeout_seconds,
                }
                for step in self._steps
            ],
        }
        # Compare and persist JSON types; a tuple parameter is stored as a list.
        return json.loads(json.dumps(payload))

    def _source_sha256(self, job_id: str) -> str:
        job = self._store.get(job_id)
        if job is None:
            raise ResumableAnalysisError("job does not exist")
        return job.spec.source_sha256

    def _score_sha256(self, job_id: str) -> str | None:
        job = self._store.get(job_id)
        if job is None:
            raise ResumableAnalysisError("job does not exist")
        return job.spec.score_sha256


def _identity_differences(
    persisted: Mapping[str, object], current: Mapping[str, object]
) -> str:
    """Name the differing top-level keys, and for stages the stage and field."""
    names: list[str] = []
    for key in sorted(persisted.keys() | current.keys()):
        before, after = persisted.get(key), current.get(key)
        if before == after:
            continue
        if (
            key == "stages"
            and isinstance(before, list)
            and isinstance(after, list)
            and len(before) == len(after)
        ):
            fields = [
                f"{new['stage']}: {field}"
                for old, new in zip(before, after, strict=True)
                if isinstance(old, dict)
                for field in sorted(old.keys() | new.keys())
                if old.get(field) != new.get(field)
            ]
            if fields:
                key = f"stages ({', '.join(fields)})"
        names.append(key)
    return ", ".join(names)


def _note_or_pitch_ids(chunks: list[StageChunk]) -> tuple[str, ...]:
    return tuple(
        hypothesis.hypothesis_id
        for chunk in chunks
        for hypothesis in chunk.batch.hypotheses
        if isinstance(hypothesis, (NoteHypothesis, PitchPointHypothesis))
    )


_MAX_LEASE_RENEWAL_SECONDS = 30.0


class _LeaseRenewer:
    """Renew a stage lease without giving the adapter store ownership."""

    def __init__(
        self,
        store: SQLiteJobStore,
        job_id: str,
        owner_id: str,
        lease_seconds: float,
    ) -> None:
        self._store = store
        self._job_id = job_id
        self._owner_id = owner_id
        self._lease_seconds = lease_seconds
        self._interval_seconds = min(lease_seconds / 3, _MAX_LEASE_RENEWAL_SECONDS)
        self._stopped = threading.Event()
        self._failure: BaseException | None = None
        self._thread = threading.Thread(target=self._renew, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        self._thread.join()

    def raise_if_lost(self) -> None:
        if self._failure is not None:
            raise self._failure

    def _renew(self) -> None:
        while not self._stopped.wait(self._interval_seconds):
            try:
                self._store.heartbeat(
                    self._job_id,
                    owner_id=self._owner_id,
                    lease_seconds=self._lease_seconds,
                )
            except Exception as exc:
                # Only lost ownership is terminal; a transient store error such as
                # ``database is locked`` is retried, also after the lease expired.
                if isinstance(exc, JobConflictError):
                    self._failure = exc
                    self._stopped.set()
                    return
            except BaseException as exc:
                self._failure = exc
                self._stopped.set()
                return
