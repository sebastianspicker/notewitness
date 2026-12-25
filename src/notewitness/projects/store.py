"""Private, atomic persistence for one local NoteWitness project."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Any
from uuid import uuid4

from notewitness.core.evidence.graph import (
    MAX_PROJECT_BYTES,
    EvidenceGraph,
    EvidenceGraphError,
)
from notewitness.core.strict_json import is_sha256_hex, reject_duplicate_keys
from notewitness.projects.document import finite_float, reject_nonstandard_number
from notewitness.projects.private_fs import (
    flush_to_disk,
    mode_repair_hint,
    open_directory_no_follow,
    trusted_absolute_path,
)


_DIRECTORY_MODE = 0o700
_FILE_MODE = 0o600
_PROJECT_NAME = "project.json"
_LOCK_NAME = ".project.lock"
# Machine imports leave this much free so that review decisions can still be saved.
REVIEW_RESERVE_BYTES = MAX_PROJECT_BYTES // 10


class ProjectStoreError(RuntimeError):
    """A project document cannot be accessed safely."""


class ProjectNearlyFullError(ProjectStoreError):
    """A machine import would use the space kept for review decisions."""


class ProjectConflictError(ProjectStoreError):
    """The caller attempted to update an unexpected document version."""


@dataclass(frozen=True, slots=True)
class ProjectSnapshot:
    """One validated project document and the digest of its on-disk bytes."""

    payload: dict[str, Any]
    sha256: str


Mutation = Callable[[dict[str, Any]], None]


class ProjectStore:
    """Owner-private project storage accepting its root or ``project.json``."""

    def __init__(self, project_root: str | Path) -> None:
        target = Path(project_root)
        if target.name == _PROJECT_NAME:
            target = target.parent
        self.root = trusted_absolute_path(target)

    def load(self) -> ProjectSnapshot:
        """Load and validate the current project document without mutating it."""
        with self._open_root() as root_descriptor:
            return self._load_from(root_descriptor)

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Hold the project-local advisory writer lock for a short transaction."""
        with self._open_root() as root_descriptor:
            descriptor = _open_lock(root_descriptor)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
                os.close(descriptor)

    def mutate(
        self,
        mutation: Mutation,
        *,
        expected_sha256: str | None = None,
        reserve_bytes: int = 0,
    ) -> ProjectSnapshot:
        """Validate and atomically publish a mutation, optionally compare-and-swap."""
        if expected_sha256 is not None and not is_sha256_hex(expected_sha256):
            raise ProjectConflictError("expected_sha256 must be a lowercase SHA-256 digest")
        with self.locked(), self._open_root() as root_descriptor:
            return self._mutate_from(
                root_descriptor, mutation, expected_sha256, reserve_bytes
            )

    def ensure_private_directory(self, name: str) -> Path:
        """Create or verify one allowlisted owner-private runtime directory."""

        if name not in {"exports", "runs"}:
            raise ProjectStoreError("runtime directory name is not allowlisted")
        with self.locked(), self._open_root() as root_descriptor:
            with suppress(FileExistsError):
                os.mkdir(name, _DIRECTORY_MODE, dir_fd=root_descriptor)
            descriptor = os.open(
                name,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=root_descriptor,
            )
            try:
                _require_private_directory(descriptor, self.root / name)
                os.fchmod(descriptor, _DIRECTORY_MODE)
            finally:
                os.close(descriptor)
        return self.root / name

    @contextmanager
    def _open_root(self) -> Iterator[int]:
        descriptor = _open_existing_private_directory(self.root)
        try:
            yield descriptor
        finally:
            os.close(descriptor)

    @staticmethod
    def _load_from(root_descriptor: int) -> ProjectSnapshot:
        raw = _read_private_regular_file(root_descriptor, _PROJECT_NAME)
        payload = _parse_payload(raw)
        _validate_payload(payload)
        return ProjectSnapshot(payload, hashlib.sha256(raw).hexdigest())

    @staticmethod
    def _mutate_from(
        root_descriptor: int,
        mutation: Mutation,
        expected_sha256: str | None,
        reserve_bytes: int,
    ) -> ProjectSnapshot:
        """Mutate while the caller owns ``locked()``."""
        before = ProjectStore._load_from(root_descriptor)
        if expected_sha256 is not None and before.sha256 != expected_sha256:
            raise ProjectConflictError("project document changed before mutation")
        candidate = before.payload
        outcome = mutation(candidate)
        if outcome is not None:
            raise ProjectStoreError("mutation must update its payload in place and return None")
        _validate_payload(candidate)
        raw = _serialize(candidate)
        if reserve_bytes:
            _require_free_reserve(root_descriptor, raw, MAX_PROJECT_BYTES - reserve_bytes)
        if len(raw) > MAX_PROJECT_BYTES:
            raise ProjectStoreError(f"project document exceeds {MAX_PROJECT_BYTES} bytes")
        _replace_private_file(root_descriptor, _PROJECT_NAME, raw)
        return ProjectSnapshot(candidate, hashlib.sha256(raw).hexdigest())


def _require_free_reserve(root_descriptor: int, raw: bytes, limit: int) -> None:
    if len(raw) <= limit:
        return
    # A repeated import that adds nothing stays possible in a nearly full project.
    current = _parse_payload(_read_private_regular_file(root_descriptor, _PROJECT_NAME))
    if len(raw) > len(_serialize(current)):
        raise ProjectNearlyFullError(
            "the project file is nearly full: this import needs "
            f"{len(raw) - limit} more bytes than are free, and the rest is kept for "
            "review decisions. Start a new project for further recordings."
        )


def _open_existing_private_directory(directory: Path) -> int:
    if directory == Path(os.path.sep):
        raise ProjectStoreError("project root must not be the filesystem root")
    descriptor: int | None = None
    try:
        descriptor = open_directory_no_follow(directory)
        _require_private_directory(descriptor, directory)
        return descriptor
    except OSError as exc:
        if descriptor is not None:
            os.close(descriptor)
        if exc.errno in {errno.ELOOP, errno.ENOTDIR, errno.ENOENT}:
            raise ProjectStoreError(
                f"project root must be an existing non-symlink directory: {directory}"
            ) from exc
        raise
    except BaseException:
        if descriptor is not None:
            os.close(descriptor)
        raise


def _require_private_directory(descriptor: int, label: Path) -> None:
    metadata = os.fstat(descriptor)
    if not stat.S_ISDIR(metadata.st_mode):
        raise ProjectStoreError(f"project root is not a directory: {label}")
    if metadata.st_uid != os.getuid():
        raise ProjectStoreError("project root must be owned by the current user")
    if stat.S_IMODE(metadata.st_mode) & 0o077:
        raise ProjectStoreError(
            f"project directory must deny group and other access: {mode_repair_hint(label)}"
        )


def _read_private_regular_file(directory_descriptor: int, name: str) -> bytes:
    descriptor: int | None = None
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_descriptor)
        metadata = os.fstat(descriptor)
        _require_private_regular(metadata, name)
        chunks: list[bytes] = []
        remaining = MAX_PROJECT_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(64 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        if len(raw) > MAX_PROJECT_BYTES:
            raise ProjectStoreError(f"project document exceeds {MAX_PROJECT_BYTES} bytes")
        return raw
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOENT, errno.ENOTDIR}:
            raise ProjectStoreError(
                f"project document is not a safe regular file: {name}"
            ) from exc
        raise
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _require_private_regular(metadata: os.stat_result, name: str) -> None:
    if not stat.S_ISREG(metadata.st_mode):
        raise ProjectStoreError(f"project path is not a regular file: {name}")
    if metadata.st_uid != os.getuid():
        raise ProjectStoreError(f"project file must be owned by the current user: {name}")
    if stat.S_IMODE(metadata.st_mode) & 0o077:
        raise ProjectStoreError(f"project file must deny group and other access: {name}")


_no_duplicates = reject_duplicate_keys(lambda key: ValueError(f"duplicate object key {key!r}"))


def _parse_payload(raw: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_duplicates,
            parse_constant=reject_nonstandard_number,
            parse_float=finite_float,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise ProjectStoreError(f"project document contains invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ProjectStoreError("project document must be a JSON object")
    return payload


def _validate_payload(payload: Mapping[str, Any]) -> None:
    try:
        EvidenceGraph(payload).require_valid()
    except EvidenceGraphError as exc:
        raise ProjectStoreError(f"project graph is invalid: {exc}") from exc


def _serialize(payload: Mapping[str, Any]) -> bytes:
    try:
        return (
            json.dumps(
                payload,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProjectStoreError(f"project mutation is not JSON serializable: {exc}") from exc


def _replace_private_file(directory_descriptor: int, name: str, raw: bytes) -> None:
    existing = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
    _require_private_regular(existing, name)
    temporary = f".{name}.{uuid4().hex}.tmp"
    descriptor: int | None = None
    try:
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            _FILE_MODE,
            dir_fd=directory_descriptor,
        )
        os.fchmod(descriptor, _FILE_MODE)
        offset = 0
        while offset < len(raw):
            offset += os.write(descriptor, raw[offset:])
        flush_to_disk(descriptor)
        os.close(descriptor)
        descriptor = None
        os.replace(
            temporary,
            name,
            src_dir_fd=directory_descriptor,
            dst_dir_fd=directory_descriptor,
        )
        os.fsync(directory_descriptor)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory_descriptor)


def _open_lock(directory_descriptor: int) -> int:
    descriptor = os.open(
        _LOCK_NAME,
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
        _FILE_MODE,
        dir_fd=directory_descriptor,
    )
    try:
        _require_private_regular(os.fstat(descriptor), _LOCK_NAME)
        os.fchmod(descriptor, _FILE_MODE)
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise
