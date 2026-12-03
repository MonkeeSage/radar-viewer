"""radar-gui: the same radar loops in a Qt window (needs the gui extra)."""

from __future__ import annotations

import sys

PROG = "radar-gui"


def main(argv: list[str] | None = None) -> int:
    try:
        from .app import run
    except ImportError as e:
        if not (e.name or "").startswith(("PySide6", "shiboken6")):
            raise
        print(
            f"{PROG}: PySide6 is not installed; install radar-viewer[gui], or see "
            "the README for using your system's PySide6",
            file=sys.stderr,
        )
        return 1
    return run(argv)
