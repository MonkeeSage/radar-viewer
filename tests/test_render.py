import io

import numpy as np
import pytest
from PIL import Image

from radar_data import api
from radar_viewer import render


def test_map_size_keeps_mercator_aspect():
    bbox = (-111.824, 30.15055, -101.82455, 40.15)
    width, height = render.map_size(bbox, 800)
    assert height == 800 and width < 800
    x0, y0, x1, y1 = api.mercator_bbox(bbox)
    assert width / height == pytest.approx((x1 - x0) / (y1 - y0), rel=0.01)
    assert render.map_size(bbox, 800, max_height=400)[1] == 400


def test_marker_position():
    bbox = (-100.0, 30.0, -90.0, 40.0)
    assert render.marker_position(bbox, (100, 200), 30.0, -100.0) == pytest.approx((0, 200))
    assert render.marker_position(bbox, (100, 200), 40.0, -90.0) == pytest.approx((100, 0))
    x, y = render.marker_position(bbox, (100, 200), 35.0, -95.0)
    # Web Mercator stretches latitude, so the midpoint sits below the center.
    assert x == pytest.approx(50) and y > 100
    assert render.marker_position(bbox, (100, 200), 41.0, -95.0) is None
    assert render.marker_position(bbox, (100, 200), 35.0, -89.0) is None


def test_markers_are_composited_faintly():
    buf = io.BytesIO()
    Image.new("RGB", (120, 80), render.THEMES["dark"]).save(buf, "PNG")
    layer = render.marker_layer((120, 80), [(60, 70, "Home")], "dark")
    out = render.compose(buf.getvalue(), None, "dark", [layer])
    assert out.size == (120, 80)
    # The white pin's center blends to ~30% over the background.
    r = out.getpixel((60, 70 - render.PIN_HEIGHT + render.PIN_RADIUS - 4))[0]
    bg = render.THEMES["dark"][0]
    assert r == pytest.approx(bg + (255 - bg) * render.MARKER_OPACITY, abs=8)
    # The label above the pin is drawn opaque.
    label = out.crop((0, 0, 120, 70 - render.PIN_HEIGHT))
    assert label.getextrema()[0][1] == 255


def test_marker_color_and_opacity():
    buf = io.BytesIO()
    Image.new("RGB", (120, 80), render.THEMES["dark"]).save(buf, "PNG")
    center = (60, 70 - render.PIN_HEIGHT + render.PIN_RADIUS - 4)
    layer = render.marker_layer((120, 80), [(60, 70, "")], "dark", (255, 0, 0), 1.0)
    assert render.compose(buf.getvalue(), None, "dark", [layer]).getpixel(center) == (255, 0, 0)
    layer = render.marker_layer((120, 80), [(60, 70, "")], "dark", (255, 0, 0), 0.0)
    out = render.compose(buf.getvalue(), None, "dark", [layer])
    assert out.getpixel(center) == render.THEMES["dark"]
    assert render.contrast((255, 255, 0)) == (0, 0, 0)
    assert render.contrast((0, 0, 128)) == (255, 255, 255)


def test_marker_size():
    def pin_rows(height):
        layer = render.marker_layer((120, 120), [(60, 100, "")], "dark", pin_height=height)
        # Measure at half the peak alpha, ignoring the antialiasing fringe.
        alpha = layer.getchannel("A")
        half = alpha.getextrema()[1] // 2
        top, bottom = alpha.point(lambda a: 255 if a > half else 0).getbbox()[1::2]
        return top, bottom

    for height in (10, 22, 60):
        top, bottom = pin_rows(height)
        assert bottom == pytest.approx(100, abs=1)
        assert bottom - top == pytest.approx(height, abs=2)


def test_tower_sprite_stands_on_its_base():
    for height in (12, 16, 40):
        sprite, (ax, ay) = render.tower_sprite(height, (0, 0, 255), (255, 255, 255))
        alpha = sprite.getchannel("A").point(lambda a: 255 if a > 128 else 0)
        left, top, right, bottom = alpha.getbbox()
        assert ax == pytest.approx((left + right) / 2, abs=1)
        # Only the outline reaches below the base.
        assert 0 <= bottom - ay <= max(2.5, height / 10)
        # The waves rise a little past the stated height.
        assert height <= bottom - top <= height * 1.3


def test_station_layer():
    buf = io.BytesIO()
    Image.new("RGB", (160, 100), render.THEMES["dark"]).save(buf, "PNG")
    layer = render.station_layer((160, 100), [(80, 90, "Albuquerque"), (-50, 10, "")], opacity=1.0)
    out = render.compose(buf.getvalue(), None, "dark", [layer])

    def blue(box):
        return sum(c for c, (r, g, b) in out.crop(box).getcolors(4096) if b > r + 100)

    # The tower is blue, standing on (80, 90); the off-map one is dropped.
    assert blue((70, 90 - render.TOWER_HEIGHT, 90, 91)) > 20
    assert out.crop((0, 0, 10, 100)).getextrema() == tuple((c, c) for c in render.THEMES["dark"])
    # The label sits above it.
    assert blue((0, 0, 160, 90 - render.TOWER_HEIGHT - 2)) > 20
    faint = render.station_layer((160, 100), [(80, 90, "")], opacity=0.5)
    assert faint.getchannel("A").getextrema()[1] == pytest.approx(128, abs=2)


def test_state_label_layer_is_centered_faint_and_themed():
    layer = render.state_label_layer((200, 100), [(100, 50, "TX", 40), (-500, 50, "NM", 40)], "dark")
    box = layer.getchannel("A").getbbox()
    assert box is not None
    # Centered on its point; the one far off the layer draws nothing.
    assert (box[0] + box[2]) / 2 == pytest.approx(100, abs=2)
    assert (box[1] + box[3]) / 2 == pytest.approx(50, abs=2)
    assert layer.getchannel("A").getextrema()[1] == round(255 * render.STATE_LABEL_OPACITY)
    light = np.asarray(
        render.state_label_layer((200, 100), [(100, 50, "TX", 40)], "light", opacity=1.0)
    )
    solid = light[light[..., 3] == 255]
    # Black on the light theme (white on dark).
    assert len(solid) and not solid[:, :3].any()


def test_city_label_layer_draws_a_dot_under_the_name():
    layer = render.city_label_layer(
        (200, 100), [(100, 60, 100, 45, "Austin")], "dark", color=(255, 0, 0), opacity=1.0
    )
    r, g, b, _ = layer.getpixel((100, 60))
    assert r > 250 and g < 10 and b < 10
    name = layer.crop((60, 35, 140, 55)).getchannel("A").getbbox()
    assert name is not None
    faint = render.city_label_layer((200, 100), [(100, 60, 100, 45, "Austin")], "dark")
    assert faint.getpixel((100, 60))[3] == round(255 * render.CITY_LABEL_OPACITY)
