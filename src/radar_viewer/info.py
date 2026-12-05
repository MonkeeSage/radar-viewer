"""Station information for -i/--info and the i key, shared by the programs."""

from __future__ import annotations

import statistics
import textwrap
from dataclasses import dataclass
from datetime import datetime, timezone

from radar_data import api


@dataclass(frozen=True)
class Section:
    title: str
    # (label, value); the Products section's labels are product names,
    # with "*" before the one shown.
    rows: tuple[tuple[str, str], ...]


def lookup_station(workspace: str) -> api.Station | None:
    """The station's entry in the station list; None for regions or if missing."""
    if workspace in api.REGIONS:
        return None
    return next((s for s in api.list_stations() if s.id == workspace), None)


def stations_within(
    stations: list[api.Station], bbox: tuple[float, float, float, float], exclude: str = ""
) -> list[api.Station]:
    """The stations located inside bbox, apart from the one whose ID is exclude."""
    return [
        s
        for s in stations
        if s.id != exclude
        and s.lat is not None
        and s.lon is not None
        and bbox[0] <= s.lon <= bbox[2]
        and bbox[1] <= s.lat <= bbox[3]
    ]


def station_label(station: api.Station) -> str:
    """A station's ID and name for its map label, or just its ID if it has no name."""
    if station.name:
        return f"{station.id.upper()} - {station.name}"
    return station.id.upper()


def kind(workspace: str) -> str:
    if workspace in api.REGIONS:
        return "MRMS regional mosaic"
    if workspace.startswith("t"):
        return "TDWR (Terminal Doppler Weather Radar)"
    return "NEXRAD (WSR-88D)"


def time_range(times: list[str] | tuple[str, ...]) -> str:
    if not times:
        return "no captures"
    first, last = api.parse_time(times[0]), api.parse_time(times[-1])
    if first == last:
        return f"{first:%Y-%m-%d %H:%M} UTC"
    if first.date() == last.date():
        return f"{first:%Y-%m-%d %H:%M}–{last:%H:%M} UTC"
    return f"{first:%Y-%m-%d %H:%M} – {last:%Y-%m-%d %H:%M} UTC"


def _lat(value: float) -> str:
    return f"{abs(value):.4f}°{'N' if value >= 0 else 'S'}"


def _lon(value: float) -> str:
    return f"{abs(value):.4f}°{'E' if value >= 0 else 'W'}"


def _interval(times: tuple[str, ...]) -> str | None:
    """The usual time between captures, e.g. "about every 7 min"."""
    if len(times) < 2:
        return None
    parsed = [api.parse_time(t) for t in times]
    gaps = [(b - a).total_seconds() / 60 for a, b in zip(parsed, parsed[1:])]
    return f"about every {statistics.median(gaps):.0f} min"


def _age(when: datetime, now: datetime) -> str:
    return f"{int((now - when).total_seconds() // 60)} min ago"


def describe(
    layers: dict[str, api.Layer],
    product: str,
    *,
    station: api.Station | str | None = None,
    count: int,
    overlays: tuple[str, ...] = (),
    size: tuple[int, int] | None = None,
    native: int | str | None = None,
    current: int | None = None,
    alerts: list[api.Alert] | Exception | None = None,
    now: datetime | None = None,
) -> list[Section]:
    """Everything known about a station and what is shown of it.

    station is its entry in the station list, or a note in its place (e.g.
    "loading..."); native the server's resolution, or a note likewise.
    current is the frame on screen among the newest count captures, with
    alerts the alerts in view on it (None if not looked up).
    """
    now = now or datetime.now(timezone.utc)
    layer = layers[product]
    workspace = layer.workspace

    rows = [("ID", workspace.upper()), ("Type", kind(workspace))]
    if isinstance(station, api.Station):
        if station.name:
            rows.append(("Name", station.name))
        if station.wfo:
            rows.append(("Forecast office", station.wfo))
        if station.lat is not None and station.lon is not None:
            rows.append(("Location", f"{_lat(station.lat)}, {_lon(station.lon)}"))
    elif station:
        rows.append(("Name", station))
    west, south, east, north = layer.bbox
    rows.append(("Coverage", f"{_lat(south)} to {_lat(north)}, {_lon(west)} to {_lon(east)}"))
    sections = [Section("Station", tuple(rows))]

    shown = layer.times[-count:]
    rows = [
        ("Product", f"{product} – {layer.title}" if layer.title else product),
        ("Layer", layer.qualified_name),
    ]
    if layer.style:
        rows.append(("Style", layer.style))
    rows.append(("Captures", f"{len(layer.times)}, {time_range(layer.times)}"))
    interval = _interval(layer.times)
    if interval:
        rows.append(("Interval", interval))
    if layer.times:
        rows.append(("Latest", _age(api.parse_time(layer.times[-1]), now)))
    rows.append(("Showing", f"newest {len(shown)}, {time_range(shown)}"))
    rows.append(("Overlays", ", ".join(overlays) if overlays else "none"))
    if size is not None:
        rows.append(("Frame size", f"{size[0]}×{size[1]} px"))
    if native is not None:
        value = f"{native} px on the longest side" if isinstance(native, int) else native
        rows.append(("Server resolution", value))
    sections.append(Section("Product", tuple(rows)))

    if current is not None and current < len(shown):
        when = api.parse_time(shown[current])
        rows = [
            ("Capture", f"{current + 1}/{len(shown)}"),
            ("Time", f"{when:%Y-%m-%d %H:%M:%S} UTC ({_age(when, now)})"),
        ]
        if isinstance(alerts, Exception):
            rows.append(("Alerts in view", f"could not load: {alerts}"))
        elif alerts is not None:
            events = len({a.event for a in alerts})
            rows.append(
                ("Alerts in view", f"{len(alerts)} ({events} event types)" if alerts else "none")
            )
        sections.append(Section("Current frame", tuple(rows)))

    rows = []
    for name, other in sorted(layers.items()):
        latest = (
            f", latest {api.parse_time(other.times[-1]):%H:%M} UTC" if other.times else ""
        )
        title = f"{other.title} – " if other.title else ""
        rows.append(
            (f"{'*' if name == product else ' '} {name}", f"{title}{len(other.times)} captures{latest}")
        )
    sections.append(Section("Products", tuple(rows)))
    return sections


def text_lines(sections: list[Section], width: int | None = None) -> list[str]:
    """Sections as plain lines, values aligned, wrapped under the value if width."""
    lines: list[str] = []
    for section in sections:
        if lines:
            lines.append("")
        lines.append(section.title)
        products = section.title == "Products"
        labels = [label if products else f"{label}:" for label, _ in section.rows]
        column = max(len(label) for label in labels) + 3
        for label, (_, value) in zip(labels, section.rows):
            line = f"  {label:<{column - 3}} {value}"
            if width is None:
                lines.append(line)
            else:
                lines += textwrap.wrap(line, width, subsequent_indent=" " * column) or [""]
    return lines
