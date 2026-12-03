"""Command-line options shared by radar-sixel and radar-gui."""

from __future__ import annotations

import argparse
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from radar_data import api
from radar_data.cache import DEFAULT_LIMIT_MB

from . import __version__, render


@dataclass(frozen=True)
class Marker:
    lat: float
    lon: float
    label: str = ""

    def __str__(self) -> str:
        where = f"{self.lat:g},{self.lon:g}"
        return f"{self.label!r} ({where})" if self.label else where


def parse_marker(value: str) -> Marker:
    """argparse type for --marker LAT,LON[,LABEL]."""
    parts = value.split(",", 2)
    if len(parts) < 2:
        raise argparse.ArgumentTypeError(f"expected LAT,LON[,LABEL], got {value!r}")
    try:
        lat, lon = float(parts[0]), float(parts[1])
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid coordinates in {value!r}") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise argparse.ArgumentTypeError(f"coordinates out of range in {value!r}")
    return Marker(lat, lon, parts[2].strip() if len(parts) > 2 else "")


def positive_int(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def non_negative_int(value: str) -> int:
    n = int(value)
    if n < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return n


def positive_float(value: str) -> float:
    n = float(value)
    if n <= 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return n


def percent(value: str) -> int:
    n = int(value)
    if not 0 <= n <= 100:
        raise argparse.ArgumentTypeError("must be from 0 to 100")
    return n


HEX_COLOR_RE = re.compile(r"#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})")


def parse_color(value: str) -> tuple[int, int, int]:
    """argparse type for a hex color: #RRGGBB or #RGB, the # optional."""
    match = HEX_COLOR_RE.fullmatch(value.strip())
    if not match:
        raise argparse.ArgumentTypeError(f"expected a hex color like #FF8800, got {value!r}")
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    return tuple(int(digits[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


NATIVE = "native"


def size_or_native(value: str) -> int | str:
    """argparse type for radar-gui's --size: a number of pixels, or "native"."""
    if value.strip().lower() == NATIVE:
        return NATIVE
    try:
        return positive_int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"expected a number of pixels or {NATIVE!r}, got {value!r}"
        ) from None


def _default(value, remembered: bool):
    """The option's default, or None where radar-gui uses its saved setting."""
    return None if remembered else value


def _shown(value, remembered: bool) -> str:
    return "last used, at first %s" % value if remembered else "%(default)s"


def add_view_options(
    parser: argparse.ArgumentParser,
    *,
    remembered: bool = False,
    size_help: str,
    size_type: Callable[[str], Any] = positive_int,
) -> None:
    """Options for what is shown and how, after the station options.

    With remembered, options that radar-gui saves between runs (those it has
    controls for) default to None, so only those given override the saved
    settings.
    """
    r = remembered
    parser.add_argument(
        "-p",
        "--product",
        type=str.lower,
        help="product to show (default: base reflectivity, i.e. sr_bref for "
        "NEXRAD stations, bref1 for TDWR, bref_qcd for regions)",
    )
    parser.add_argument(
        "-o",
        "--overlay",
        action="append",
        default=None if r else [],
        type=str.lower,
        choices=list(api.OVERLAYS),
        help="add a map overlay; repeat for more (see below)",
    )
    parser.add_argument(
        "--marker",
        action="append",
        default=[],
        type=parse_marker,
        metavar="LAT,LON[,LABEL]",
        help="mark a location on the map, with an optional label; repeat for more",
    )
    parser.add_argument(
        "--marker-opacity",
        type=percent,
        default=round(render.MARKER_OPACITY * 100),
        metavar="PERCENT",
        help="marker pin opacity from 0 to 100 (default: %(default)s)",
    )
    parser.add_argument(
        "--marker-size",
        type=positive_int,
        default=render.PIN_HEIGHT,
        metavar="PX",
        help="marker pin height in pixels (default: %(default)s)",
    )
    parser.add_argument(
        "--marker-color",
        type=parse_color,
        metavar="HEX",
        help="marker pin and label color, e.g. '#FF8800' (default: white on the "
        "dark theme, black on light)",
    )
    parser.add_argument(
        "--show-stations",
        action="store_true",
        default=None if r else False,
        help="draw a tower at the other radar stations on the map (the n key toggles them)"
        + ("; clicking one opens it" if r else ""),
    )
    parser.add_argument(
        "--station-labels",
        action="store_true",
        help="write each station's name above its tower",
    )
    parser.add_argument(
        "--station-opacity",
        type=percent,
        default=round(render.STATION_OPACITY * 100),
        metavar="PERCENT",
        help="station tower opacity from 0 to 100 (default: %(default)s)",
    )
    parser.add_argument(
        "--station-size",
        type=positive_int,
        default=render.TOWER_HEIGHT,
        metavar="PX",
        help="station tower height in pixels (default: %(default)s)",
    )
    parser.add_argument(
        "--station-color",
        type=parse_color,
        metavar="HEX",
        help="station tower and label color (default: #{:02X}{:02X}{:02X})".format(
            *render.STATION_COLOR
        ),
    )
    parser.add_argument(
        "--state-labels",
        action="store_true",
        default=None if r else False,
        help="write each state's name (or abbreviation, where the name doesn't fit) "
        "at its center (the a key toggles them)",
    )
    parser.add_argument(
        "--state-label-opacity",
        type=percent,
        default=round(render.STATE_LABEL_OPACITY * 100),
        metavar="PERCENT",
        help="state label opacity from 0 to 100 (default: %(default)s)",
    )
    parser.add_argument(
        "--state-label-size",
        type=positive_int,
        default=render.STATE_LABEL_SIZE,
        metavar="PX",
        help="state label font size in pixels; smaller states get smaller "
        "labels (default: %(default)s)",
    )
    parser.add_argument(
        "--state-label-color",
        type=parse_color,
        metavar="HEX",
        help="state label color (default: white on the dark theme, black on light)",
    )
    parser.add_argument(
        "--city-labels",
        action="store_true",
        default=None if r else False,
        help="mark major cities with a dot and their name; fewer are shown on "
        "maps of larger areas (the c key toggles them)",
    )
    parser.add_argument(
        "--city-label-opacity",
        type=percent,
        default=round(render.CITY_LABEL_OPACITY * 100),
        metavar="PERCENT",
        help="city dot and name opacity from 0 to 100 (default: %(default)s)",
    )
    parser.add_argument(
        "--city-label-size",
        type=positive_int,
        default=render.CITY_LABEL_SIZE,
        metavar="PX",
        help="city name font size in pixels; the dot grows with it (default: %(default)s)",
    )
    parser.add_argument(
        "--city-label-color",
        type=parse_color,
        metavar="HEX",
        help="city dot and name color (default: white on the dark theme, black on light)",
    )
    parser.add_argument(
        "-n",
        "--count",
        type=positive_int,
        default=_default(10, r),
        help=f"number of most recent captures to show (default: {_shown(10, r)})",
    )
    parser.add_argument(
        "-d",
        "--delay",
        type=positive_float,
        default=_default(1.5, r),
        help=f"seconds between frames (default: {_shown(1.5, r)})",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        default=None if r else False,
        help="loop the slideshow instead of stopping",
    )
    parser.add_argument(
        "--size", type=size_type, default=None if r else 800, metavar="SIZE", help=size_help
    )
    parser.add_argument(
        "--theme",
        choices=sorted(render.THEMES),
        default=_default("dark", r),
        help=f"map background (default: {_shown('dark', r)})",
    )
    parser.add_argument(
        "--no-legend",
        action="store_true",
        default=None if r else False,
        help="do not draw the color legend",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        metavar="DIR",
        help="where to keep fetched layers and rendered frames (default: "
        "$XDG_CACHE_HOME/radar-viewer, or ~/.cache/radar-viewer)",
    )
    parser.add_argument(
        "--cache-size",
        type=non_negative_int,
        default=DEFAULT_LIMIT_MB,
        metavar="MB",
        help="cache size limit; the oldest files are deleted past it, and 0 "
        "turns the cache off (default: %(default)s)",
    )


def add_version(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-V", "--version", action="version", version=__version__)


def overlays_epilog() -> str:
    return "overlays: " + "; ".join(f"{k} = {o.description}" for k, o in api.OVERLAYS.items())
