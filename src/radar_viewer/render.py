"""Frame sizing and composition (map + legend)."""

from __future__ import annotations

import functools
import io
import math
from collections.abc import Sequence

from PIL import Image, ImageDraw, ImageFont

from radar_data.api import mercator_bbox

THEMES = {
    "dark": (0x1C, 0x1C, 0x1C),
    "light": (0xE8, 0xE8, 0xE8),
}
LEGEND_PAD = 8
# --marker pins: (fill, outline) per theme, default size (radius and height)
# in pixels, and default opacity.
PIN_COLORS = {
    "dark": ((0xFF, 0xFF, 0xFF), (0x00, 0x00, 0x00)),
    "light": ((0x00, 0x00, 0x00), (0xFF, 0xFF, 0xFF)),
}
PIN_RADIUS = 7
PIN_HEIGHT = 22
PIN_SCALE = 4
MARKER_OPACITY = 0.3
LABEL_SIZE = 13
# --show-stations towers: default color, height in pixels and opacity.
STATION_COLOR = (0x1E, 0x90, 0xFF)
TOWER_HEIGHT = 16
STATION_OPACITY = 0.6
# --state-labels and --city-labels: default font sizes in pixels and
# opacities; their default color is the theme's pin fill.
STATE_LABEL_SIZE = 80
STATE_LABEL_OPACITY = 0.25
CITY_LABEL_SIZE = 13
CITY_LABEL_OPACITY = 0.7


def bgcolor(theme: str) -> str:
    """WMS bgcolor parameter for a theme, e.g. "0x1C1C1C"."""
    return "0x%02X%02X%02X" % THEMES[theme]


def map_size(
    bbox: tuple[float, float, float, float], size: int, max_height: int | None = None
) -> tuple[int, int]:
    """Fit the map's Web Mercator aspect ratio in a size x size box."""
    x0, y0, x1, y1 = mercator_bbox(bbox)
    aspect = (x1 - x0) / (y1 - y0)
    if aspect >= 1:
        width, height = size, round(size / aspect)
    else:
        width, height = round(size * aspect), size
    if max_height is not None and height > max_height:
        width, height = round(width * max_height / height), max_height
    return max(width, 1), max(height, 1)


def legend_height(legend: Image.Image | None, width: int) -> int:
    if legend is None:
        return 0
    scale = min(1.0, width / legend.width)
    return round(legend.height * scale) + 2 * LEGEND_PAD


def load_legend(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(data)).convert("RGBA")


def project(
    bbox: tuple[float, float, float, float], size: tuple[float, float], lat: float, lon: float
) -> tuple[float, float]:
    """Pixel position of a point relative to the map, which may be outside it."""
    x0, y0, x1, y1 = mercator_bbox(bbox)
    px, py = mercator_bbox((lon, lat, lon, lat))[:2]
    return (px - x0) / (x1 - x0) * size[0], (y1 - py) / (y1 - y0) * size[1]


def marker_position(
    bbox: tuple[float, float, float, float], size: tuple[float, float], lat: float, lon: float
) -> tuple[float, float] | None:
    """Pixel position of a point on the map, or None if it is outside."""
    if not (bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]):
        return None
    return project(bbox, size, lat, lon)


def _draw_pin(
    draw: ImageDraw.ImageDraw, x: float, y: float, height: int, fill: tuple, edge: tuple
) -> None:
    """A map pin of the given height whose tip is at (x, y)."""
    h = height * PIN_SCALE
    r = h * PIN_RADIUS / PIN_HEIGHT
    cx, cy = x * PIN_SCALE, y * PIN_SCALE - h + r
    # Tangent points of the lines from the tip to the circle.
    d = h - r
    s = math.asin(r / d)
    tx, ty = r * math.cos(s), r * math.sin(s)
    outline = h * 2 / PIN_HEIGHT
    draw.polygon([(cx - tx, cy + ty), (cx + tx, cy + ty), (x * PIN_SCALE, y * PIN_SCALE)], fill=edge)
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=edge)
    inner = r - outline
    draw.polygon(
        [
            (cx - tx * inner / r, cy + ty * inner / r),
            (cx + tx * inner / r, cy + ty * inner / r),
            (x * PIN_SCALE, y * PIN_SCALE - outline * d / r),
        ],
        fill=fill,
    )
    draw.ellipse([cx - inner, cy - inner, cx + inner, cy + inner], fill=fill)
    dot = inner * 0.4
    draw.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=edge)


def contrast(color: tuple[int, int, int]) -> tuple[int, int, int]:
    """Black or white, whichever stands out more against color."""
    luma = 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]
    return (0, 0, 0) if luma >= 128 else (0xFF, 0xFF, 0xFF)


def marker_layer(
    size: tuple[int, int],
    markers: list[tuple[float, float, str]],
    theme: str,
    color: tuple[int, int, int] | None = None,
    opacity: float = MARKER_OPACITY,
    pin_height: int = PIN_HEIGHT,
) -> Image.Image:
    """Transparent map-sized layer with a pin at each (x, y) and its label.

    Pins are pin_height pixels tall, drawn at the given opacity in color (or
    the theme's default);
    labels stay opaque so they are readable.
    """
    fill, edge = (color, contrast(color)) if color else PIN_COLORS[theme]
    # Pins are drawn supersampled, then scaled down for smooth edges.
    pins = Image.new("RGBA", (size[0] * PIN_SCALE, size[1] * PIN_SCALE))
    draw = ImageDraw.Draw(pins)
    for x, y, _ in markers:
        _draw_pin(draw, x, y, pin_height, fill + (255,), edge + (255,))
    pins = pins.resize(size, Image.Resampling.LANCZOS)
    _fade(pins, opacity)

    layer = Image.new("RGBA", size)
    layer.alpha_composite(pins)
    _draw_labels(layer, markers, pin_height, fill, edge)
    return layer


def _fade(image: Image.Image, opacity: float) -> None:
    image.putalpha(image.getchannel("A").point(lambda a: round(a * opacity)))


def _draw_labels(
    layer: Image.Image,
    placed: list[tuple[float, float, str]],
    above: float,
    fill: tuple[int, int, int],
    edge: tuple[int, int, int],
) -> None:
    """Each label centered above its (x, y) by above pixels, kept on the layer."""
    draw = ImageDraw.Draw(layer)
    font = ImageFont.load_default(LABEL_SIZE)
    for x, y, label in placed:
        if not label:
            continue
        left, top, right, bottom = draw.textbbox((0, 0), label, font=font, stroke_width=2)
        width, height = right - left, bottom - top
        lx = min(max(x - width / 2, 0), max(layer.width - width, 0)) - left
        ly = max(y - above - 2 - height, 0) - top
        draw.text((lx, ly), label, font=font, fill=fill, stroke_width=2, stroke_fill=edge)


def tower_sprite(
    height: int, fill: tuple[int, int, int], edge: tuple[int, int, int]
) -> tuple[Image.Image, tuple[float, float]]:
    """An opaque radio tower height pixels tall, and the point of its base.

    A lattice mast with a beacon on top sending out waves (which rise a
    little past the height), filled with fill and outlined with edge. The
    image is cropped to what is drawn, so the base's y is also how far the
    tower reaches above it.
    """
    s = height * PIN_SCALE
    line = max(s / 13, PIN_SCALE)
    outline = max(s / 22, PIN_SCALE * 0.75)
    pad = outline + line
    width = s * 0.8
    # Room above for the waves, which rise past the beacon.
    image = Image.new("RGBA", (math.ceil(width + 2 * pad), math.ceil(s * 1.15 + 2 * pad)))
    draw = ImageDraw.Draw(image)
    cx, base = image.width / 2, image.height - pad
    beacon_r = s * 0.09
    beacon_y = base - s + beacon_r + outline
    apex = beacon_y + beacon_r * 1.6
    leg = s * 0.26

    def x_at(y: float, side: int) -> float:
        """The x of the left (-1) or right (1) leg at y."""
        return cx + side * leg * (y - apex) / (base - apex)

    bars = [base - (base - apex) * f for f in (0.33, 0.62)]
    lines = [[(x_at(base, -1), base), (cx, apex), (x_at(base, 1), base)]]
    lines += [[(x_at(y, -1), y), (x_at(y, 1), y)] for y in bars]
    # Braces between the bars, zigzagging up the mast.
    lines.append([(x_at(base, -1), base), (x_at(bars[0], 1), bars[0]), (x_at(bars[1], -1), bars[1])])
    waves = [s * 0.2, s * 0.34]
    for color, extra in ((edge, outline * 2), (fill, 0)):
        w = round(line + extra)
        for points in lines:
            draw.line(points, fill=color + (255,), width=w, joint="curve")
            for px, py in (points[0], points[-1]):
                r = w / 2
                draw.ellipse([px - r, py - r, px + r, py + r], fill=color + (255,))
        for radius in waves:
            # An arc's width grows inward from its box: center it on radius.
            r = radius + w / 2
            box = [cx - r, beacon_y - r, cx + r, beacon_y + r]
            draw.arc(box, -35, 35, fill=color + (255,), width=w)
            draw.arc(box, 145, 215, fill=color + (255,), width=w)
        r = beacon_r + extra / 2
        draw.ellipse([cx - r, beacon_y - r, cx + r, beacon_y + r], fill=color + (255,))
    sprite = image.resize(
        (max(round(image.width / PIN_SCALE), 1), max(round(image.height / PIN_SCALE), 1)),
        Image.Resampling.LANCZOS,
    )
    box = sprite.getchannel("A").getbbox() or (0, 0, sprite.width, sprite.height)
    return sprite.crop(box), (cx / PIN_SCALE - box[0], base / PIN_SCALE - box[1])


def station_layer(
    size: tuple[int, int],
    stations: list[tuple[float, float, str]],
    color: tuple[int, int, int] | None = None,
    opacity: float = STATION_OPACITY,
    height: int = TOWER_HEIGHT,
) -> Image.Image:
    """Transparent map-sized layer with a tower at each (x, y) and its label.

    Like marker_layer: towers are drawn at the given opacity, labels opaque.
    """
    fill = color or STATION_COLOR
    edge = contrast(fill)
    sprite, (ax, ay) = tower_sprite(height, fill, edge)
    towers = Image.new("RGBA", size)
    for x, y, _ in stations:
        left, top = round(x - ax), round(y - ay)
        # Clip to the layer: alpha_composite takes no negative positions.
        x0, y0 = max(-left, 0), max(-top, 0)
        x1, y1 = min(sprite.width, size[0] - left), min(sprite.height, size[1] - top)
        if x1 > x0 and y1 > y0:
            towers.alpha_composite(sprite, (left + x0, top + y0), (x0, y0, x1, y1))
    _fade(towers, opacity)
    _draw_labels(towers, stations, ay, fill, edge)
    return towers


@functools.lru_cache(maxsize=16)
def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size)


def measure_state_label(text: str, size: int) -> tuple[float, float]:
    """Width and height of a state label as state_label_layer draws it."""
    left, top, right, bottom = _font(size).getbbox(text)
    return right - left, bottom - top


def measure_city_label(text: str, size: int) -> tuple[float, float]:
    """Width and height of a city name as city_label_layer draws it."""
    left, top, right, bottom = _font(size).getbbox(text, stroke_width=2)
    return right - left, bottom - top


def city_dot_radius(font_size: int) -> float:
    """Radius of a city's dot, which grows with its name's font size."""
    return max(2.0, font_size * 0.22)


def _draw_centered(
    draw: ImageDraw.ImageDraw, cx: float, cy: float, text: str, size: int, **kwargs
) -> None:
    """Draw text with the middle of what is drawn at (cx, cy)."""
    font = _font(size)
    left, top, right, bottom = font.getbbox(text, stroke_width=kwargs.get("stroke_width", 0))
    draw.text((cx - (left + right) / 2, cy - (top + bottom) / 2), text, font=font, **kwargs)


def state_label_layer(
    size: tuple[int, int],
    states: list[tuple[float, float, str, int]],
    theme: str,
    color: tuple[int, int, int] | None = None,
    opacity: float = STATE_LABEL_OPACITY,
) -> Image.Image:
    """Transparent map-sized layer with each (x, y, text, font size) state
    label centered on (x, y), in color (or the theme's default) at opacity."""
    fill = color or PIN_COLORS[theme][0]
    layer = Image.new("RGBA", size)
    draw = ImageDraw.Draw(layer)
    for x, y, text, text_size in states:
        _draw_centered(draw, x, y, text, text_size, fill=fill + (255,))
    _fade(layer, opacity)
    return layer


def city_label_layer(
    size: tuple[int, int],
    cities: list[tuple[float, float, float, float, str]],
    theme: str,
    color: tuple[int, int, int] | None = None,
    opacity: float = CITY_LABEL_OPACITY,
    font_size: int = CITY_LABEL_SIZE,
) -> Image.Image:
    """Transparent map-sized layer with a dot at each city's (x, y) and its
    name centered on (cx, cy), in color (or the theme's default), outlined,
    all at opacity."""
    if color:
        fill, edge = color, contrast(color)
    else:
        fill, edge = PIN_COLORS[theme]
    # Dots are drawn supersampled, then scaled down for smooth edges.
    dots = Image.new("RGBA", (size[0] * PIN_SCALE, size[1] * PIN_SCALE))
    draw = ImageDraw.Draw(dots)
    r = city_dot_radius(font_size) * PIN_SCALE
    outline = PIN_SCALE
    for x, y, *_ in cities:
        x, y = x * PIN_SCALE, y * PIN_SCALE
        draw.ellipse([x - r - outline, y - r - outline, x + r + outline, y + r + outline], fill=edge)
        draw.ellipse([x - r, y - r, x + r, y + r], fill=fill)
    layer = dots.resize(size, Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(layer)
    for _, _, cx, cy, name in cities:
        _draw_centered(
            draw, cx, cy, name, font_size, fill=fill + (255,), stroke_width=2, stroke_fill=edge
        )
    _fade(layer, opacity)
    return layer


def compose(
    map_png: bytes,
    legend: Image.Image | None,
    theme: str,
    layers: Sequence[Image.Image] = (),
) -> Image.Image:
    """Stack the map (with any marker or station layers, bottom first) and
    the legend centered below it."""
    radar = Image.open(io.BytesIO(map_png)).convert("RGB")
    if layers:
        radar = radar.convert("RGBA")
        for layer in layers:
            if layer.size != radar.size:
                layer = layer.resize(radar.size, Image.Resampling.LANCZOS)
            radar.alpha_composite(layer)
        radar = radar.convert("RGB")
    if legend is None:
        return radar

    if legend.width > radar.width:
        height = round(legend.height * radar.width / legend.width)
        legend = legend.resize((radar.width, max(height, 1)), Image.Resampling.LANCZOS)

    canvas = Image.new(
        "RGB", (radar.width, radar.height + legend.height + 2 * LEGEND_PAD), THEMES[theme]
    )
    canvas.paste(radar, (0, 0))
    canvas.paste(
        legend,
        ((radar.width - legend.width) // 2, radar.height + LEGEND_PAD),
        legend,
    )
    return canvas
