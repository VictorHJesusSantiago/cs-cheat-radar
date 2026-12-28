"""Restrictive local-file helpers for credentials and analysis history."""

from __future__ import annotations

import os
import secrets
from pathlib import Path


def set_private_creation_umask() -> None:
    """Keep SQLite journals and later app-created files private on POSIX."""
    if os.name == "posix":
        os.umask(0o077)


def ensure_private_directory(path: Path | str) -> Path:
    directory = Path(path)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return directory


def secure_existing_file(path: Path | str) -> None:
    """Tighten an existing regular file without following a symlink."""
    target = Path(path)
    if target.is_symlink():
        raise OSError(f"arquivo privado nao pode ser symlink: {target.name}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags)
    except FileNotFoundError:
        return
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def prepare_private_file(path: Path | str) -> None:
    """Create/tighten a file before another library opens it by pathname."""
    set_private_creation_umask()
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.is_symlink():
        raise OSError(f"arquivo privado nao pode ser symlink: {target.name}")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o600)
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def write_private(path: Path | str, text: str) -> Path:
    """Atomically write UTF-8 text with owner-only POSIX permissions."""
    set_private_creation_umask()
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = target.parent / f".{target.name}.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(temp, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
        if os.name == "posix":
            os.chmod(target, 0o600)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass
    return target
