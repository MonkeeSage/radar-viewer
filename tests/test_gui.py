import io
import json
import os
import time
from datetime import datetime, timezone

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QPointF, QSettings
from PySide6.QtWidgets import QApplication

from radar_data import api
from radar_viewer import gui
from radar_viewer.gui import app as gui_app

TIMES = tuple(f"2026-11-15T00:0{i}:00.000Z" for i in range(3))
BBOX = (-100.0, 30.0, -90.0, 40.0)
ALERTS = [
    api.Alert("Tornado Warning", "KFWS", "W", "https://api.weather.gov/alerts/1", None),
    api.Alert(
        "Wind Advisory",
        "KOUN",
        "Y",
        "https://api.weather.gov/alerts/2",
        datetime(2026, 11, 15, 1, tzinfo=timezone.utc),
    ),
]


def png(size, color=(0, 0, 0)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def server(monkeypatch):
    calls = {"frames": [], "sizes": []}

    def layers(workspace):
        return {
            p: api.Layer(workspace, p, f"{p} title", "radar_reflectivity", BBOX, TIMES)
            for p in ("sr_bref", "sr_bvel")
        }

    def fetch_frame(layer, ts, w, h, bg, overlays=(), snapshots=None):
        calls["frames"].append((layer.workspace, layer.product, TIMES.index(ts), overlays))
        calls["sizes"].append((w, h))
        return png((w, h))

    monkeypatch.setattr(api, "workspace_layers", layers)
    monkeypatch.setattr(api, "native_size", lambda layer: 400)
    monkeypatch.setattr(api, "fetch_frame", fetch_frame)
    monkeypatch.setattr(api, "fetch_legend", lambda layer: png((50, 10), (255, 0, 0)))
    monkeypatch.setattr(api, "overlay_times", dict)
    monkeypatch.setattr(api, "fetch_alerts", lambda *a: ALERTS)
    monkeypatch.setattr(
        api,
        "fetch_alert_text",
        lambda alert: api.AlertText(alert.event, "HEADLINE", "NWS", "Tarrant", "BODY", ""),
    )
    monkeypatch.setattr(
        api,
        "list_stations",
        lambda: [
            api.Station("kfws", "Dallas/Fort Worth", 32.5, -97.3, "FWD"),
            api.Station("kabx", "Albuquerque", 35.1, -106.8, "ABQ"),
        ],
    )
    return calls


@pytest.fixture
def make_window(qapp, server, tmp_path):
    windows = []

    def make(*argv):
        settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
        window = gui_app.MainWindow(gui_app.build_parser().parse_args(list(argv)), settings)
        windows.append(window)
        return window

    yield make
    for window in windows:
        window.close()


def wait(qapp, condition, timeout=5.0):
    end = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        qapp.processEvents()
        time.sleep(0.005)


def loaded(window):
    loader = window.station and window.station.loader
    return loader is not None and loader.loaded() == len(loader.times)


def test_plays_every_frame_sized_to_half_the_screen(qapp, make_window, server):
    window = make_window("-s", "KFWS", "-d", "0.1", "-n", "3")
    seen = set()
    wait(qapp, lambda: seen.add(window.station.current) or seen >= {0, 1, 2})
    # Played once, stopping at the end.
    wait(qapp, lambda: not window.station.playing)
    assert window.station.current == 2
    # Fit in half the screen's width and height, keeping the Mercator aspect.
    screen = window.screen()
    ratio = screen.devicePixelRatio()
    box = window.screen_box()
    assert box == (
        round(screen.size().width() * ratio / 2),
        round(screen.size().height() * ratio / 2),
    )
    assert set(server["sizes"]) == {gui_app.render.map_size(BBOX, *box)}
    assert window.map.image is not None and window.map.legend is not None
    assert "KFWS sr_bref" in window.status.text() and "end" in window.status.text()
    assert window.panel.header.text() == "No warning or alert overlays"


def test_native_size(qapp, make_window, server, monkeypatch):
    window = make_window("-s", "kfws", "--size", "Native", "-n", "1")
    wait(qapp, lambda: loaded(window))
    # Native size is 400 on the longest side, kept to the Mercator aspect.
    assert server["sizes"] == [gui_app.render.map_size(BBOX, 400)]

    def unknown(layer):
        raise api.ApiError("no such coverage")

    monkeypatch.setattr(api, "native_size", unknown)
    window = make_window("-s", "kfws", "--size", "native", "-n", "1")
    wait(qapp, lambda: loaded(window))
    # Without a native size, the default is used instead.
    assert server["sizes"][1] == gui_app.render.map_size(BBOX, *window.screen_box())


def test_size_must_be_a_number_or_native(capsys):
    for bad in ("0", "big", "-5"):
        with pytest.raises(SystemExit):
            gui_app.build_parser().parse_args(["--size", bad])
    assert "expected a number of pixels or 'native'" in capsys.readouterr().err


def test_size_option_and_product(qapp, make_window, server):
    window = make_window("-s", "kfws", "--size", "100", "-p", "sr_bvel", "-n", "1")
    wait(qapp, lambda: loaded(window))
    assert server["sizes"] == [gui_app.render.map_size(BBOX, 100)]
    assert server["frames"][0][:2] == ("kfws", "sr_bvel")
    assert window.product_combo.currentText() == "sr_bvel"


def test_unknown_product_falls_back(qapp, make_window, server):
    window = make_window("-s", "kfws", "-p", "nope", "-n", "1")
    wait(qapp, lambda: loaded(window))
    assert server["frames"][0][1] == "sr_bref"


def test_overlay_toggle_lists_alerts(qapp, make_window, server):
    window = make_window("-s", "kfws", "-n", "2", "-d", "60")
    wait(qapp, lambda: loaded(window))
    window.overlay_actions["warnings"].setChecked(True)
    wait(qapp, lambda: loaded(window) and window.panel.list.count() == 2)
    assert window.station.loader.overlays == ("warnings",)
    assert window.panel.list.item(0).text() == "Tornado Warning\n  KFWS"
    assert "until Sun 01:00 UTC" in window.panel.list.item(1).text()
    window.open_messages()
    assert not window.station.playing
    wait(qapp, lambda: "HEADLINE" in window.text.browser.toPlainText())
    assert window.text.windowTitle() == "Alerts in view at 00:01 UTC"
    # M again closes it; I switches it to the station info.
    window.open_messages()
    assert not window.text.isVisible()
    window.open_info()
    wait(qapp, lambda: "Dallas/Fort Worth" in window.text.browser.toPlainText())
    text = window.text.browser.toPlainText()
    assert "Alerts in view" in text and "2 (2 event types)" in text
    assert "Server resolution" in text and "400 px" in text
    window.text.close()


def test_stepping_and_stations(qapp, make_window, server):
    window = make_window("-s", "kfws", "-r", "conus", "-n", "3", "-d", "60")
    assert [s.workspace for s in window.stations] == ["kfws", "conus"]
    wait(qapp, lambda: loaded(window))
    window.toggle_play()
    window.step(1)
    window.step(1)
    window.step(1)
    assert window.station.target == 2 and not window.station.playing
    window.next_station()
    assert window.station.workspace == "conus"
    wait(qapp, lambda: loaded(window))
    window.next_station()
    # Back where it was left.
    assert window.station.workspace == "kfws" and window.station.current == 2


def test_turning_loop_on_plays(qapp, make_window, server):
    window = make_window("-s", "kfws", "-n", "3", "-d", "0.1")
    wait(qapp, lambda: loaded(window) and not window.station.playing)
    assert window.station.current == 2
    window.loop_action.setChecked(True)
    assert window.station.playing
    # Wraps around from the end instead of stopping.
    wait(qapp, lambda: window.station.current == 0)
    assert window.station.playing
    # Turning it off leaves playback alone.
    window.loop_action.setChecked(False)
    assert window.station.playing


def test_settings_are_remembered_and_flags_override(qapp, make_window, server):
    window = make_window("-s", "kfws", "-s", "kabx", "-o", "counties", "--theme", "light")
    window.switch_station(1)
    window.delay_spin.setValue(3.0)
    window.loop_action.setChecked(True)
    window.close()
    state = json.loads(window.settings.value("state"))
    assert state["stations"] == ["kfws", "kabx"] and state["current"] == "kabx"
    assert state["overlays"] == ["counties"] and state["theme"] == "light"

    again = make_window()
    assert [s.workspace for s in again.stations] == ["kfws", "kabx"]
    assert again.station.workspace == "kabx"
    assert again.delay == 3.0 and again.loop and again.theme == "light"
    assert again.overlays == ("counties",)
    again.close()

    flagged = make_window("-r", "conus", "-d", "0.5", "--no-legend")
    assert [s.workspace for s in flagged.stations] == ["conus"]
    assert flagged.delay == 0.5 and flagged.loop and not flagged.map.legend_visible


def test_no_station_opens_picker(qapp, make_window):
    window = make_window()
    wait(qapp, lambda: window.picker is not None and window.picker.isVisible())
    picker = window.picker
    wait(qapp, lambda: picker.list.count() == len(api.REGIONS) + 2)
    picker.search.setText("albq")
    assert picker.list.count() == 1 and picker.selected() == ["kabx"]
    picker.accept()
    assert window.station.workspace == "kabx"


def test_pin_shape():
    outline, fill = gui_app.pin_paths(50, 100, 22)
    box = outline.boundingRect()
    assert box.bottom() == pytest.approx(100, abs=0.5)
    assert box.height() == pytest.approx(22, abs=0.5)
    # The center dot is outline color, ringed by the fill, which the
    # outline doesn't overlap, so a translucent pin is one even shade.
    center = QPointF(50, 100 - 22 + gui_app.render.PIN_RADIUS)
    assert outline.contains(center) and not fill.contains(center)
    assert fill.contains(center + QPointF(0, 3.5))
    assert outline.intersected(fill).boundingRect().width() < 0.01


def test_missing_pyside_message(monkeypatch, capsys):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "app" or name.endswith("gui.app"):
            raise ImportError("No module named 'PySide6'", name="PySide6")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert gui.main([]) == 1
    assert "install radar-viewer[gui]" in capsys.readouterr().err


def test_install_desktop_flag(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(gui.desktop, "program", lambda: ["radar-gui"])
    assert gui.main(["-s", "KFWS", "--install-desktop", "--loop"]) == 0
    entry = tmp_path / "applications" / "radar-gui.desktop"
    assert "Exec=radar-gui -s KFWS --loop\n" in entry.read_text()
    assert str(entry) in capsys.readouterr().out
    # Bad options are rejected rather than written into the entry.
    with pytest.raises(SystemExit):
        gui.main(["--install-desktop", "-n", "zero"])


def test_info_flag_opens_info(qapp, make_window):
    window = make_window("-r", "conus", "-i", "-n", "2")
    wait(qapp, lambda: window.text is not None and window.text.isVisible())
    wait(qapp, lambda: "MRMS regional mosaic" in window.text.browser.toPlainText())
    assert window.text.windowTitle() == "CONUS station info"
    assert "sr_bvel" in window.text.browser.toPlainText()


def shown_pixel(window, x, y):
    """The color drawn at widget position x, y."""
    return window.map.grab().toImage().pixelColor(x, y).getRgb()[:3]


@pytest.fixture
def zoom_window(qapp, make_window, monkeypatch):
    # A frame with a red left half and blue right half, at 200x200.
    def fetch_frame(layer, ts, w, h, bg, overlays=(), snapshots=None):
        image = Image.new("RGB", (w, h), (0, 0, 255))
        image.paste((255, 0, 0), (0, 0, w // 2, h))
        buf = io.BytesIO()
        image.save(buf, "PNG")
        return buf.getvalue()

    monkeypatch.setattr(api, "fetch_frame", fetch_frame)
    window = make_window("-s", "kfws", "-n", "2", "-d", "60", "--size", "200", "--no-legend")
    window.resize(900, 700)
    window.show()
    wait(qapp, lambda: loaded(window) and window.map.image is not None)
    window.toggle_play()
    return window


def test_zoom_keeps_point_under_cursor_and_stays_in_bounds(qapp, zoom_window):
    view = zoom_window.map
    rect, virtual = view.layout_view()
    assert view.zoom == 1 and virtual == rect.size()
    # Zooming out past the fitted size does nothing.
    view.zoom_by(-3)
    assert view.zoom == 1
    # Zoom in on a point a quarter of the way across: it stays put.
    anchor = QPointF(rect.x() + rect.width() / 4, rect.center().y())
    before = (anchor.x() - rect.x()) / rect.width()
    view.zoom_by(2, anchor)
    assert view.zoom == pytest.approx(1.25**2)
    rect2, virtual2 = view.layout_view()
    origin = view._origin(rect2, virtual2)
    assert (origin.x() + anchor.x() - rect2.x()) / virtual2.width() == pytest.approx(before)
    assert "zoom 1.6\u00d7" in zoom_window.status.text()
    # Zoomed, the left of the view is red and its right still blue.
    assert shown_pixel(zoom_window, int(rect2.x()) + 5, int(rect2.center().y()))[0] > 200
    view.set_zoom(100)
    assert view.zoom == gui_app.MAX_ZOOM
    view.set_zoom(1)
    assert view.center == QPointF(0.5, 0.5)


def test_arrows_pan_when_zoomed_and_step_otherwise(qapp, zoom_window):
    view = zoom_window.map
    zoom_window.arrow(1, 0)
    assert zoom_window.station.target == 1 and view.center == QPointF(0.5, 0.5)
    zoom_window.arrow(-1, 0)
    assert zoom_window.station.target == 0
    view.set_zoom(4)
    zoom_window.arrow(-1, 0)
    assert zoom_window.station.target == 0
    assert view.center.x() < 0.5
    for _ in range(50):
        zoom_window.arrow(-1, -1)
    # Panned to the top left corner and no further.
    rect, virtual = view.layout_view()
    assert view._origin(rect, virtual) == QPointF(0, 0)
    assert shown_pixel(zoom_window, int(rect.right()) - 5, int(rect.center().y()))[0] > 200
    for _ in range(50):
        zoom_window.arrow(1, 0)
    rect, virtual = view.layout_view()
    assert view._origin(rect, virtual).x() == pytest.approx(virtual.width() - rect.width())
    assert shown_pixel(zoom_window, int(rect.x()) + 5, int(rect.center().y()))[2] > 200


def test_zoom_is_kept_across_frames_and_stations_but_not_saved(qapp, zoom_window, make_window):
    zoom_window.map.set_zoom(2)
    zoom_window.step(1)
    zoom_window.open_stations(["kabx"])
    assert zoom_window.map.zoom == 2
    zoom_window.close()
    assert "zoom" not in json.loads(zoom_window.settings.value("state"))
    assert make_window().map.zoom == 1


def test_arrow_keys_reach_the_window(qapp, zoom_window):
    """Real key presses: no widget with focus may swallow the arrows."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    zoom_window.overlay_actions["warnings"].setChecked(True)
    wait(qapp, lambda: zoom_window.panel.list.count() > 0)

    def press(key):
        QTest.keyClick(qapp.focusWidget() or zoom_window, key)
        qapp.processEvents()

    press(Qt.Key.Key_Right)
    assert zoom_window.station.target == 1
    press(Qt.Key.Key_Left)
    assert zoom_window.station.target == 0
    # Back out to 1x by steps that don't multiply back to exactly 1.
    zoom_window.map.zoom_by(0.3)
    zoom_window.map.zoom_by(-0.1)
    zoom_window.map.zoom_by(-0.2)
    assert zoom_window.map.zoom == 1
    press(Qt.Key.Key_Right)
    assert zoom_window.station.target == 1
    zoom_window.map.set_zoom(2)
    press(Qt.Key.Key_Up)
    assert zoom_window.map.center.y() < 0.5
    # Ctrl+arrows step frames even zoomed in, without panning.
    center = zoom_window.map.center
    QTest.keyClick(qapp.focusWidget() or zoom_window, Qt.Key.Key_Left, Qt.KeyboardModifier.ControlModifier)
    qapp.processEvents()
    assert zoom_window.station.target == 0 and zoom_window.map.center == center
    QTest.keyClick(qapp.focusWidget() or zoom_window, Qt.Key.Key_Right, Qt.KeyboardModifier.ControlModifier)
    qapp.processEvents()
    assert zoom_window.station.target == 1 and zoom_window.map.center == center
    assert zoom_window.count_spin.value() == 2


STATIONS = [
    api.Station("kfws", "Dallas/Fort Worth", 32.5, -97.3, "FWD"),
    api.Station("kinx", "Tulsa", 36.2, -95.6, "TSA"),
    api.Station("kabx", "Albuquerque", 35.1, -106.8, "ABQ"),
]


@pytest.fixture
def station_window(qapp, make_window, monkeypatch):
    monkeypatch.setattr(api, "list_stations", lambda: STATIONS)
    window = make_window(
        "-s", "kfws", "-n", "1", "-d", "60", "--size", "200", "--no-legend",
        "--show-stations", "--station-labels",
    )
    window.resize(900, 700)
    window.show()
    wait(qapp, lambda: loaded(window) and window.map.image is not None and window.map.stations)
    window.map.grab()  # Paints, placing the towers.
    return window


def click(widget, pos, release=None):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    left, none = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    QTest.mousePress(widget, left, none, pos.toPoint())
    if release is not None:
        QTest.mouseMove(widget, release.toPoint())
    QTest.mouseRelease(widget, left, none, (release or pos).toPoint())


def tower_box(window, station):
    boxes = [box for box, s in window.map.station_hits if s == station]
    # The tower comes first; then its label, above it.
    assert len(boxes) == 2 and boxes[1].bottom() <= boxes[0].top() + 2
    return boxes[0]


def test_stations_in_view_get_towers(qapp, station_window):
    view = station_window.map
    # Not the station shown, and not one off the map.
    assert {s for _, s in view.station_hits} == {"kinx"}
    box = tower_box(station_window, "kinx")
    rect, virtual = view.layout_view()
    base = view._place(rect, virtual, 36.2, -95.6)
    assert box.center().x() == pytest.approx(base.x(), abs=1)
    assert box.bottom() == pytest.approx(base.y(), abs=4)
    image = view.grab().toImage()
    ratio = image.devicePixelRatio()
    colors = [
        image.pixelColor(round(x * ratio), round(y * ratio)).getRgb()[:3]
        for x in range(int(box.left()), int(box.right()))
        for y in range(int(box.top()), int(box.bottom()))
    ]
    assert any(b > r + 100 for r, g, b in colors)
    # N hides them, and nothing is left to click.
    station_window.stations_action.trigger()
    view.grab()
    assert view.station_hits == []
    station_window.close()
    assert json.loads(station_window.settings.value("state"))["show_stations"] is False


def test_clicking_a_tower_opens_and_switches_station(qapp, station_window):
    view = station_window.map
    click(view, tower_box(station_window, "kinx").center())
    assert station_window.station.workspace == "kinx"
    assert [s.workspace for s in station_window.stations] == ["kfws", "kinx"]
    # Now KFWS has a tower (its label, too, opens it), and KINX none.
    wait(qapp, lambda: loaded(station_window) and view.image is not None)
    view.grab()
    assert {s for _, s in view.station_hits} == {"kfws"}
    label = [box for box, s in view.station_hits if s == "kfws"][1]
    click(view, label.center())
    # Switched back, without opening it twice.
    assert station_window.station.workspace == "kfws"
    assert station_window.station_combo.count() == 2


def test_towers_are_clickable_zoomed_in(qapp, station_window):
    view = station_window.map
    before = tower_box(station_window, "kinx")
    view.zoom_by(4, before.center())
    view.grab()
    box = tower_box(station_window, "kinx")
    # The tower stays its size, under the cursor it was zoomed on.
    assert box.size() == before.size()
    assert box.center().x() == pytest.approx(before.center().x(), abs=2)
    # Panned off screen, it can't be clicked.
    zoomed = view.center
    view.pan(5, 0)
    view.grab()
    assert view.station_hits == []
    view.center = zoomed
    view.grab()
    box = tower_box(station_window, "kinx")
    # A drag starting on it pans instead of opening it.
    center = view.center
    click(view, box.center(), box.center() + QPointF(60, 0))
    assert station_window.station.workspace == "kfws" and view.center != center
    view.grab()
    click(view, tower_box(station_window, "kinx").center())
    assert station_window.station.workspace == "kinx"


def test_stations_off_by_default_and_listed_when_turned_on(qapp, make_window, monkeypatch):
    calls = []
    monkeypatch.setattr(api, "list_stations", lambda: calls.append(1) or STATIONS)
    window = make_window("-s", "kfws", "-n", "1")
    assert not window.map.show_stations and not window.stations_action.isChecked()
    qapp.processEvents()
    assert calls == []
    window.stations_action.trigger()
    wait(qapp, lambda: window.map.stations == STATIONS)
    window.stations_action.trigger()
    window.stations_action.trigger()
    qapp.processEvents()
    assert calls == [1]


def hover(widget, pos):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QMouseEvent

    global_pos = QPointF(widget.mapToGlobal(pos.toPoint()))
    event = QMouseEvent(
        QMouseEvent.Type.MouseMove, pos, global_pos,
        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(widget, event)


def test_hovering_a_tower_shows_its_name_without_labels(qapp, make_window, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QToolTip

    shown = []
    monkeypatch.setattr(QToolTip, "showText", lambda *a: shown.append(a))
    monkeypatch.setattr(api, "list_stations", lambda: STATIONS)
    window = make_window("-s", "kfws", "-n", "1", "-d", "60", "--size", "200", "--no-legend", "--show-stations")
    window.resize(900, 700)
    window.show()
    view = window.map
    wait(qapp, lambda: loaded(window) and view.image is not None and view.stations)
    view.grab()
    # No labels: the tower alone can be clicked.
    [(box, station)] = view.station_hits
    assert station == "kinx"
    hover(view, box.center())
    assert view.cursor().shape() == Qt.CursorShape.PointingHandCursor
    # Anchored at the base of the tower, kept while over it.
    [(pos, text, widget, rect)] = shown
    assert text == "KINX - Tulsa" and widget is view and rect == box.toAlignedRect()
    rect_, virtual = view.layout_view()
    assert pos == view.mapToGlobal(view._place(rect_, virtual, 36.2, -95.6).toPoint())
    hover(view, box.center() + QPointF(1, 0))
    assert len(shown) == 1 and view._tip == "kinx"
    # Off the tower, or zooming, hides it.
    hover(view, box.topLeft() - QPointF(30, 30))
    assert view._tip is None and view.cursor().shape() == Qt.CursorShape.ArrowCursor
    hover(view, box.center())
    view.zoom_by(1)
    assert view._tip is None and len(shown) == 2


def test_no_tooltip_with_station_labels(qapp, station_window, monkeypatch):
    from PySide6.QtWidgets import QToolTip

    shown = []
    monkeypatch.setattr(QToolTip, "showText", lambda *a: shown.append(a))
    hover(station_window.map, tower_box(station_window, "kinx").center())
    assert shown == [] and station_window.map.station_tips == {}


def test_clicking_a_tower_centers_on_its_station(qapp, station_window):
    view = station_window.map

    def middle_of_view(lat, lon):
        rect, virtual = view.layout_view()
        return view._place(rect, virtual, lat, lon) - rect.center()

    view.zoom_by(4)
    view.grab()
    # Not open yet: centered once its map area is in.
    click(view, tower_box(station_window, "kinx").center())
    wait(qapp, lambda: loaded(station_window) and view.image is not None)
    assert station_window._recenter is None
    offset = middle_of_view(36.2, -95.6)
    assert abs(offset.x()) < 1 and abs(offset.y()) < 1
    # Already open: centered at once, as far as the edge of the map allows.
    view.set_zoom(1.25)
    view.grab()
    click(view, tower_box(station_window, "kfws").center())
    assert station_window.station.workspace == "kfws"
    rect, virtual = view.layout_view()
    x, y = gui_app.render.marker_position(BBOX, (1, 1), 32.5, -97.3)
    half_x, half_y = rect.width() / virtual.width() / 2, rect.height() / virtual.height() / 2
    assert x < half_x and y > 1 - half_y
    assert view.center.x() == pytest.approx(half_x)
    assert view.center.y() == pytest.approx(1 - half_y)
    # Switching elsewhere before the map area is in drops it.
    station_window._recenter = ("kinx", 36.2, -95.6)
    station_window.open_stations(["kabx"])
    assert station_window._recenter is None


def test_render_icon():
    image = Image.open(io.BytesIO(gui_app.render_icon(64)))
    assert image.size == (64, 64)
    image = image.convert("RGBA")
    # Inset to Apple's margin: clear at the corners and edges, drawn inside.
    assert image.getpixel((0, 0))[3] == 0
    assert image.getpixel((32, 3))[3] == 0
    assert image.getpixel((32, 10))[3] > 0


def test_state_and_city_labels_toggle_and_are_remembered(qapp, make_window):
    window = make_window("-s", "kfws", "-n", "1", "--state-labels", "--city-label-size", "16")
    view = window.map
    assert view.show_states and window.states_action.isChecked()
    assert not view.show_cities and not window.cities_action.isChecked()
    assert view.city_label_size == 16
    wait(qapp, lambda: loaded(window) and view.image is not None)
    blank = view.grab().toImage()
    window.cities_action.trigger()
    assert view.show_cities
    # Something more is drawn: the dots and names of the cities in view.
    assert view.grab().toImage() != blank
    window.states_action.trigger()
    window.close()
    state = json.loads(window.settings.value("state"))
    assert state["show_states"] is False and state["show_cities"] is True
    # Remembered next time, unless given.
    again = make_window("-s", "kfws", "-n", "1")
    assert not again.map.show_states and again.map.show_cities
