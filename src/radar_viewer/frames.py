"""Background loading of a station's frames and alerts, shared by the programs."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from radar_data import api

from . import __version__, render


@dataclass(frozen=True)
class AlertGroup:
    """The alerts of one event type, for listing beside the map."""

    event: str
    # Significance of the first (most severe) one; see api.Alert.
    sig: str
    count: int
    offices: tuple[str, ...]
    ends: datetime | None


def group_alerts(alerts: list[api.Alert]) -> list[AlertGroup]:
    """Alerts by event type, in the order given (most severe first)."""
    groups: dict[str, list[api.Alert]] = {}
    for alert in alerts:
        groups.setdefault(alert.event, []).append(alert)
    return [
        AlertGroup(
            event=event,
            sig=group[0].sig,
            count=len(group),
            offices=tuple(sorted({a.wfo for a in group if a.wfo})),
            ends=max((a.ends for a in group if a.ends), default=None),
        )
        for event, group in groups.items()
    ]


class FrameLoader:
    """Fetches a layer's frames serially in a background thread.

    For each frame slot, frames holds the finished frame, the exception that
    stopped it, or None while pending; alerts holds the alerts in view,
    filled in before the frame itself (only with timed overlays). A set of
    frames is kept per combination of overlays and of the markers and
    stations shown (show_markers, show_stations), and a set of alerts per
    combination of overlays, so toggling one back is instant. Toggling the
    markers or stations draws the frames again from their maps, which are
    kept for that (only with markers or stations).

    compose draws each fetched map with the legend, stations and markers,
    and encode turns the result into what frames holds. With a cache_format
    name, its output (which must then be bytes) is kept in the shared cache
    under that name. on_update is called from the fetch thread whenever a
    slot is filled.
    """

    cache_format: str | None = None

    def __init__(
        self,
        layer: api.Layer,
        times: list[str],
        size: tuple[int, int],
        theme: str,
        legend: bool,
        overlays: tuple[str, ...] = (),
        markers: list[tuple[float, float, str]] | None = None,
        marker_color: tuple[int, int, int] | None = None,
        marker_opacity: float = render.MARKER_OPACITY,
        marker_size: int = render.PIN_HEIGHT,
        on_update: Callable[[], None] | None = None,
        stations: list[tuple[float, float, str]] | None = None,
        station_color: tuple[int, int, int] | None = None,
        station_opacity: float = render.STATION_OPACITY,
        station_size: int = render.TOWER_HEIGHT,
    ) -> None:
        self.layer = layer
        self.times = times
        self.size = size
        self.theme = theme
        self.legend = legend
        self.overlays = overlays
        # Marker and station pixel positions and labels, already limited to
        # the map.
        self.markers = markers or []
        self.marker_color = marker_color
        self.marker_opacity = marker_opacity
        self.marker_size = marker_size
        self.stations = stations or []
        self.station_color = station_color
        self.station_opacity = station_opacity
        self.station_size = station_size
        self.show_markers = True
        self.show_stations = True
        self.on_update = on_update
        self._frames: dict[tuple, list] = {}
        self._alerts: dict[tuple[str, ...], list] = {}
        # Fetched maps by (overlays, frame), to draw again on a toggle.
        self._maps: dict[tuple[tuple[str, ...], int], bytes] = {}
        # Drawn by the fetcher when first needed.
        self._station_layer: Any = None
        self._marker_layer: Any = None
        self._select()
        self._fetcher: threading.Thread | None = None
        # Wakes the fetcher when a toggle gives it more to fetch.
        self._wake = threading.Condition()
        # Frame the fetcher starts from: the one on screen when toggled.
        self._fetch_from = 0
        self._stopped = False

    def compose(self, png: bytes, legend, layers: list) -> Any:
        """The image for a fetched map, with any legend, station and marker layers."""
        return render.compose(png, legend, self.theme, layers)

    def encode(self, image) -> Any:
        return image

    def decorations(self) -> tuple[bool, bool]:
        """Whether markers and stations are drawn: shown, and there are any."""
        return (
            bool(self.markers) and self.show_markers,
            bool(self.stations) and self.show_stations,
        )

    def _select(self) -> None:
        """Point frames and alerts at the sets for the current toggles."""
        self.timed = tuple(o for o in api.OVERLAYS if o in self.overlays and api.OVERLAYS[o].timed)
        key = tuple(o for o in api.OVERLAYS if o in self.overlays)
        n = len(self.times)
        self.frames = self._frames.setdefault((key, *self.decorations()), [None] * n)
        self.alerts = self._alerts.setdefault(key, [None] * n)

    def start(self) -> None:
        if self._fetcher is None:
            self._fetcher = threading.Thread(target=self._fetch_all, daemon=True)
            self._fetcher.start()

    def stop(self) -> None:
        """Stop fetching once the frame in progress is done."""
        with self._wake:
            self._stopped = True
            self._wake.notify()

    def _reselect(self, current: int | None) -> None:
        """Switch to the frame sets for the toggles, fetching any missing from current on."""
        with self._wake:
            self._select()
            self._fetch_from = current or 0
            self._wake.notify()

    def set_overlays(self, overlays: tuple[str, ...], current: int | None) -> None:
        """Show these overlays, fetching any missing frames from current on."""
        self.overlays = overlays
        self._reselect(current)

    def set_decorations(self, markers: bool, stations: bool, current: int | None) -> None:
        """Show or hide the markers and stations, drawing any missing frames from current on."""
        self.show_markers, self.show_stations = markers, stations
        self._reselect(current)

    def _toggle_overlay(self, name: str, current: int | None) -> None:
        if name in self.overlays:
            overlays = tuple(o for o in self.overlays if o != name)
        else:
            overlays = self.overlays + (name,)
        self.set_overlays(overlays, current)

    def loaded(self) -> int:
        return sum(f is not None for f in self.frames)

    def _next_fetch(self) -> tuple | None:
        """The overlays, timed overlays, decorations, frame and alert sets, and frame to fetch next."""
        n = len(self.times)
        for k in range(n):
            i = (self._fetch_from + k) % n
            if self.frames[i] is None:
                return self.overlays, self.timed, self.decorations(), self.frames, self.alerts, i
        return None

    def _render_key(
        self,
        ts: str,
        overlays: tuple[str, ...],
        tag: str | None,
        legend: str | None,
        decorations: tuple[bool, bool],
    ) -> str | None:
        """Cache key for an encoded frame; None if it can't be cached (yet).

        tag is the overlay snapshots (see api.snapshot_tag), legend a digest
        of the legend image.
        """
        if tag is None or self.cache_format is None:
            return None
        # Everything the encoded image depends on; the version covers changes
        # to how frames are drawn and encoded.
        spec: list = [
            self.cache_format,
            __version__,
            self.layer.qualified_name,
            self.layer.bbox,
            ts,
            self.size,
            self.theme,
            overlays,
            tag,
            legend,
        ]
        markers, stations = decorations
        if markers:
            spec += [self.markers, self.marker_color, self.marker_opacity, self.marker_size]
        if stations:
            spec += [
                "stations",
                self.stations,
                self.station_color,
                self.station_opacity,
                self.station_size,
            ]
        return json.dumps(spec)

    @staticmethod
    def _load(key: str | None) -> Any:
        entry = api.cache.get(key) if key else None
        return entry.data if entry else None

    def _encode(self, key: str | None, image) -> Any:
        data = self.encode(image)
        if key:
            api.cache.put(key, data)
        return data

    def _updated(self) -> None:
        if self.on_update is not None:
            self.on_update()

    def _layers(self, decorations: tuple[bool, bool]) -> list:
        """The station and marker layers to draw, bottom first; made once each."""
        markers, stations = decorations
        layers = []
        if stations:
            if self._station_layer is None:
                self._station_layer = render.station_layer(
                    self.size,
                    self.stations,
                    self.station_color,
                    self.station_opacity,
                    self.station_size,
                )
            layers.append(self._station_layer)
        if markers:
            if self._marker_layer is None:
                self._marker_layer = render.marker_layer(
                    self.size,
                    self.markers,
                    self.theme,
                    self.marker_color,
                    self.marker_opacity,
                    self.marker_size,
                )
            layers.append(self._marker_layer)
        return layers

    def _fetch_all(self) -> None:
        legend = legend_id = None
        if self.legend:
            try:
                png = api.fetch_legend(self.layer)
                legend = render.load_legend(png)
                legend_id = hashlib.sha256(png).hexdigest()
            except Exception:
                pass  # The legend is optional; frames still render without it.
        # Maps are kept to draw again only if a toggle can need them.
        keep_maps = bool(self.markers or self.stations)
        # Fetched the first time a timed overlay is shown.
        snapshots: dict[str, tuple[str, ...]] | Exception | None = None
        while True:
            with self._wake:
                while not self._stopped and (work := self._next_fetch()) is None:
                    self._wake.wait()
                if self._stopped:
                    return
            overlays, timed, decorations, frames, alerts, i = work
            ts = self.times[i]
            if timed and alerts[i] is None:
                if snapshots is None:
                    try:
                        snapshots = api.overlay_times()
                    except Exception as e:
                        snapshots = e
                try:
                    if isinstance(snapshots, Exception):
                        raise snapshots
                    alerts[i] = api.fetch_alerts(timed, self.layer.bbox, ts, snapshots)
                except Exception as e:
                    alerts[i] = e
                self._updated()
            known = snapshots if isinstance(snapshots, dict) else None
            tag = api.snapshot_tag(overlays, ts, known)
            try:
                key = self._render_key(ts, overlays, tag, legend_id, decorations)
                frame = self._load(key)
                if frame is None:
                    png = self._maps.get((overlays, i))
                    if png is None:
                        png = api.fetch_frame(
                            self.layer,
                            ts,
                            *self.size,
                            render.bgcolor(self.theme),
                            overlays,
                            snapshots=known,
                        )
                        if keep_maps:
                            self._maps[(overlays, i)] = png
                    frame = self._encode(key, self.compose(png, legend, self._layers(decorations)))
                frames[i] = frame
            except Exception as e:
                frames[i] = e
            self._updated()
