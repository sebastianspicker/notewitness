"""Runtime-configuration parsing for the local workbench executor."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import stat
from typing import Any

from notewitness.analysis.local_tools.discovery import (
    LocalTool,
    discover_local_tool,
    executable_stat_identity,
    validated_trusted_path,
)
from notewitness.analysis.suite.adapter import LocalAnalysisSource
from notewitness.analysis.suite.identity import analysis_artifact_identity
from notewitness.analysis.transcription.whisper_cli import WhisperCLISettings
from notewitness.core.analysis.analysis import AnalysisStage
from notewitness.core.strict_json import reject_duplicate_keys
from notewitness.projects.private_fs import content_stat_identity, is_owner_private

from .jobs import WorkbenchProcessingError


MAX_RUNTIME_CONFIG_BYTES = 64 * 1024
# How the example files mark a value that the owner has to fill in.
_PLACEHOLDER = "REPLACE-WITH-"
# Hashing asks for a cancellation once per this many 1 MiB chunks.
_CANCELLATION_CHUNKS = 64


class WorkbenchRuntimeConfigurationError(WorkbenchProcessingError):
    """An owner-supplied runtime configuration is unsafe or incomplete."""

    # The configuration is read once, so the same run would fail the same way.
    retryable = False


class WorkbenchRunCancelled(WorkbenchProcessingError):
    """The durable GUI job requested cancellation of a local stage."""


@dataclass(frozen=True, slots=True)
class TranscriptionProfile:
    whisper: LocalTool
    ffprobe: LocalTool
    ffmpeg: LocalTool
    settings: WhisperCLISettings
    checkpoint_sha256: str
    checkpoint_size_bytes: int


@dataclass(frozen=True, slots=True)
class AnalysisProviderProfile:
    stage: AnalysisStage
    tool: LocalTool
    model: LocalAnalysisSource
    adapter_version: str
    adapter_license: str
    model_license: str
    timeout_seconds: int
    parameters: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class AnalysisProfile:
    ffprobe: LocalTool
    providers: tuple[AnalysisProviderProfile, ...]
    diarization_mode: str
    exact_speaker_count: int | None
    detect_overlap: bool
    score: LocalAnalysisSource | None
    score_license: str | None
    ffmpeg: LocalTool | None = None

    @property
    def stages(self) -> tuple[AnalysisStage, ...]:
        return tuple(provider.stage for provider in self.providers)


def stable_file_identity(
    path: Path, cancellation_requested: Callable[[], bool] | None = None
) -> tuple[str, int]:
    """Return a stable checksum for one owner-approved regular artifact."""

    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise WorkbenchRuntimeConfigurationError(
            "configured_artifact_unavailable"
        ) from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size <= 0:
            raise WorkbenchRuntimeConfigurationError("configured_artifact_not_regular")
        digest = hashlib.sha256()
        chunks = 0
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
            chunks += 1
            if (
                cancellation_requested is not None
                and chunks % _CANCELLATION_CHUNKS == 0
                and cancellation_requested()
            ):
                raise WorkbenchRunCancelled("local_processing_cancelled")
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    if content_stat_identity(before) != content_stat_identity(after):
        raise WorkbenchRuntimeConfigurationError("configured_artifact_changed")
    return digest.hexdigest(), before.st_size


def transcription_profile(payload: Mapping[str, Any]) -> TranscriptionProfile:
    required = {
        "adapter_license", "ffmpeg_license", "ffmpeg_path", "ffprobe_path",
        "model_checkpoint", "model_license", "whisper_path",
    }
    allowed = required | {
        "beam_size",
        "device",
        "language",
        "threads",
        "timeout_seconds",
    }
    exact_keys(payload, allowed, required)
    whisper = discover_local_tool("whisper", _path(payload, "whisper_path"))
    ffprobe = discover_local_tool("ffprobe", _path(payload, "ffprobe_path"))
    ffmpeg = discover_local_tool("ffmpeg", _path(payload, "ffmpeg_path"))
    settings = WhisperCLISettings(
        model_checkpoint=_path(payload, "model_checkpoint"),
        model_license=_bounded_text(payload, "model_license"),
        adapter_license=_bounded_text(payload, "adapter_license"),
        ffmpeg_license=_bounded_text(payload, "ffmpeg_license"),
        language=_optional_text(payload, "language"),
        beam_size=_integer(payload, "beam_size", 5),
        threads=_integer(payload, "threads", 0),
        device=_bounded_text(payload, "device", "cpu"),
        timeout_seconds=_integer(payload, "timeout_seconds", 7_200),
    )
    checkpoint_sha256, checkpoint_size = stable_file_identity(
        settings.model_checkpoint
    )
    return TranscriptionProfile(
        whisper,
        ffprobe,
        ffmpeg,
        settings,
        checkpoint_sha256,
        checkpoint_size,
    )


def analysis_profile(payload: Mapping[str, Any]) -> AnalysisProfile:
    required = {"ffprobe_path", "providers"}
    allowed = required | {
        "detect_overlap",
        "diarization_mode",
        "exact_speaker_count",
        "ffmpeg_path",
        "score_id",
        "score_license",
        "score_path",
    }
    exact_keys(payload, allowed, required)
    ffprobe = discover_local_tool("ffprobe", _path(payload, "ffprobe_path"))
    ffmpeg = None
    if payload.get("ffmpeg_path") is not None:
        ffmpeg = discover_local_tool("ffmpeg", _path(payload, "ffmpeg_path"))
        if ffmpeg.executable.name != "ffmpeg":
            raise WorkbenchRuntimeConfigurationError("analysis_ffmpeg_name_invalid")
    raw_providers = payload.get("providers")
    if (
        not isinstance(raw_providers, list)
        or not raw_providers
        or len(raw_providers) > 16
    ):
        raise WorkbenchRuntimeConfigurationError("analysis_providers_invalid")
    providers = tuple(
        _analysis_provider_profile(
            require_object(item, f"analysis_provider_{index}"),
            index=index,
        )
        for index, item in enumerate(raw_providers, start=1)
    )
    stages = tuple(provider.stage for provider in providers)
    if len(stages) != len(set(stages)):
        raise WorkbenchRuntimeConfigurationError("analysis_stages_repeated")
    score, score_license = _analysis_score(payload)
    if AnalysisStage.SCORE_ALIGNMENT in stages and score is None:
        raise WorkbenchRuntimeConfigurationError("score_alignment_requires_score")
    mode, exact, detect_overlap = _diarization_options(payload)
    return AnalysisProfile(
        ffprobe,
        providers,
        mode,
        exact,
        detect_overlap,
        score,
        score_license,
        ffmpeg,
    )


def _analysis_provider_profile(
    payload: Mapping[str, Any], *, index: int
) -> AnalysisProviderProfile:
    required = {
        "adapter_license",
        "adapter_version",
        "analysis_path",
        "model_license",
        "model_path",
        "stage",
    }
    allowed = required | {"parameters", "timeout_seconds"}
    exact_keys(payload, allowed, required)
    try:
        stage = AnalysisStage(_bounded_text(payload, "stage"))
    except ValueError as exc:
        raise WorkbenchRuntimeConfigurationError(
            "analysis_provider_stage_invalid"
        ) from exc
    supported = {
        AnalysisStage.ACTIVITY_SEGMENTATION, AnalysisStage.ANONYMOUS_DIARIZATION,
        AnalysisStage.NOTE_TRANSCRIPTION, AnalysisStage.CONTINUOUS_PITCH,
        AnalysisStage.INSTRUMENT_DETECTION, AnalysisStage.INSTRUMENT_DIARIZATION,
        AnalysisStage.SCORE_ALIGNMENT,
    }
    if stage not in supported:
        raise WorkbenchRuntimeConfigurationError("analysis_provider_stage_invalid")
    parameters = _provider_parameters(payload.get("parameters"))
    if stage in {
        AnalysisStage.ANONYMOUS_DIARIZATION,
        AnalysisStage.NOTE_TRANSCRIPTION,
        AnalysisStage.SCORE_ALIGNMENT,
    } and parameters:
        raise WorkbenchRuntimeConfigurationError("analysis_provider_parameters_invalid")
    model_path = _path(payload, "model_path")
    model_sha, model_size = analysis_artifact_identity(model_path)
    return AnalysisProviderProfile(
        stage=stage,
        tool=discover_local_tool(
            f"analysis-bridge-{index}",
            _path(payload, "analysis_path"),
        ),
        model=LocalAnalysisSource(
            f"model:{stage.value}-{model_sha[:32]}",
            model_path,
            model_sha,
            model_size,
        ),
        adapter_version=_bounded_text(payload, "adapter_version"),
        adapter_license=_bounded_text(payload, "adapter_license"),
        model_license=_bounded_text(payload, "model_license"),
        timeout_seconds=_integer(payload, "timeout_seconds", 3_600),
        parameters=parameters,
    )


def _analysis_score(
    payload: Mapping[str, Any],
) -> tuple[LocalAnalysisSource | None, str | None]:
    score_fields = (
        payload.get("score_path"),
        payload.get("score_id"),
        payload.get("score_license"),
    )
    if any(value is not None for value in score_fields) and not all(
        value is not None for value in score_fields
    ):
        raise WorkbenchRuntimeConfigurationError("score_configuration_incomplete")
    if score_fields[0] is None:
        return None, None
    score_path = _path(payload, "score_path")
    score_sha, score_size = stable_file_identity(score_path)
    return (
        LocalAnalysisSource(
            _bounded_text(payload, "score_id"),
            score_path,
            score_sha,
            score_size,
        ),
        _bounded_text(payload, "score_license"),
    )


def _provider_parameters(value: object) -> Mapping[str, object]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 32:
        raise WorkbenchRuntimeConfigurationError("analysis_provider_parameters_invalid")
    def validate(item: object, depth: int = 0) -> object:
        if depth > 8:
            raise WorkbenchRuntimeConfigurationError(
                "analysis_provider_parameters_invalid"
            )
        if item is None or isinstance(item, (bool, int)):
            return item
        if isinstance(item, float):
            if not math.isfinite(item):
                raise WorkbenchRuntimeConfigurationError(
                    "analysis_provider_parameters_invalid"
                )
            return item
        if isinstance(item, str):
            if len(item) > 4_096 or item.startswith(("/", "~")):
                raise WorkbenchRuntimeConfigurationError(
                    "analysis_provider_parameters_invalid"
                )
            return item
        if isinstance(item, list) and len(item) <= 1_024:
            return [validate(child, depth + 1) for child in item]
        if isinstance(item, dict) and len(item) <= 1_024:
            result: dict[str, object] = {}
            for key, child in item.items():
                if (
                    not isinstance(key, str)
                    or not key
                    or len(key) > 256
                    or "path" in key.casefold()
                    or "media" in key.casefold()
                ):
                    raise WorkbenchRuntimeConfigurationError(
                        f"analysis_provider_parameters_invalid: {str(key)[:80]!r} (names must "
                        "not contain 'path' or 'media')"
                    )
                result[key] = validate(child, depth + 1)
            return result
        raise WorkbenchRuntimeConfigurationError("analysis_provider_parameters_invalid")
    return validate(value)  # type: ignore[return-value]


def _diarization_options(payload: Mapping[str, Any]) -> tuple[str, int | None, bool]:
    mode = _bounded_text(payload, "diarization_mode", "auto")
    if mode not in {"off", "auto", "exact"}:
        raise WorkbenchRuntimeConfigurationError("diarization_mode_invalid")
    exact = payload.get("exact_speaker_count")
    if exact is not None and (
        not isinstance(exact, int)
        or isinstance(exact, bool)
        or not 1 <= exact <= 10
    ):
        raise WorkbenchRuntimeConfigurationError("exact_speaker_count_invalid")
    if (mode == "exact") != (exact is not None):
        raise WorkbenchRuntimeConfigurationError(
            "exact_diarization_configuration_invalid"
        )
    detect_overlap = payload.get("detect_overlap", False)
    if not isinstance(detect_overlap, bool):
        raise WorkbenchRuntimeConfigurationError("detect_overlap_must_be_boolean")
    return mode, exact, detect_overlap


def analysis_parameters(
    profile: AnalysisProfile,
    provider: AnalysisProviderProfile,
) -> dict[str, object]:
    parameters = dict(provider.parameters)
    if provider.stage is AnalysisStage.ANONYMOUS_DIARIZATION:
        parameters.update(
            {
                "detect_overlap": profile.detect_overlap,
                "diarization_mode": profile.diarization_mode,
                "exact_speaker_count": profile.exact_speaker_count,
            }
        )
    if provider.stage is AnalysisStage.SCORE_ALIGNMENT:
        parameters["score_id"] = profile.score.source_id if profile.score else None
    return parameters


def read_private_configuration(path: Path) -> Mapping[str, Any]:
    if not path.is_absolute():
        raise WorkbenchRuntimeConfigurationError("runtime_config_path_must_be_absolute")
    try:
        parent = validated_trusted_path(path.parent, kind="directory")
    except ValueError as exc:
        raise WorkbenchRuntimeConfigurationError(
            f"runtime_config_directory_untrusted: {exc}"
        ) from exc
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(parent / path.name, flags)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            raise WorkbenchRuntimeConfigurationError("runtime_config_unavailable") from exc
        raise WorkbenchRuntimeConfigurationError(
            "runtime_config_must_be_owner_private"
        ) from exc
    try:
        before = os.fstat(descriptor)
        if not _private_runtime_config_stat(before):
            raise WorkbenchRuntimeConfigurationError(
                "runtime_config_must_be_owner_private"
            )
        content = bytearray()
        while len(content) <= MAX_RUNTIME_CONFIG_BYTES:
            chunk = os.read(
                descriptor,
                min(8192, MAX_RUNTIME_CONFIG_BYTES + 1 - len(content)),
            )
            if not chunk:
                break
            content.extend(chunk)
        after = os.fstat(descriptor)
    except OSError as exc:
        raise WorkbenchRuntimeConfigurationError("runtime_config_json_invalid") from exc
    finally:
        os.close(descriptor)
    if len(content) > MAX_RUNTIME_CONFIG_BYTES or executable_stat_identity(
        before
    ) != executable_stat_identity(after):
        raise WorkbenchRuntimeConfigurationError("runtime_config_must_be_owner_private")
    try:
        payload = json.loads(
            bytes(content).decode("utf-8"), object_pairs_hook=_unique_object
        )
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise WorkbenchRuntimeConfigurationError("runtime_config_json_invalid") from exc
    if not isinstance(payload, dict):
        raise WorkbenchRuntimeConfigurationError("runtime_config_must_be_object")
    return payload


def _private_runtime_config_stat(metadata: os.stat_result) -> bool:
    return (
        stat.S_ISREG(metadata.st_mode)
        and is_owner_private(metadata)
        and 0 < metadata.st_size <= MAX_RUNTIME_CONFIG_BYTES
    )


_unique_object = reject_duplicate_keys(
    lambda _key: WorkbenchRuntimeConfigurationError("runtime_config_duplicate_key")
)


def exact_keys(
    payload: Mapping[str, Any],
    allowed: set[str],
    required: set[str],
) -> None:
    problems = [
        f"{label} {', '.join(sorted(keys))[:200]}"
        for label, keys in (
            ("unknown:", set(payload) - allowed),
            ("missing:", required - set(payload)),
        )
        if keys
    ]
    if problems:
        raise WorkbenchRuntimeConfigurationError(
            f"runtime_config_keys_invalid: {'; '.join(problems)}"
        )


def require_object(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise WorkbenchRuntimeConfigurationError(
            f"runtime_config_{label}_must_be_object"
        )
    return value


def _require_filled_in(key: str, value: str) -> None:
    if _PLACEHOLDER in value:
        raise WorkbenchRuntimeConfigurationError(f"runtime_config_placeholder_left: {key}")


def _path(payload: Mapping[str, Any], key: str) -> Path:
    value = payload.get(key)
    if not isinstance(value, str) or not value or "\x00" in value:
        raise WorkbenchRuntimeConfigurationError(f"runtime_config_path_invalid: {key}")
    _require_filled_in(key, value)
    path = Path(value)
    if not path.is_absolute():
        raise WorkbenchRuntimeConfigurationError(
            f"runtime_config_path_must_be_absolute: {key}"
        )
    return path


def _bounded_text(
    payload: Mapping[str, Any],
    key: str,
    default: str | None = None,
) -> str:
    value = payload.get(key, default)
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise WorkbenchRuntimeConfigurationError(f"runtime_config_text_invalid: {key}")
    _require_filled_in(key, value)
    return value.strip()


def _optional_text(payload: Mapping[str, Any], key: str) -> str | None:
    value = payload.get(key)
    return None if value is None else _bounded_text(payload, key)


def _integer(payload: Mapping[str, Any], key: str, default: int) -> int:
    value = payload.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool):
        raise WorkbenchRuntimeConfigurationError(f"runtime_config_integer_invalid: {key}")
    return value
