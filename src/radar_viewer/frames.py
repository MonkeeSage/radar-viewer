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
    stopped it, or None while pending; plain holds the same frames without
    markers, filled in just before frames (only with markers); alerts holds
    the alerts in view, filled in before the frame itself (only with timed
    overlays). A set of each is kept per combination of overlays, so
    toggling one back is instant.

    compose draws each fetched map with the legend and markers, and encode
    turns the result into what frames holds. With a
    cache_format name, its output (which must then be bytes) is kept in the
    shared cache under that name. on_update is called from the fetch thread
    whenever a slot is filled.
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
    ) -> None:
        self.layer = layer
        self.times = times
        self.size = size
        self.theme = theme
        self.legend = legend
        self.overlays = overlays
        # Marker pixel positions and labels, already limited to the map.
        self.markers = markers or []
        self.marker_color = marker_color
        self.marker_opacity = marker_opacity
        self.marker_size = marker_size
        self.on_update = on_update
        self._cache: dict[tuple[str, ...], tuple[list, list, list]] = {}
        self._select()
        self._fetcher: threading.Thread | None = None
        # Wakes the fetcher when an overlay toggle gives it more to fetch.
        self._wake = threading.Condition()
        # Frame the fetcher starts from: the one on screen when toggled.
        self._fetch_from = 0
        self._stopped = False

    def compose(self, png: bytes, legend, markers) -> Any:
        """The image for a fetched map, with any legend and marker layer."""
        return render.compose(png, legend, self.theme, markers)

    def encode(self, image) -> Any:
        return image

    def _select(self) -> None:
        """Point frames, plain and alerts at the set for the current overlays."""
        self.timed = tuple(o for o in api.OVERLAYS if o in self.overlays and api.OVERLAYS[o].timed)
        key = tuple(o for o in api.OVERLAYS if o in self.overlays)
        n = len(self.times)
        self.frames, self.plain, self.alerts = self._cache.setdefault(
            key, ([None] * n, [None] * n, [None] * n)
        )

    def start(self) -> None:
        if self._fetcher is None:
            self._fetcher = threading.Thread(target=self._fetch_all, daemon=True)
            self._fetcher.start()

    def stop(self) -> None:
        """Stop fetching once the frame in progress is done."""
        with self._wake:
            self._stopped = True
            self._wake.notify()

    def set_overlays(self, overlays: tuple[str, ...], current: int | None) -> None:
        """Show these overlays, fetching any missing frames from current on."""
        with self._wake:
            self.overlays = overlays
            self._select()
            self._fetch_from = current or 0
            self._wake.notify()

    def _toggle_overlay(self, name: str, current: int | None) -> None:
        if name in self.overlays:
            overlays = tuple(o for o in self.overlays if o != name)
        else:
            overlays = self.overlays + (name,)
        self.set_overlays(overlays, current)

    def loaded(self) -> int:
        return sum(f is not None for f in self.frames)

    def _next_fetch(self) -> tuple[tuple[str, ...], tuple[str, ...], tuple, int] | None:
        """The overlays, timed overlays, frame set and frame to fetch next."""
        n = len(self.times)
        for k in range(n):
            i = (self._fetch_from + k) % n
            if self.frames[i] is None:
                return self.overlays, self.timed, (self.frames, self.plain, self.alerts), i
        return None

    def _render_key(
        self, ts: str, overlays: tuple[str, ...], tag: str | None, legend: str | None, markers: bool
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
        if markers:
            spec += [self.markers, self.marker_color, self.marker_opacity, self.marker_size]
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

    def _fetch_all(self) -> None:
        legend = legend_id = None
        if self.legend:
            try:
                png = api.fetch_legend(self.layer)
                legend = render.load_legend(png)
                legend_id = hashlib.sha256(png).hexdigest()
            except Exception:
                pass  # The legend is optional; frames still render without it.
        markers = None
        if self.markers:
            markers = render.marker_layer(
                self.size,
                self.markers,
                self.theme,
                self.marker_color,
                self.marker_opacity,
                self.marker_size,
            )
        # Fetched the first time a timed overlay is shown.
        snapshots: dict[str, tuple[str, ...]] | Exception | None = None
        while True:
            with self._wake:
                while not self._stopped and (work := self._next_fetch()) is None:
                    self._wake.wait()
                if self._stopped:
                    return
            overlays, timed, (frames, plain, alerts), i = work
            ts = self.times[i]
            if timed:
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
                # Without markers, plain and frames are the same image.
                key = self._render_key(ts, overlays, tag, legend_id, markers is not None)
                plain_key = self._render_key(ts, overlays, tag, legend_id, False)
                frame = self._load(key)
                bare = self._load(plain_key) if markers is not None else frame
                if frame is None or bare is None:
                    png = api.fetch_frame(
                        self.layer,
                        ts,
                        *self.size,
                        render.bgcolor(self.theme),
                        overlays,
                        snapshots=known,
                    )
                    if markers is not None and bare is None:
                        bare = self._encode(plain_key, self.compose(png, legend, None))
                    if frame is None:
                        frame = self._encode(key, self.compose(png, legend, markers))
                if markers is not None:
                    plain[i] = bare
                frames[i] = frame
            except Exception as e:
                plain[i] = frames[i] = e
            self._updated()
