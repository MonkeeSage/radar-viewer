import pytest

from radar_data import api
from radar_viewer import cli, options

TIMES = tuple(f"2026-11-15T0{i}:00:00.000Z" for i in range(5))
LAYERS = {
    p: api.Layer("conus", p, f"{p} title", "radar_reflectivity", (0, 0, 1, 1), TIMES)
    for p in ("bref_qcd", "cref_qcd")
}


@pytest.fixture(autouse=True)
def fake_layers(monkeypatch):
    requested = []

    def workspace_layers(ws):
        requested.append(ws)
        return LAYERS

    monkeypatch.setattr(api, "workspace_layers", workspace_layers)
    return requested


def test_products_follows_region_product_count_and_overlays(capsys, fake_layers):
    code = cli.main(["-r", "CONUS", "--products", "-p", "cref_qcd", "-n", "2", "-o", "warnings"])
    out = capsys.readouterr().out
    assert code == 0
    assert fake_layers == ["conus"]
    assert "CONUS products" in out and "newest 2 captures" in out
    lines = out.splitlines()
    cref = next(line for line in lines if "cref_qcd" in line)
    bref = next(line for line in lines if "bref_qcd" in line)
    assert cref.startswith("*") and bref.startswith(" ")
    assert "2/5" in cref and "2026-11-15 03:00–04:00 UTC" in cref
    assert "warnings" in out and "matched to each frame's time" in out


def test_products_marks_default(capsys):
    assert cli.main(["-s", "kabx", "--products"]) == 0
    out = capsys.readouterr().out
    assert next(line for line in out.splitlines() if "bref_qcd" in line).startswith("*")
    assert "Overlays" not in out


def test_repeated_station_lists_each(capsys, fake_layers):
    assert cli.main(["-s", "kabx", "-s", "KFWS", "-s", "kabx", "--products"]) == 0
    assert fake_layers == ["kabx", "kfws"]
    assert capsys.readouterr().out.count("products (* = selected") == 2


def test_unknown_product_errors(capsys):
    with pytest.raises(SystemExit):
        cli.main(["-r", "conus", "--products", "-p", "sr_bvel"])
    assert "available: bref_qcd, cref_qcd" in capsys.readouterr().err


def test_station_and_region_are_exclusive(capsys):
    with pytest.raises(SystemExit):
        cli.main(["-s", "kabx", "-r", "conus"])
    assert "not allowed with" in capsys.readouterr().err


def test_bad_overlay_rejected(capsys):
    with pytest.raises(SystemExit):
        cli.main(["-s", "kabx", "-o", "roads"])
    assert "invalid choice" in capsys.readouterr().err


def test_parse_marker():
    assert options.parse_marker("32.75,-97.33") == options.Marker(32.75, -97.33)
    assert options.parse_marker("32.75,-97.33, Fort Worth, TX") == options.Marker(
        32.75, -97.33, "Fort Worth, TX"
    )
    for bad in ("32.75", "north,west", "91,0", "0,181"):
        with pytest.raises(Exception):
            options.parse_marker(bad)


def test_bad_marker_rejected(capsys):
    with pytest.raises(SystemExit):
        cli.main(["-s", "kabx", "--marker", "abc,1"])
    assert "invalid coordinates" in capsys.readouterr().err


def test_markers_outside_map_are_skipped(capsys):
    markers = [options.Marker(0.5, 0.5, "in"), options.Marker(5, 5, "out"), options.Marker(-1, 0.5)]
    placed = cli.place_markers(markers, (0, 0, 1, 1), (100, 100))
    assert [label for *_, label in placed] == ["in"]
    err = capsys.readouterr().err
    assert "marker 'out' (5,5) is outside the map area" in err
    assert "marker -1,0.5 is outside" in err
    cli.place_markers(markers[1:2], (0, 0, 1, 1), (100, 100), "KFWS")
    assert "outside the KFWS map area" in capsys.readouterr().err


def test_place_stations_skips_current_and_labels_by_id_and_name():
    stations = [
        api.Station("kfws", "Dallas/Fort Worth", 0.5, 0.5, "FWD"),
        api.Station("kgrk", "Fort Hood", 0.25, 0.75, "FWD"),
        api.Station("kabx", "Albuquerque", 5, 5, "ABQ"),
    ]
    placed = cli.place_stations(stations, (0, 0, 1, 1), (100, 100), "kfws", labels=True)
    assert [label for *_, label in placed] == ["KGRK - Fort Hood"]
    assert placed[0][0] == pytest.approx(75)
    placed = cli.place_stations(stations, (0, 0, 1, 1), (100, 100), "kabx", labels=False)
    assert [label for *_, label in placed] == ["", ""]


def test_station_options():
    args = cli.build_parser().parse_args(["-s", "kabx"])
    assert not args.show_stations and not args.station_labels
    assert (args.station_opacity, args.station_size, args.station_color) == (60, 16, None)
    args = cli.build_parser().parse_args(
        ["-s", "kabx", "--show-stations", "--station-labels", "--station-opacity", "80",
         "--station-size", "24", "--station-color", "#00f"]
    )
    assert args.show_stations and args.station_labels
    assert (args.station_opacity, args.station_size, args.station_color) == (80, 24, (0, 0, 255))


def test_label_options():
    args = cli.build_parser().parse_args(["-s", "kabx"])
    assert not args.state_labels and not args.city_labels
    assert (args.state_label_opacity, args.state_label_size, args.state_label_color) == (
        25,
        80,
        None,
    )
    assert (args.city_label_opacity, args.city_label_size, args.city_label_color) == (70, 13, None)
    args = cli.build_parser().parse_args(
        ["-s", "kabx", "--state-labels", "--city-labels", "--state-label-size", "40",
         "--state-label-color", "#f00", "--city-label-opacity", "100", "--city-label-size", "16"]
    )
    assert args.state_labels and args.city_labels
    assert (args.state_label_size, args.state_label_color) == (40, (255, 0, 0))
    assert (args.city_label_opacity, args.city_label_size) == (100, 16)


def test_parse_color():
    assert options.parse_color("#FF8800") == (255, 136, 0)
    assert options.parse_color("ff8800") == (255, 136, 0)
    assert options.parse_color("#f80") == (255, 136, 0)
    for bad in ("#ff88", "orange", "#gg0000"):
        with pytest.raises(Exception):
            options.parse_color(bad)


def test_marker_style_options(capsys):
    args = cli.build_parser().parse_args(["-s", "kabx"])
    assert args.marker_opacity == 30 and args.marker_color is None
    assert args.marker_size == 22
    assert cli.build_parser().parse_args(["-s", "kabx", "--marker-size", "40"]).marker_size == 40
    args = cli.build_parser().parse_args(
        ["-s", "kabx", "--marker-opacity", "0", "--marker-color", "#00ff00"]
    )
    assert args.marker_opacity == 0 and args.marker_color == (0, 255, 0)
    with pytest.raises(SystemExit):
        cli.main(["-s", "kabx", "--marker-opacity", "101"])
    assert "must be from 0 to 100" in capsys.readouterr().err


def test_info_prints_station_and_products(capsys, monkeypatch):
    monkeypatch.setattr(api, "native_size", lambda layer: 7000)
    assert cli.main(["-r", "conus", "-i", "-n", "2", "-o", "warnings"]) == 0
    out = capsys.readouterr().out
    assert "Type:     MRMS regional mosaic" in out
    assert "Captures:          5, 2026-11-15 00:00–04:00 UTC" in out
    assert "Interval:          about every 60 min" in out
    assert "Showing:           newest 2, 2026-11-15 03:00–04:00 UTC" in out
    assert "Overlays:          warnings" in out
    assert "Server resolution: 7000 px on the longest side" in out
    assert "  * bref_qcd" in out and "    cref_qcd" in out


def test_info_looks_up_station(capsys, monkeypatch):
    monkeypatch.setattr(
        api, "list_stations", lambda: [api.Station("kabx", "Albuquerque", 35.15, -106.82, "ABQ")]
    )

    def native(layer):
        raise api.ApiError("nope")

    monkeypatch.setattr(api, "native_size", native)
    monkeypatch.setattr(
        api,
        "workspace_layers",
        lambda ws: {p: api.Layer(ws, p, "", "", (0, 0, 1, 1), TIMES) for p in ("sr_bref",)},
    )
    assert cli.main(["-s", "KABX", "--info", "--products"]) == 0
    out = capsys.readouterr().out
    assert "Name:            Albuquerque" in out
    assert "Location:        35.1500°N, 106.8200°W" in out
    assert "Server resolution: unknown (nope)" in out
    # --products follows.
    assert "KABX products (* = selected" in out
