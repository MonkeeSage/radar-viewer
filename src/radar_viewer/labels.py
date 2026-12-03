"""Where state and city labels go on a map: lookups in the precomputed places.

Both front ends place labels with these, passing a measure of how big a
text is in their own font; they only differ in how they draw them.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from radar_data.api import mercator_bbox

from . import render
from .places import CITIES, STATES

# (text, font size in pixels) -> (width, height) of the drawn text.
Measure = Callable[[str, int], tuple[float, float]]
# A box in map pixels: (left, top, right, bottom).
Box = tuple[float, float, float, float]

# State names (or abbreviations) are shrunk to fit their state, down to this.
MIN_STATE_LABEL_SIZE = 12
# Map scales, in Web Mercator meters per pixel, from which only the top city
# tiers are shown: tier 1 from the first, tiers 1-2 from the second. (CONUS
# at 800 pixels is about 9700, a station about 1400.)
CITY_TIER_SCALES = ((5000.0, 1), (2500.0, 2))
# Space kept between city labels, and between a city's dot and its name.
CITY_GAP = 2.0


def _scale(bbox: tuple[float, float, float, float], size: tuple[float, float]) -> float:
    """Pixels per Web Mercator meter (the same across the map)."""
    x0, _, x1, _ = mercator_bbox(bbox)
    return size[0] / (x1 - x0)


def _overlaps(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def place_states(
    bbox: tuple[float, float, float, float],
    size: tuple[float, float],
    font_size: int,
    measure: Measure,
    view: Box | None = None,
) -> list[tuple[float, float, str, int]]:
    """The center, text and font size of each state label touching the view.

    Each label is centered on its state's label point, even if that is off
    the map. It is the state's name if that fits inside the state at
    font_size, else its abbreviation, shrunk to fit if need be (or left out
    if that would be smaller than MIN_STATE_LABEL_SIZE). view is the part of
    the map shown, in map pixels (default: all of it).
    """
    view = view or (0, 0, size[0], size[1])
    scale = _scale(bbox, size)
    placed = []
    for abbr, name, lat, lon, name_fit, abbr_fit in STATES:
        if font_size <= name_fit * scale:
            text, text_size = name, font_size
        elif font_size <= abbr_fit * scale:
            text, text_size = abbr, font_size
        else:
            text, text_size = abbr, math.floor(abbr_fit * scale)
            if text_size < MIN_STATE_LABEL_SIZE:
                continue
        x, y = render.project(bbox, size, lat, lon)
        w, h = measure(text, text_size)
        if _overlaps((x - w / 2, y - h / 2, x + w / 2, y + h / 2), view):
            placed.append((x, y, text, text_size))
    return placed


def max_city_tier(bbox: tuple[float, float, float, float], size: tuple[float, float]) -> int:
    meters = 1 / _scale(bbox, size)
    return next((tier for scale, tier in CITY_TIER_SCALES if meters >= scale), 3)


def place_cities(
    bbox: tuple[float, float, float, float],
    size: tuple[float, float],
    font_size: int,
    measure: Measure,
    view: Box | None = None,
) -> list[tuple[float, float, float, float, str]]:
    """The dot (x, y) and label center of each city shown in the view, and its name.

    Only the top tiers are shown on maps of large areas (see
    CITY_TIER_SCALES), and a city whose dot or name would overlap one
    already placed is left out, so the more important one wins. Names are
    centered above their dots, kept inside the view.
    """
    view = view or (0, 0, size[0], size[1])
    max_tier = max_city_tier(bbox, size)
    r = render.city_dot_radius(font_size)
    taken: list[Box] = []
    placed = []
    for name, _, lat, lon, _, tier in CITIES:
        if tier > max_tier:
            continue
        x, y = render.project(bbox, size, lat, lon)
        if not (view[0] <= x <= view[2] and view[1] <= y <= view[3]):
            continue
        w, h = measure(name, font_size)
        cx = min(max(x, view[0] + w / 2), max(view[2] - w / 2, view[0] + w / 2))
        cy = max(y - r - CITY_GAP - h / 2, view[1] + h / 2)
        g = CITY_GAP
        boxes = [
            (cx - w / 2 - g, cy - h / 2 - g, cx + w / 2 + g, cy + h / 2 + g),
            (x - r - g, y - r - g, x + r + g, y + r + g),
        ]
        if any(_overlaps(a, b) for a in boxes for b in taken):
            continue
        taken += boxes
        placed.append((x, y, cx, cy, name))
    return placed
