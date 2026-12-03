import configparser
import io
import json
import os
import plistlib
import re
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest
from PIL import Image

from radar_viewer.gui import desktop


def parse_exec(value):
    """Split an Exec value back into arguments, per the Desktop Entry spec."""
    value = re.sub(
        r"\\(.)", lambda m: {"n": "\n", "t": "\t", "r": "\r"}.get(m[1], m[1]), value
    )
    args = []
    for m in re.finditer(r'"((?:[^"\\]|\\.)*)"|(\S+)', value):
        arg = re.sub(r"\\(.)", r"\1", m[1]) if m[1] is not None else m[2]
        args.append(arg.replace("%%", "%"))
    return args


def read_entry(path):
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read(path, encoding="utf-8")
    return parser["Desktop Entry"]


@pytest.fixture
def data_home(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setattr(desktop, "is_macos", lambda: False)
    monkeypatch.setattr(desktop, "program", lambda: ["/opt/radar gui/radar-gui"])
    return tmp_path / "share"


# Prints the arguments it's run with, as JSON.
ECHO = [sys.executable, "-c", "import json, sys; print(json.dumps(sys.argv[1:]))"]


@pytest.fixture
def applications(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop, "is_macos", lambda: True)
    monkeypatch.setattr(desktop, "applications_dir", lambda: tmp_path / "Applications")
    monkeypatch.setattr(desktop, "program", lambda: ECHO)
    return tmp_path / "Applications"


def render_png(size):
    out = io.BytesIO()
    Image.new("RGBA", (size, size), (0, 128, 0, 255)).save(out, "PNG")
    return out.getvalue()


def icns_entries(data):
    """{type: PNG bytes} from an .icns file."""
    assert data[:4] == b"icns"
    assert struct.unpack(">I", data[4:8])[0] == len(data)
    entries, pos = {}, 8
    while pos < len(data):
        kind, length = (
            data[pos : pos + 4],
            struct.unpack(">I", data[pos + 4 : pos + 8])[0],
        )
        entries[kind] = data[pos + 8 : pos + length]
        pos += length
    assert pos == len(data)
    return entries


@pytest.mark.parametrize(
    "arg",
    [
        "KFWS",
        "",
        "a b",
        'say "hi"',
        "$HOME `x` back\\slash",
        "100%",
        "%f",
        "tab\tand\nnewline",
        "it's ~ <a> | b & c; (d) * ? #",
    ],
)
def test_quote_round_trip(arg):
    value = desktop.escape_value(desktop.quote_arg(arg))
    assert parse_exec(value) == [arg]
    assert "\n" not in value


def test_plain_args_unquoted():
    assert desktop.quote_arg("-s") == "-s"
    assert desktop.quote_arg("32.7,-97.3,Home") == "32.7,-97.3,Home"


def test_without_flag():
    argv = ["-s", "KFWS", "--install-desktop", "--loop", "--install-d"]
    assert desktop.without_flag(argv) == ["-s", "KFWS", "--loop"]


def test_install(data_home):
    args = ["-s", "KFWS", "--marker", '32.7,-97.3,Home "Base" 100%']
    entry_path, icon = desktop.install(args)

    assert entry_path == data_home / "applications" / "radar-gui.desktop"
    assert (
        icon == data_home / "icons" / "hicolor" / "scalable" / "apps" / "radar-gui.svg"
    )
    assert ET.parse(icon).getroot().tag == "{http://www.w3.org/2000/svg}svg"

    entry = read_entry(entry_path)
    assert parse_exec(entry["Exec"]) == ["/opt/radar gui/radar-gui", *args]
    assert entry["Icon"] == str(icon)
    assert entry["Type"] == "Application"
    assert entry["StartupWMClass"] == "radar-gui"


def test_reinstall_replaces_args(data_home):
    desktop.install(["-s", "KFWS"])
    entry_path, _ = desktop.install(["-r", "conus"])
    assert parse_exec(read_entry(entry_path)["Exec"])[1:] == ["-r", "conus"]


def test_relative_data_home_ignored(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", "relative/share")
    assert desktop.data_home() == tmp_path / ".local" / "share"


def test_program(monkeypatch, tmp_path):
    script = tmp_path / "radar-gui"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["radar-gui"])
    assert desktop.program() == [str(script)]

    monkeypatch.setattr("sys.argv", ["/usr/bin/pytest"])
    monkeypatch.setattr("sys.executable", "/usr/bin/python3")
    assert desktop.program() == ["/usr/bin/python3", "-m", "radar_viewer.gui"]


def test_entry_template_is_valid():
    validate = "/usr/bin/desktop-file-validate"
    if not os.access(validate, os.X_OK):
        pytest.skip("desktop-file-validate not installed")

    path = desktop._resource("radar-gui.desktop")
    result = subprocess.run(
        [validate, str(path)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_install_bundle(applications):
    args = ["-s", "KFWS", "--marker", "32.7,-97.3,Home \"Base\" $HOME 'q' 100%"]
    (bundle,) = desktop.install(args, render_png)
    assert bundle == applications / "Radar Viewer.app"

    info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleExecutable"] == "radar-gui"
    assert info["CFBundleName"] == "Radar Viewer"
    assert info["CFBundlePackageType"] == "APPL"
    assert info["CFBundleShortVersionString"] == desktop.__version__
    icon = bundle / "Contents" / "Resources" / info["CFBundleIconFile"]

    entries = icns_entries(icon.read_bytes())
    assert set(entries) == {kind for kind, _ in desktop.ICNS_TYPES}
    for kind, size in desktop.ICNS_TYPES:
        assert Image.open(io.BytesIO(entries[kind])).size == (size, size)
    with Image.open(icon) as image:
        assert image.format == "ICNS"

    executable = bundle / "Contents" / "MacOS" / info["CFBundleExecutable"]
    assert os.access(executable, os.X_OK)
    result = subprocess.run(
        [str(executable), "from launch"], capture_output=True, text=True, check=True
    )
    assert json.loads(result.stdout) == [*args, "from launch"]


def test_reinstall_bundle_replaces_args(applications):
    desktop.install(["-s", "KFWS"], render_png)
    (bundle,) = desktop.install(["-r", "conus"], render_png)
    result = subprocess.run(
        [str(bundle / "Contents" / "MacOS" / "radar-gui")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout) == ["-r", "conus"]


def test_bundle_needs_renderer(applications):
    with pytest.raises(ValueError):
        desktop.install([])
    assert not applications.exists()
