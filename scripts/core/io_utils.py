"""Cross-platform UTF-8 stdio, file I/O, and subprocess utilities."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


def ensure_utf8_stdio(streams: Sequence[Any] | None = None) -> None:
    """Reconfigure stdout/stderr (or provided streams) to UTF-8 with replacement.

    Eliminates Windows cp1252/gbk UnicodeEncodeError when printing Chinese text
    or status symbols in CLI entry points.
    """
    targets = streams if streams is not None else (sys.stdout, sys.stderr)
    for stream in targets:
        if stream is None:
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError, io.UnsupportedOperation):
                continue


def read_text_utf8(
    path: str | Path,
    *,
    errors: str = "replace",
    strip_bom: bool = False,
) -> str:
    """Read a text file explicitly as UTF-8."""
    enc = "utf-8-sig" if strip_bom else "utf-8"
    return Path(path).read_text(encoding=enc, errors=errors)


def write_text_utf8(
    path: str | Path,
    text: str,
    *,
    errors: str = "replace",
    newline: str = "\n",
    atomic: bool = False,
) -> Path:
    """Write a text file explicitly as UTF-8, optionally via atomic replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not atomic:
        with target.open("w", encoding="utf-8", errors=errors, newline=newline) as fh:
            fh.write(text)
        return target

    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors=errors, newline=newline) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def decode_fs_text(value: str) -> str:
    """Recover clean UTF-8 text from POSIX surrogateescape strings (e.g. LC_ALL=C, PYTHONUTF8=0)."""
    if not any(0xDC80 <= ord(ch) <= 0xDCFF for ch in value):
        return value
    try:
        return os.fsencode(value).decode("utf-8", errors="replace")
    except (UnicodeError, ValueError):
        return value.encode("utf-8", errors="replace").decode("utf-8")


def utf8_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Build a process environment enforcing UTF-8 mode for Python child processes."""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        env.update(extra)
    return env


def run_utf8_subprocess(
    cmd: Sequence[str] | str,
    *,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    input: str | bytes | None = None,
    timeout: float | None = None,
    check: bool = False,
    text: bool = True,
    capture_output: bool = True,
    errors: str = "replace",
    shell: bool = False,
    stdin: Any = None,
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """Run a subprocess with PYTHONUTF8=1, PYTHONIOENCODING=utf-8, and UTF-8 decoding."""
    child_env = utf8_env(env)
    sub_kwargs: dict[str, Any] = dict(kwargs)
    sub_kwargs.update(
        {
            "cwd": str(cwd) if cwd is not None else None,
            "env": child_env,
            "input": input,
            "timeout": timeout,
            "check": check,
            "capture_output": capture_output,
            "shell": shell,
        }
    )
    if input is None and stdin is None and "stdin" not in kwargs:
        sub_kwargs["stdin"] = subprocess.DEVNULL
    elif stdin is not None:
        sub_kwargs["stdin"] = stdin

    if text:
        sub_kwargs["encoding"] = "utf-8"
        sub_kwargs["errors"] = errors
    else:
        sub_kwargs["text"] = False

    return subprocess.run(cmd, **sub_kwargs)
