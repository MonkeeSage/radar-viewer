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
    frames is kept per combination of overlays and of the decorations shown
    (show_markers, show_stations, show_states, show_cities), and a set of
    alerts per combination of overlays, so toggling one back is instant.
    Toggling a decoration draws the frames again from their maps, which are
    kept for that (only with decorations to toggle).

    compose draws each fetched map with the legend and decorations,
    and encode turns the result into what frames holds. With a cache_format
    name, its output (which must then be bytes) is kept in the shared cache
    under that name. on_update is called from the fetch thread whenever a
    slot is filled.
    """

    cache_format: str | None = None
    # What can be drawn on the maps, in the order of decorations(); each
    # is drawn if its show_<name> is set and there are any.
    DECORATIONS = ("markers", "stations", "states", "cities")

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
        states: list[tuple[float, float, str, int]] | None = None,
        state_color: tuple[int, int, int] | None = None,
        state_opacity: float = render.STATE_LABEL_OPACITY,
        show_states: bool = False,
        cities: list[tuple[float, float, float, float, str]] | None = None,
        city_color: tuple[int, int, int] | None = None,
        city_opacity: float = render.CITY_LABEL_OPACITY,
        city_size: int = render.CITY_LABEL_SIZE,
        show_cities: bool = False,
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
        # State and city labels, placed whether shown or not (see
        # labels.place_states and place_cities), so they can be toggled on.
        self.states = states or []
        self.state_color = state_color
        self.state_opacity = state_opacity
        self.cities = cities or []
        self.city_color = city_color
        self.city_opacity = city_opacity
        self.city_size = city_size
        self.show_markers = True
        self.show_stations = True
        self.show_states = show_states
        self.show_cities = show_cities
        self.on_update = on_update
        self._frames: dict[tuple, list] = {}
        self._alerts: dict[tuple[str, ...], list] = {}
        # Fetched maps by (overlays, frame), to draw again on a toggle.
        self._maps: dict[tuple[tuple[str, ...], int], bytes] = {}
        # Drawn by the fetcher when first needed.
        self._layer_cache: dict[str, Any] = {}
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

    def decorations(self) -> tuple[bool, ...]:
        """Whether each of DECORATIONS is drawn: shown, and there are any."""
        return tuple(
            bool(getattr(self, name)) and getattr(self, f"show_{name}")
            for name in self.DECORATIONS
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

    def set_decoration(self, name: str, on: bool, current: int | None) -> None:
        """Show or hide one of DECORATIONS, drawing any missing frames from current on."""
        setattr(self, f"show_{name}", on)
        self._reselect(current)

    def toggle_decoration(self, name: str, current: int | None) -> None:
        self.set_decoration(name, not getattr(self, f"show_{name}"), current)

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
        decorations: tuple[bool, ...],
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
        markers, stations, states, cities = decorations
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
        if states:
            spec += ["states", self.states, self.state_color, self.state_opacity]
        if cities:
            spec += ["cities", self.cities, self.city_color, self.city_opacity, self.city_size]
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

    def _make_layer(self, name: str) -> Any:
        if name == "states":
            return render.state_label_layer(
                self.size, self.states, self.theme, self.state_color, self.state_opacity
            )
        if name == "cities":
            return render.city_label_layer(
                self.size,
                self.cities,
                self.theme,
                self.city_color,
                self.city_opacity,
                self.city_size,
            )
        if name == "stations":
            return render.station_layer(
                self.size,
                self.stations,
                self.station_color,
                self.station_opacity,
                self.station_size,
            )
        return render.marker_layer(
            self.size,
            self.markers,
            self.theme,
            self.marker_color,
            self.marker_opacity,
            self.marker_size,
        )

    def _layers(self, decorations: tuple[bool, ...]) -> list:
        """The decoration layers to draw, bottom first; made once each.

        State labels go at the bottom, then city labels, stations and markers.
        """
        shown = dict(zip(self.DECORATIONS, decorations))
        layers = []
        for name in ("states", "cities", "stations", "markers"):
            if shown[name]:
                if name not in self._layer_cache:
                    self._layer_cache[name] = self._make_layer(name)
                layers.append(self._layer_cache[name])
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
        keep_maps = any(getattr(self, name) for name in self.DECORATIONS)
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
