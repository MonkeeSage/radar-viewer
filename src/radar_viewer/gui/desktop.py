"""Install a launcher for radar-gui: a desktop entry and icon under the XDG data
directory, or on macOS an app bundle in ~/Applications.

Kept free of Qt so it can be tested without PySide6.
"""

from __future__ import annotations

import os
import plistlib
import re
import shlex
import struct
import sys
from collections.abc import Callable, Sequence
from importlib import resources
from pathlib import Path

from .. import __version__
from . import PROG

FLAG = "--install-desktop"

BUNDLE_ID = "io.github.monkeesage.radar-gui"

# The icon's PNG representations: (type, pixels). The @2x types share sizes
# with the plain ones, so each size is rendered once.
ICNS_TYPES = (
    (b"icp4", 16),
    (b"icp5", 32),
    (b"ic11", 32),
    (b"ic12", 64),
    (b"ic07", 128),
    (b"ic08", 256),
    (b"ic13", 256),
    (b"ic09", 512),
    (b"ic14", 512),
    (b"ic10", 1024),
)

# Characters that make an Exec argument need double quotes (Desktop Entry
# Specification, "The Exec key").
_RESERVED = frozenset(" \t\n\"'\\><~|&;$*?#()`")


def is_macos() -> bool:
    return sys.platform == "darwin"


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


def template() -> dict[str, str]:
    """The keys of the desktop entry template, which also name the app bundle."""
    text = _resource(f"{PROG}.desktop").read_text(encoding="utf-8")
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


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


def install(
    args: Sequence[str], render_png: Callable[[int], bytes] | None = None
) -> tuple[Path, ...]:
    """Install the launcher for this platform, running radar-gui with args;
    return the paths written. render_png(pixels) draws the icon for macOS."""
    if is_macos():
        if render_png is None:
            raise ValueError("an icon renderer is needed for the app bundle")
        return (install_bundle(args, render_png),)
    return install_entry(args)


def install_entry(args: Sequence[str]) -> tuple[Path, Path]:
    """Write the desktop entry and icon; return their paths."""
    base = data_home()
    icon = base / "icons" / "hicolor" / "scalable" / "apps" / f"{PROG}.svg"
    desktop = base / "applications" / f"{PROG}.desktop"
    icon.parent.mkdir(parents=True, exist_ok=True)
    icon.write_bytes(icon_resource().read_bytes())
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text(entry(args, icon), encoding="utf-8")
    return desktop, icon


def applications_dir() -> Path:
    return Path.home() / "Applications"


def icns(render_png: Callable[[int], bytes]) -> bytes:
    """An .icns icon holding PNGs from render_png(pixels)."""
    pngs = {size: render_png(size) for size in {size for _, size in ICNS_TYPES}}
    body = b"".join(
        kind + struct.pack(">I", 8 + len(pngs[size])) + pngs[size]
        for kind, size in ICNS_TYPES
    )
    return b"icns" + struct.pack(">I", 8 + len(body)) + body


def launcher(args: Sequence[str]) -> str:
    """The bundle's executable: a script running radar-gui with args."""
    return f'#!/bin/sh\nexec {shlex.join([*program(), *args])} "$@"\n'


def info_plist() -> bytes:
    keys = template()
    return plistlib.dumps(
        {
            "CFBundleDevelopmentRegion": "en",
            "CFBundleDisplayName": keys["Name"],
            "CFBundleExecutable": PROG,
            "CFBundleGetInfoString": keys["Comment"],
            "CFBundleIconFile": f"{PROG}.icns",
            "CFBundleIdentifier": BUNDLE_ID,
            "CFBundleInfoDictionaryVersion": "6.0",
            "CFBundleName": keys["Name"],
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            "LSApplicationCategoryType": "public.app-category.weather",
            "NSHighResolutionCapable": True,
        }
    )


def install_bundle(args: Sequence[str], render_png: Callable[[int], bytes]) -> Path:
    """Write a minimal app bundle in ~/Applications; return its path."""
    bundle = applications_dir() / f"{template()['Name']}.app"
    contents = bundle / "Contents"
    executable = contents / "MacOS" / PROG
    icon = contents / "Resources" / f"{PROG}.icns"
    for directory in (executable.parent, icon.parent):
        directory.mkdir(parents=True, exist_ok=True)
    (contents / "Info.plist").write_bytes(info_plist())
    icon.write_bytes(icns(render_png))
    executable.write_text(launcher(args), encoding="utf-8")
    executable.chmod(0o755)
    # Finder and the Dock cache bundle icons until the bundle's mtime changes.
    os.utime(bundle)
    return bundle
