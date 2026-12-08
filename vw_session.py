"""A per-profile ``bw`` session token kept only in a RAM-backed private file.

``hermes vaultwarden unlock`` writes the token here instead of ``.env``, so
it vanishes at reboot or logout and is never part of a backup of
``$HERMES_HOME``.  The directory is ``$XDG_RUNTIME_DIR`` (per-user tmpfs) or,
failing that, ``/dev/shm``.  With neither, writing refuses: a silent fall-back
to a disk temp dir would persist the token.

A file in a world-writable ``/dev/shm`` could be planted by another user, so
reads accept only a regular file (no symlink) owned by this user, mode 0600,
inside a 0700 directory owned by this user.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Optional

_FALLBACK_DIR = Path("/dev/shm")
_SUBDIR = "hermes-vaultwarden"


class SessionStoreError(RuntimeError):
    """The session cannot be stored or read safely."""


def _ram_root() -> Optional[Path]:
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    for candidate in (Path(runtime) if runtime else None, _FALLBACK_DIR):
        if candidate is not None and candidate.is_dir():
            return candidate
    return None


def ram_dir_available() -> bool:
    return _ram_root() is not None


def _owned_private(path: Path, *, file: bool) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    kind_ok = stat.S_ISREG(info.st_mode) if file else stat.S_ISDIR(info.st_mode)
    return kind_ok and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0


def _paths(home: Path) -> Optional[tuple[Path, Path]]:
    root = _ram_root()
    if root is None:
        return None
    directory = root / f"{_SUBDIR}-{os.getuid()}"
    name = hashlib.sha256(str(Path(home).resolve()).encode()).hexdigest()[:16]
    return directory, directory / f"{name}.session"


def write_session(home: Path, token: str) -> Path:
    paths = _paths(home)
    if paths is None:
        raise SessionStoreError(
            "no RAM-backed directory (XDG_RUNTIME_DIR or /dev/shm); refusing to "
            "write the session to disk"
        )
    directory, path = paths
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
    except OSError as exc:
        raise SessionStoreError(f"cannot create {directory}: {exc.strerror}") from exc
    if not _owned_private(directory, file=False):
        raise SessionStoreError(f"{directory} is not a private directory owned by you")
    tmp = path.with_suffix(".tmp")
    try:
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(token)
        os.replace(tmp, path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise SessionStoreError(f"cannot write the session file: {exc.strerror}") from exc
    return path


def read_session(home: Path) -> str:
    """The stored token, or ``""`` when absent or not safe to trust."""
    paths = _paths(home)
    if paths is None:
        return ""
    directory, path = paths
    if not (_owned_private(directory, file=False) and _owned_private(path, file=True)):
        return ""
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def clear_session(home: Path) -> bool:
    """Delete the stored token; True when a file was removed."""
    paths = _paths(home)
    if paths is None:
        return False
    try:
        paths[1].unlink()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise SessionStoreError(f"cannot remove the session file: {exc.strerror}") from exc
    return True
