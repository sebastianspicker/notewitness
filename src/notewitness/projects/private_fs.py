"""Owner-private filesystem primitives: pinned directories and no-follow walks."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
import ctypes
import errno
import fcntl
import os
from pathlib import Path
import shlex
import stat
import sys
from typing import Self
from uuid import uuid4


class PrivatePathError(RuntimeError):
    """A private directory was replaced, linked, or no longer owner-private."""


_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def open_private_directory(
    path: str | Path, *, require_trusted_ancestors: bool = False
) -> PrivateDirectory:
    """Pin an existing private directory and retain its no-follow descriptor."""
    absolute = trusted_absolute_path(Path(path))
    descriptor = _open_existing_private_directory(
        absolute, require_trusted_ancestors=require_trusted_ancestors
    )
    try:
        metadata = os.fstat(descriptor)
        _require_private_directory(metadata, absolute)
        return PrivateDirectory(
            absolute,
            descriptor,
            metadata.st_dev,
            metadata.st_ino,
            require_trusted_ancestors=require_trusted_ancestors,
        )
    except BaseException:
        os.close(descriptor)
        raise


class PrivateDirectory:
    """A directory FD whose pathname must continue to identify the same directory."""

    def __init__(
        self,
        path: Path,
        descriptor: int,
        device: int,
        inode: int,
        *,
        require_trusted_ancestors: bool = False,
    ) -> None:
        self.path = path
        self._descriptor = descriptor
        self._identity = (device, inode)
        self._require_trusted_ancestors = require_trusted_ancestors

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def descriptor(self) -> int:
        self.require_current()
        return self._descriptor

    @property
    def identity(self) -> tuple[int, int]:
        return self._identity

    def close(self) -> None:
        if self._descriptor >= 0:
            os.close(self._descriptor)
            self._descriptor = -1

    def require_current(self) -> None:
        """Fail closed if the public path no longer resolves to this pinned FD."""
        if self._descriptor < 0:
            raise PrivatePathError("private directory capability is closed")
        metadata = os.fstat(self._descriptor)
        _require_private_directory(metadata, self.path)
        if (metadata.st_dev, metadata.st_ino) != self._identity:
            raise PrivatePathError("private directory identity changed")
        current = _open_existing_private_directory(
            self.path,
            require_trusted_ancestors=self._require_trusted_ancestors,
        )
        try:
            current_metadata = os.fstat(current)
            _require_private_directory(current_metadata, self.path)
            if (current_metadata.st_dev, current_metadata.st_ino) != self._identity:
                raise PrivatePathError("private directory identity changed")
        finally:
            os.close(current)

    def open_file(self, name: str, flags: int, mode: int = 0o600) -> int:
        """Open one flat child through the pinned directory without following links."""
        _flat_name(name)
        self.require_current()
        descriptor: int | None = None
        try:
            descriptor = os.open(name, flags | os.O_NOFOLLOW, mode, dir_fd=self._descriptor)
            self.require_current()
            return descriptor
        except BaseException:
            if descriptor is not None:
                os.close(descriptor)
            raise

    def stat(self, name: str) -> os.stat_result:
        _flat_name(name)
        self.require_current()
        result = os.stat(name, dir_fd=self._descriptor, follow_symlinks=False)
        self.require_current()
        return result

    def unlink(self, name: str) -> None:
        _flat_name(name)
        self.require_current()
        os.unlink(name, dir_fd=self._descriptor)
        self.require_current()


@contextmanager
def private_directory(
    path: str | Path, *, require_trusted_ancestors: bool = False
) -> Iterator[PrivateDirectory]:
    capability = open_private_directory(
        path, require_trusted_ancestors=require_trusted_ancestors
    )
    try:
        yield capability
    finally:
        capability.close()


def is_owner_private(metadata: os.stat_result) -> bool:
    """Whether the current user owns the file and group/other have no access."""
    return metadata.st_uid == os.getuid() and not stat.S_IMODE(metadata.st_mode) & 0o077


def write_new_private_file(directory_descriptor: int, name: str, contents: bytes) -> None:
    """Atomically publish a new 0600 file; raise FileExistsError rather than replace a path."""
    temporary_name = f".{name}.{uuid4().hex}.tmp"
    descriptor: int | None = None
    try:
        descriptor = os.open(
            temporary_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory_descriptor,
        )
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as temporary_file:
            descriptor = None
            temporary_file.write(contents)
            temporary_file.flush()
            flush_to_disk(temporary_file.fileno())
        os.link(
            temporary_name,
            name,
            src_dir_fd=directory_descriptor,
            dst_dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        os.unlink(temporary_name, dir_fd=directory_descriptor)
        os.fsync(directory_descriptor)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        with suppress(FileNotFoundError):
            os.unlink(temporary_name, dir_fd=directory_descriptor)


def flush_to_disk(descriptor: int) -> None:
    """Flush one file through the drive's cache where the system allows it."""
    # On macOS fsync leaves the data in the drive's cache; see fsync(2).
    command = getattr(fcntl, "F_FULLFSYNC", None)
    if command is not None:
        try:
            fcntl.fcntl(descriptor, command)
            return
        except OSError:
            pass  # Some filesystems do not support it.
    os.fsync(descriptor)


def mode_repair_hint(path: Path) -> str:
    """Say how to make one of the user's own directories private again."""
    return f"{path} needs mode 0700. Run: chmod 700 {shlex.quote(str(path))}"


def require_private_regular(metadata: os.stat_result, label: str) -> None:
    if not stat.S_ISREG(metadata.st_mode):
        raise PrivatePathError(f"private path is not a regular file: {label}")
    if not is_owner_private(metadata):
        raise PrivatePathError(f"private file is not owner-private: {label}")


def _flat_name(name: str) -> None:
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        raise PrivatePathError("private child name must be a flat filename")


def trusted_absolute_path(path: str | Path) -> Path:
    """Return a lexical absolute path, allowing only macOS's system ``/var`` alias."""
    absolute = Path(os.path.abspath(os.fspath(path)))
    var = Path("/var")
    private_var = Path("/private/var")
    # macOS exposes /var as this OS-owned alias. Normalize it before opening
    # from / so every user-controlled component is still opened no-follow.
    if (
        (absolute == var or var in absolute.parents)
        and var.is_symlink()
        and Path(os.path.realpath(var)) == private_var
    ):
        return private_var / absolute.relative_to(var)
    return absolute


def open_directory_no_follow(
    path: Path, *, require_trusted_ancestors: bool = False
) -> int:
    """Walk an absolute path from ``/`` without following any symlink component.

    Returns the final directory descriptor; walk failures propagate as ``OSError``
    so each caller keeps its own error vocabulary.
    """
    if not path.is_absolute():
        raise ValueError("no-follow directory walk requires an absolute path")
    descriptor = os.open(os.path.sep, _DIRECTORY_FLAGS)
    try:
        for component in path.parts[1:]:
            parent_metadata = os.fstat(descriptor)
            if require_trusted_ancestors:
                _require_no_extended_acl(descriptor, component)
            child = os.open(component, _DIRECTORY_FLAGS, dir_fd=descriptor)
            try:
                if require_trusted_ancestors:
                    _require_trusted_ancestor(
                        parent_metadata, os.fstat(child), component
                    )
            except BaseException:
                os.close(child)
                raise
            os.close(descriptor)
            descriptor = child
        if require_trusted_ancestors:
            _require_no_extended_acl(descriptor, path.name)
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def content_stat_identity(metadata: os.stat_result) -> tuple[int, ...]:
    """Identify one file's inode and content-change state for before/after checks."""
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _open_existing_private_directory(
    path: Path, *, require_trusted_ancestors: bool = False
) -> int:
    if not path.is_absolute() or path == Path(os.path.sep):
        raise PrivatePathError("private directory must be an existing non-root directory")
    try:
        return open_directory_no_follow(
            path, require_trusted_ancestors=require_trusted_ancestors
        )
    except PrivatePathError:
        raise
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOENT, errno.ENOTDIR}:
            raise PrivatePathError("private directory must be existing and contain no symlinks") from exc
        raise


def _require_trusted_ancestor(
    parent: os.stat_result, child: os.stat_result, component: str
) -> None:
    trusted_owners = {0, os.getuid()}
    if parent.st_uid not in trusted_owners:
        raise PrivatePathError(f"private path has an untrusted ancestor before {component}")
    peer_writable = stat.S_IMODE(parent.st_mode) & 0o022
    if not peer_writable:
        return
    if not parent.st_mode & stat.S_ISVTX or child.st_uid not in trusted_owners:
        raise PrivatePathError(f"private path has a replaceable ancestor before {component}")


def _require_no_extended_acl(descriptor: int, component: str) -> None:
    if _directory_has_extended_acl(descriptor):
        raise PrivatePathError(
            f"private path has an ACL-controlled ancestor at {component}"
        )


def _directory_has_extended_acl(descriptor: int) -> bool:
    if sys.platform != "darwin":
        return False
    library = ctypes.CDLL(None, use_errno=True)
    get_acl = library.acl_get_fd_np
    get_acl.argtypes = (ctypes.c_int, ctypes.c_int)
    get_acl.restype = ctypes.c_void_p
    get_entry = library.acl_get_entry
    get_entry.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))
    get_entry.restype = ctypes.c_int
    get_tag = library.acl_get_tag_type
    get_tag.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))
    get_tag.restype = ctypes.c_int
    free_acl = library.acl_free
    free_acl.argtypes = (ctypes.c_void_p,)
    free_acl.restype = ctypes.c_int
    acl = get_acl(descriptor, 0x00000100)
    if not acl:
        error = ctypes.get_errno()
        if error == errno.ENOENT:
            return False
        raise PrivatePathError(f"private path ACL could not be inspected: errno {error}")
    try:
        entry = ctypes.c_void_p()
        entry_id = 0
        while True:
            result = get_entry(acl, entry_id, ctypes.byref(entry))
            if result < 0:
                error = ctypes.get_errno()
                if error == errno.EINVAL:
                    return False
                raise PrivatePathError(
                    f"private path ACL could not be inspected: errno {error}"
                )
            tag = ctypes.c_int()
            if get_tag(entry, ctypes.byref(tag)) != 0:
                error = ctypes.get_errno()
                raise PrivatePathError(
                    f"private path ACL could not be inspected: errno {error}"
                )
            if tag.value == 1:
                return True
            entry_id = -1
    finally:
        free_acl(acl)


def _require_private_directory(metadata: os.stat_result, label: Path) -> None:
    if not stat.S_ISDIR(metadata.st_mode):
        raise PrivatePathError(f"private path is not a directory: {label}")
    if not is_owner_private(metadata):
        detail = mode_repair_hint(label) if metadata.st_uid == os.getuid() else str(label)
        raise PrivatePathError(f"private directory is not owner-private: {detail}")
