import pytest

from radar_viewer import labels, render
from radar_viewer.places import CITIES, STATES


def measure(text, size):
    """Text as wide as 0.6 of its size per character, and as tall as its size."""
    return len(text) * size * 0.6, size


TEXAS = (-107.0, 25.5, -93.0, 37.0)
KFFC = (-89.566, 28.36355, -79.56655, 38.363)


def test_states_use_the_name_where_it_fits_else_the_abbreviation():
    placed = labels.place_states(TEXAS, (800, 800), 80, measure)
    texts = {text for _, _, text, _ in placed}
    assert "TEXAS" in texts
    # Too small to spell out at this scale.
    assert "LA" in texts and "LOUISIANA" not in texts
    x, y, _, size = next(p for p in placed if p[2] == "TEXAS")
    tx = next(s for s in STATES if s[0] == "TX")
    assert (x, y) == pytest.approx(render.project(TEXAS, (800, 800), tx[2], tx[3]))
    assert size == 80


def test_small_states_shrink_or_are_left_out():
    conus = (-130.0, 20.0, -60.0, 55.0)
    placed = {text: size for _, _, text, size in labels.place_states(conus, (800, 522), 80, measure)}
    assert labels.MIN_STATE_LABEL_SIZE <= placed["CT"] < placed["TX"] < 80
    assert "NJ" not in placed and "RI" not in placed and "DC" not in placed


def test_states_anchored_off_the_map_are_kept_while_they_touch_it():
    # Kentucky's label point is just north of this map, but its label reaches in.
    bbox = (-89.0, 28.0, -80.0, 37.6)
    size = render.map_size(bbox, 800)
    ky = next(s for s in STATES if s[0] == "KY")
    assert ky[2] > bbox[3]
    placed = labels.place_states(bbox, size, 80, measure)
    y = next(y for _, y, text, _ in placed if text == "KY")
    assert y < 0 and y + 80 / 2 > 0
    # Showing only the bottom half, it is left out.
    view = (0, size[1] / 2, size[0], size[1])
    assert "KY" not in {t for _, _, t, _ in labels.place_states(bbox, size, 80, measure, view)}


def test_cities_thin_out_on_larger_maps():
    conus = (-130.0, 20.0, -60.0, 55.0)
    assert labels.max_city_tier(conus, (800, 522)) == 1
    assert labels.max_city_tier(KFFC, (667, 800)) == 3
    tiers = {c[0]: c[5] for c in CITIES if c[1] in ("GA", "AL", "TN")}
    near = {name for *_, name in labels.place_cities(KFFC, (667, 800), 13, measure)}
    far = {name for *_, name in labels.place_cities(KFFC, (167, 200), 13, measure)}
    assert {"Atlanta", "Macon", "Columbus"} <= near
    assert "Atlanta" in far and all(tiers.get(n, 1) == 1 for n in far)


def test_cities_never_overlap_and_the_bigger_one_wins():
    # Dallas and Fort Worth (both tier 1) are close: at this scale only one fits.
    dfw = (-98.0, 32.0, -96.0, 33.5)
    placed = labels.place_cities(dfw, (100, 100), 13, measure)
    names = [name for *_, name in placed]
    assert "Dallas" in names and "Fort Worth" not in names
    placed = labels.place_cities(dfw, (1000, 1000), 13, measure)
    assert {"Dallas", "Fort Worth"} <= {name for *_, name in placed}
    boxes = []
    for x, y, cx, cy, name in placed:
        w, h = measure(name, 13)
        boxes.append((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))
        # The name is above its dot.
        assert cy < y
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            assert not labels._overlaps(a, b)
