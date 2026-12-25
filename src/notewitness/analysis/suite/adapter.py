"""Strict adapter for offline JSON-speaking analysis executables."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from notewitness.analysis.local_tools.contracts import (
    LocalToolCancelled,
    LocalToolError,
    LocalToolFailure,
)
from notewitness.analysis.local_tools.discovery import LocalTool
from notewitness.analysis.local_tools.runner import BoundedLocalToolRunner
from notewitness.analysis.suite import identity as _identity
from notewitness.analysis.suite import protocol as _protocol
from notewitness.analysis.suite.protocol import (
    MAX_RESPONSE_BYTES,
    MAX_STRING_CHARS,
    AnalysisCLIError,
)
from notewitness.core.analysis.analysis import (
    AnalysisBatch,
    AnalysisRequest,
    AnalysisStage,
)
from notewitness.core.strict_json import is_sha256_hex
from notewitness.projects.store import ProjectStore


_SUPPORTED_STAGES = frozenset(
    {
        AnalysisStage.ACTIVITY_SEGMENTATION,
        AnalysisStage.ANONYMOUS_DIARIZATION,
        AnalysisStage.NOTE_TRANSCRIPTION,
        AnalysisStage.CONTINUOUS_PITCH,
        AnalysisStage.INSTRUMENT_DETECTION,
        AnalysisStage.INSTRUMENT_DIARIZATION,
        AnalysisStage.SCORE_ALIGNMENT,
    }
)


MAX_STDERR_TAIL_CHARS = 2_000
MAX_FAILURE_REASON_CHARS = 1_000


def failure_reason(exc: BaseException) -> str:
    """Return a bounded, printable ``<ExceptionClass>: <message>`` for a failed run."""

    text = "".join(
        character if character.isprintable() else " "
        for character in f"{type(exc).__name__}: {exc}"
    )
    if len(text) > MAX_FAILURE_REASON_CHARS:
        # Keep the end too: the last lines of stderr usually name the cause.
        text = f"{text[:200]} ... {text[-(MAX_FAILURE_REASON_CHARS - 205):]}"
    return text


class AnalysisCLIExecutionError(AnalysisCLIError):
    """A failed execution carrying bounded stdout for private recovery only."""

    def __init__(
        self,
        message: str,
        *,
        request_sha256: str,
        raw_output: bytes,
        stderr: str = "",
    ) -> None:
        tail = stderr[-MAX_STDERR_TAIL_CHARS:].strip()
        super().__init__(f"{message} stderr: {tail}" if tail else message)
        self.request_sha256 = request_sha256
        self.raw_output = raw_output
        self.raw_output_sha256 = hashlib.sha256(raw_output).hexdigest()


class AnalysisCLICancelled(AnalysisCLIError):
    """The caller cancelled a running analysis executable."""


@dataclass(frozen=True, slots=True)
class LocalAnalysisSource:
    """Runtime-owned input identity, never supplied through request parameters."""

    source_id: str
    path: Path
    sha256: str
    size_bytes: int

    def __post_init__(self) -> None:
        if not isinstance(self.source_id, str) or not self.source_id:
            raise ValueError("Analysis inputs require a source ID.")
        object.__setattr__(self, "path", _identity.private_analysis_input(Path(self.path)))
        if not is_sha256_hex(self.sha256):
            raise ValueError("Analysis input sha256 must be a lowercase digest.")
        if (
            not isinstance(self.size_bytes, int)
            or isinstance(self.size_bytes, bool)
            or self.size_bytes <= 0
        ):
            raise ValueError("Analysis input size_bytes must be positive.")


@dataclass(frozen=True, slots=True)
class LocalAnalysisCLISettings:
    working_directory: Path
    media: LocalAnalysisSource
    model: LocalAnalysisSource
    model_license: str
    adapter_license: str
    timeout_seconds: int = 3_600
    score: LocalAnalysisSource | None = None
    score_license: str | None = None
    ffmpeg: LocalTool | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "working_directory",
            _identity.private_directory(Path(self.working_directory)),
        )
        if not isinstance(self.media, LocalAnalysisSource):
            raise ValueError("Analysis CLI settings require a media input.")
        if not isinstance(self.model, LocalAnalysisSource):
            raise ValueError("Analysis CLI settings require a model artifact.")
        if self.score is not None and not isinstance(self.score, LocalAnalysisSource):
            raise ValueError("score must be a LocalAnalysisSource or None.")
        if (self.score is None) != (self.score_license is None):
            raise ValueError("score and score_license must be configured together.")
        if (
            not isinstance(self.timeout_seconds, int)
            or isinstance(self.timeout_seconds, bool)
            or not 1 <= self.timeout_seconds <= 43_200
        ):
            raise ValueError("timeout_seconds must be an integer in [1, 43200].")
        for value, label in (
            (self.model_license, "model_license"),
            (self.adapter_license, "adapter_license"),
        ):
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > MAX_STRING_CHARS
            ):
                raise ValueError(f"{label} must be a bounded non-empty string.")
        # The bridge finds ffmpeg by its command name, so the name has to match.
        if self.ffmpeg is not None and (
            not isinstance(self.ffmpeg, LocalTool) or self.ffmpeg.executable.name != "ffmpeg"
        ):
            raise ValueError("ffmpeg must be a LocalTool whose file is named 'ffmpeg'.")
        if self.score_license is not None and (
            not isinstance(self.score_license, str)
            or not self.score_license.strip()
            or len(self.score_license) > MAX_STRING_CHARS
        ):
            raise ValueError("score_license must be a bounded non-empty string.")


@dataclass(frozen=True, slots=True)
class LocalAnalysisCLIExecution:
    batch: AnalysisBatch
    request_sha256: str
    raw_output: bytes
    raw_output_sha256: str
    duration_ms: int
    network_isolated: bool


class LocalAnalysisCLIAdapter:
    """One fixed executable and stage; output remains machine suggestion evidence."""

    def __init__(
        self,
        tool: LocalTool,
        *,
        stage: AnalysisStage,
        version: str,
        generator_id: str,
        settings: LocalAnalysisCLISettings,
    ) -> None:
        if not isinstance(tool, LocalTool):
            raise ValueError("LocalAnalysisCLIAdapter requires one explicit LocalTool.")
        if stage not in _SUPPORTED_STAGES:
            raise ValueError(
                "This adapter does not support the requested analysis stage."
            )
        if (
            not isinstance(version, str)
            or not version
            or len(version) > MAX_STRING_CHARS
        ):
            raise ValueError("Analysis CLI version must be a bounded non-empty string.")
        if (
            not isinstance(generator_id, str)
            or not generator_id
            or len(generator_id) > MAX_STRING_CHARS
        ):
            raise ValueError(
                "Analysis CLI generator_id must be a bounded non-empty string."
            )
        self.tool = tool
        self.stage = stage
        self.version = version
        self.generator_id = generator_id
        self.settings = settings
        self.name = tool.name
        self._runner = BoundedLocalToolRunner(tool)

    def require_executable_identity(self) -> None:
        """Require the exact executables approved when the adapter was built."""

        try:
            self.tool.require_unchanged()
            if self.settings.ffmpeg is not None:
                self.settings.ffmpeg.require_unchanged()
        except LocalToolError as exc:
            raise AnalysisCLIError(
                "Analysis executable changed after adapter construction."
            ) from exc

    def execute(
        self,
        request: AnalysisRequest,
        *,
        cancellation_requested: Callable[[], bool] | None = None,
    ) -> LocalAnalysisCLIExecution:
        """Run once and retain exact UTF-8 JSON bytes for provenance storage."""

        _validate_request(request, self)
        request_bytes = _protocol.json_bytes(_request_payload(request, self), "request")
        request_sha256 = hashlib.sha256(request_bytes).hexdigest()
        # Under runs/, so a killed process leaves nothing in the project root.
        runs = ProjectStore(self.settings.working_directory).ensure_private_directory("runs")
        with TemporaryDirectory(prefix="analysis-cli-", dir=runs) as raw:
            workdir = Path(raw)
            workdir.chmod(0o700)
            request_file = workdir / "request.json"
            request_file.write_bytes(request_bytes)
            request_file.chmod(0o600)
            self.require_executable_identity()
            failure: LocalToolFailure | None = None
            try:
                result = self._runner.run(
                    ("--request", "request.json"),
                    working_directory=workdir,
                    timeout_seconds=self.settings.timeout_seconds,
                    deny_network=True,
                    executable_search_paths=(
                        (self.settings.ffmpeg.executable.parent,)
                        if self.settings.ffmpeg is not None
                        else ()
                    ),
                    cancellation_requested=cancellation_requested,
                    max_stdout_bytes=MAX_RESPONSE_BYTES,
                )
            except LocalToolCancelled as exc:
                raise AnalysisCLICancelled(
                    "Analysis CLI process was cancelled."
                ) from exc
            except LocalToolFailure as exc:
                failure = exc
            finally:
                self.require_executable_identity()
            if failure is not None:
                raise AnalysisCLIExecutionError(
                    f"Analysis CLI process failed with exit status {failure.return_code}.",
                    request_sha256=request_sha256,
                    raw_output=failure.stdout_bytes,
                    stderr=failure.stderr,
                ) from failure
        _require_configured_source_identities(self)
        raw_output = result.stdout_bytes
        try:
            batch = _protocol.parse_batch(raw_output.decode("utf-8"), request, self)
        except (AnalysisCLIError, UnicodeDecodeError) as exc:
            raise AnalysisCLIExecutionError(
                f"Analysis CLI output could not be normalized: {exc}",
                request_sha256=request_sha256,
                raw_output=raw_output,
                stderr=result.stderr,
            ) from exc
        return LocalAnalysisCLIExecution(
            batch=batch,
            request_sha256=request_sha256,
            raw_output=raw_output,
            raw_output_sha256=hashlib.sha256(raw_output).hexdigest(),
            duration_ms=result.duration_ms,
            network_isolated=result.network_isolated,
        )

    def require_source_identities(self) -> None:
        """Re-hash the configured media, model and score against their identities."""

        _require_configured_source_identities(self)

    def replay(self, request: AnalysisRequest, raw_output: bytes) -> AnalysisBatch:
        """Validate retained exact output without invoking the local executable.

        Replay reads no configured input, so callers verify source identities
        once per run with ``require_source_identities`` instead of per chunk.
        """

        _validate_request_identity(request, self)
        if not isinstance(raw_output, bytes) or len(raw_output) > MAX_RESPONSE_BYTES:
            raise AnalysisCLIError(
                "Retained analysis output exceeds the bounded contract."
            )
        try:
            raw = raw_output.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AnalysisCLIError(
                "Retained analysis output must be UTF-8 JSON."
            ) from exc
        return _protocol.parse_batch(raw, request, self)


def analysis_generator_parameters(
    stage: AnalysisStage,
    tool: LocalTool,
    settings: LocalAnalysisCLISettings,
    parameters: Mapping[str, Any],
) -> dict[str, Any]:
    """Return one stage's generator parameters from per-stage facts only.

    Job-wide fingerprints belong in the job identity manifest; anything here
    is covered by ``analysis_generator_id``.
    """

    result: dict[str, Any] = {
        "adapter_license": settings.adapter_license,
        "effective_stage_parameters": dict(parameters),
        "executable_sha256": tool.identity.sha256,
        "model_license": settings.model_license,
        "network_requirement": "none",
    }
    if settings.ffmpeg is not None:
        result["ffmpeg_sha256"] = settings.ffmpeg.identity.sha256
    if stage is AnalysisStage.SCORE_ALIGNMENT:
        result["score_license"] = settings.score_license
        # A user-chosen score_id is not tied to bytes; the digest is.
        if settings.score is not None:
            result["score_sha256"] = settings.score.sha256
            result["score_size_bytes"] = settings.score.size_bytes
    return result


def analysis_generator_id(
    stage: AnalysisStage,
    tool: LocalTool,
    version: str,
    settings: LocalAnalysisCLISettings,
    parameters: Mapping[str, Any],
) -> str:
    """Derive a generator ID that hashes every field of its generator record.

    Two records with the same ID therefore always have identical contents.
    """

    record = {
        "model": settings.model.source_id,
        "name": tool.name,
        "parameters": analysis_generator_parameters(stage, tool, settings, parameters),
        "version": version,
        "weight_hash_state": f"sha256:{settings.model.sha256}",
    }
    digest = hashlib.sha256(
        json.dumps(
            record, allow_nan=False, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
    ).hexdigest()
    return (
        f"generator:analysis-{stage.value}-{tool.identity.sha256[:8]}-"
        f"{settings.model.sha256[:8]}-{digest[:8]}"
    )


def _validate_request(
    request: AnalysisRequest,
    adapter: LocalAnalysisCLIAdapter,
) -> None:
    _validate_request_identity(request, adapter)
    _require_configured_source_identities(adapter)


def _validate_request_identity(
    request: AnalysisRequest,
    adapter: LocalAnalysisCLIAdapter,
) -> None:
    if not isinstance(request, AnalysisRequest):
        raise TypeError("Analysis CLI requests must be AnalysisRequest instances.")
    if request.source_id != adapter.settings.media.source_id:
        raise AnalysisCLIError(
            "Analysis request source does not match the configured media input."
        )


def _require_configured_source_identities(adapter: LocalAnalysisCLIAdapter) -> None:
    _require_source_identity(adapter.settings.media)
    _require_source_identity(adapter.settings.model)
    if adapter.settings.score is not None:
        _require_source_identity(adapter.settings.score)


def _request_payload(
    request: AnalysisRequest,
    adapter: LocalAnalysisCLIAdapter,
) -> dict[str, Any]:
    parameters = _protocol.json_value(request.parameters, "parameters")
    _protocol.reject_path_like_values(parameters, "parameters")
    return {
        "schema_version": 1,
        "stage": adapter.stage.value,
        "version": adapter.version,
        "generator_id": adapter.generator_id,
        "model": _source_payload(adapter.settings.model),
        "job_id": request.job_id,
        "source_id": request.source_id,
        "media": _source_payload(adapter.settings.media),
        "score": (
            _source_payload(adapter.settings.score)
            if adapter.settings.score is not None
            else None
        ),
        "spans": [_protocol.span_payload(span, include_source=False) for span in request.spans],
        "parameters": parameters,
        "continuation_token": request.continuation_token,
    }


def _source_payload(source: LocalAnalysisSource) -> dict[str, Any]:
    return {
        "source_id": source.source_id,
        "path": os.fspath(source.path),
        "sha256": source.sha256,
        "size_bytes": source.size_bytes,
    }


def _require_source_identity(source: LocalAnalysisSource) -> None:
    try:
        digest, size = _identity.analysis_artifact_identity(source.path)
    except (OSError, ValueError) as exc:
        raise AnalysisCLIError("Configured analysis input became unavailable.") from exc
    if size != source.size_bytes:
        raise AnalysisCLIError("Configured analysis input size changed.")
    if digest != source.sha256:
        raise AnalysisCLIError("Configured analysis input checksum changed.")
