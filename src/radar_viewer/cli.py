"""Command-line interface and slideshow loop."""

from __future__ import annotations

import argparse
import math
import re
import sys
import textwrap
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from radar_data import api
from radar_data.cache import Cache, default_dir

from . import __version__, info, labels, render, sixel
from .frames import FrameLoader, group_alerts
from .options import (
    Marker,
    add_version,
    add_view_options,
    overlays_epilog,
)
from .term import CSI, ESC, Terminal

PROG = "radar-sixel"
# Status and help lines under the map.
STATUS_LINES = 2
# Smallest side panel worth showing, and its gap from the map, in columns.
PANEL_MIN_WIDTH = 30
PANEL_GAP = 2
SIG_COLORS = {"W": "31", "A": "33", "Y": "36"}
SCROLL_KEYS = {"up", "down", "pageup", "pagedown", "home", "end"}
SGR_RE = re.compile(r"\x1b\[[0-9;]*m")


def fill_line(text: str, cols: int) -> str:
    """Pad a line to the full width with concealed spaces.

    Some terminals (e.g. Konsole) only repaint rows whose cells changed, so
    rows left blank over a removed sixel image keep showing its pixels.
    Concealed spaces look blank but differ from empty cells, forcing every
    row to be repainted, both now and when the image is drawn again.
    """
    pad = cols - len(SGR_RE.sub("", text))
    return f"{text}{CSI}0;8m{' ' * pad}{CSI}0m" if pad > 0 else text


def side_panel(
    term_size: tuple[int, int, int, int], map_size: tuple[int, int]
) -> tuple[int, int, int] | None:
    """First column, width and rows of the alert panel right of the map.

    None if the terminal does not report its pixel size or the panel would
    be too narrow; the alert summary then goes under the status line.
    """
    rows, cols, xpix, ypix = term_size
    if not (rows and cols and xpix and ypix):
        return None
    first = math.ceil(map_size[0] * cols / xpix) + PANEL_GAP + 1
    # The last column is left alone so no line can wrap.
    width = cols - first
    height = int(map_size[1] * rows / ypix)
    if width < PANEL_MIN_WIDTH or height < 1:
        return None
    return first, width, height


def place_markers(
    markers: list[Marker],
    bbox: tuple[float, float, float, float],
    size: tuple[int, int],
    where: str = "",
) -> list[tuple[float, float, str]]:
    """Pixel positions and labels of the markers, warning about any off the map."""
    area = f"the {where} map area" if where else "the map area"
    placed = []
    for marker in markers:
        pos = render.marker_position(bbox, size, marker.lat, marker.lon)
        if pos is None:
            print(f"{PROG}: marker {marker} is outside {area}; skipping", file=sys.stderr)
        else:
            placed.append((*pos, marker.label))
    return placed


@dataclass
class Messages:
    """State of the full-text view for one frame: alert messages or station info."""

    index: int
    alerts: list[api.Alert]
    # "messages" or "info": the key that opened the view, and closes it.
    kind: str = "messages"
    offset: int = 0
    drawn: str = ""
    # Identity token: the text fetcher stops once the view is closed.
    token: object = field(default_factory=object)


class Slideshow(FrameLoader):
    """Plays a station's frames in the terminal as the loader fetches them."""

    cache_format = "sixel"

    def __init__(
        self,
        term: Terminal,
        layer: api.Layer,
        times: list[str],
        size: tuple[int, int],
        theme: str,
        delay: float,
        loop: bool,
        legend: bool,
        overlays: tuple[str, ...] = (),
        markers: list[tuple[float, float, str]] | None = None,
        marker_color: tuple[int, int, int] | None = None,
        marker_opacity: float = render.MARKER_OPACITY,
        marker_size: int = render.PIN_HEIGHT,
        station_index: int = 0,
        station_count: int = 1,
        layers: dict[str, api.Layer] | None = None,
        stations: list[tuple[float, float, str]] | None = None,
        station_color: tuple[int, int, int] | None = None,
        station_opacity: float = render.STATION_OPACITY,
        station_size: int = render.TOWER_HEIGHT,
        **labels: Any,
    ) -> None:
        """labels are FrameLoader's state and city label arguments."""
        super().__init__(
            layer,
            times,
            size,
            theme,
            legend,
            overlays,
            markers,
            marker_color,
            marker_opacity,
            marker_size,
            stations=stations,
            station_color=station_color,
            station_opacity=station_opacity,
            station_size=station_size,
            **labels,
        )
        self.term = term
        self.delay = delay
        self.loop = loop
        # Position among the -s stations the s key cycles through.
        self.station_index = station_index
        self.station_count = station_count
        # Every product at the station, for the i key.
        self.layers = layers or {layer.product: layer}
        # The station's list entry and the server's resolution, looked up
        # the first time the i key is pressed.
        self.station_info: api.Station | str | None = None
        self.native: int | str | None = None
        # Full alert text by URL, shared between frames.
        self.texts: dict[str, api.AlertText | Exception] = {}
        self.messages: Messages | None = None
        self._status = ""
        # Side panel lines on screen.
        self._panel: list[str] = []
        # The frame set on screen (see FrameLoader._select), redrawn from the
        # new one after a toggle.
        self._shown_set: list | None = None
        # (current, target, playing), kept so switching back to this station
        # resumes where it left off.
        self._position: tuple[int | None, int, bool] = (None, 0, True)

    def encode(self, image) -> bytes:
        return sixel.encode(image)

    def _show(self, index: int) -> None:
        frame = self.frames[index]
        if isinstance(frame, Exception):
            body = f"Could not load capture {index + 1}: {frame}\r\n".encode()
        elif frame is None:
            # Still being drawn after a toggle; the run loop shows it once done.
            body = b""
        else:
            body = frame + b"\r\n"
        # Clear, draw, then save the cursor so the status lines can be redrawn
        # below the image without touching it.
        self.term.write(f"{CSI}H{CSI}2J".encode() + body + f"{ESC}7".encode())
        self._status = ""
        self._panel = []
        self._shown_set = self.frames if frame is not None else None

    def _draw_status(self, text: str) -> None:
        if text != self._status:
            self._status = text
            self.term.write(f"{ESC}8{CSI}J{text}")

    def _status_text(self, current: int | None, target: int, playing: bool) -> str:
        n = len(self.times)
        cols = self.term.size()[1] or 80
        loaded = self.loaded()
        parts = [f"{self.layer.workspace.upper()} {self.layer.product}"]
        if self.overlays:
            parts[0] += f" +{','.join(self.overlays)}"
        if current is not None:
            when = api.parse_time(self.times[current])
            age = int((datetime.now(timezone.utc) - when).total_seconds() // 60)
            parts.append(f"{current + 1}/{n}")
            parts.append(f"{when:%Y-%m-%d %H:%M} UTC ({age} min ago)")
        if target != current:
            parts.append(f"loading {target + 1}/{n}...")
        elif playing:
            parts.append("playing")
        elif current == n - 1 and not self.loop:
            parts.append("end")
        else:
            parts.append("paused")
        if loaded < n:
            parts.append(f"[fetched {loaded}/{n}]")
        lines = ["  ".join(parts)[:cols]]
        if side_panel(self.term.size(), self.size) is None:
            lines.append(self._alert_line(current, cols))
        help_text = "space: play/pause  ←/→: step  "
        if self.timed:
            help_text += "m: messages  "
        help_text += "i: info  "
        help_text += f"l: {'stop looping' if self.loop else 'loop'}  "
        for key, name in (("h", "hazards"), ("w", "warnings")):
            help_text += f"{key}: {'hide' if name in self.overlays else 'show'} {name}  "
        if self.markers:
            help_text += f"t: {'hide' if self.show_markers else 'show'} markers  "
        if self.stations:
            help_text += f"n: {'hide' if self.show_stations else 'show'} stations  "
        if self.states:
            help_text += f"a: {'hide' if self.show_states else 'show'} states  "
        if self.cities:
            help_text += f"c: {'hide' if self.show_cities else 'show'} cities  "
        if self.station_count > 1:
            help_text += f"s: next station ({self.station_index + 1}/{self.station_count})  "
        lines.append((help_text + "q/esc: quit")[:cols])
        return "\r\n".join(lines)

    def _alert_line(self, index: int | None, cols: int) -> str:
        """The frame's most severe alert, with a count of any others."""
        if not self.timed:
            return "No warning or alert overlays."[:cols]
        alerts = None if index is None else self.alerts[index]
        if alerts is None:
            return "alerts: loading..."
        if isinstance(alerts, Exception):
            return f"alerts: {alerts}"[:cols]
        if not alerts:
            return "no active alerts in view"
        # Alerts come most severe first; the first event type is summarized.
        groups = group_alerts(alerts)
        group = groups[0]
        text = group.event if group.count == 1 else f"{group.event} \u00d7{group.count}"
        if group.offices:
            text += f"  {', '.join(group.offices)}"
        if group.ends:
            text += f"  until {group.ends:%a %H:%M} UTC"
        others = len(groups) - 1
        more = f"  (+{others} more, m: messages)" if others else ""
        # Keep the count visible by shortening the summary instead.
        text = text[: max(cols - len(more), 0)]
        color = SIG_COLORS.get(group.sig)
        return (f"{CSI}{color}m{text}{CSI}0m" if color else text) + more[: cols - len(text)]

    def _panel_lines(self, index: int | None, width: int, height: int) -> list[str]:
        """The frame's alerts by event type, most severe first, to fit the panel."""
        alerts = None if index is None else self.alerts[index]
        if alerts is None:
            return ["alerts: loading..."]
        if isinstance(alerts, Exception):
            return textwrap.wrap(f"alerts: {alerts}", width)[:height]
        when = api.parse_time(self.times[index])
        header = f"{CSI}1m{f'Alerts in view at {when:%H:%M} UTC'[:width]}{CSI}0m"
        if not alerts:
            return [header, "none"][:height]
        blocks = []
        for group in group_alerts(alerts):
            title = group.event if group.count == 1 else f"{group.event} \u00d7{group.count}"
            color = SIG_COLORS.get(group.sig)
            block = [f"{CSI}1;{color}m{title[:width]}{CSI}0m" if color else title[:width]]
            if group.offices:
                block += textwrap.wrap(
                    ", ".join(group.offices), width, initial_indent="  ", subsequent_indent="  "
                )
            if group.ends:
                block.append(f"  until {group.ends:%a %H:%M} UTC"[:width])
            blocks.append(block)
        lines = [header]
        for i, block in enumerate(blocks):
            # Keep a line for the count of event types left out, if any.
            room = height - len(lines) - (i < len(blocks) - 1)
            if len(block) > room:
                more = len(blocks) - i
                lines.append(f"... and {more} more (m: messages)"[:width])
                break
            lines += block
        return lines[:height]

    def _draw_panel(self, index: int | None) -> None:
        """Write the alert panel right of the map, if there is room for one.

        Old lines are overwritten with concealed spaces rather than erased:
        tmux drops a sixel image when an erase touches any of its rows.
        """
        panel = side_panel(self.term.size(), self.size)
        if panel is None:
            return
        first, width, height = panel
        lines = self._panel_lines(index, width, height) if self.timed else []
        if lines == self._panel:
            return
        rows = len(lines) + max(len(self._panel) - len(lines), 0)
        padded = lines + [""] * (rows - len(lines))
        self._panel = lines
        self.term.write(
            "".join(f"{CSI}{y};{first}H{fill_line(line, width)}" for y, line in enumerate(padded, 1))
        )

    def _open_messages(self, index: int) -> None:
        alerts = self.alerts[index]
        self.messages = Messages(index, alerts if isinstance(alerts, list) else [])
        threading.Thread(
            target=self._fetch_texts, args=(self.messages,), daemon=True
        ).start()

    def _open_info(self, index: int) -> None:
        self.messages = Messages(index, [], kind="info")
        if self.station_info is None:
            self.station_info = self.native = "loading..."
            threading.Thread(target=self._fetch_info, daemon=True).start()

    def _fetch_info(self) -> None:
        try:
            self.station_info = info.lookup_station(self.layer.workspace) or ""
        except Exception as e:
            self.station_info = f"could not look up the station: {e}"
        try:
            self.native = api.native_size(self.layer)
        except Exception as e:
            self.native = f"unknown ({e})"

    def _info_lines(self, index: int, width: int) -> list[str]:
        sections = info.describe(
            self.layers,
            self.layer.product,
            station=self.station_info,
            count=len(self.times),
            overlays=self.overlays,
            size=self.size,
            native=self.native,
            current=index,
            alerts=self.alerts[index] if self.timed else None,
        )
        return [
            f"{CSI}1m{line}{CSI}0m" if line and not line.startswith(" ") else line
            for line in info.text_lines(sections, width)
        ]

    def _fetch_texts(self, messages: Messages) -> None:
        for alert in messages.alerts:
            if self.messages is not messages:
                return
            if alert.url not in self.texts:
                try:
                    self.texts[alert.url] = api.fetch_alert_text(alert)
                except Exception as e:
                    self.texts[alert.url] = e

    def _message_lines(self, alerts: list[api.Alert], width: int) -> list[str]:
        def wrap(text: str, indent: str = "") -> list[str]:
            out = []
            for line in text.splitlines():
                out += textwrap.wrap(
                    line, width, initial_indent=indent, subsequent_indent=indent
                ) or [""]
            return out

        if not alerts:
            return ["No active alerts in view for this frame."]
        lines: list[str] = []
        for i, alert in enumerate(alerts, 1):
            color = SIG_COLORS.get(alert.sig)
            title = f"{i}/{len(alerts)}  {alert.event}  {alert.wfo}"[:width]
            lines.append(f"{CSI}1;{color}m{title}{CSI}0m" if color else f"{CSI}1m{title}{CSI}0m")
            text = self.texts.get(alert.url)
            if text is None:
                lines.append("loading...")
            elif isinstance(text, Exception):
                lines += wrap(f"could not load message: {text}")
            else:
                if text.headline:
                    lines += wrap(text.headline)
                if text.area:
                    lines += wrap(f"Areas: {text.area}")
                for body in (text.description, text.instruction):
                    if body:
                        lines.append("")
                        lines += wrap(body)
            lines += ["\u2500" * min(width, 72), ""]
        return lines

    def _draw_messages(self) -> None:
        messages = self.messages
        assert messages is not None
        rows, cols = self.term.size()[:2]
        rows, cols = rows or 24, cols or 80
        if messages.kind == "info":
            lines = self._info_lines(messages.index, max(cols - 1, 20))
        else:
            lines = self._message_lines(messages.alerts, max(cols - 1, 20))
        page = max(rows - 1, 1)
        messages.offset = min(max(messages.offset, 0), max(len(lines) - page, 0))
        shown = lines[messages.offset : messages.offset + page]
        body = shown + [""] * (page - len(shown))
        loaded = sum(a.url in self.texts for a in messages.alerts)
        when = api.parse_time(self.times[messages.index])
        what = "station info" if messages.kind == "info" else "alerts"
        footer = (
            f"{what} at {when:%H:%M} UTC  lines {messages.offset + 1}-"
            f"{messages.offset + len(shown)}/{len(lines)}"
        )
        if loaded < len(messages.alerts):
            footer += f"  loading {loaded}/{len(messages.alerts)}..."
        back = "i" if messages.kind == "info" else "m"
        footer += f"  \u2191/\u2193 PgUp/PgDn: scroll  {back}/esc: back  q: quit"
        screen = (
            f"{CSI}H{CSI}2J"
            + "".join(f"{CSI}{y};1H{fill_line(line, cols)}" for y, line in enumerate(body, 1))
            + f"{CSI}{rows};1H{fill_line(f'{CSI}7m{footer[:cols]}', cols)}"
        )
        if screen != messages.drawn:
            messages.drawn = screen
            self.term.write(screen)

    def _scroll_messages(self, key: str) -> None:
        messages = self.messages
        assert messages is not None
        page = max((self.term.size()[0] or 24) - 2, 1)
        delta = {"up": -1, "down": 1, "pageup": -page, "pagedown": page}
        if key == "home":
            messages.offset = 0
        elif key == "end":
            messages.offset = sys.maxsize  # Clamped when drawn.
        else:
            messages.offset += delta[key]

    def run(self) -> str:
        """Play until quit; return "quit", or "station" to switch stations."""
        n = len(self.times)
        self.start()

        current, target, playing = self._position
        if current is None or self.frames[current] is None:
            # A frame not loaded yet is drawn by the loop once it is.
            self.term.write(f"{CSI}H{CSI}2J{ESC}7")
            self._status = ""
            self._panel = []
            self._shown_set = None
        else:
            self._show(current)
        next_due = time.monotonic() + self.delay

        while True:
            if self.messages is not None:
                self._draw_messages()
                key = self.term.read_key(0.1)
                if key == "quit":
                    return "quit"
                if key == "esc" or key == self.messages.kind:
                    self.messages = None
                    assert current is not None
                    self._show(current)
                elif key == "messages" and self.timed:
                    self._open_messages(self.messages.index)
                elif key == "info":
                    self._open_info(self.messages.index)
                elif key in SCROLL_KEYS:
                    self._scroll_messages(key)
                continue

            now = time.monotonic()
            if playing and current is not None and target == current and now >= next_due:
                if current < n - 1:
                    target = current + 1
                elif self.loop and n > 1:
                    target = 0
                else:
                    playing = False

            # After a toggle, redraw once the current frame is loaded.
            if (
                current is not None
                and target == current
                and self._shown_set is not self.frames
                and self.frames[current] is not None
            ):
                self._show(current)

            if target != current and self.frames[target] is not None:
                self._show(target)
                current = target
                next_due = now + self.delay

            self._draw_status(self._status_text(current, target, playing))
            self._draw_panel(current)

            key = self.term.read_key(0.1)
            if key in ("quit", "esc"):
                return "quit"
            if key == "station" and self.station_count > 1:
                self._position = (current, target, playing)
                return "station"
            if key == "messages" and self.timed and current is not None:
                playing = False
                target = current
                self._open_messages(current)
            elif key == "info" and current is not None:
                playing = False
                target = current
                self._open_info(current)
            elif key == "loop":
                self.loop = not self.loop
            elif key in ("hazards", "warnings"):
                self._toggle_overlay(key, current)
            elif key in self.DECORATIONS and getattr(self, key):
                self.toggle_decoration(key, current)
            elif key == "space":
                if playing:
                    playing = False
                    if current is not None:
                        target = current
                else:
                    playing = True
                    if current == n - 1 and target == current and not self.loop:
                        target = 0  # Replay from the start.
                    next_due = time.monotonic() + self.delay
            elif key in ("left", "right"):
                playing = False
                base = target if current is None else current
                step = -1 if key == "left" else 1
                target = min(max(base + step, 0), n - 1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=(
            "Show the most recent NOAA radar captures for a station or region "
            "as a sixel slideshow."
        ),
        epilog=overlays_epilog()
        + ". keys: space play/pause, left/right step, m read alert messages "
        "(with hazards/warnings), i station info, h/w show/hide hazards/warnings, l loop on/off, "
        "t show/hide markers, n show/hide stations (with --show-stations), a show/hide state "
        "labels, c show/hide city labels, s next station "
        "(with several -s), q or esc quit",
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "-l",
        "--list",
        nargs="?",
        const="",
        metavar="FILTER",
        help="list stations, optionally filtered by ID, name or WFO",
    )
    source.add_argument(
        "-s",
        "--station",
        action="append",
        help="station ID, e.g. KABX; repeat to cycle between stations with the s key",
    )
    source.add_argument(
        "-r",
        "--region",
        type=str.lower,
        choices=api.REGIONS,
        help="show a regional MRMS mosaic instead of a single station",
    )
    parser.add_argument(
        "-i",
        "--info",
        action="store_true",
        help="show everything known about the selected station or region (its "
        "location, product, captures and products) and exit",
    )
    parser.add_argument(
        "--products",
        action="store_true",
        help="list the products for the selected station or region, marking the "
        "one selected and the captures that would be shown",
    )
    add_view_options(
        parser,
        size_help="maximum image width/height in pixels (default: %(default)s; "
        "shrunk to fit the terminal)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="skip the terminal sixel support check",
    )
    add_version(parser)
    return parser


def print_stations(filter_text: str) -> None:
    needle = filter_text.lower()
    stations = [
        s
        for s in api.list_stations()
        if needle in s.id or needle in s.name.lower() or needle in s.wfo.lower()
    ]
    if not stations:
        print(f"no stations match {filter_text!r}", file=sys.stderr)
        return
    width = max(len("NAME"), *(len(s.name) for s in stations)) + 2
    print(f"{'ID':<6}{'NAME':<{width}}{'WFO':<6}{'LAT':>9}{'LON':>11}")
    for s in stations:
        lat = f"{s.lat:9.4f}" if s.lat is not None else " " * 9
        lon = f"{s.lon:11.4f}" if s.lon is not None else " " * 11
        print(f"{s.id.upper():<6}{s.name:<{width}}{s.wfo:<6}{lat}{lon}")


def print_info(
    layers: dict[str, api.Layer], product: str, count: int, overlays: tuple[str, ...]
) -> None:
    """Print what -i shows: the station, product, captures and products."""
    workspace = layers[product].workspace
    try:
        station: api.Station | str | None = info.lookup_station(workspace)
    except api.ApiError as e:
        station = f"could not look up the station: {e}"
    try:
        native: int | str = api.native_size(layers[product])
    except api.ApiError as e:
        native = f"unknown ({e})"
    sections = info.describe(
        layers, product, station=station, count=count, overlays=overlays, native=native
    )
    print("\n".join(info.text_lines(sections)))


def print_products(
    layers: dict[str, api.Layer], selected: str, count: int, overlays: list[str]
) -> None:
    """List products, marking the selection and the captures -n would show."""
    workspace = next(iter(layers.values())).workspace.upper()
    plural = "capture" if count == 1 else "captures"
    print(f"{workspace} products (* = selected; showing newest {count} {plural}):")
    width = max(len(p) for p in layers) + 2
    for product, layer in sorted(layers.items()):
        mark = "*" if product == selected else " "
        shown = list(layer.times[-count:])
        print(
            f"{mark} {product:<{width}}{len(shown):>3}/{len(layer.times):<3} "
            f"{info.time_range(shown):<29} {layer.title}"
        )
    if overlays:
        print("\nOverlays:")
        for name in overlays:
            o = api.OVERLAYS[name]
            timing = "matched to each frame's time" if o.timed else "static"
            print(f"  {name:<{width}}{o.layer:<20} {timing:<29} {o.description}")


def place_stations(
    stations: list[api.Station],
    bbox: tuple[float, float, float, float],
    size: tuple[int, int],
    exclude: str,
    labels: bool,
) -> list[tuple[float, float, str]]:
    """Pixel positions of the stations on the map apart from exclude, and their labels."""
    placed = []
    for station in info.stations_within(stations, bbox, exclude):
        assert station.lat is not None and station.lon is not None
        pos = render.marker_position(bbox, size, station.lat, station.lon)
        if pos is not None:
            placed.append((*pos, info.station_label(station) if labels else ""))
    return placed


def fit_size(term: Terminal, layer: api.Layer, size: int, legend: bool) -> tuple[int, int]:
    """Map size from --size, shrunk if the terminal reports a smaller window."""
    term_size = term.size()
    rows, _, xpix, ypix = term_size
    box = min(size, xpix) if xpix else size

    def fit(lines: int) -> tuple[int, int]:
        max_height = None
        if ypix and rows:
            cell_height = ypix / rows
            # Leave room for the legend, the lines below and sixel band rounding.
            reserved = (lines + 1) * cell_height + 6
            if legend:
                reserved += 30 + 2 * render.LEGEND_PAD
            max_height = max(int(ypix - reserved), 32)
        return render.map_size(layer.bbox, box, max_height)

    map_size = fit(STATUS_LINES)
    if side_panel(term_size, map_size) is None:
        # No room beside the map: the alert summary goes under the status line.
        map_size = fit(STATUS_LINES + 1)
    return map_size


def cycle_stations(shows: list[Slideshow]) -> None:
    """Run each station's slideshow in turn as the s key is pressed."""
    i = 0
    while shows[i].run() == "station":
        nxt = shows[(i + 1) % len(shows)]
        # The l, t, n, a, c, h and w toggles carry over to the next station.
        nxt.loop = shows[i].loop
        for name in nxt.DECORATIONS:
            on = getattr(shows[i], f"show_{name}")
            if on != getattr(nxt, f"show_{name}"):
                nxt.set_decoration(name, on, nxt._position[0])
        for name in ("hazards", "warnings"):
            if (name in shows[i].overlays) != (name in nxt.overlays):
                nxt._toggle_overlay(name, nxt._position[0])
        i = (i + 1) % len(shows)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    api.USER_AGENT = f"{PROG}/{__version__}"
    api.cache = Cache(args.cache_dir or default_dir(), args.cache_size * 1024 * 1024)

    try:
        if args.list is not None:
            print_stations(args.list)
            return 0
        # Keep the order given, dropping repeats.
        workspaces = list(dict.fromkeys(s.lower() for s in args.station or ()))
        if args.region:
            workspaces = [args.region]
        if not workspaces:
            parser.error("one of --list, --station or --region is required")
        overlays = tuple(dict.fromkeys(args.overlay))

        # Check every station before showing anything.
        selected: list[tuple[dict[str, api.Layer], str]] = []
        for workspace in workspaces:
            layers = api.workspace_layers(workspace)
            product = args.product or api.default_product(layers)
            if product not in layers:
                parser.error(
                    f"{workspace.upper()} has no product {product!r} "
                    f"(available: {', '.join(sorted(layers))})"
                )
            selected.append((layers, product))
        if args.info or args.products:
            for i, (layers, product) in enumerate(selected):
                if i:
                    print()
                if args.info:
                    print_info(layers, product, args.count, overlays)
                if args.info and args.products:
                    print()
                if args.products:
                    print_products(layers, product, args.count, list(overlays))
            return 0

        shown: list[tuple[api.Layer, list[str], dict[str, api.Layer]]] = []
        for layers, product in selected:
            layer = layers[product]
            times = list(layer.times[-args.count :])
            if not times:
                raise api.ApiError(f"no captures available for {layer.name}")
            shown.append((layer, times, layers))

        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            parser.error("the slideshow needs an interactive terminal")

        stations: list[api.Station] = []
        if args.show_stations:
            try:
                stations = api.list_stations()
            except api.ApiError as e:
                print(f"{PROG}: can't show stations: {e}", file=sys.stderr)

        with Terminal() as term:
            if not args.force and term.supports_sixel() is False:
                raise api.ApiError(
                    "this terminal does not report sixel support (use --force to try anyway)"
                )
            shows = []
            for i, (layer, times, layers) in enumerate(shown):
                size = fit_size(term, layer, args.size, not args.no_legend)
                # Warnings go to the main screen, which is restored on exit.
                markers = place_markers(
                    list(dict.fromkeys(args.marker)),
                    layer.bbox,
                    size,
                    layer.workspace.upper() if len(shown) > 1 else "",
                )
                shows.append(
                    Slideshow(
                        term,
                        layer,
                        times,
                        size,
                        args.theme,
                        args.delay,
                        args.loop,
                        legend=not args.no_legend,
                        overlays=overlays,
                        markers=markers,
                        marker_color=args.marker_color,
                        marker_opacity=args.marker_opacity / 100,
                        marker_size=args.marker_size,
                        station_index=i,
                        station_count=len(shown),
                        layers=layers,
                        stations=place_stations(
                            stations, layer.bbox, size, layer.workspace, args.station_labels
                        ),
                        station_color=args.station_color,
                        station_opacity=args.station_opacity / 100,
                        station_size=args.station_size,
                        states=labels.place_states(
                            layer.bbox, size, args.state_label_size, render.measure_state_label
                        ),
                        state_color=args.state_label_color,
                        state_opacity=args.state_label_opacity / 100,
                        show_states=args.state_labels,
                        cities=labels.place_cities(
                            layer.bbox, size, args.city_label_size, render.measure_city_label
                        ),
                        city_color=args.city_label_color,
                        city_opacity=args.city_label_opacity / 100,
                        city_size=args.city_label_size,
                        show_cities=args.city_labels,
                    )
                )
            term.enter_alt_screen()
            cycle_stations(shows)
    except api.ApiError as e:
        print(f"{PROG}: error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
