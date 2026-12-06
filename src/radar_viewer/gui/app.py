"""The radar-gui window: the radar-sixel slideshow, drawn by Qt."""

from __future__ import annotations

import argparse
import html
import json
import math
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib import resources
from typing import Any

from PIL import Image
from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QEvent,
    QIODevice,
    QObject,
    QPointF,
    QRectF,
    QSettings,
    QSizeF,
    Qt,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QColor,
    QFont,
    QIcon,
    QImage,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QTextBrowser,
    QToolBar,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from radar_data import api
from radar_data.cache import Cache, default_dir

from .. import __version__, fuzzy, info, labels, render
from ..frames import FrameLoader, group_alerts
from ..options import (
    NATIVE,
    Marker,
    add_version,
    add_view_options,
    overlays_epilog,
    size_or_native,
)
from . import PROG, desktop

ORGANIZATION = "radar-viewer"
# Without --size, frames are fetched to fit in this fraction of the screen's
# width and height (in device pixels).
SCREEN_FRACTION = 0.5
TICK_MS = 100
# Zoom: the factor per wheel notch or key press, and the most allowed.
ZOOM_STEP = 1.25
MAX_ZOOM = 16.0
# How far an arrow key pans, as a fraction of the view.
PAN_STEP = 0.1
# Settings saved between runs, with their first-run values.
DEFAULTS: dict[str, Any] = {
    "stations": [],
    "current": None,
    "products": {},
    "overlays": [],
    "count": 10,
    "delay": 1.5,
    "loop": False,
    "theme": "dark",
    "legend": True,
    "show_markers": True,
    "show_stations": False,
    "show_states": False,
    "show_cities": False,
}
# Alert colors by significance: warnings, watches, advisories.
SIG_COLORS = {"W": "#e04848", "A": "#d8a800", "Y": "#20a8b8"}
MAX_SCALED = 32


class Bridge(QObject):
    """Runs callables on the GUI thread, wherever they are sent from."""

    call = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.call.connect(self._run, Qt.ConnectionType.QueuedConnection)

    @Slot(object)
    def _run(self, fn: Callable[[], None]) -> None:
        fn()

    def background(
        self,
        work: Callable[[], Any],
        done: Callable[[Any], None],
        failed: Callable[[Exception], None] | None = None,
    ) -> None:
        """Run work in a thread, then done(result) or failed(error) here."""

        def run() -> None:
            try:
                result = work()
            except Exception as e:
                if failed is not None:
                    self.call.emit(lambda err=e: failed(err))
                return
            self.call.emit(lambda: done(result))

        threading.Thread(target=run, daemon=True).start()


class GuiLoader(FrameLoader):
    """Frames as Pillow images, straight from the server's PNGs.

    The legend and markers are drawn by MapView at the window's size, so
    they stay readable however far the frame is scaled.
    """


def to_qimage(image: Image.Image) -> QImage:
    rgb = image if image.mode == "RGB" else image.convert("RGB")
    data = rgb.tobytes()
    # copy() so the QImage owns its pixels once data is gone.
    return QImage(data, rgb.width, rgb.height, 3 * rgb.width, QImage.Format.Format_RGB888).copy()


def to_qimage_rgba(image: Image.Image) -> QImage:
    rgba = image if image.mode == "RGBA" else image.convert("RGBA")
    data = rgba.tobytes()
    return QImage(
        data, rgba.width, rgba.height, 4 * rgba.width, QImage.Format.Format_RGBA8888
    ).copy()


@dataclass
class Station:
    workspace: str
    layers: dict[str, api.Layer] | None = None
    product: str | None = None
    loader: GuiLoader | None = None
    legend: QImage | None = None
    error: str = ""
    # The station's list entry and the server's resolution (or notes in
    # their place), looked up for the info view.
    meta: api.Station | str | None = None
    native: int | str | None = None
    # Bumped whenever the loader is replaced; background results for an
    # older one are dropped.
    generation: int = 0
    current: int | None = None
    target: int = 0
    playing: bool = True
    next_due: float = 0.0

    @property
    def layer(self) -> api.Layer | None:
        if self.layers is None or self.product is None:
            return None
        return self.layers[self.product]


def pin_paths(x: float, y: float, height: float) -> tuple[QPainterPath, QPainterPath]:
    """The outline (with the center dot) and fill of a pin whose tip is at x, y.

    The same shape render.marker_layer draws for radar-sixel; the two never
    overlap, so the pin can be drawn translucent.
    """
    r = height * render.PIN_RADIUS / render.PIN_HEIGHT
    cx, cy = x, y - height + r
    d = height - r
    s = math.asin(r / d)
    tx, ty = r * math.cos(s), r * math.sin(s)
    outline = height * 2 / render.PIN_HEIGHT

    def shape(radius: float, tip: float) -> QPainterPath:
        k = radius / r
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.WindingFill)
        path.addEllipse(QPointF(cx, cy), radius, radius)
        path.addPolygon(
            QPolygonF([QPointF(cx - tx * k, cy + ty * k), QPointF(cx + tx * k, cy + ty * k), QPointF(x, tip)])
        )
        return path.simplified()

    inner = r - outline
    outer = shape(r, y)
    fill = shape(inner, y - outline * d / r)
    dot = QPainterPath()
    dot.addEllipse(QPointF(cx, cy), inner * 0.4, inner * 0.4)
    return outer.subtracted(fill).united(dot), fill.subtracted(dot)


class MapView(QWidget):
    """A frame scaled to fit, which can be zoomed and panned.

    At zoom 1 the frame fits the widget above the legend. Zoomed in, it is
    that size times the zoom, seen through the widget as a viewport; the
    view is kept as the point of the frame at its center, in fractions of
    the frame, so it holds across resizes, frames and stations. Only the
    part in view is scaled (with Lanczos), to the size it is drawn at. The
    legend and markers are drawn at screen size on top.
    """

    view_changed = Signal()
    # A station's tower or label was clicked: its ID.
    station_clicked = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumSize(240, 240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        # For the pointing hand over a station.
        self.setMouseTracking(True)
        self.image: Image.Image | None = None
        self.message = ""
        self.theme = "dark"
        self.legend: QImage | None = None
        self.legend_visible = True
        self.bbox: tuple[float, float, float, float] | None = None
        self.markers: list[Marker] = []
        self.marker_color: tuple[int, int, int] | None = None
        self.marker_opacity = render.MARKER_OPACITY
        self.marker_size = render.PIN_HEIGHT
        self.show_markers = True
        # Every station in the list; those on the map, apart from the one
        # shown (workspace), get a tower.
        self.stations: list[api.Station] = []
        self.workspace = ""
        self.show_stations = False
        self.station_labels = False
        self.station_color: tuple[int, int, int] | None = None
        self.station_opacity = render.STATION_OPACITY
        self.station_size = render.TOWER_HEIGHT
        self.show_states = False
        self.state_label_color: tuple[int, int, int] | None = None
        self.state_label_opacity = render.STATE_LABEL_OPACITY
        self.state_label_size = render.STATE_LABEL_SIZE
        self.show_cities = False
        self.city_label_color: tuple[int, int, int] | None = None
        self.city_label_opacity = render.CITY_LABEL_OPACITY
        self.city_label_size = render.CITY_LABEL_SIZE
        # Label text outlines at the origin by (text, pixel size, bold).
        self._text_paths: dict[tuple[str, int, bool], QPainterPath] = {}
        # Where each tower and label was last drawn, in widget pixels, with
        # its station ID, topmost last: what a click lands on.
        self.station_hits: list[tuple[QRectF, str]] = []
        # Without station labels: each station's name and the base of its
        # tower as last drawn, for the tooltip on hover; and whose it shows.
        self.station_tips: dict[str, tuple[str, QPointF]] = {}
        self._tip: str | None = None
        # Tower images by (height, color, device pixel ratio).
        self._towers: dict[tuple, tuple[QImage, QPointF]] = {}
        self.zoom = 1.0
        self.center = QPointF(0.5, 0.5)
        self._drag: QPointF | None = None
        # Where the left button went down, to tell a click from a drag.
        self._press: QPointF | None = None
        # Scaled views by id(image): (image, scaled), so the id can't be
        # reused while it is here. Emptied whenever the view changes.
        self._scaled: dict[int, tuple[Image.Image, QImage]] = {}
        self._scaled_view: tuple = ()

    def show_frame(self, image: Image.Image | None, message: str = "") -> None:
        if image is not self.image or message != self.message:
            self.image, self.message = image, message
            self._clamp()
            self.update()

    def background(self) -> QColor:
        return QColor(*render.THEMES[self.theme])

    def _legend_size(self, width: float) -> QSizeF | None:
        if not (self.legend_visible and self.legend is not None):
            return None
        size = self.legend.size().toSizeF()
        if size.width() > width:
            size = size.scaled(width, size.height(), Qt.AspectRatioMode.KeepAspectRatio)
        return size

    def layout_view(self) -> tuple[QRectF, QSizeF] | None:
        """Where the frame is drawn on screen, and its whole size at the zoom."""
        if self.image is None:
            return None
        area = QRectF(self.rect())
        legend = self._legend_size(area.width())
        if legend is not None:
            area.setHeight(max(area.height() - legend.height() - 2 * render.LEGEND_PAD, 1))
        fit = QSizeF(*self.image.size).scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
        virtual = fit * self.zoom
        width, height = min(virtual.width(), area.width()), min(virtual.height(), area.height())
        rect = QRectF(
            area.x() + (area.width() - width) / 2,
            area.y() + (area.height() - height) / 2,
            width,
            height,
        )
        return rect, virtual

    def _origin(self, rect: QRectF, virtual: QSizeF) -> QPointF:
        """The top left of the view, in pixels of the zoomed frame."""
        return QPointF(
            self.center.x() * virtual.width() - rect.width() / 2,
            self.center.y() * virtual.height() - rect.height() / 2,
        )

    def _clamp(self) -> None:
        """Keep the view inside the frame."""
        view = self.layout_view()
        if view is None:
            return
        rect, virtual = view
        half_x = rect.width() / virtual.width() / 2
        half_y = rect.height() / virtual.height() / 2
        self.center = QPointF(
            min(max(self.center.x(), half_x), 1 - half_x),
            min(max(self.center.y(), half_y), 1 - half_y),
        )

    def set_zoom(self, zoom: float, anchor: QPointF | None = None) -> None:
        """Zoom, keeping the point of the frame under anchor (or the middle) in place."""
        zoom = min(max(zoom, 1.0), MAX_ZOOM)
        if zoom - 1 < 1e-6:
            zoom = 1.0  # So the arrow keys step frames again, not pan.
        if abs(zoom - self.zoom) < 1e-9:
            return
        view = self.layout_view()
        if view is None:
            self.zoom = zoom
            self.view_changed.emit()
            return
        rect, virtual = view
        if anchor is None:
            anchor = rect.center()
        origin = self._origin(rect, virtual)
        fx = (origin.x() + anchor.x() - rect.x()) / virtual.width()
        fy = (origin.y() + anchor.y() - rect.y()) / virtual.height()
        self.zoom = zoom
        rect, virtual = self.layout_view()  # type: ignore[misc]
        self.center = QPointF(
            (fx * virtual.width() - (anchor.x() - rect.x()) + rect.width() / 2) / virtual.width(),
            (fy * virtual.height() - (anchor.y() - rect.y()) + rect.height() / 2) / virtual.height(),
        )
        self._clamp()
        self.hide_tip()
        self.setCursor(Qt.CursorShape.OpenHandCursor if self.zoom > 1 else Qt.CursorShape.ArrowCursor)
        self.update()
        self.view_changed.emit()

    def center_on(self, lat: float, lon: float) -> None:
        """Move the view to put a point of the map in the middle, as near as
        the zoom allows; nothing if it is off the map."""
        if self.bbox is None:
            return
        pos = render.marker_position(self.bbox, (1, 1), lat, lon)
        if pos is None:
            return
        self.center = QPointF(*pos)
        self._clamp()
        self.hide_tip()
        self.update()
        self.view_changed.emit()

    def zoom_by(self, steps: float, anchor: QPointF | None = None) -> None:
        self.set_zoom(self.zoom * ZOOM_STEP**steps, anchor)

    def pan(self, dx: float, dy: float) -> None:
        """Move the view by fractions of its own size."""
        view = self.layout_view()
        if view is None:
            return
        rect, virtual = view
        self._move(QPointF(dx * rect.width(), dy * rect.height()), virtual)

    def _move(self, delta: QPointF, virtual: QSizeF) -> None:
        """Move the view by delta screen pixels."""
        self.center = QPointF(
            self.center.x() + delta.x() / virtual.width(),
            self.center.y() + delta.y() / virtual.height(),
        )
        self._clamp()
        self.hide_tip()
        self.update()
        self.view_changed.emit()

    def wheelEvent(self, event: QWheelEvent) -> None:
        steps = event.angleDelta().y() / 120
        if steps:
            self.zoom_by(steps, event.position())
        event.accept()

    def _hit_at(self, pos: QPointF) -> tuple[QRectF, str] | None:
        """Where the topmost station drawn at pos is drawn, and its ID, if any."""
        for box, station in reversed(self.station_hits):
            if box.contains(pos):
                return box, station
        return None

    def station_at(self, pos: QPointF) -> str | None:
        """The ID of the station whose tower or label is drawn at pos, if any."""
        hit = self._hit_at(pos)
        return hit[1] if hit else None

    def _hover(self, pos: QPointF) -> None:
        """Point at a station under the mouse, with its ID and name in a tooltip
        below its tower if labels are off."""
        hit = self._hit_at(pos)
        if hit is None:
            self.hide_tip()
            self.setCursor(Qt.CursorShape.OpenHandCursor if self.zoom > 1 else Qt.CursorShape.ArrowCursor)
            return
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        box, station = hit
        tip = self.station_tips.get(station)
        if tip is None:
            self.hide_tip()
        elif station != self._tip:
            name, base = tip
            # Qt hides it once the mouse leaves the tower.
            QToolTip.showText(self.mapToGlobal(base.toPoint()), name, self, box.toAlignedRect())
            self._tip = station

    def hide_tip(self) -> None:
        if self._tip is not None:
            self._tip = None
            QToolTip.hideText()

    def leaveEvent(self, event) -> None:
        self.hide_tip()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position()
            self.hide_tip()
            if self.zoom > 1:
                self._drag = event.position()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        view = self.layout_view()
        if self._drag is not None and view is not None:
            # Drag the frame: the view moves the other way.
            self._move(self._drag - event.position(), view[1])
            self._drag = event.position()
        elif self._press is None:
            self._hover(event.position())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        press, self._press = self._press, None
        self._drag = None
        station = None
        if event.button() == Qt.MouseButton.LeftButton and press is not None:
            # Barely moved: a click, not a drag. Hits are from the last paint,
            # which a drag this short may have moved by a pixel or two.
            moved = (event.position() - press).manhattanLength()
            station = self.station_at(press) if moved < QApplication.startDragDistance() else None
            if station is not None:
                self.station_clicked.emit(station)
        if station is None:
            self._hover(event.position())
        else:
            # The hits are the old station's until the next paint: no tooltip.
            self.setCursor(Qt.CursorShape.OpenHandCursor if self.zoom > 1 else Qt.CursorShape.ArrowCursor)
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:
        self._clamp()
        super().resizeEvent(event)

    def _scaled_image(self, image: Image.Image, rect: QRectF, virtual: QSizeF) -> QImage:
        ratio = self.devicePixelRatioF()
        out = (max(round(rect.width() * ratio), 1), max(round(rect.height() * ratio), 1))
        view = (out, self.zoom, self.center.x(), self.center.y())
        if view != self._scaled_view:
            self._scaled.clear()
            self._scaled_view = view
        entry = self._scaled.get(id(image))
        if entry is None:
            origin = self._origin(rect, virtual)
            sx, sy = image.width / virtual.width(), image.height / virtual.height()
            box = (
                max(origin.x() * sx, 0),
                max(origin.y() * sy, 0),
                min((origin.x() + rect.width()) * sx, image.width),
                min((origin.y() + rect.height()) * sy, image.height),
            )
            scaled = to_qimage(
                image.resize(out, Image.Resampling.LANCZOS, box=box, reducing_gap=3.0)
            )
            scaled.setDevicePixelRatio(ratio)
            if len(self._scaled) >= MAX_SCALED:
                self._scaled.pop(next(iter(self._scaled)))
            entry = self._scaled[id(image)] = (image, scaled)
        return entry[1]

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), self.background())
        view = self.layout_view()
        if self.image is not None and view is not None:
            rect, virtual = view
            p.drawImage(rect.topLeft(), self._scaled_image(self.image, rect, virtual))
            legend = self._legend_size(rect.width())
            if legend is not None:
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.drawImage(
                    QRectF(
                        rect.x() + (rect.width() - legend.width()) / 2,
                        rect.bottom() + render.LEGEND_PAD,
                        legend.width(),
                        legend.height(),
                    ),
                    self.legend,
                )
            p.save()
            p.setClipRect(rect)
            hits = []
            self.station_tips = {}
            if self.show_states and self.bbox is not None:
                self._draw_states(p, rect, virtual)
            if self.show_cities and self.bbox is not None:
                self._draw_cities(p, rect, virtual)
            if self.show_stations and self.stations and self.bbox is not None:
                hits = self._draw_stations(p, rect, virtual)
            if self.show_markers and self.markers and self.bbox is not None:
                self._draw_markers(p, rect, virtual)
            p.restore()
            self.station_hits = hits
        else:
            self.station_hits = []
            self.station_tips = {}
        if self.message:
            p.setPen(QColor(*render.contrast(render.THEMES[self.theme])))
            p.drawText(
                self.rect().adjusted(20, 20, -20, -20),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self.message,
            )

    def _place(self, rect: QRectF, virtual: QSizeF, lat: float, lon: float) -> QPointF | None:
        """Where a point of the map is drawn in the widget, or None if off the map."""
        assert self.bbox is not None
        pos = render.marker_position(self.bbox, (virtual.width(), virtual.height()), lat, lon)
        if pos is None:
            return None
        origin = rect.topLeft() - self._origin(rect, virtual)
        return QPointF(origin.x() + pos[0], origin.y() + pos[1])

    def _draw_markers(self, p: QPainter, rect: QRectF, virtual: QSizeF) -> None:
        if self.marker_color:
            fill, edge = self.marker_color, render.contrast(self.marker_color)
        else:
            fill, edge = render.PIN_COLORS[self.theme]
        fill_color, edge_color = QColor(*fill), QColor(*edge)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        placed = []
        for marker in self.markers:
            pos = self._place(rect, virtual, marker.lat, marker.lon)
            if pos is not None:
                placed.append((pos.x(), pos.y(), marker.label))
        p.setOpacity(self.marker_opacity)
        p.setPen(Qt.PenStyle.NoPen)
        for x, y, _ in placed:
            outline, inside = pin_paths(x, y, self.marker_size)
            p.fillPath(outline, edge_color)
            p.fillPath(inside, fill_color)
        # Labels stay opaque so they are readable.
        p.setOpacity(1.0)
        self._draw_labels(p, rect, placed, self.marker_size, fill_color, edge_color)

    def _draw_labels(
        self,
        p: QPainter,
        rect: QRectF,
        placed: list[tuple[float, float, str]],
        above: float,
        fill: QColor,
        edge: QColor,
    ) -> list[QRectF | None]:
        """Each label centered above its x, y by above pixels, kept in rect.

        Returns where each was drawn (None for no label).
        """
        font = QFont(p.font())
        font.setPixelSize(render.LABEL_SIZE)
        font.setBold(True)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        boxes: list[QRectF | None] = []
        for x, y, label in placed:
            if not label:
                boxes.append(None)
                continue
            path = QPainterPath()
            path.addText(0, 0, font, label)
            box = path.boundingRect()
            lx = min(max(x - box.width() / 2, rect.left()), max(rect.right() - box.width(), rect.left()))
            ly = max(y - above - 2 - box.height(), rect.top())
            path.translate(lx - box.left(), ly - box.top())
            p.strokePath(path, QPen(edge, 3))
            p.fillPath(path, fill)
            boxes.append(path.boundingRect().adjusted(-1.5, -1.5, 1.5, 1.5))
        return boxes

    def _text_path(self, text: str, size: int, bold: bool) -> QPainterPath:
        """text's outline in the widget's font at size pixels, at the origin."""
        key = (text, size, bold)
        if key not in self._text_paths:
            font = QFont(self.font())
            font.setPixelSize(max(size, 1))
            font.setBold(bold)
            path = QPainterPath()
            path.addText(0, 0, font, text)
            self._text_paths[key] = path
        return self._text_paths[key]

    def _label_view(self, rect: QRectF, virtual: QSizeF) -> tuple[labels.Box, QPointF]:
        """The part of the zoomed map in view, in its pixels, and where its
        origin is drawn in the widget."""
        o = self._origin(rect, virtual)
        return (o.x(), o.y(), o.x() + rect.width(), o.y() + rect.height()), rect.topLeft() - o

    def _centered(self, text: str, size: int, bold: bool, center: QPointF) -> QPainterPath:
        path = self._text_path(text, size, bold)
        return path.translated(center - path.boundingRect().center())

    def _draw_states(self, p: QPainter, rect: QRectF, virtual: QSizeF) -> None:
        assert self.bbox is not None
        view, origin = self._label_view(rect, virtual)

        def measure(text: str, size: int) -> tuple[float, float]:
            box = self._text_path(text, size, False).boundingRect()
            return box.width(), box.height()

        placed = labels.place_states(
            self.bbox, (virtual.width(), virtual.height()), self.state_label_size, measure, view
        )
        color = QColor(*(self.state_label_color or render.PIN_COLORS[self.theme][0]))
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(self.state_label_opacity)
        for x, y, text, size in placed:
            p.fillPath(self._centered(text, size, False, origin + QPointF(x, y)), color)
        p.setOpacity(1.0)

    def _draw_cities(self, p: QPainter, rect: QRectF, virtual: QSizeF) -> None:
        assert self.bbox is not None
        view, origin = self._label_view(rect, virtual)
        size = self.city_label_size

        def measure(text: str, size: int) -> tuple[float, float]:
            box = self._text_path(text, size, True).boundingRect()
            # Plus the outline, 1.5 pixels on each side.
            return box.width() + 3, box.height() + 3

        placed = labels.place_cities(
            self.bbox, (virtual.width(), virtual.height()), size, measure, view
        )
        if not placed:
            return
        if self.city_label_color:
            fill, edge = self.city_label_color, render.contrast(self.city_label_color)
        else:
            fill, edge = render.PIN_COLORS[self.theme]
        fill_color, edge_color = QColor(*fill), QColor(*edge)
        # Drawn opaque on a layer of their own, then faded as a whole like
        # radar-sixel's, so outlines don't show through what is drawn on them.
        ratio = self.devicePixelRatioF()
        layer = QImage(
            max(math.ceil(rect.width() * ratio), 1),
            max(math.ceil(rect.height() * ratio), 1),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        layer.setDevicePixelRatio(ratio)
        layer.fill(Qt.GlobalColor.transparent)
        q = QPainter(layer)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        q.translate(-rect.topLeft())
        r = render.city_dot_radius(size)
        q.setPen(QPen(edge_color, 1))
        q.setBrush(fill_color)
        for x, y, *_ in placed:
            q.drawEllipse(origin + QPointF(x, y), r, r)
        for _, _, cx, cy, name in placed:
            path = self._centered(name, size, True, origin + QPointF(cx, cy))
            q.strokePath(path, QPen(edge_color, 3))
            q.fillPath(path, fill_color)
        q.end()
        p.setOpacity(self.city_label_opacity)
        p.drawImage(rect.topLeft(), layer)
        p.setOpacity(1.0)

    def _tower(self, fill: tuple[int, int, int], edge: tuple[int, int, int]) -> tuple[QImage, QPointF]:
        """The tower image at the screen's resolution, and its base in logical pixels."""
        ratio = self.devicePixelRatioF()
        key = (self.station_size, fill, ratio)
        if key not in self._towers:
            sprite, (ax, ay) = render.tower_sprite(max(round(self.station_size * ratio), 1), fill, edge)
            image = to_qimage_rgba(sprite)
            image.setDevicePixelRatio(ratio)
            self._towers[key] = (image, QPointF(ax / ratio, ay / ratio))
        return self._towers[key]

    def _draw_stations(self, p: QPainter, rect: QRectF, virtual: QSizeF) -> list[tuple[QRectF, str]]:
        """Draw a tower at each station in view; return where, for clicks."""
        assert self.bbox is not None
        fill = self.station_color or render.STATION_COLOR
        edge = render.contrast(fill)
        tower, anchor = self._tower(fill, edge)
        size = tower.deviceIndependentSize()
        ratio = self.devicePixelRatioF()
        placed = []
        for station in info.stations_within(self.stations, self.bbox, self.workspace):
            assert station.lat is not None and station.lon is not None
            pos = self._place(rect, virtual, station.lat, station.lon)
            if pos is None:
                continue
            # On whole device pixels, so the tower stays sharp.
            left = round((pos.x() - anchor.x()) * ratio) / ratio
            top = round((pos.y() - anchor.y()) * ratio) / ratio
            box = QRectF(QPointF(left, top), size)
            if box.intersects(rect):
                name = info.station_label(station)
                if self.station_labels:
                    placed.append((box, pos, name, station.id))
                else:
                    placed.append((box, pos, "", station.id))
                    self.station_tips[station.id] = (name, pos)
        p.setOpacity(self.station_opacity)
        for box, *_ in placed:
            p.drawImage(box.topLeft(), tower)
        p.setOpacity(1.0)
        labels = self._draw_labels(
            p,
            rect,
            [(pos.x(), pos.y(), label) for _, pos, label, _ in placed],
            anchor.y(),
            QColor(*fill),
            QColor(*edge),
        )
        hits = []
        for (box, _, _, station), label_box in zip(placed, labels):
            hits.append((box.intersected(rect), station))
            if label_box is not None:
                hits.append((label_box.intersected(rect), station))
        return hits


class AlertPanel(QWidget):
    """The frame's alerts by event type, most severe first."""

    open_messages = Signal()

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 0, 0, 0)
        self.header = QLabel()
        self.header.setWordWrap(True)
        font = self.header.font()
        font.setBold(True)
        self.header.setFont(font)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        # A list with focus takes the arrow keys, which step and pan the map.
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.setWordWrap(True)
        self.list.itemActivated.connect(lambda _: self.open_messages.emit())
        self.button = QPushButton("Read messages (M)")
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button.clicked.connect(self.open_messages.emit)
        layout.addWidget(self.header)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.button)
        self.shown: tuple = ()

    def show_alerts(self, timed: tuple[str, ...], when: datetime | None, alerts) -> None:
        key = (timed, when, id(alerts) if alerts is not None else None)
        if key == self.shown:
            return
        self.shown = key
        self.list.clear()
        self.button.setEnabled(bool(timed) and isinstance(alerts, list))
        if not timed:
            self.header.setText("No warning or alert overlays")
            self.list.addItem("Turn on hazards (H) or warnings (W) to list the alerts in view.")
            return
        self.header.setText(f"Alerts in view at {when:%H:%M} UTC" if when else "Alerts in view")
        if alerts is None:
            self.list.addItem("loading...")
        elif isinstance(alerts, Exception):
            self.list.addItem(f"could not load alerts: {alerts}")
        elif not alerts:
            self.list.addItem("none")
        else:
            for group in group_alerts(alerts):
                title = group.event if group.count == 1 else f"{group.event} ×{group.count}"
                lines = [title]
                if group.offices:
                    lines.append("  " + ", ".join(group.offices))
                if group.ends:
                    lines.append(f"  until {group.ends:%a %H:%M} UTC")
                item = QListWidgetItem("\n".join(lines))
                font = item.font()
                font.setBold(True)
                item.setFont(font)
                color = SIG_COLORS.get(group.sig)
                if color:
                    item.setForeground(QColor(color))
                self.list.addItem(item)


class TextDialog(QDialog):
    """The full alert messages for a frame, or the station information."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.resize(720, 640)
        layout = QVBoxLayout(self)
        self.browser = QTextBrowser()
        self.browser.setOpenExternalLinks(True)
        layout.addWidget(self.browser)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)
        # "messages" or "info": what is shown, and the key that toggles it.
        self.mode = ""
        self._html = ""

    def set_content(self, title: str, content: str) -> None:
        """Show content, keeping the scroll position (and selection) if unchanged."""
        self.setWindowTitle(title)
        if content == self._html:
            return
        self._html = content
        bar = self.browser.verticalScrollBar()
        position = bar.value()
        self.browser.setHtml(content)
        bar.setValue(position)


def messages_html(alerts: list[api.Alert], texts: dict[str, api.AlertText | Exception]) -> str:
    if not alerts:
        return "<p>No active alerts in view for this frame.</p>"
    parts = []
    for i, alert in enumerate(alerts, 1):
        color = SIG_COLORS.get(alert.sig, "")
        style = f' style="color: {color}"' if color else ""
        parts.append(
            f"<h3{style}>{i}/{len(alerts)}&nbsp; {html.escape(alert.event)}"
            f"&nbsp; {html.escape(alert.wfo)}</h3>"
        )
        text = texts.get(alert.url)
        if text is None:
            parts.append("<p>loading...</p>")
        elif isinstance(text, Exception):
            parts.append(f"<p>could not load message: {html.escape(str(text))}</p>")
        else:
            if text.headline:
                parts.append(f"<p><b>{html.escape(text.headline)}</b></p>")
            if text.area:
                parts.append(f"<p>Areas: {html.escape(text.area)}</p>")
            for body in (text.description, text.instruction):
                if body:
                    parts.append(f'<p style="white-space: pre-wrap">{html.escape(body)}</p>')
        parts.append(f'<p><a href="{html.escape(alert.url)}">{html.escape(alert.url)}</a></p><hr>')
    return "".join(parts)


def info_html(sections: list[info.Section]) -> str:
    parts = []
    for section in sections:
        parts.append(f"<h3>{html.escape(section.title)}</h3><table cellspacing='0' cellpadding='2'>")
        for label, value in section.rows:
            if section.title == "Products":
                selected, label = label.startswith("*"), label[2:]
                mark = " \u2190 shown" if selected else ""
                cells = f"<td><b>{html.escape(label)}</b>{mark}</td>"
            else:
                cells = f"<td><b>{html.escape(label)}</b></td>"
            parts.append(
                f"<tr>{cells}<td style='padding-left: 12px'>{html.escape(value)}</td></tr>"
            )
        parts.append("</table>")
    return "".join(parts)


class StationPicker(QDialog):
    """Search stations and regions by ID, name or forecast office."""

    chosen = Signal(list)

    def __init__(self, parent: QWidget, bridge: Bridge) -> None:
        super().__init__(parent)
        self.setWindowTitle("Open stations")
        self.resize(520, 560)
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search by ID, name or forecast office")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self.accept)
        self.search.installEventFilter(self)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.itemActivated.connect(lambda _: self.accept())
        self.note = QLabel("Loading the station list...")
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(self.search)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.note)
        layout.addWidget(buttons)
        # (workspace, text shown and searched)
        self.entries = [(r, f"{r.upper()}  MRMS regional mosaic") for r in api.REGIONS]
        self._filter()
        bridge.background(api.list_stations, self._loaded, self._failed)

    def _loaded(self, stations: list[api.Station]) -> None:
        for s in stations:
            text = s.id.upper()
            if s.name:
                text += f"  {s.name}"
            if s.wfo:
                text += f"  ({s.wfo})"
            self.entries.append((s.id, text))
        self.note.setText(f"{len(stations)} stations, {len(api.REGIONS)} regions")
        self._filter()

    def _failed(self, error: Exception) -> None:
        self.note.setText(f"Could not load the station list: {error}")

    def _filter(self) -> None:
        self.list.clear()
        for workspace, text in fuzzy.rank(self.search.text(), self.entries, lambda e: e[1]):
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, workspace)
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)

    def eventFilter(self, obj, event) -> bool:
        # Up and down in the search box move through the list.
        if obj is self.search and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_PageDown, Qt.Key.Key_PageUp):
                QApplication.sendEvent(self.list, event)
                return True
        return super().eventFilter(obj, event)

    def selected(self) -> list[str]:
        items = self.list.selectedItems() or ([self.list.currentItem()] if self.list.currentItem() else [])
        return [item.data(Qt.ItemDataRole.UserRole) for item in items]

    def accept(self) -> None:
        workspaces = self.selected()
        if workspaces:
            self.chosen.emit(workspaces)
            super().accept()


class MainWindow(QMainWindow):
    def __init__(self, args: argparse.Namespace, settings: QSettings) -> None:
        super().__init__()
        self.settings = settings
        self.bridge = Bridge()
        state = dict(DEFAULTS)
        try:
            saved = json.loads(str(settings.value("state", "{}")))
            state.update({k: v for k, v in saved.items() if k in DEFAULTS})
        except (ValueError, AttributeError):
            pass
        # Options given on the command line override the saved settings.
        given = {
            "count": args.count,
            "delay": args.delay,
            "loop": args.loop,
            "theme": args.theme,
            "legend": None if args.no_legend is None else not args.no_legend,
            "overlays": args.overlay,
            "show_stations": args.show_stations,
            "show_states": args.state_labels,
            "show_cities": args.city_labels,
        }
        state.update({k: v for k, v in given.items() if v is not None})
        self.count = int(state["count"])
        self.delay = float(state["delay"])
        self.loop = bool(state["loop"])
        self.theme = state["theme"] if state["theme"] in render.THEMES else "dark"
        self.overlays = tuple(o for o in api.OVERLAYS if o in state["overlays"])
        self.products: dict[str, str] = dict(state["products"])
        self.product_arg: str | None = args.product
        # A number of pixels, NATIVE, or None for a fraction of the screen.
        self.size_arg: int | str | None = args.size
        self.markers: list[Marker] = list(dict.fromkeys(args.marker))
        self.texts: dict[str, api.AlertText | Exception] = {}
        self.stations: list[Station] = []
        self.index = -1
        self.text: TextDialog | None = None
        self.message_alerts: list[api.Alert] = []
        self.message_time: datetime | None = None
        self.message_token = object()
        self.picker: StationPicker | None = None
        # A station clicked on the map, and its location: the view centers on
        # it once its map area is known, unless another station is shown first.
        self._recenter: tuple[str, float, float] | None = None

        self.map = MapView()
        self.map.theme = self.theme
        self.map.legend_visible = bool(state["legend"])
        self.map.markers = self.markers
        self.map.marker_color = args.marker_color
        self.map.marker_opacity = args.marker_opacity / 100
        self.map.marker_size = args.marker_size
        self.map.show_markers = bool(state["show_markers"])
        self.map.show_stations = bool(state["show_stations"])
        self.map.station_labels = args.station_labels
        self.map.station_color = args.station_color
        self.map.station_opacity = args.station_opacity / 100
        self.map.station_size = args.station_size
        self.map.show_states = bool(state["show_states"])
        self.map.state_label_color = args.state_label_color
        self.map.state_label_opacity = args.state_label_opacity / 100
        self.map.state_label_size = args.state_label_size
        self.map.show_cities = bool(state["show_cities"])
        self.map.city_label_color = args.city_label_color
        self.map.city_label_opacity = args.city_label_opacity / 100
        self.map.city_label_size = args.city_label_size
        self.map.station_clicked.connect(self.open_clicked_station)
        self._station_list_loading = False
        if self.map.show_stations:
            self._load_station_list()
        # Zoom and pan show in the status bar.
        self.map.view_changed.connect(self.tick)
        self.panel = AlertPanel()
        self.panel.open_messages.connect(self.open_messages)
        self.splitter = QSplitter()
        self.splitter.addWidget(self.map)
        self.splitter.addWidget(self.panel)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setSizes([800, 260])
        self.setCentralWidget(self.splitter)
        self.status = QLabel()
        self.statusBar().addWidget(self.status, 1)
        self._build_actions()
        self.resize(1100, 860)
        geometry = settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        splitter = settings.value("splitter")
        if splitter is not None:
            self.splitter.restoreState(splitter)

        flags = [s.lower() for s in args.station or ()] + list(args.region or ())
        workspaces = list(dict.fromkeys(flags or state["stations"]))
        current = state["current"] if not flags else None
        self.open_stations(workspaces, current if current in workspaces else None)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(TICK_MS)
        if not workspaces:
            QTimer.singleShot(0, self.pick_stations)
        if args.info:
            QTimer.singleShot(0, self.open_info)
        self.map.setFocus()
        self.tick()

    # -- actions and toolbar ------------------------------------------------

    def _action(
        self,
        text: str,
        slot: Callable,
        shortcut: str | QKeySequence.StandardKey | None = None,
        checkable: bool = False,
        checked: bool = False,
    ) -> QAction:
        action = QAction(text, self)
        if shortcut is not None:
            action.setShortcut(QKeySequence(shortcut))
        if checkable:
            action.setCheckable(True)
            action.setChecked(checked)
            action.toggled.connect(slot)
        else:
            action.triggered.connect(slot)
        self.addAction(action)
        return action

    def _build_actions(self) -> None:
        menu = self.menuBar()
        file = menu.addMenu("&File")
        self.open_action = self._action("&Open stations...", self.pick_stations, QKeySequence.StandardKey.Open)
        self.close_action = self._action("&Close station", self.close_station, "Ctrl+W")
        self.reload_action = self._action("&Reload station", self.reload_station, "F5")
        quit_action = self._action("&Quit", self.close, QKeySequence.StandardKey.Quit)
        for action in (self.open_action, self.close_action, self.reload_action):
            file.addAction(action)
        file.addSeparator()
        file.addAction(quit_action)

        play = menu.addMenu("&Playback")
        self.play_action = self._action("Play", self.toggle_play, "Space")
        # The arrow keys step frames, or pan when zoomed in (see arrow);
        # these (Ctrl+arrow, and in the toolbar) always step.
        self.prev_action = self._action("Previous", lambda: self.step(-1), "Ctrl+Left")
        self.next_action = self._action("Next", lambda: self.step(1), "Ctrl+Right")
        for action, key in ((self.prev_action, "Left"), (self.next_action, "Right")):
            action.setToolTip(f"{action.text()} frame (Ctrl+{key}, or {key} when not zoomed in)")
        for key, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, -1), ("Down", 0, 1)):
            # triggered passes checked first; it must not land in dx.
            self._action(key, lambda _checked=False, dx=dx, dy=dy: self.arrow(dx, dy), key)
        self.loop_action = self._action("&Loop", self.set_loop, "L", True, self.loop)
        self.station_action = self._action("Next &station", self.next_station, "S")
        self.messages_action = self._action("Read alert &messages", self.open_messages, "M")
        for action in (
            self.play_action,
            self.prev_action,
            self.next_action,
            self.loop_action,
            self.station_action,
            self.messages_action,
        ):
            play.addAction(action)

        view = menu.addMenu("&View")
        overlays = view.addMenu("&Overlays")
        self.overlay_actions: dict[str, QAction] = {}
        shortcuts = {"hazards": "H", "warnings": "W"}
        for name, overlay in api.OVERLAYS.items():
            action = self._action(
                f"{name} ({overlay.description})",
                lambda on, name=name: self.set_overlay(name, on),
                shortcuts.get(name),
                True,
                name in self.overlays,
            )
            overlays.addAction(action)
            self.overlay_actions[name] = action
        themes = view.addMenu("&Theme")
        group = QActionGroup(self)
        for theme in sorted(render.THEMES):
            action = self._action(
                theme.capitalize(),
                lambda on, theme=theme: on and self.set_theme(theme),
                None,
                True,
                theme == self.theme,
            )
            group.addAction(action)
            themes.addAction(action)
        self.legend_action = self._action(
            "Le&gend", self.set_legend, None, True, self.map.legend_visible
        )
        self.markers_action = self._action(
            "Mar&kers", self.set_markers, "T", True, self.map.show_markers
        )
        self.markers_action.setEnabled(bool(self.markers))
        self.stations_action = self._action(
            "Statio&ns", self.set_stations, "N", True, self.map.show_stations
        )
        self.stations_action.setToolTip("Show the other radar stations; click one to open it (N)")
        self.states_action = self._action(
            "St&ate labels", self.set_states, "A", True, self.map.show_states
        )
        self.cities_action = self._action(
            "&City labels", self.set_cities, "C", True, self.map.show_cities
        )
        view.addAction(self.legend_action)
        view.addAction(self.markers_action)
        view.addAction(self.stations_action)
        view.addAction(self.states_action)
        view.addAction(self.cities_action)
        view.addSeparator()
        self.zoom_in_action = self._action("Zoom &in", lambda: self.map.zoom_by(1), "=")
        self.zoom_in_action.setShortcuts([QKeySequence("="), QKeySequence("+")])
        self.zoom_out_action = self._action("Zoom &out", lambda: self.map.zoom_by(-1), "-")
        self.zoom_reset_action = self._action("&Reset zoom", lambda: self.map.set_zoom(1), "0")
        for action in (self.zoom_in_action, self.zoom_out_action, self.zoom_reset_action):
            view.addAction(action)
        view.addSeparator()
        self.info_action = self._action("Station &info", self.open_info, "I")
        view.addAction(self.info_action)

        bar = QToolBar("Controls")
        bar.setObjectName("controls")
        self.addToolBar(bar)
        self.station_combo = QComboBox()
        self.station_combo.setMinimumContentsLength(6)
        self.station_combo.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.station_combo.activated.connect(self.switch_station)
        self.product_combo = QComboBox()
        self.product_combo.setMinimumContentsLength(8)
        self.product_combo.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.product_combo.activated.connect(self.choose_product)
        bar.addWidget(self.station_combo)
        bar.addAction(self.open_action)
        bar.addWidget(self.product_combo)
        bar.addSeparator()
        bar.addAction(self.prev_action)
        bar.addAction(self.play_action)
        bar.addAction(self.next_action)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.slider.setMinimumWidth(160)
        self.slider.valueChanged.connect(self.seek)
        bar.addWidget(self.slider)
        bar.addSeparator()
        bar.addWidget(QLabel(" Captures "))
        self.count_spin = QSpinBox()
        self.count_spin.setRange(1, 100)
        self.count_spin.setValue(self.count)
        self.count_spin.setKeyboardTracking(False)
        self.count_spin.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.count_spin.editingFinished.connect(self.map.setFocus)
        self.count_spin.valueChanged.connect(self.set_count)
        bar.addWidget(self.count_spin)
        bar.addWidget(QLabel(" Delay "))
        self.delay_spin = QDoubleSpinBox()
        self.delay_spin.setRange(0.1, 60)
        self.delay_spin.setSingleStep(0.1)
        self.delay_spin.setDecimals(1)
        self.delay_spin.setSuffix(" s")
        self.delay_spin.setValue(self.delay)
        self.delay_spin.valueChanged.connect(self.set_delay)
        # Spin boxes take the arrow keys too: only when clicked, and they
        # hand them back to the map on Enter.
        self.delay_spin.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.delay_spin.editingFinished.connect(self.map.setFocus)
        bar.addWidget(self.delay_spin)
        bar.addSeparator()
        for action in (
            self.loop_action,
            self.overlay_actions["hazards"],
            self.overlay_actions["warnings"],
            self.markers_action,
            self.stations_action,
            self.states_action,
            self.cities_action,
        ):
            bar.addAction(action)
        self.overlay_actions["hazards"].setIconText("Hazards")
        self.overlay_actions["warnings"].setIconText("Warnings")
        self.states_action.setIconText("States")
        self.cities_action.setIconText("Cities")

    # -- stations ------------------------------------------------------------

    @property
    def station(self) -> Station | None:
        return self.stations[self.index] if 0 <= self.index < len(self.stations) else None

    def pick_stations(self) -> None:
        if self.picker is None:
            self.picker = StationPicker(self, self.bridge)
            self.picker.chosen.connect(lambda ws: self.open_stations(ws, ws[0]))
        self.picker.search.selectAll()
        self.picker.search.setFocus()
        self.picker.show()
        self.picker.raise_()

    def open_stations(self, workspaces: list[str], current: str | None = None) -> None:
        """Open any not already open, then switch to current (or the first)."""
        open_ = {s.workspace for s in self.stations}
        for workspace in workspaces:
            if workspace not in open_:
                station = Station(workspace)
                self.stations.append(station)
                self.station_combo.addItem(workspace.upper())
                self._load_layers(station)
        if workspaces:
            target = current or workspaces[0]
            self.switch_station(next(i for i, s in enumerate(self.stations) if s.workspace == target))

    def _load_layers(self, station: Station) -> None:
        station.error = ""
        station.generation += 1
        generation = station.generation

        def done(layers: dict[str, api.Layer]) -> None:
            if station.generation == generation and station in self.stations:
                self._layers_loaded(station, layers)

        def failed(error: Exception) -> None:
            if station.generation == generation:
                station.error = str(error)

        self.bridge.background(lambda: api.workspace_layers(station.workspace), done, failed)

    def _layers_loaded(self, station: Station, layers: dict[str, api.Layer]) -> None:
        station.layers = layers
        wanted = self.product_arg or self.products.get(station.workspace)
        if wanted and wanted not in layers:
            if self.product_arg:
                self.notice(
                    f"{station.workspace.upper()} has no product {wanted!r}; showing "
                    f"{api.default_product(layers)}"
                )
            wanted = None
        station.product = wanted or api.default_product(layers)
        if station is self.station:
            self._update_products()
        self._prepare(station)

    def _prepare(self, station: Station) -> None:
        """Replace the station's loader for its product and the settings."""
        if station.loader is not None:
            station.loader.stop()
            station.loader = None
        layer = station.layer
        if layer is None:
            return
        station.generation += 1
        generation = station.generation
        times = list(layer.times[-self.count :])
        if not times:
            station.error = f"no captures available for {layer.name}"
            return
        station.error = ""

        # The screen is only looked at here, on the GUI thread.
        box = self.screen_box()

        def size() -> tuple[int, int]:
            if isinstance(self.size_arg, int):
                return render.map_size(layer.bbox, self.size_arg)
            if self.size_arg == NATIVE:
                try:
                    return render.map_size(layer.bbox, api.native_size(layer))
                except api.ApiError:
                    pass  # The server didn't say; fit the screen instead.
            return render.map_size(layer.bbox, box[0], box[1])

        def ready(map_size: tuple[int, int]) -> None:
            if station.generation != generation or station not in self.stations:
                return
            station.loader = GuiLoader(
                layer,
                times,
                map_size,
                self.theme,
                legend=False,
                overlays=self.overlays,
                on_update=lambda: self.bridge.call.emit(self.tick),
            )
            station.current, station.target = None, 0
            station.playing, station.next_due = True, 0.0
            if station is self.station:
                self._activate(station)

        def legend(png: bytes) -> None:
            image = QImage.fromData(png, "PNG")
            if station.layer is layer and not image.isNull():
                station.legend = image
                if station is self.station:
                    self.map.legend = image
                    self.map.update()

        station.legend = None
        self.bridge.background(size, ready, lambda e: setattr(station, "error", str(e)))
        self.bridge.background(lambda: api.fetch_legend(layer), legend)
        outside = [m for m in self.markers if render.marker_position(layer.bbox, (1, 1), m.lat, m.lon) is None]
        for marker in outside:
            self.notice(f"marker {marker} is outside the {station.workspace.upper()} map area")

    def screen_box(self) -> tuple[int, int]:
        """The default frame size limits: a fraction of the screen, in device pixels."""
        screen = self.screen() or QApplication.primaryScreen()
        ratio = screen.devicePixelRatio()
        size = screen.size()
        return (
            max(round(size.width() * ratio * SCREEN_FRACTION), 1),
            max(round(size.height() * ratio * SCREEN_FRACTION), 1),
        )

    def _activate(self, station: Station) -> None:
        """Bring the station's loader in line with the window and start it."""
        loader = station.loader
        if loader is None:
            return
        if loader.overlays != self.overlays:
            loader.set_overlays(self.overlays, station.current)
        loader.start()
        self.map.bbox = loader.layer.bbox
        self.map.legend = station.legend
        self._apply_recenter()
        self.tick()

    def switch_station(self, index: int) -> None:
        if not 0 <= index < len(self.stations):
            return
        self.index = index
        self.station_combo.setCurrentIndex(index)
        station = self.stations[index]
        self.map.workspace = station.workspace
        self.map.show_frame(None)
        self.map.bbox = station.layer.bbox if station.layer else None
        self.map.legend = station.legend
        self._update_products()
        self._apply_recenter()
        self._activate(station)
        self.tick()

    def open_clicked_station(self, workspace: str) -> None:
        """Open a station clicked on the map (unless open already), switch to
        it and center the view on it."""
        station = next((s for s in self.map.stations if s.id == workspace), None)
        self._recenter = None
        if station is not None and station.lat is not None and station.lon is not None:
            self._recenter = (workspace, station.lat, station.lon)
        self.open_stations([workspace], workspace)

    def _apply_recenter(self) -> None:
        """Center on the clicked station, once its map area is known."""
        if self._recenter is None:
            return
        workspace, lat, lon = self._recenter
        if self.station is None or self.station.workspace != workspace:
            self._recenter = None  # Another station is shown instead.
        elif self.map.bbox is not None:
            self._recenter = None
            self.map.center_on(lat, lon)

    def next_station(self) -> None:
        if len(self.stations) > 1:
            self.switch_station((self.index + 1) % len(self.stations))

    def close_station(self) -> None:
        station = self.station
        if station is None:
            return
        if station.loader is not None:
            station.loader.stop()
        del self.stations[self.index]
        self.station_combo.removeItem(self.index)
        self.index = -1
        if self.stations:
            self.switch_station(min(self.station_combo.currentIndex(), len(self.stations) - 1))
        else:
            self._update_products()
            self.tick()

    def reload_station(self) -> None:
        """Fetch the station's capture list again, for captures since."""
        station = self.station
        if station is not None:
            self._load_layers(station)

    def _update_products(self) -> None:
        self.product_combo.clear()
        station = self.station
        if station is None or station.layers is None:
            return
        for product, layer in sorted(station.layers.items()):
            self.product_combo.addItem(product)
            self.product_combo.setItemData(
                self.product_combo.count() - 1, layer.title, Qt.ItemDataRole.ToolTipRole
            )
        self.product_combo.setCurrentText(station.product or "")

    def choose_product(self, index: int) -> None:
        station = self.station
        product = self.product_combo.itemText(index)
        if station is None or not product or product == station.product:
            return
        station.product = product
        self.products[station.workspace] = product
        self._prepare(station)

    # -- settings that apply to every station -------------------------------

    def set_overlay(self, name: str, on: bool) -> None:
        wanted = set(self.overlays) | {name} if on else set(self.overlays) - {name}
        self.overlays = tuple(o for o in api.OVERLAYS if o in wanted)
        station = self.station
        if station is not None and station.loader is not None:
            station.loader.set_overlays(self.overlays, station.current)
        self.tick()

    def _rebuild_all(self) -> None:
        for station in self.stations:
            self._prepare(station)

    def set_theme(self, theme: str) -> None:
        if theme != self.theme:
            self.theme = self.map.theme = theme
            self.map.update()
            self._rebuild_all()

    def set_count(self, count: int) -> None:
        if count != self.count:
            self.count = count
            self._rebuild_all()

    def set_delay(self, delay: float) -> None:
        self.delay = delay

    def set_loop(self, on: bool) -> None:
        self.loop = on
        # Turning looping on means wanting to watch it loop: start playing.
        if on and self.station is not None and not self.station.playing:
            self.toggle_play()

    def set_legend(self, on: bool) -> None:
        self.map.legend_visible = on
        self.map.update()

    def set_markers(self, on: bool) -> None:
        self.map.show_markers = on
        self.map.update()

    def set_stations(self, on: bool) -> None:
        self.map.show_stations = on
        self.map.hide_tip()
        if on:
            self._load_station_list()
        self.map.update()

    def set_states(self, on: bool) -> None:
        self.map.show_states = on
        self.map.update()

    def set_cities(self, on: bool) -> None:
        self.map.show_cities = on
        self.map.update()

    def _load_station_list(self) -> None:
        """Fetch the station list for the towers, unless it is in or on its way."""
        if self.map.stations or self._station_list_loading:
            return
        self._station_list_loading = True

        def done(stations: list[api.Station]) -> None:
            self._station_list_loading = False
            self.map.stations = stations
            self.map.update()

        def failed(error: Exception) -> None:
            # Toggling the stations again tries again.
            self._station_list_loading = False
            self.notice(f"can't show stations: {error}")

        self.bridge.background(api.list_stations, done, failed)

    def notice(self, text: str) -> None:
        print(f"{PROG}: {text}", file=sys.stderr)
        self.statusBar().showMessage(text, 10000)

    # -- playback -------------------------------------------------------------

    def toggle_play(self) -> None:
        station = self.station
        if station is None or station.loader is None:
            return
        n = len(station.loader.times)
        if station.playing:
            station.playing = False
            if station.current is not None:
                station.target = station.current
        else:
            station.playing = True
            if station.current == n - 1 and station.target == station.current and not self.loop:
                station.target = 0  # Replay from the start.
            station.next_due = time.monotonic() + self.delay
        self.tick()

    def step(self, delta: int) -> None:
        station = self.station
        if station is None or station.loader is None:
            return
        station.playing = False
        base = station.target if station.current is None else station.current
        station.target = min(max(base + delta, 0), len(station.loader.times) - 1)
        self.tick()

    def seek(self, index: int) -> None:
        station = self.station
        if station is None or station.loader is None or index == station.target:
            return
        station.playing = False
        station.target = index
        self.tick()

    def tick(self) -> None:
        """Advance playback and bring the window up to date."""
        station = self.station
        loader = station.loader if station else None
        if station is None or loader is None:
            if station is None:
                message = "No station open. Press Ctrl+O to pick one."
            elif station.error:
                message = f"{station.workspace.upper()}: {station.error}"
            else:
                message = f"Loading {station.workspace.upper()}..."
            self.map.show_frame(None, message)
            self.panel.show_alerts(self.overlays, None, None)
            self._sync_controls(station, None)
            self.status.setText(message if station else "")
            return
        n = len(loader.times)
        now = time.monotonic()
        if station.playing and station.current is not None and station.target == station.current:
            if now >= station.next_due:
                if station.current < n - 1:
                    station.target = station.current + 1
                elif self.loop and n > 1:
                    station.target = 0
                else:
                    station.playing = False
        if station.target != station.current and loader.frames[station.target] is not None:
            station.current = station.target
            station.next_due = now + self.delay
        current = station.current
        if current is None:
            self.map.show_frame(None, f"Loading capture {station.target + 1}/{n}...")
        else:
            frame = loader.frames[current]
            if isinstance(frame, Exception):
                self.map.show_frame(None, f"Could not load capture {current + 1}: {frame}")
            elif frame is not None:
                self.map.show_frame(frame)
            # Otherwise overlays were just toggled: keep the old frame up
            # until the new one is in.
        when = api.parse_time(loader.times[current]) if current is not None else None
        alerts = loader.alerts[current] if current is not None else None
        self.panel.show_alerts(loader.timed, when, alerts)
        self._sync_controls(station, loader)
        self.status.setText(self._status_text(station, loader))
        self.refresh_text()

    def _sync_controls(self, station: Station | None, loader: GuiLoader | None) -> None:
        playing = bool(station and station.playing)
        self.play_action.setText("Pause" if playing else "Play")
        has_frames = loader is not None
        for action in (self.play_action, self.prev_action, self.next_action):
            action.setEnabled(has_frames)
        self.slider.setEnabled(has_frames)
        self.close_action.setEnabled(station is not None)
        self.reload_action.setEnabled(station is not None)
        self.station_action.setEnabled(len(self.stations) > 1)
        self.messages_action.setEnabled(bool(loader and loader.timed and station.current is not None))
        self.slider.blockSignals(True)
        if loader is not None and station is not None:
            self.slider.setRange(0, len(loader.times) - 1)
            self.slider.setValue(station.target)
        else:
            self.slider.setRange(0, 0)
        self.slider.blockSignals(False)
        title = PROG
        if station is not None:
            title = f"{station.workspace.upper()} {station.product or ''} — {PROG}"
        self.setWindowTitle(title)

    def _status_text(self, station: Station, loader: GuiLoader) -> str:
        n = len(loader.times)
        current, target = station.current, station.target
        parts = [f"{loader.layer.workspace.upper()} {loader.layer.product}"]
        if self.overlays:
            parts[0] += f" +{','.join(self.overlays)}"
        if current is not None:
            when = api.parse_time(loader.times[current])
            age = int((datetime.now(timezone.utc) - when).total_seconds() // 60)
            parts.append(f"{current + 1}/{n}")
            parts.append(f"{when:%Y-%m-%d %H:%M} UTC ({age} min ago)")
        if target != current:
            parts.append(f"loading {target + 1}/{n}...")
        elif station.playing:
            parts.append("playing")
        elif current == n - 1 and not self.loop:
            parts.append("end")
        else:
            parts.append("paused")
        loaded = loader.loaded()
        if loaded < n:
            parts.append(f"[fetched {loaded}/{n}]")
        parts.append(f"{loader.size[0]}×{loader.size[1]} px")
        if self.map.zoom > 1:
            parts.append(f"zoom {self.map.zoom:.1f}×")
        return "   ".join(parts)

    # -- zoom ------------------------------------------------------------------

    def arrow(self, dx: int, dy: int) -> None:
        """Pan when zoomed in; otherwise left and right step through the frames."""
        if self.map.zoom > 1:
            self.map.pan(dx * PAN_STEP, dy * PAN_STEP)
        elif dx:
            self.step(dx)

    # -- alert messages and station info ------------------------------------------

    def _text_dialog(self, mode: str) -> TextDialog | None:
        """The text dialog switched to mode; None if it was showing it (and is now closed)."""
        if self.text is None:
            self.text = TextDialog(self)
        elif self.text.isVisible() and self.text.mode == mode:
            self.text.close()
            return None
        self.text.mode = mode
        return self.text

    def open_messages(self) -> None:
        station = self.station
        loader = station.loader if station else None
        if loader is None or station is None or not loader.timed or station.current is None:
            return
        dialog = self._text_dialog("messages")
        if dialog is None:
            return
        station.playing = False
        station.target = station.current
        alerts = loader.alerts[station.current]
        self.message_alerts = alerts if isinstance(alerts, list) else []
        self.message_time = api.parse_time(loader.times[station.current])
        self.message_token = token = object()
        dialog.show()
        dialog.raise_()
        self.refresh_text()
        missing = [a for a in self.message_alerts if a.url not in self.texts]

        def fetch() -> None:
            for alert in missing:
                if self.message_token is not token:
                    return
                try:
                    self.texts[alert.url] = api.fetch_alert_text(alert)
                except Exception as e:
                    self.texts[alert.url] = e
                self.bridge.call.emit(self.refresh_text)

        threading.Thread(target=fetch, daemon=True).start()
        self.tick()

    def open_info(self) -> None:
        dialog = self._text_dialog("info")
        if dialog is not None:
            dialog.show()
            dialog.raise_()
            self.refresh_text()

    def _lookup_info(self, station: Station) -> None:
        """Look up what the info view shows beyond the layers, once per station."""
        if station.meta is not None:
            return
        station.meta = station.native = "loading..."
        layer = station.layer

        def work() -> tuple[api.Station | str, int | str]:
            try:
                meta: api.Station | str = info.lookup_station(station.workspace) or ""
            except api.ApiError as e:
                meta = f"could not look up the station: {e}"
            try:
                native: int | str = api.native_size(layer) if layer else ""
            except api.ApiError as e:
                native = f"unknown ({e})"
            return meta, native

        def done(result: tuple[api.Station | str, int | str]) -> None:
            station.meta, station.native = result
            self.refresh_text()

        self.bridge.background(work, done)

    def refresh_text(self) -> None:
        """Bring the open text dialog up to date."""
        dialog = self.text
        if dialog is None or not dialog.isVisible():
            return
        if dialog.mode == "messages":
            when = self.message_time
            dialog.set_content(
                f"Alerts in view at {when:%H:%M} UTC" if when else "Alerts",
                messages_html(self.message_alerts, self.texts),
            )
            return
        station = self.station
        if station is None:
            dialog.set_content("Station info", "<p>No station open.</p>")
            return
        title = f"{station.workspace.upper()} station info"
        if station.layers is None or station.product is None:
            note = station.error or "loading..."
            dialog.set_content(title, f"<p>{html.escape(note)}</p>")
            return
        self._lookup_info(station)
        loader = station.loader
        current = station.current if loader else None
        sections = info.describe(
            station.layers,
            station.product,
            station=station.meta,
            count=len(loader.times) if loader else self.count,
            overlays=self.overlays,
            size=loader.size if loader else None,
            native=station.native or None,
            current=current,
            alerts=loader.alerts[current] if loader and loader.timed and current is not None else None,
        )
        dialog.set_content(title, info_html(sections))

    # -- saving ------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        station = self.station
        return {
            "stations": [s.workspace for s in self.stations],
            "current": station.workspace if station else None,
            "products": self.products
            | {s.workspace: s.product for s in self.stations if s.product},
            "overlays": list(self.overlays),
            "count": self.count,
            "delay": self.delay,
            "loop": self.loop,
            "theme": self.theme,
            "legend": self.map.legend_visible,
            "show_markers": self.map.show_markers,
            "show_stations": self.map.show_stations,
            "show_states": self.map.show_states,
            "show_cities": self.map.show_cities,
        }

    def save(self) -> None:
        self.settings.setValue("state", json.dumps(self.state()))
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("splitter", self.splitter.saveState())
        self.settings.sync()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.save()
        for station in self.stations:
            if station.loader is not None:
                station.loader.stop()
        super().closeEvent(event)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Show the most recent NOAA radar captures for stations or "
        "regions in a window.",
        epilog=overlays_epilog()
        + ". The stations open, products, overlays, captures, delay, looping, "
        "theme, legend, marker, station, state and city label toggles and window layout are "
        "remembered between runs; options given here override them.",
    )
    parser.add_argument(
        "-s",
        "--station",
        action="append",
        help="station ID, e.g. KABX; repeat to open several (default: the "
        "stations open last time)",
    )
    parser.add_argument(
        "-r",
        "--region",
        action="append",
        type=str.lower,
        choices=api.REGIONS,
        help="open a regional MRMS mosaic; repeatable",
    )
    parser.add_argument(
        "-i",
        "--info",
        action="store_true",
        help="open the station information (also the i key)",
    )
    add_view_options(
        parser,
        remembered=True,
        size_type=size_or_native,
        size_help="fetch frames at this many pixels on their longest side, or "
        "'native' for the server's full resolution (e.g. 7406 for a NEXRAD "
        "station; slow, and memory hungry). Default: to fit in half the "
        "screen's width and height. Frames are scaled to fit the window",
    )
    if desktop.is_macos():
        install_help = "add a Radar Viewer app to ~/Applications"
    else:
        install_help = (
            "add radar-gui to your applications menu, with a desktop entry and "
            "icon under $XDG_DATA_HOME (default ~/.local/share)"
        )
    parser.add_argument(
        desktop.FLAG,
        action="store_true",
        help=f"{install_help}, and exit. The other options given here become "
        "the ones it starts with",
    )
    add_version(parser)
    return parser


def render_icon(size: int) -> bytes:
    """The icon as a size x size PNG, inset to the margin macOS icons have."""
    renderer = QSvgRenderer(QByteArray(desktop.icon_resource().read_bytes()))
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    # Apple's icon grid: an 824 point body on a 1024 point canvas.
    inset = size * (1024 - 824) / 2 / 1024
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(inset, inset, size - 2 * inset, size - 2 * inset))
    painter.end()
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return data.data()


def run(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    args = build_parser().parse_args(argv)
    if args.install_desktop:
        try:
            paths = desktop.install(desktop.without_flag(argv), render_icon)
        except OSError as e:
            what = "app" if desktop.is_macos() else "desktop entry"
            print(f"{PROG}: can't install the {what}: {e}", file=sys.stderr)
            return 1
        for path in paths:
            print(f"installed {path}")
        return 0
    api.USER_AGENT = f"{PROG}/{__version__}"
    api.cache = Cache(args.cache_dir or default_dir(), args.cache_size * 1024 * 1024)
    app = QApplication.instance() or QApplication([PROG])
    app.setOrganizationName(ORGANIZATION)
    app.setApplicationName(PROG)
    # Matches the window to the desktop entry, for its icon on Wayland.
    app.setDesktopFileName(PROG)
    with resources.as_file(desktop.icon_resource()) as icon:
        app.setWindowIcon(QIcon(str(icon)))
    window = MainWindow(args, QSettings(ORGANIZATION, PROG))
    window.show()
    return app.exec()
