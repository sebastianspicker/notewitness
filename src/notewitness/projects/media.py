"""Streaming, local-only media ingest for private NoteWitness projects."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
import errno
import fcntl
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat
from typing import Protocol

from notewitness.projects.private_fs import (
    flush_to_disk,
    is_owner_private,
    mode_repair_hint,
    trusted_absolute_path,
)
from notewitness.projects.store import ProjectSnapshot, ProjectStore, ProjectStoreError


_FILE_MODE = 0o600
_CHUNK_SIZE = 1024 * 1024
# 20 GiB accommodates multi-hour, high-bitrate local lesson recordings while
# keeping one ingest transaction bounded against accidental or hostile inputs.
MAX_INGEST_BYTES = 20 * 1024 * 1024 * 1024
_INGEST_FREE_SPACE_MARGIN = 16 * 1024 * 1024
_STAGING_NAME = re.compile(r"\.ingest-\d+-[0-9a-f]{64}\.tmp", re.ASCII)


class MediaIngestError(RuntimeError):
    """A local media item could not be ingested without weakening project safety."""


@dataclass(frozen=True, slots=True)
class MediaMetadata:
    """Optional, probe-supplied descriptive metadata; it is not evidence analysis."""

    kind: str
    duration_us: int | None = None
    stream_count: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or not self.kind.strip():
            raise ValueError("media kind must be a non-empty string")
        for field in ("duration_us", "stream_count"):
            value = getattr(self, field)
            if value is not None and (
                not isinstance(value, int) or isinstance(value, bool) or value < 0
            ):
                raise ValueError(f"{field} must be a non-negative integer or None")


class MediaMetadataProbe(Protocol):
    """Injected metadata boundary; adapters may wrap ffprobe outside this module."""

    def probe(self, source_path: Path) -> MediaMetadata:
        """Return descriptive metadata for the already-explicit local source path."""


@dataclass(frozen=True, slots=True)
class MediaPublication:
    source_id: str
    rights_id: str
    relative_path: str
    sha256: str
    byte_count: int
    metadata: MediaMetadata | None


class MediaPublicationHook(Protocol):
    """Append source-linked records in the same validated project transaction."""

    def __call__(
        self,
        payload: dict[str, object],
        publication: MediaPublication,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class ImportedMedia:
    source_id: str
    rights_id: str
    relative_path: str
    sha256: str
    byte_count: int
    metadata: MediaMetadata | None
    project: ProjectSnapshot


def is_project_media_uri(uri: object, *, nested: bool) -> bool:
    """Whether ``uri`` names a file under the project-owned ``media/`` directory.

    ``nested=False`` accepts only ``media/<name>``; ``nested=True`` also accepts
    deeper paths below ``media/``. The URI is judged on its normalised POSIX
    parts, as every caller resolves it through ``PurePosixPath``.
    """

    if not isinstance(uri, str) or "\\" in uri:
        return False
    relative = PurePosixPath(uri)
    parts = relative.parts
    return bool(
        not relative.is_absolute()
        and parts
        and parts[0] == "media"
        and (nested or len(parts) == 2)
        and all(part not in {"", ".", ".."} for part in parts)
    )


def ingest_media(
    project_root: str | Path,
    source_path: str | Path,
    *,
    rights_id: str | None = None,
    create_restricted_rights: bool = False,
    probe: MediaMetadataProbe | None = None,
    publication_hook: MediaPublicationHook | None = None,
) -> ImportedMedia:
    """Stage one regular local file, then publish evidence under a short lock.

    The caller must either select an existing ``rights_id`` or explicitly opt in
    to a new restricted/local-only rights record.  Media is never uploaded,
    inspected for content, or treated as an automatic annotation here.
    """
    if create_restricted_rights == (rights_id is not None):
        raise MediaIngestError(
            "select an existing rights_id or set create_restricted_rights=True"
        )
    if rights_id is not None and not _valid_id(rights_id):
        raise MediaIngestError("rights_id must be a stable evidence identifier")

    return _ingest_media(
        project_root,
        source_path=Path(source_path),
        source_descriptor=None,
        source_name=Path(source_path).name,
        rights_id=rights_id,
        create_restricted_rights=create_restricted_rights,
        probe=probe,
        publication_hook=publication_hook,
    )


def ingest_open_media(
    project_root: str | Path,
    source_descriptor: int,
    source_name: str,
    *,
    rights_id: str | None = None,
    create_restricted_rights: bool = False,
    probe: MediaMetadataProbe | None = None,
    publication_hook: MediaPublicationHook | None = None,
) -> ImportedMedia:
    """Ingest a caller-pinned regular file without reopening its pathname."""
    if not isinstance(source_descriptor, int) or source_descriptor < 0:
        raise MediaIngestError("source descriptor must be an open regular file")
    return _ingest_media(
        project_root,
        source_path=None,
        source_descriptor=source_descriptor,
        source_name=source_name,
        rights_id=rights_id,
        create_restricted_rights=create_restricted_rights,
        probe=probe,
        publication_hook=publication_hook,
    )


def _ingest_media(
    project_root: str | Path,
    *,
    source_path: Path | None,
    source_descriptor: int | None,
    source_name: str,
    rights_id: str | None,
    create_restricted_rights: bool,
    probe: MediaMetadataProbe | None,
    publication_hook: MediaPublicationHook | None,
) -> ImportedMedia:
    """Implement path and descriptor-backed media ingest through one publish flow."""
    metadata: MediaMetadata | None = None

    store = ProjectStore(project_root)
    destination_name: str | None = None
    try:
        store.load()
        with store._open_root() as root_descriptor:
            media_descriptor = _open_private_media_directory(root_descriptor, store.root)
            try:
                digest, byte_count, destination_name, published = _stream_copy(
                    store,
                    source_path,
                    media_descriptor,
                    source_descriptor=source_descriptor,
                    source_name=source_name,
                )
            finally:
                os.close(media_descriptor)
        try:
            relative_path = f"media/{destination_name}"
            if probe is not None:
                metadata = probe.probe(store.root / relative_path)
                if not isinstance(metadata, MediaMetadata):
                    raise MediaIngestError("metadata probe must return MediaMetadata")
            source_id = f"source:media-{digest[:32]}"
            effective_rights_id = rights_id or f"rights:local-{digest[:32]}"
            publication = MediaPublication(
                source_id,
                effective_rights_id,
                relative_path,
                digest,
                byte_count,
                metadata,
            )

            def publish(payload: dict[str, object]) -> None:
                # Under the project lock: a parallel failed ingest may have removed it.
                if not (store.root / relative_path).is_file():
                    raise MediaIngestError("the copied media file is gone; run the ingest again")
                _append_records(
                    payload,
                    source_id=source_id,
                    rights_id=effective_rights_id,
                    relative_path=relative_path,
                    sha256=digest,
                    create_restricted_rights=create_restricted_rights,
                )
                if publication_hook is not None:
                    publication_hook(payload, publication)

            project = store.mutate(publish)
        except BaseException:
            if published:
                _discard_unrecorded_media(store, destination_name)
            raise
    except (OSError, ProjectStoreError) as exc:
        raise MediaIngestError(str(exc)) from exc

    return ImportedMedia(
        source_id=source_id,
        rights_id=effective_rights_id,
        relative_path=relative_path,
        sha256=digest,
        byte_count=byte_count,
        metadata=metadata,
        project=project,
    )


def _append_records(
    payload: dict[str, object],
    *,
    source_id: str,
    rights_id: str,
    relative_path: str,
    sha256: str,
    create_restricted_rights: bool,
) -> None:
    rights = payload.get("rights")
    sources = payload.get("sources")
    if not isinstance(rights, list) or not isinstance(sources, list):
        raise MediaIngestError("project graph does not contain mutable rights and sources")
    existing_rights = {record.get("id") for record in rights if isinstance(record, dict)}
    existing_sources = {record.get("id") for record in sources if isinstance(record, dict)}
    if source_id in existing_sources:
        raise MediaIngestError("identical media is already recorded in this project")
    if create_restricted_rights:
        if rights_id in existing_rights:
            raise MediaIngestError("restricted rights record already exists")
        rights.append(
            {
                "id": rights_id,
                "access": "restricted",
                "remote_processing": False,
                "model_training": False,
                "retention": "local-project-only",
                "license": "local-restricted",
            }
        )
    elif rights_id not in existing_rights:
        raise MediaIngestError("rights_id does not reference an existing project rights record")
    sources.append(
        {
            "id": source_id,
            "kind": "media",
            "uri": relative_path,
            "sha256": sha256,
            "rights_id": rights_id,
        }
    )


def _open_private_media_directory(root_descriptor: int, root: Path) -> int:
    descriptor = os.open(
        "media", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_descriptor
    )
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISDIR(info.st_mode)
            or not is_owner_private(info)
        ):
            hint = mode_repair_hint(root / "media") if info.st_uid == os.getuid() else root
            raise MediaIngestError(f"project media directory must be owner-private: {hint}")
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _stream_copy(
    store: ProjectStore,
    source_path: Path | None,
    media_descriptor: int,
    *,
    source_descriptor: int | None,
    source_name: str,
) -> tuple[str, int, str, bool]:
    """Copy into ``media/``; the last value says whether this call published the file."""
    if source_descriptor is None:
        if source_path is None:
            raise MediaIngestError("source path or descriptor is required")
        source_descriptor = _open_explicit_regular_file(source_path)
    else:
        source_descriptor = os.dup(source_descriptor)
    destination_descriptor: int | None = None
    destination_name: str | None = None
    staging_name: str | None = None
    linked_destination = False
    try:
        source_info = os.fstat(source_descriptor)
        if not stat.S_ISREG(source_info.st_mode):
            raise MediaIngestError("source descriptor must be a regular file")
        suffix = _safe_suffix(source_name)
        os.lseek(source_descriptor, 0, os.SEEK_SET)
        # The project lock keeps a parallel ingest from removing a staging file
        # between its creation and its own lock.
        with store.locked():
            _remove_stale_staging(media_descriptor)
            _require_ingest_capacity(source_info, media_descriptor)
            # Reserve a stable digest-derived filename only after hash streaming
            # into a private staging file.  The final link remains O_EXCL-safe.
            staging_name = (
                f".ingest-{os.getpid()}-{hashlib.sha256(os.urandom(32)).hexdigest()}.tmp"
            )
            destination_descriptor = os.open(
                staging_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                _FILE_MODE,
                dir_fd=media_descriptor,
            )
            fcntl.flock(destination_descriptor, fcntl.LOCK_EX)
        os.fchmod(destination_descriptor, _FILE_MODE)
        digest, byte_count = _copy_and_hash(
            source_descriptor, destination_descriptor, source_info.st_size
        )
        final_source_info = os.fstat(source_descriptor)
        if not _same_source_snapshot(source_info, final_source_info):
            raise MediaIngestError("source file changed while it was being copied")
        if byte_count <= 0:
            raise MediaIngestError("source media must not be empty")
        flush_to_disk(destination_descriptor)
        destination_name = f"{digest}{suffix}"
        try:
            _link_staged_media(media_descriptor, staging_name, destination_name)
            linked_destination = True
        except MediaIngestError:
            if not _is_adoptable(store, media_descriptor, destination_name, digest):
                raise
        os.unlink(staging_name, dir_fd=media_descriptor)
        staging_name = None
        os.fsync(media_descriptor)
        return digest, byte_count, destination_name, linked_destination
    except BaseException:
        if linked_destination and destination_name is not None:
            _discard_unrecorded_media(store, destination_name)
        raise
    finally:
        # Closing releases the staging lock, so it happens after the name is gone.
        if destination_descriptor is not None:
            os.close(destination_descriptor)
        if staging_name is not None:
            _unlink_if_present(media_descriptor, staging_name)
        os.close(source_descriptor)


def _is_staging_name(name: str) -> bool:
    return _STAGING_NAME.fullmatch(name) is not None


def _remove_stale_staging(media_descriptor: int) -> None:
    """Delete staging copies that no running ingest holds."""
    for name in os.listdir(media_descriptor):
        if _is_staging_name(name):
            # A busy or unreadable leftover must not stop the new ingest.
            with contextlib.suppress(OSError):
                _remove_if_unlocked(media_descriptor, name)


def _remove_if_unlocked(media_descriptor: int, name: str) -> None:
    descriptor = os.open(
        name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=media_descriptor
    )
    try:
        info = os.fstat(descriptor)
        if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid():
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.unlink(name, dir_fd=media_descriptor)
    finally:
        os.close(descriptor)


def _is_adoptable(
    store: ProjectStore, media_descriptor: int, name: str, digest: str
) -> bool:
    """Whether an existing file is this recording, left unrecorded by a crash."""
    try:
        descriptor = os.open(
            name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=media_descriptor
        )
    except OSError:
        return False
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or not is_owner_private(info):
            return False
        existing = hashlib.sha256()
        while chunk := os.read(descriptor, _CHUNK_SIZE):
            existing.update(chunk)
    finally:
        os.close(descriptor)
    return existing.hexdigest() == digest and not _is_recorded(store, name)


def _is_recorded(store: ProjectStore, name: str) -> bool:
    return any(
        isinstance(source, dict) and source.get("uri") == f"media/{name}"
        for source in store.load().payload["sources"]
    )


def _discard_unrecorded_media(store: ProjectStore, name: str) -> None:
    """Delete a file this ingest published, unless the project may refer to it."""
    # When the project cannot be reloaded, keeping the file is the safe choice.
    with (
        contextlib.suppress(OSError, ProjectStoreError, MediaIngestError),
        store.locked(),
        store._open_root() as root_descriptor,
    ):
        if not _is_recorded(store, name):
            _unlink_new_media(root_descriptor, store.root, name)


def _require_ingest_capacity(source_info: os.stat_result, media_descriptor: int) -> None:
    if source_info.st_size > MAX_INGEST_BYTES:
        raise MediaIngestError(f"source media exceeds {MAX_INGEST_BYTES} bytes")
    filesystem = os.fstatvfs(media_descriptor)
    available_bytes = filesystem.f_bavail * filesystem.f_frsize
    if source_info.st_size + _INGEST_FREE_SPACE_MARGIN > available_bytes:
        raise MediaIngestError("project storage has insufficient space for media ingest")


def _copy_and_hash(
    source_descriptor: int, destination_descriptor: int, maximum_bytes: int
) -> tuple[str, int]:
    digest = hashlib.sha256()
    byte_count = 0
    while chunk := os.read(source_descriptor, _CHUNK_SIZE):
        if byte_count + len(chunk) > maximum_bytes:
            raise MediaIngestError("source file grew while it was being copied")
        digest.update(chunk)
        byte_count += len(chunk)
        _write_all(destination_descriptor, chunk)
    return digest.hexdigest(), byte_count


def _write_all(descriptor: int, data: bytes) -> None:
    offset = 0
    while offset < len(data):
        offset += os.write(descriptor, data[offset:])


def _link_staged_media(media_descriptor: int, staging_name: str, destination_name: str) -> None:
    try:
        os.link(
            staging_name,
            destination_name,
            src_dir_fd=media_descriptor,
            dst_dir_fd=media_descriptor,
            follow_symlinks=False,
        )
    except FileExistsError as exc:
        raise MediaIngestError(
            "a media file with this stable destination already exists"
        ) from exc


def _unlink_if_present(directory_descriptor: int, name: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(name, dir_fd=directory_descriptor)


def _open_explicit_regular_file(source: Path) -> int:
    absolute = trusted_absolute_path(source)
    if absolute == Path(os.path.sep):
        raise MediaIngestError("source path must be a regular file")
    directory = os.open(os.path.sep, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in absolute.parts[1:-1]:
            child = os.open(
                component,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=directory,
            )
            os.close(directory)
            directory = child
        descriptor = os.open(
            absolute.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory
        )
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            os.close(descriptor)
            raise MediaIngestError("source path must be a regular file")
        return descriptor
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            raise MediaIngestError(f"file not found: {absolute}") from exc
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise MediaIngestError("source path must not contain symlinks") from exc
        raise
    finally:
        os.close(directory)


def _same_source_snapshot(before: os.stat_result, after: os.stat_result) -> bool:
    return (
        before.st_dev == after.st_dev
        and before.st_ino == after.st_ino
        and before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
        and before.st_ctime_ns == after.st_ctime_ns
    )


def _unlink_new_media(root_descriptor: int, root: Path, name: str) -> None:
    descriptor = _open_private_media_directory(root_descriptor, root)
    try:
        os.unlink(name, dir_fd=descriptor)
        os.fsync(descriptor)
    except FileNotFoundError:
        pass
    finally:
        os.close(descriptor)


def _safe_suffix(name: str) -> str:
    suffix = Path(name).suffix.lower()
    if len(suffix) > 16 or any(
        character not in ".abcdefghijklmnopqrstuvwxyz0123456789" for character in suffix
    ):
        return ""
    return suffix


def _valid_id(value: str) -> bool:
    return bool(value) and value[0].isalpha() and all(
        character.isalnum() or character in "._:-" for character in value
    )
