# radar-viewer

Show the latest NOAA NEXRAD/TDWR radar captures for a station, or MRMS
regional mosaics, as a slideshow: `radar-sixel` plays it as sixel images in
your terminal, and `radar-gui` in a window.

Imagery comes from the NWS/NCEP
[opengeo GeoServer](https://opengeo.ncep.noaa.gov/geoserver/www/index.html)
(WMS for images, WFS for the station list). Each frame shows the radar product
with state/country boundaries and a color legend.

The network and cache layer is the `radar_data` package (`radar_data.api`,
`radar_data.cache`), which knows nothing about how frames are shown; the
programs live in `radar_viewer`.

## Install

```sh
pipx install .          # radar-sixel only
pipx install '.[gui]'   # radar-sixel and radar-gui (pulls in PySide6)
# or
pip install '.[gui]'
```

Requires Python 3.10+. `radar-sixel` needs a terminal with sixel support
(e.g. foot, WezTerm, xterm with `-ti vt340`, mlterm, Konsole, or tmux 3.4+
built with sixel); `radar-gui` needs PySide6 6.6+.

### KDE Plasma: use the system PySide6

The PySide6 wheels from PyPI bundle their own copy of Qt, which can't load
Plasma's platform theme, so `radar-gui` would ignore your Breeze style,
colors and fonts. To get them, install PySide6 (and the other dependencies)
from your distribution, then install radar-viewer against the system
packages without letting pip fetch its own copies:

```sh
sudo pacman -S pyside6 python-numpy python-pillow                     # Arch
sudo dnf install python3-pyside6 python3-numpy python3-pillow         # Fedora
sudo apt install python3-pyside6.qtwidgets python3-numpy python3-pil  # Debian/Ubuntu

pipx install --system-site-packages --pip-args=--no-deps .
# or, in a virtualenv
python -m venv --system-site-packages .venv && .venv/bin/pip install --no-deps .
```

Leave off `[gui]` here: it would install the PyPI PySide6 over the system
one. `radar-gui` is installed either way, and finds the system PySide6.

## Usage

```sh
radar-sixel --list              # all stations with imagery
radar-sixel --list fort         # filter by ID, name or forecast office
radar-sixel -s KABX --products  # products available at a station
radar-sixel -s KABX -i          # everything known about a station
radar-sixel -s KABX             # last 10 base reflectivity captures
radar-sixel -s KABX -n 1        # just the newest capture
radar-sixel -s KFWS -p sr_bvel -n 5 -d 0.8 --loop --theme light
radar-sixel -s KFWS -o counties -o warnings      # add map overlays
radar-sixel -s KFWS -s KGRK -s KDYX              # press s to switch stations
radar-sixel -r conus -p cref_qcd -o hazards      # regional mosaic
radar-sixel -s KFWS --marker 32.7555,-97.3308,"Fort Worth" --marker 32.78,-96.8
radar-sixel -s KFWS --marker 32.7555,-97.3308,Home --marker-color "#f80" --marker-opacity 60 --marker-size 32
radar-sixel -s KFWS --show-stations --station-labels
radar-sixel -s KFFC --state-labels --city-labels   # or press a / c
radar-sixel -r conus -p cref_qcd -n 5 --products # what would be shown
```

`--products` honors the other flags: it lists the products for the selected
station or region, marks the one `-p` (or the default) selects, shows the time
range the newest `-n` captures cover, and describes any `-o` overlays.

`-i, --info` prints everything known about the station or region and exits:
its name, type, forecast office, location and coverage; the product, its
captures (how many, the time they span and how often they come), the newest
`-n` shown, the `-o` overlays and the server's native resolution; and every
product at the station. With `--products` too, both are printed.

The newest `-n` captures are fetched one at a time, oldest first, and the
slideshow advances as each one finishes loading. It plays once and stays on
the last frame until you quit (or loops with `--loop` or the `l` key).

| Key         | Action                                      |
|-------------|---------------------------------------------|
| space       | pause / resume (replays from the start at the end) |
| left/right  | pause and step to the previous / next frame |
| m           | read the full alert messages (with `-o hazards`/`-o warnings`) |
| i           | show the station information, as `-i` does, plus the frame on screen |
| h, w        | show / hide the `hazards` / `warnings` overlays |
| l           | turn looping on / off                       |
| t           | show / hide the `--marker` pins and labels  |
| n           | show / hide the `--show-stations` towers and labels |
| a           | show / hide the state labels (`--state-labels`) |
| c           | show / hide the city labels (`--city-labels`) |
| s           | switch to the next `-s` station (with several) |
| q, esc      | quit                                        |

Options:

- `-s, --station` / `-r, --region` – a radar station, or one of the MRMS
  mosaics `conus`, `alaska`, `hawaii`, `carib`, `guam`. `-s` is repeatable:
  the `s` key cycles through the stations in the order given. Each station
  starts loading when first shown and resumes where it left off when you come
  back to it; `-p` must be available at every station (without it, each uses
  its own default), and `--products` lists each station's products
- `-p, --product` – base reflectivity by default. NEXRAD: `sr_bref`, `sr_bvel`,
  `bdhc`, `boha`, `bdsa`; TDWR stations (`T...`): `bref1`, `brefl`, `bvel`;
  regions: `bref_qcd`, `cref_qcd` (composite), `neet_v18` (echo tops),
  `pcpn_typ` (precipitation type)
- `-o, --overlay` – repeatable; see below
- `--marker LAT,LON[,LABEL]` – repeatable; draws a pin at 30% opacity at that
  location, with the label (if given) above it. Markers outside the map are
  skipped with a message on stderr
- `--marker-opacity PERCENT` – pin opacity from 0 to 100 (default 30); labels
  are always opaque
- `--marker-size PX` – pin height in pixels (default 22); the label sits just
  above the pin
- `--marker-color HEX` – pin and label color, `#RRGGBB` or `#RGB` (`#`
  optional; default white on the dark theme, black on light). The outline is
  black or white, whichever contrasts more
- `--show-stations` – draws a small blue radio tower at 60% opacity at every
  other radar station (NEXRAD and TDWR) on the map, under any markers
- `--station-labels` – writes each station's ID and name above its tower,
  like `KINX - Tulsa` (just its ID if the station list has no name for it)
- `--station-opacity PERCENT`, `--station-size PX`, `--station-color HEX` –
  as for markers: tower opacity (default 60; labels are always opaque),
  height (default 16) and color (default `#1E90FF`)
- `--state-labels` – writes each state's name, faintly and large, centered
  on the point farthest inside the state, under everything else. Where the
  name doesn't fit inside the state at that size, its abbreviation is used,
  shrunk to fit if need be (down to 12 pixels; smaller states are left out).
  A label is clipped at the edge of the map, never moved, and left out if
  none of it is on the map. DC, Puerto Rico, Guam, the U.S. Virgin Islands,
  American Samoa and the Northern Mariana Islands are labeled too
- `--state-label-opacity PERCENT`, `--state-label-size PX`,
  `--state-label-color HEX` – opacity (default 25), font size (default 80)
  and color (default white on the dark theme, black on light)
- `--city-labels` – marks major cities with a dot and their name, above the
  state labels and under the towers and markers: each state's capital, its
  five most populous places and every place of 250,000 or more. Maps of
  large areas show only the most important (on the CONUS mosaic, each
  state's largest city and those of a million or more), and a city whose
  name would overlap a more important one's is left out
- `--city-label-opacity PERCENT`, `--city-label-size PX`,
  `--city-label-color HEX` – opacity of the dots and names (default 70), font
  size (default 13; the dot grows with it) and color (default as for state
  labels)
- `-n, --count` – number of captures (default 10)
- `-d, --delay` – seconds between frames (default 1.5)
- `--loop` – loop instead of stopping on the last frame
- `--size` – maximum image width/height in pixels (default 800; shrunk to fit
  if the terminal reports a smaller window)
- `--theme dark|light` – map background
- `--no-legend` – omit the color legend
- `--cache-dir DIR` – where to cache (default `$XDG_CACHE_HOME/radar-viewer`,
  or `~/.cache/radar-viewer`); see below
- `--cache-size MB` – cache size limit (default 250); 0 turns the cache off
- `--force` – skip the terminal sixel support check

Overlays (state and country borders are always drawn):

| Overlay     | Layer                 | Notes |
|-------------|-----------------------|-------|
| `counties`  | `nws:us_counties`     | light grey county lines |
| `provinces` | `nws:ca_provinces`    | Canadian provinces |
| `cwa`       | `nws:cwa_boundary`    | NWS forecast office areas |
| `rfc`       | `nws:rfc_boundary`    | River Forecast Center basins |
| `artcc`     | `nws:artcc_boundary`  | FAA air route traffic control centers |
| `hazards`   | `wwa:hazards`         | advisories/watches/warnings, filled, drawn under the radar |
| `warnings`  | `wwa:warnings`        | tornado/severe/flash flood/marine warnings, outlined on top |

`hazards` and `warnings` are matched to each frame's capture time. The `h`
and `w` keys turn them on and off in the slideshow, whether or not they were
given with `-o`. The frames for a new combination are fetched starting from
the one on screen, and each combination is kept, so switching back is
instant.

With either of them, the alerts in view for the current frame are listed to
the right of the map: one entry per event type with its forecast offices and
end time, colored by significance (warnings red, watches yellow, advisories
cyan), with short-fuse warnings such as tornado and severe thunderstorm
first. If the terminal does not report its pixel size, or leaves fewer than
30 columns beside the map, a single line under the status line shows the most
severe one with a count of the others instead (or "No warning or alert
overlays." without them). Press `m` to pause and read
the full messages (headline, areas, description and instructions) from
[api.weather.gov](https://www.weather.gov/documentation/services-web-api);
scroll with the arrow keys, PgUp/PgDn, Home/End or j/k, and press `m` or esc
to return to the map.

## radar-gui

```sh
radar-gui                          # the stations open last time, or a picker
radar-gui -s KFWS -s KGRK -o warnings
radar-gui -r conus -p cref_qcd --size 1600
radar-gui -s KFWS -n 3 --size native  # full resolution: slow, see below
```

`radar-gui` shows the same frames, alerts and messages as `radar-sixel` in a
window, without the sixel conversion. It takes the same options apart from
`--list`, `--products` and `--force`, and `-r` can be repeated and mixed with
`-s`.

- Frames are fetched to fit in half the screen's width and height (in
  device pixels, so a HiDPI screen gets sharper frames), or at `--size`
  pixels on their longest side, and scaled to fit the window. The legend
  and `--marker` pins, station towers and state and city labels are drawn at
  screen size, so they stay readable however the frame is scaled. Zooming in
  shows more cities, and state names where only abbreviations fit before.
- Click a station's tower (or its label) to open that station, adding it to
  the station box if it isn't there yet, and switch to it. This works zoomed
  in, too, and keeps the zoom, with the view centered on the new station (as
  near as the edges of its map allow). Without `--station-labels`, hovering over a tower shows the
  station's ID and name in a tooltip below it. `n` (View > Stations, or the
  toolbar) shows and hides the towers.
- `--size native` fetches frames at the server's full resolution: 7406
  pixels square for a NEXRAD station, 7000×3500 for the CONUS mosaic. That
  is about 85 times the pixels of an 800-pixel frame, and it shows. Each
  frame takes 15–30 seconds for the server to draw (longer with overlays)
  and 2–4 MB to download, so a 10-frame loop takes several minutes to load.
  Each frame then takes up to about 200 MB of memory, so 10 frames need
  about 2 GB. The downloads count against `--cache-size` too: at the
  default 250 MB, the cache holds only a few loops. Use it with a small
  `-n`, for a close look at a few captures.
- File > Open stations (Ctrl+O) opens a picker with fuzzy search by ID, name
  or forecast office; select several to open them all. The station box in
  the toolbar switches between open stations (or press `s`), Ctrl+W closes
  one, and F5 fetches its capture list again.
- The toolbar has the product, playback, a frame slider, the number of
  captures, the delay and the loop, hazards, warnings, markers, stations,
  states and cities toggles;
  View has every overlay, the theme and the legend.
- The alerts in view are listed beside the map; `m`, the button below them
  or double-clicking one opens the full messages.
- `i` (View > Station info, or `-i` at startup) shows the station
  information, as `radar-sixel -i` does, plus the frame on screen; it
  follows the station and frame as they change. `m` and `i` share a window:
  each switches it to its view, or closes it if already showing.
- Zoom in on the map with the mouse wheel, centered on the cursor, or with
  `=` (or `+`) and `-`; `0` resets. At most 16×, and no further out than
  fitted to the window. Zoomed in, the map fills the window as a viewport:
  pan with the arrow keys or by dragging. The zoom holds across frames and
  stations, but each run starts at 1×. For now zooming scales the fetched
  frame (with Lanczos) rather than fetching a sharper one, so use a larger
  `--size` for crisper close-ups.
- The keys are those of `radar-sixel`: space, left/right, `m`, `i`, `h`,
  `w`, `l`, `t`, `n`, `a`, `c` and `s`. Zoomed in, the arrow keys pan
  instead; Ctrl+left and Ctrl+right, Previous, Next and the slider still step
  through frames.

The open stations, products, overlays, captures, delay, looping, theme,
legend, marker, station, state and city label visibility, and the window
layout are remembered between runs (in `~/.config/radar-viewer/radar-gui.conf`); options given on
the command line override them. Markers and their style, the station style
and labels, the state and city label styles, `--size` and the cache options
apply only to the run they're given for.

### Applications menu

```sh
radar-gui --install-desktop                     # plain radar-gui
radar-gui --install-desktop -s KFWS -o warnings # starts with these options
```

`--install-desktop` adds Radar Viewer to your desktop's applications menu
and exits. It writes `applications/radar-gui.desktop` and the icon
`icons/hicolor/scalable/apps/radar-gui.svg` under `$XDG_DATA_HOME`
(default `~/.local/share`). Any other options you give it become the ones the
menu entry starts with. The entry runs this `radar-gui` by its full path, so
it works without `radar-gui` on the menu's `PATH`. Run it again to change the
options. To remove it, delete those two files.

On macOS it writes a small app bundle, `~/Applications/Radar Viewer.app`,
instead, so Radar Viewer shows up in Launchpad, Spotlight and Finder and can be
kept in the Dock. Its launcher is a shell script that runs this `radar-gui`
with your options, and its icon is drawn from the same SVG. Run it again to
change the options; to remove it, delete the app. Since the script hands off
to Python, the running app's menu bar may say Python rather than Radar Viewer.

## Cache

To go easy on the weather service, fetched imagery and alerts are cached on
disk, along with the frames as drawn for the terminal, so replaying a loop or
starting again later only fetches the captures that are new since. Both
programs share the cache, so whatever one fetched the other reuses.

A capture never changes once published, so frames are identified by their
capture time and kept until evicted; the same goes for each `hazards` and
`warnings` snapshot and for the full alert messages. A frame with those
overlays is identified by the snapshots it was drawn with too, and isn't
cached while a newer snapshot could still replace them (until there's one at
or after the capture time). The lists of captures and snapshots are reused
only as long as the server allows (15 seconds); the station list and legends
for a day. Where the server sends `ETag` or `Last-Modified` (currently only
the station index page), a stale copy is revalidated rather than downloaded
again.

When the cache grows past `--cache-size`, the oldest files are deleted first.
Each file is one entry, so it is safe to delete the directory at any time.

## State and city data

The state label points and major cities are looked up in
`src/radar_viewer/places.py`, generated from public-domain U.S. government
data by `tools/gen_places.py`: Census cartographic boundaries (the label
point is the point farthest inside each state's largest part), Census
population estimates and Gazetteer, and USGS GNIS (for each city's downtown
location). To regenerate it, with GDAL's `ogr2ogr` on the `PATH`:

```sh
uv pip install shapely pillow     # or: pip install shapely pillow
python tools/gen_places.py --src /some/dir   # downloads about 60 MB there
```
