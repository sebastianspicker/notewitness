"""Creation of empty, private-by-default NoteWitness project documents."""

from __future__ import annotations

from datetime import UTC, datetime
import errno
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from notewitness.core.evidence.graph import SCHEMA_VERSION, EvidenceGraph
from notewitness.projects.private_fs import (
    trusted_absolute_path,
    write_new_private_file,
)


class ProjectInitializationError(RuntimeError):
    pass


_DIRECTORY_MODE = 0o700
_PROJECT_DIRECTORIES = ("media", "runs", "exports")
_MEDIA_README = "Private source media belongs here. Do not commit this directory.\n"
_IGNORED_ENTRIES = frozenset({".DS_Store"})
# The names write_new_private_file stages under; a kill leaves them behind.
_STAGED_DOCUMENT = re.compile(r"\.project\.json\.[0-9a-f]{32}\.tmp", re.ASCII)
_STAGED_README = re.compile(r"\.README\.txt\.[0-9a-f]{32}\.tmp", re.ASCII)


def _open_or_create_private_directory(
    parent_descriptor: int, component: str
) -> int:
    """Open a directory component, creating it with private permissions if absent."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        return os.open(component, flags, dir_fd=parent_descriptor)
    except FileNotFoundError:
        _create_private_directory_if_absent(parent_descriptor, component)
    return os.open(component, flags, dir_fd=parent_descriptor)


def _create_private_directory_if_absent(
    parent_descriptor: int, component: str
) -> None:
    """Create and restrict a previously absent directory component."""
    try:
        os.mkdir(component, _DIRECTORY_MODE, dir_fd=parent_descriptor)
    except FileExistsError:
        return
    os.chmod(
        component,
        _DIRECTORY_MODE,
        dir_fd=parent_descriptor,
        follow_symlinks=False,
    )


def _open_private_directory_component(
    parent_descriptor: int, component: str, target: Path
) -> int:
    """Open one trusted directory component without following symlinks."""
    try:
        return _open_or_create_private_directory(parent_descriptor, component)
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise ProjectInitializationError(
                f"Project target contains a symlink or non-directory component: {target}"
            ) from exc
        raise


def _require_empty_private_directory(descriptor: int, target: Path) -> None:
    """Require an empty target directory before restoring its private mode."""
    for name in sorted(os.listdir(descriptor)):
        if (
            name in _IGNORED_ENTRIES
            or _is_staged_file(descriptor, name, _STAGED_DOCUMENT)
            or _is_interrupted_init_directory(descriptor, name)
        ):
            continue
        raise ProjectInitializationError(
            f"Refusing to initialize non-empty directory: {target} (it contains {name!r})"
        )
    os.fchmod(descriptor, _DIRECTORY_MODE)


def _is_staged_file(descriptor: int, name: str, pattern: re.Pattern[str]) -> bool:
    if pattern.fullmatch(name) is None:
        return False
    metadata = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
    return stat.S_ISREG(metadata.st_mode) and metadata.st_uid == os.getuid()


def _is_interrupted_init_directory(project_descriptor: int, name: str) -> bool:
    """Whether an entry is a directory that an unfinished init left without content."""
    if name not in _PROJECT_DIRECTORIES:
        return False
    try:
        descriptor = os.open(
            name,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            dir_fd=project_descriptor,
        )
    except OSError:
        return False
    try:
        entries = set(os.listdir(descriptor)) - _IGNORED_ENTRIES
        if name == "media":
            entries = {
                entry for entry in entries
                if not _is_staged_file(descriptor, entry, _STAGED_README)
            }
        if name == "media" and entries == {"README.txt"}:
            return _is_media_readme(descriptor)
        return not entries
    finally:
        os.close(descriptor)


def _is_media_readme(media_descriptor: int) -> bool:
    try:
        descriptor = os.open(
            "README.txt",
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=media_descriptor,
        )
    except OSError:
        return False
    with os.fdopen(descriptor, "rb") as handle:
        expected = _MEDIA_README.encode("utf-8")
        return handle.read(len(expected) + 1) == expected


def _open_empty_private_directory(target: Path) -> int:
    """Open an empty project directory from the trusted root descriptor."""
    absolute_target = trusted_absolute_path(target)
    if absolute_target == Path(os.path.sep):
        raise ProjectInitializationError("Refusing to initialize the filesystem root.")
    if absolute_target.is_symlink():
        raise ProjectInitializationError(f"Project target is a symlink: {target}")

    descriptor = os.open(os.path.sep, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    keep_descriptor = False
    try:
        for component in absolute_target.parts[1:]:
            child_descriptor = _open_private_directory_component(
                descriptor, component, target
            )
            os.close(descriptor)
            descriptor = child_descriptor
        _require_empty_private_directory(descriptor, target)
        keep_descriptor = True
        return descriptor
    finally:
        if not keep_descriptor:
            os.close(descriptor)


def _write_private_file(directory_descriptor: int, name: str, contents: str) -> None:
    """Atomically publish a new private file without replacing an existing path."""
    try:
        write_new_private_file(directory_descriptor, name, contents.encode("utf-8"))
    except FileExistsError as exc:
        raise ProjectInitializationError(
            f"Refusing to replace existing project path: {name}"
        ) from exc


def _create_private_project_directory(
    project_descriptor: int, directory_name: str
) -> None:
    """Create a project-owned directory, or keep an empty one from an earlier try."""
    _create_private_directory_if_absent(project_descriptor, directory_name)
    descriptor = os.open(
        directory_name,
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
        dir_fd=project_descriptor,
    )
    try:
        os.fchmod(descriptor, _DIRECTORY_MODE)
    finally:
        os.close(descriptor)


def _write_private_media_readme(project_descriptor: int) -> None:
    """Write the media directory's private-use notice through its descriptor."""
    media_descriptor = os.open(
        "media",
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
        dir_fd=project_descriptor,
    )
    try:
        os.fchmod(media_descriptor, _DIRECTORY_MODE)
        if not _is_media_readme(media_descriptor):
            _write_private_file(media_descriptor, "README.txt", _MEDIA_README)
    finally:
        os.close(media_descriptor)


def _initialize_project_contents(project_descriptor: int, payload: dict[str, object]) -> None:
    """Publish the required directories, then the project document that completes them."""
    for directory_name in _PROJECT_DIRECTORIES:
        _create_private_project_directory(project_descriptor, directory_name)
    _write_private_media_readme(project_descriptor)
    _write_private_file(
        project_descriptor,
        "project.json",
        json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        + "\n",
    )


def initialize_project(directory: str | Path, *, name: str | None = None) -> Path:
    target = Path(directory)
    project_name = (name or Path(os.path.abspath(target)).name).strip()
    if not project_name:
        raise ProjectInitializationError("Project name must not be empty.")

    payload = {
        "schema_version": SCHEMA_VERSION,
        "project": {
            "id": f"project:{uuid4()}",
            "name": project_name,
            "created_at": datetime.now(UTC).isoformat(),
        },
        "network": {"mode": "offline"},
        "rights": [],
        "sources": [],
        "actors": [],
        "targets": [],
        "generators": [],
        "events": [],
        "relations": [],
        "revisions": [],
    }
    EvidenceGraph(payload).require_valid()

    project_descriptor = _open_empty_private_directory(target)
    try:
        _initialize_project_contents(project_descriptor, payload)
    finally:
        os.close(project_descriptor)
    return target / "project.json"
