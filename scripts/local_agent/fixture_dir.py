"""Scratch directories for the journey harnesses.

By default a fixture is a temporary directory that is removed when the journey ends.
Setting LOCAL_AGENT_KEEP_FIXTURES_DIR to an existing absolute directory keeps every
fixture as a fresh, uniquely named subdirectory there instead, so a verification run can
preserve its evidence. Nothing is ever removed in that mode. A harness's own assertions
about files that the product removes (a pid file, a lock) are unaffected.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator
from pathlib import Path
import shutil
import tempfile

KEEP_ENV = "LOCAL_AGENT_KEEP_FIXTURES_DIR"


def keep_root() -> Path | None:
    """The directory that keeps fixtures, or None for the default (removed) behaviour."""
    value = os.environ.get(KEEP_ENV)
    if not value:
        return None
    root = Path(value)
    if not root.is_absolute() or not root.is_dir():
        # Refuse instead of silently falling back to a mode that deletes the evidence.
        raise ValueError(f"{KEEP_ENV} must name an existing absolute directory")
    return root


@contextlib.contextmanager
def fixture_directory(prefix: str) -> Iterator[str]:
    """Stand-in for tempfile.TemporaryDirectory(prefix=...) used as a context manager."""
    root = keep_root()
    if root is None:
        with tempfile.TemporaryDirectory(prefix=prefix) as directory:
            yield directory
    else:
        yield tempfile.mkdtemp(prefix=prefix, dir=root)


def new_fixture(prefix: str) -> Path:
    """Stand-in for tempfile.mkdtemp(prefix=...) where the caller discards it itself."""
    return Path(tempfile.mkdtemp(prefix=prefix, dir=keep_root()))


def discard_fixture(path: Path) -> None:
    """Remove a fixture made by new_fixture, unless fixtures are being kept."""
    if keep_root() is None:
        shutil.rmtree(path, ignore_errors=True)
