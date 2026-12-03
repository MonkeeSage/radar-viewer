"""Install radar-gui's desktop entry and icon under the XDG data directory.

Kept free of Qt so it can be tested without PySide6.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Sequence
from importlib import resources
from pathlib import Path

from . import PROG

FLAG = "--install-desktop"

# Characters that make an Exec argument need double quotes (Desktop Entry
# Specification, "The Exec key").
_RESERVED = frozenset(" \t\n\"'\\><~|&;$*?#()`")


def data_home() -> Path:
    # The spec says a relative $XDG_DATA_HOME is invalid and should be ignored.
    value = os.environ.get("XDG_DATA_HOME", "")
    return Path(value) if os.path.isabs(value) else Path.home() / ".local" / "share"


def quote_arg(arg: str) -> str:
    """Quote one Exec argument (before the string escaping of the whole value)."""
    arg = arg.replace("%", "%%")
    if arg and not _RESERVED.intersection(arg):
        return arg
    return '"' + re.sub(r'(["`$\\])', r"\\\1", arg) + '"'


def escape_value(value: str) -> str:
    """Escape a desktop entry string value."""
    return (
        value.replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
        .replace("\r", "\\r")
    )


def without_flag(argv: Sequence[str]) -> list[str]:
    """argv less --install-desktop, or the abbreviation argparse accepted for it."""
    return [a for a in argv if not (len(a) > 2 and FLAG.startswith(a))]


def program() -> list[str]:
    """The command that runs this radar-gui."""
    script = sys.argv[0]
    if os.path.basename(script) == PROG and os.access(script, os.X_OK):
        # Not resolved, so a pipx symlink in ~/.local/bin survives reinstalls.
        return [os.path.abspath(script)]
    return [sys.executable, "-m", "radar_viewer.gui"]


def _resource(name: str):
    return resources.files(__package__).joinpath(name)


def icon_resource():
    return _resource(f"{PROG}.svg")


def entry(args: Sequence[str], icon: Path) -> str:
    """The desktop entry, running radar-gui with args."""
    command = " ".join(quote_arg(a) for a in [*program(), *args])
    lines = []
    for line in _resource(f"{PROG}.desktop").read_text(encoding="utf-8").splitlines():
        if line.startswith("Exec="):
            line = "Exec=" + escape_value(command)
        elif line.startswith("Icon="):
            line = "Icon=" + escape_value(str(icon))
        lines.append(line)
    return "\n".join(lines) + "\n"


def install(args: Sequence[str]) -> tuple[Path, Path]:
    """Write the desktop entry and icon; return their paths."""
    base = data_home()
    icon = base / "icons" / "hicolor" / "scalable" / "apps" / f"{PROG}.svg"
    desktop = base / "applications" / f"{PROG}.desktop"
    icon.parent.mkdir(parents=True, exist_ok=True)
    icon.write_bytes(icon_resource().read_bytes())
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text(entry(args, icon), encoding="utf-8")
    return desktop, icon
