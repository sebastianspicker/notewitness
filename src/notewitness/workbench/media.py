"""Safe local-media HTTP handlers and container validation for the workbench."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import asdict
import hashlib
from http import HTTPStatus
import os
from pathlib import Path
import secrets
import stat
from typing import Any, BinaryIO
import unicodedata
from urllib.parse import unquote

from notewitness.core.strict_json import is_sha256_hex
from notewitness.lessons.capture import capture_publication_hook
from notewitness.projects.media import (
    MAX_INGEST_BYTES,
    ImportedMedia,
    ingest_open_media,
)
from notewitness.projects.private_fs import (
    PrivateDirectory,
    PrivatePathError,
    content_stat_identity,
    is_owner_private,
    private_directory,
)
from notewitness.projects.store import ProjectStore

from .protocol import RequestError, required_header
from .snapshot import resolve_media_source


MAX_CAPTURE_BYTES = 512 * 1024 * 1024
_STREAM_CHUNK_BYTES = 1024 * 1024
_CAPTURE_SUFFIXES = {
    "audio/mp4": ".m4a", "audio/ogg": ".ogg", "audio/wav": ".wav",
    "audio/webm": ".webm", "video/mp4": ".mp4", "video/webm": ".webm",
}
_IMPORT_SUFFIXES = {
    "audio/aac": ".aac", "audio/aiff": ".aiff", "audio/flac": ".flac",
    "audio/mp3": ".mp3", "audio/mp4": ".m4a", "audio/mpeg": ".mp3",
    "audio/ogg": ".ogg", "audio/wav": ".wav", "audio/webm": ".webm",
    "audio/x-aiff": ".aiff", "audio/x-caf": ".caf", "audio/x-flac": ".flac",
    "audio/x-m4a": ".m4a", "audio/x-pn-wav": ".wav", "audio/x-wav": ".wav",
    "audio/vnd.wave": ".wav", "video/mp4": ".mp4", "video/webm": ".webm",
}
# Fixed, because the system's own table calls .m4a a type that browsers reject.
_PLAYBACK_TYPES = {
    ".aac": "audio/aac", ".aif": "audio/aiff", ".aiff": "audio/aiff",
    ".caf": "audio/x-caf", ".flac": "audio/flac", ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg", ".mp4": "video/mp4", ".ogg": "audio/ogg",
    ".wav": "audio/wav", ".webm": "video/webm",
}
_UPLOAD_SPACE_MARGIN = 32 * 1024 * 1024
_IMPORT_NAME_SUFFIXES = frozenset(_IMPORT_SUFFIXES.values())


class WorkbenchMediaMixin:
    """Handlers that open, stream, and ingest private local media safely."""

    def _media(self, source_id: str, *, send_body: bool) -> None:
        _, source, relative = resolve_media_source(
            str(self.server.project_root), source_id, snapshot=self.server.project_snapshot()
        )
        if len(relative.parts) != 2 or relative.parts[0] != "media":
            raise RequestError("Media path is not an ingested source.")
        directory_descriptor = os.open(
            self.server.project_root / "media", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        )
        descriptor: int | None = None
        try:
            descriptor = os.open(
                relative.parts[1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_descriptor
            )
            metadata = os.fstat(descriptor)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or not is_owner_private(metadata)
            ):
                raise RequestError("Media must be an owner-private regular file.")
            _require_verified_media(
                self.server, source_id, descriptor, metadata, source.get("sha256")
            )
            size = metadata.st_size
            selected = _parse_range(self.headers.get("Range"), size)
            if selected is None:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self._security_headers()
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                if self.close_connection:
                    self.send_header("Connection", "close")
                self.end_headers()
                return
            start, end, partial = selected
            length = end - start + 1
            content_type = _PLAYBACK_TYPES.get(relative.suffix.lower(), "application/octet-stream")
            self.send_response(HTTPStatus.PARTIAL_CONTENT if partial else HTTPStatus.OK)
            self._security_headers()
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(length))
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if send_body:
                self._send_media_body(descriptor, start, length)
        finally:
            if descriptor is not None:
                os.close(descriptor)
            os.close(directory_descriptor)

    def _send_media_body(self, descriptor: int, start: int, length: int) -> None:
        # The headers are out: an error can only end the connection, because an
        # error document would land in the middle of the audio.
        try:
            os.lseek(descriptor, start, os.SEEK_SET)
            while length:
                chunk = os.read(descriptor, min(_STREAM_CHUNK_BYTES, length))
                if not chunk:
                    break
                self.wfile.write(chunk)
                length -= len(chunk)
        except OSError:
            pass
        if length:
            self.close_connection = True

    def _capture(self) -> None:
        length = self._content_length(MAX_CAPTURE_BYTES)
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip()
        suffix = _CAPTURE_SUFFIXES.get(content_type)
        if suffix is None:
            raise RequestError("Capture media type is unsupported.")
        encoded_capture_name = self.headers.get("X-Capture-Name", "Browser recording")
        try:
            capture_name = unquote(encoded_capture_name, errors="strict")
        except (UnicodeError, ValueError) as exc:
            raise RequestError("Capture name is invalid.") from exc
        if (
            not capture_name.strip()
            or len(capture_name) > 255
            or any(unicodedata.category(character) == "Cc" for character in capture_name)
        ):
            raise RequestError("Capture name must be bounded non-empty text.")
        author_id = required_header(self.headers, "X-Capture-Author", 256)
        started_at = required_header(self.headers, "X-Capture-Started-At", 64)
        duration_raw = required_header(self.headers, "X-Capture-Duration-Ms", 16)
        try:
            duration_ms = int(duration_raw)
        except ValueError as exc:
            raise RequestError("Capture duration must be an integer.") from exc
        publication_hook = capture_publication_hook(
            author_id=author_id,
            capture_name=capture_name,
            content_type=content_type,
            started_at=started_at,
            duration_ms=duration_ms,
        )
        imported = self._stage_and_ingest(
            "capture",
            suffix,
            length,
            lambda descriptor: _validate_capture_container(descriptor, content_type),
            publication_hook=publication_hook,
        )
        self._json(
            HTTPStatus.CREATED,
            {
                "byte_count": imported.byte_count,
                "name": capture_name.strip(),
                "network_used": False,
                "project_sha256": imported.project.sha256,
                "relative_path": imported.relative_path,
                "sha256": imported.sha256,
                "source_id": imported.source_id,
            },
        )

    def _import_media(self) -> None:
        length = self._content_length(MAX_INGEST_BYTES)
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip()
        encoded_name = required_header(self.headers, "X-Media-Name", 768)
        try:
            media_name = unquote(encoded_name, errors="strict")
        except (UnicodeError, ValueError) as exc:
            raise RequestError("Imported media name is invalid.") from exc
        suffix = _safe_import_suffix(content_type, media_name)
        probe_factory = getattr(self.server.processing.executor, "ingest_probe", None)
        imported = self._stage_and_ingest(
            "import",
            suffix,
            length,
            lambda descriptor: _validate_import_container(descriptor, suffix),
            probe=probe_factory() if callable(probe_factory) else None,
        )
        self._json(
            HTTPStatus.CREATED,
            {
                "byte_count": imported.byte_count,
                "metadata": asdict(imported.metadata) if imported.metadata else None,
                "name": media_name,
                "network_used": False,
                "project_sha256": imported.project.sha256,
                "sha256": imported.sha256,
                "source_id": imported.source_id,
            },
        )

    def _stage_and_ingest(
        self,
        kind: str,
        suffix: str,
        length: int,
        validate: Callable[[int], None],
        **ingest_options: Any,
    ) -> ImportedMedia:
        """Stream the request body into private staging, validate it, then ingest it."""
        runs = ProjectStore(self.server.project_root).ensure_private_directory("runs")
        filesystem = os.statvfs(runs)
        # The upload is staged first and then copied into media/.
        if filesystem.f_bavail * filesystem.f_frsize < 2 * length + _UPLOAD_SPACE_MARGIN:
            raise RequestError(
                "There is not enough free disk space for this recording. "
                f"It needs {(2 * length + _UPLOAD_SPACE_MARGIN) // 1_000_000 + 1} MB while it is saved."
            )
        staging_name = f"{kind}-{secrets.token_hex(16)}{suffix}"
        descriptor: int | None = None
        try:
            with private_directory(runs) as staging_directory:
                descriptor = staging_directory.open_file(
                    staging_name, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600
                )
                try:
                    _stream_request(
                        self.rfile, descriptor, length, self.server.stopping.is_set
                    )
                    os.fsync(descriptor)
                    validate(descriptor)
                    imported = ingest_open_media(
                        self.server.project_root,
                        descriptor,
                        staging_name,
                        create_restricted_rights=True,
                        **ingest_options,
                    )
                    os.close(descriptor)
                    descriptor = None
                    staging_directory.unlink(staging_name)
                except BaseException:
                    _discard_staging(staging_directory, descriptor, staging_name)
                    descriptor = None
                    raise
        except PrivatePathError as exc:
            raise RequestError(
                f"{kind.capitalize()} staging directory changed during import."
            ) from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
        return imported


def _discard_staging(directory: PrivateDirectory, descriptor: int | None, name: str) -> None:
    """Best-effort removal of a rejected staging file without masking the failure."""
    if descriptor is not None:
        with contextlib.suppress(OSError):
            os.close(descriptor)
    with contextlib.suppress(OSError, PrivatePathError):
        directory.unlink(name)


def _parse_range(value: str | None, size: int) -> tuple[int, int, bool] | None:
    if size <= 0:
        return None
    if value is None:
        return 0, size - 1, False
    if not value.startswith("bytes=") or "," in value:
        return None
    raw_start, separator, raw_end = value[6:].partition("-")
    if not separator:
        return None
    try:
        if raw_start:
            start = int(raw_start)
            end = int(raw_end) if raw_end else size - 1
            if start < 0 or end < start or start >= size:
                return None
            return start, min(end, size - 1), True
        suffix = int(raw_end)
        if suffix <= 0:
            return None
        return max(0, size - suffix), size - 1, True
    except ValueError:
        return None


def _stream_request(
    source: BinaryIO, descriptor: int, length: int, stopping: Callable[[], bool]
) -> None:
    remaining = length
    while remaining:
        if stopping():
            raise RequestError("The workbench is closing; the recording was not saved.")
        chunk = source.read(min(_STREAM_CHUNK_BYTES, remaining))
        if not chunk:
            raise RequestError("Capture ended before Content-Length.")
        offset = 0
        while offset < len(chunk):
            offset += os.write(descriptor, chunk[offset:])
        remaining -= len(chunk)


def _require_verified_media(
    server: Any, source_id: str, descriptor: int, metadata: os.stat_result, expected_sha256: object
) -> None:
    if not is_sha256_hex(expected_sha256):
        raise RequestError("Media source checksum is invalid.")
    identity = content_stat_identity(metadata)
    with server.media_verification_lock:
        if server.media_verifications.get(source_id) == (identity, expected_sha256):
            return
        digest = hashlib.sha256()
        offset = 0
        while offset < metadata.st_size:
            chunk = os.pread(descriptor, min(_STREAM_CHUNK_BYTES, metadata.st_size - offset), offset)
            if not chunk:
                raise RequestError("Media changed during checksum verification.")
            digest.update(chunk)
            offset += len(chunk)
        if content_stat_identity(os.fstat(descriptor)) != identity:
            raise RequestError("Media changed during checksum verification.")
        if digest.hexdigest() != expected_sha256:
            raise RequestError("Media checksum no longer matches its source record.")
        server.media_verifications[source_id] = (identity, expected_sha256)


def _validate_capture_container(descriptor: int, content_type: str) -> None:
    header = _read_header(descriptor, "Capture could not be validated safely.")
    valid = {
        "audio/ogg": header.startswith(b"OggS"),
        "audio/wav": len(header) >= 12 and header.startswith(b"RIFF") and header[8:12] == b"WAVE",
        "audio/webm": header.startswith(b"\x1a\x45\xdf\xa3"),
        "video/webm": header.startswith(b"\x1a\x45\xdf\xa3"),
        "audio/mp4": _is_mp4_header(header),
        "video/mp4": _is_mp4_header(header),
    }.get(content_type, False)
    if not valid:
        raise RequestError("Capture bytes do not match the declared media container.")


def _safe_import_suffix(content_type: str, media_name: str) -> str:
    if (
        not media_name.strip()
        or len(media_name) > 255
        or any(character in media_name for character in ("/", "\\", "\x00", "\r", "\n"))
    ):
        raise RequestError("Imported media name must be bounded plain text.")
    suffix = _IMPORT_SUFFIXES.get(content_type)
    name_suffix = Path(media_name).suffix.lower()
    if suffix is None and content_type == "application/octet-stream":
        suffix = name_suffix if name_suffix in _IMPORT_NAME_SUFFIXES else None
    if suffix is None:
        raise RequestError("Imported media type is unsupported.")
    if name_suffix in _IMPORT_NAME_SUFFIXES and not _compatible_suffixes(suffix, name_suffix):
        raise RequestError("Imported media name and declared type disagree.")
    return suffix


def _compatible_suffixes(declared: str, named: str) -> bool:
    families = (
        frozenset({".aif", ".aiff"}), frozenset({".m4a", ".mp4"}), frozenset({".wav"}),
        frozenset({".webm"}), frozenset({".ogg"}), frozenset({".flac"}),
        frozenset({".mp3"}), frozenset({".aac"}), frozenset({".caf"}),
    )
    return any(declared in family and named in family for family in families)


def _validate_import_container(descriptor: int, suffix: str) -> None:
    header = _read_header(descriptor, "Imported media could not be validated safely.")
    checks = {
        ".aac": len(header) >= 2 and header[0] == 0xFF and header[1] & 0xF6 == 0xF0,
        ".aiff": len(header) >= 12 and header.startswith(b"FORM") and header[8:12] in {b"AIFF", b"AIFC"},
        ".caf": header.startswith(b"caff"), ".flac": header.startswith(b"fLaC"),
        ".m4a": _is_mp4_header(header), ".mp4": _is_mp4_header(header),
        ".mp3": header.startswith(b"ID3") or (len(header) >= 2 and header[0] == 0xFF and header[1] & 0xE0 == 0xE0),
        ".ogg": header.startswith(b"OggS"),
        ".wav": len(header) >= 12 and header.startswith(b"RIFF") and header[8:12] == b"WAVE",
        ".webm": header.startswith(b"\x1a\x45\xdf\xa3"),
    }
    if not checks.get(suffix, False):
        raise RequestError("Imported bytes do not match the selected media container.")


def _read_header(descriptor: int, error: str) -> bytes:
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError("staging file is not regular")
        return os.pread(descriptor, min(64, metadata.st_size), 0)
    except OSError as exc:
        raise RequestError(error) from exc


def _is_mp4_header(header: bytes) -> bool:
    if len(header) < 12 or header[4:8] != b"ftyp":
        return False
    box_size = int.from_bytes(header[:4], "big")
    return box_size in {0, 1} or 8 <= box_size <= len(header)
