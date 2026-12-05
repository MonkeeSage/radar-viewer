from datetime import datetime, timezone

from radar_data import api
from radar_viewer import info

TIMES = ("2026-11-15T00:00:00Z", "2026-11-15T00:06:00Z", "2026-11-15T00:13:00Z")
LAYERS = {
    "sr_bref": api.Layer("kfws", "sr_bref", "Base Reflectivity", "radar_reflectivity", (-102.3, 27.6, -92.3, 37.6), TIMES),
    "sr_bvel": api.Layer("kfws", "sr_bvel", "", "", (-102.3, 27.6, -92.3, 37.6), ()),
}
NOW = datetime(2026, 11, 15, 0, 20, tzinfo=timezone.utc)


def rows(sections):
    return {s.title: dict(s.rows) for s in sections}


def test_describe_everything():
    station = api.Station("kfws", "Fort Worth", 32.57, -97.30, "FWD")
    alerts = [
        api.Alert("Tornado Warning", "FWD", "W", "u1", None),
        api.Alert("Tornado Warning", "FWD", "W", "u2", None),
        api.Alert("Flood Watch", "FWD", "A", "u3", None),
    ]
    got = rows(
        info.describe(
            LAYERS, "sr_bref", station=station, count=2, overlays=("warnings",),
            size=(800, 900), native=7406, current=1, alerts=alerts, now=NOW,
        )
    )
    assert got["Station"] == {
        "ID": "KFWS",
        "Type": "NEXRAD (WSR-88D)",
        "Name": "Fort Worth",
        "Forecast office": "FWD",
        "Location": "32.5700°N, 97.3000°W",
        "Coverage": "27.6000°N to 37.6000°N, 102.3000°W to 92.3000°W",
    }
    product = got["Product"]
    assert product["Product"] == "sr_bref – Base Reflectivity"
    assert product["Captures"] == "3, 2026-11-15 00:00–00:13 UTC"
    assert product["Interval"] == "about every 6 min"
    assert product["Latest"] == "7 min ago"
    assert product["Showing"] == "newest 2, 2026-11-15 00:06–00:13 UTC"
    assert product["Frame size"] == "800×900 px"
    assert product["Server resolution"] == "7406 px on the longest side"
    assert got["Current frame"] == {
        "Capture": "2/2",
        "Time": "2026-11-15 00:13:00 UTC (7 min ago)",
        "Alerts in view": "3 (2 event types)",
    }
    assert got["Products"] == {
        "* sr_bref": "Base Reflectivity – 3 captures, latest 00:13 UTC",
        "  sr_bvel": "0 captures",
    }


def test_describe_minimal_and_notes():
    got = rows(info.describe(LAYERS, "sr_bvel", station="loading...", count=10, now=NOW))
    assert got["Station"]["Name"] == "loading..."
    assert got["Product"]["Captures"] == "0, no captures"
    assert "Interval" not in got["Product"] and "Current frame" not in got
    assert info.kind("tdfw").startswith("TDWR") and info.kind("conus").startswith("MRMS")


def test_text_lines_align_and_wrap():
    sections = [info.Section("Station", (("ID", "KFWS"), ("Forecast office", "FWD " * 10)))]
    assert info.text_lines(sections)[:2] == ["Station", "  ID:              KFWS"]
    wrapped = info.text_lines(sections, 40)
    assert all(len(line) <= 40 for line in wrapped)
    # Continuation lines start under the value, after "  Forecast office: ".
    assert wrapped[3].startswith(" " * 19) and not wrapped[3].startswith(" " * 20)


def test_stations_within():
    stations = [
        api.Station("kfws", "Dallas/Fort Worth", 32.5, -97.3, "FWD"),
        api.Station("kgrk", "", 30.7, -97.4, "FWD"),
        api.Station("kabx", "Albuquerque", 35.1, -106.8, "ABQ"),
        api.Station("tdfw", "", None, None, ""),
    ]
    bbox = (-100.0, 30.0, -90.0, 40.0)
    assert [s.id for s in info.stations_within(stations, bbox)] == ["kfws", "kgrk"]
    assert [s.id for s in info.stations_within(stations, bbox, "kfws")] == ["kgrk"]
    assert [info.station_label(s) for s in stations[:2]] == ["KFWS - Dallas/Fort Worth", "KGRK"]
