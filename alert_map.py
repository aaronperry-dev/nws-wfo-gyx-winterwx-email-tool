"""Draw a PNG map of an alert's area for the email.

Uses the alert polygon when it has one (snow squalls and other polygon
warnings). Otherwise shades the forecast zones and counties in the alert's
UGC list, using basemap/gyx_basemap.json and, for a code that file doesn't
have, the zone outline from api.weather.gov.

The background is basemap/terrain.jpg (shaded relief tinted by elevation,
with lakes and ocean in light blue, built by tools/build_terrain.py) and
interstates and main state highways from basemap/interstates.json (tools/build_roads.py).

Needs Pillow. If Pillow is missing or anything goes wrong, render_alert_map
returns None and the email goes out without a map.
"""

from __future__ import annotations

import json
import math
import os
import urllib.request
from io import BytesIO

HERE = os.path.dirname(os.path.abspath(__file__))
BASEMAP_PATH = os.path.join(HERE, "basemap", "gyx_basemap.json")
API = "https://api.weather.gov"

WIDTH = 640                   # final image width in pixels
HEADER_H = 64                 # title band: product name and times
FOOTER_H = 24                 # scale bar and site credit
MAP_H = 392                   # map height between the two bands
HEIGHT = HEADER_H + MAP_H + FOOTER_H
SCALE = 2                     # drawn at 2x and shrunk, for smooth edges
MIN_SPAN_DEG = 1.0            # never zoom in tighter than this many degrees of latitude
PAD = 0.18                    # padding around the alert area, as a fraction of its size

# A light, neutral cartographic style: gray shaded relief, soft blue water, thin lines, so the
# alert color is the strongest thing on the map.
BACKGROUND = (238, 238, 236)
LAND = (246, 246, 244)
PAPER = (250, 250, 248)       # what the relief is lightened toward
WATER = (199, 217, 232)
COUNTY_LINE = (140, 140, 140, 120)
STATE_LINE = (100, 100, 104)
TEXT = (28, 30, 34)
HEADER_BG = (27, 34, 45)
HEADER_TEXT = (244, 246, 248)
HEADER_MUTED = (150, 160, 175)
FOOTER_BG = (244, 245, 247)
FOOTER_TEXT = (105, 110, 120)
ROAD = (150, 112, 92)         # interstates: muted brown
STATE_ROAD = (186, 168, 154)  # state highways: lighter and thinner
STATE_SHIELD_EDGE = (110, 110, 110)
MAX_STATE_SHIELDS = 6         # most state route shields on one map
SHIELD_BLUE = (45, 100, 196)
SHIELD_RED = (221, 70, 78)
SHIELD_SIZE = 17              # shield height in pixels (before scaling)
STATE_SHIELD_SIZE = 14        # state route shield height in pixels (before scaling)
HALO = (255, 255, 255)        # thin outline behind place names
FILL_ALPHA = 115              # alert fill opacity, 0 to 255
LAND_FALLBACK = (224, 230, 212)
RELIEF_GRAY = 0.8             # how far the relief is pulled toward gray, 0 to 1
RELIEF_LIGHTEN = 0.42         # how far the relief is pulled toward PAPER, 0 to 1

TERRAIN_PATH = os.path.join(HERE, "basemap", "terrain.jpg")
TERRAIN_META = os.path.join(HERE, "basemap", "terrain.json")
ROADS_PATH = os.path.join(HERE, "basemap", "interstates.json")
BORDERS_PATH = os.path.join(HERE, "basemap", "borders.json")
SITE_CREDIT = "aaronperry-dev.github.io"

TOWNS_PATH = os.path.join(HERE, "basemap", "towns.json")
MAX_TOWN_LABELS = 30          # most town labels on one map
LABEL_GAP = 3                 # pixels kept clear around each label (before scaling)
TOWN_TEXT = (60, 64, 72)

_basemap = None
_towns = None
_terrain = None
_roads = None
_borders = None
LAST_ERROR = ""             # why the last map was left off, for the log and the test email
LAST_LABELS: list = []        # boxes of the labels drawn on the last map, for tests
LAST_TIMES: list = []         # time rows drawn on the last map, for tests
LAST_CREDIT: list = []        # credit lines on the last map, for tests
LAST_RESERVED: list = []      # legend and credit boxes on the last map, for tests
_zone_cache: dict[str, list] = {}


def _load_basemap() -> dict:
    global _basemap
    if _basemap is None:
        with open(BASEMAP_PATH) as fh:
            _basemap = json.load(fh)
    return _basemap


def _load_terrain():
    """(image, meta) for the shaded relief basemap, or (None, None) if it's missing."""
    global _terrain
    if _terrain is None:
        try:
            from PIL import Image
            with open(TERRAIN_META) as fh:
                meta = json.load(fh)
            img = Image.open(TERRAIN_PATH)
            img.load()
            _terrain = (img.convert("RGB"), meta)
        except Exception:
            _terrain = (None, None)
    return _terrain


def _load_roads() -> list:
    global _roads
    if _roads is None:
        try:
            with open(ROADS_PATH) as fh:
                _roads = json.load(fh)["roads"]
        except (OSError, ValueError, KeyError):
            _roads = []
    return _roads


def _load_borders() -> dict:
    """State, province and international borders that run across lakes and bays, or {} if the
    file is missing (the map then falls back to the zone outlines, which stop at the shore)."""
    global _borders
    if _borders is None:
        try:
            with open(BORDERS_PATH) as fh:
                _borders = json.load(fh)
        except (OSError, ValueError):
            _borders = {}
    return _borders


# points within about 4 km, used to tell the coast from land borders
NEAR = [(0.0, 0.0)] + [(r * math.cos(t) / 0.72, r * math.sin(t)) for r in (0.012, 0.035)
                       for t in [k * math.pi / 4 for k in range(8)]]


def _on_coast(lon: float, lat: float) -> bool:
    """True in the box that holds the coast from Massachusetts to Downeast Maine, where the county
    outlines' outer edge is the shoreline rather than a land border."""
    return lat < 44.95 and lon > -71.05


def _span(line) -> float:
    xs = [p[0] for p in line]
    ys = [p[1] for p in line]
    return max(max(xs) - min(xs), max(ys) - min(ys))


def _is_water(img, meta, lon, lat) -> bool:
    x = int((lon - meta["west"]) / meta["step"])
    y = int((meta["north"] - lat) / meta["step"])
    if not (0 <= x < img.width and 0 <= y < img.height):
        return False
    r, g, b = img.getpixel((x, y))
    wr, wg, wb = meta.get("water", (176, 214, 238))
    return abs(r - wr) + abs(g - wg) + abs(b - wb) < 30


def _load_towns() -> list:
    global _towns
    if _towns is None:
        try:
            with open(TOWNS_PATH) as fh:
                _towns = json.load(fh)["towns"]
        except (OSError, ValueError, KeyError):
            _towns = []
    return _towns


def _overlaps(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _grow(box, by):
    return (box[0] - by, box[1] - by, box[2] + by, box[3] + by)


def place_labels(draw, font, items, taken, size, gap, limit=None):
    """Greedy label placement.

    items: (name, x, y, dot_radius) in priority order. taken: boxes already
    used (legend, credit, the marked place). Each label tries eight spots
    around its dot and is dropped if none is clear of every earlier label,
    dot and reserved box, or if it would leave the frame. Returns the drawn
    labels as (name, x, y, text_x, text_y, anchor, box).
    """
    W, H = size
    placed = []
    for name, x, y, r in items:
        if limit is not None and len(placed) >= limit:
            break
        dot = (x - r, y - r, x + r, y + r)
        if any(_overlaps(_grow(dot, gap), t) for t in taken):
            continue
        off = r + 2 * gap
        spots = [
            (x + off, y, "lm"), (x - off, y, "rm"), (x, y - off, "md"), (x, y + off, "ma"),
            (x + off * 0.7, y - off * 0.7, "ld"), (x + off * 0.7, y + off * 0.7, "la"),
            (x - off * 0.7, y - off * 0.7, "rd"), (x - off * 0.7, y + off * 0.7, "ra"),
        ]
        for tx, ty, anchor in spots:
            box = draw.textbbox((tx, ty), name, font=font, anchor=anchor)
            if box[0] < gap or box[1] < gap or box[2] > W - gap or box[3] > H - gap:
                continue
            g = _grow(box, gap)
            if any(_overlaps(g, t) for t in taken):
                continue
            taken.append(box)
            taken.append(dot)
            placed.append((name, x, y, tx, ty, anchor, box))
            break
    return placed


def _rings_from_geometry(geom) -> list:
    if not geom:
        return []
    if geom["type"] == "Polygon":
        return [geom["coordinates"][0]]
    if geom["type"] == "MultiPolygon":
        return [p[0] for p in geom["coordinates"]]
    if geom["type"] == "GeometryCollection":
        return [r for g in geom["geometries"] for r in _rings_from_geometry(g)]
    return []


def zone_rings(ugc: str, user_agent: str, allow_network: bool = True) -> list:
    """Outline rings ([lon, lat] lists) for a UGC zone or county code."""
    ugc = ugc.upper()
    area = _load_basemap()["areas"].get(ugc)
    if area:
        return area["rings"]
    if ugc in _zone_cache:
        return _zone_cache[ugc]
    rings = []
    if allow_network and len(ugc) == 6:
        kind = "county" if ugc[2] == "C" else "forecast"
        try:
            req = urllib.request.Request(f"{API}/zones/{kind}/{ugc}",
                                         headers={"User-Agent": user_agent, "Accept": "application/geo+json"})
            with urllib.request.urlopen(req, timeout=15) as r:
                rings = _rings_from_geometry(json.load(r).get("geometry"))
        except Exception:
            rings = []
    _zone_cache[ugc] = rings
    return rings


def alert_shapes(alert: dict, user_agent: str, allow_network: bool = True) -> tuple[list, str]:
    """Return (rings, kind) where kind is 'polygon' or 'zones'."""
    if alert.get("polygon"):
        return alert["polygon"], "polygon"
    ugcs = alert.get("ugc") or []
    zone_codes = [u for u in ugcs if len(u) == 6 and u[2] == "Z"]
    codes = zone_codes or ugcs  # forecast zones when listed, otherwise counties
    rings = [r for u in codes for r in zone_rings(u, user_agent, allow_network)]
    return rings, "zones"


def _extent(rings: list, point: tuple[float, float]) -> tuple[float, float, float, float]:
    lons = [p[0] for r in rings for p in r] + [point[1]]
    lats = [p[1] for r in rings for p in r] + [point[0]]
    west, east, south, north = min(lons), max(lons), min(lats), max(lats)
    cos_lat = math.cos(math.radians((south + north) / 2))
    # pad, then grow to the image aspect ratio and the minimum size
    dlat, dlon = north - south, east - west
    south, north = south - dlat * PAD, north + dlat * PAD
    west, east = west - dlon * PAD, east + dlon * PAD
    lat_span = max(north - south, (east - west) * cos_lat * MAP_H / WIDTH, MIN_SPAN_DEG)
    lon_span = lat_span * WIDTH / MAP_H / cos_lat
    clat, clon = (south + north) / 2, (west + east) / 2
    return clon - lon_span / 2, clon + lon_span / 2, clat - lat_span / 2, clat + lat_span / 2


FONT_DIR = os.path.join(HERE, "fonts")


FONT_FILES = {"regular": "Inter-Regular.otf", "medium": "Inter-Medium.otf",
              "semibold": "Inter-SemiBold.otf", "bold": "Inter-Bold.otf"}


def _font(size: int, bold: bool = True, weight: str | None = None):
    """Inter from the repo's fonts folder, so the map looks the same everywhere."""
    from PIL import ImageFont
    weight = weight or ("bold" if bold else "regular")
    names = [FONT_FILES.get(weight, FONT_FILES["regular"]), FONT_FILES["regular"]]
    paths = [os.path.join(FONT_DIR, n) for n in names] + ["DejaVuSans-Bold.ttf" if weight in ("bold", "semibold")
                                                          else "DejaVuSans.ttf", "Arial.ttf"]
    for name in paths:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _shield_outline(w: float, h: float, steps: int = 20) -> list:
    """Outline of an Interstate shield as Google Maps draws it: a top edge with a shallow dip between
    two rounded shoulders, nearly straight sides, and a rounded point at the bottom."""
    def cubic(p0, p1, p2, p3, n):
        out = []
        for i in range(1, n + 1):
            t = i / n
            a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t * t, t ** 3
            out.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
        return out
    # right half, from the middle of the top edge down to the bottom point; the left half mirrors it
    right = [(w * 0.5, h * 0.09)]
    right += cubic(right[-1], (w * 0.65, h * 0.09), (w * 0.78, h * 0.045), (w * 0.86, h * 0.015), steps // 2)
    right += cubic(right[-1], (w * 0.93, -h * 0.01), (w, h * 0.03), (w, h * 0.11), steps // 4)
    right += cubic(right[-1], (w, h * 0.30), (w, h * 0.50), (w * 0.985, h * 0.60), steps // 2)
    right += cubic(right[-1], (w * 0.95, h * 0.82), (w * 0.62, h * 0.93), (w * 0.5, h), steps)
    left = [(w - x, y) for x, y in reversed(right[1:-1])]
    return right + left


def interstate_shield(route: str, height: int):
    """RGBA image of an Interstate shield in the Google Maps style: white rim, red band on top, a thin
    white stripe, blue field and bold white numerals. Three digit routes get a wider shield."""
    from PIL import Image, ImageDraw
    k = 4                                    # drawn at 4x, then shrunk
    H = height * k
    W = int(H * (0.88 if len(route) <= 2 else 1.08))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.polygon(_shield_outline(W, H), fill=(255, 255, 255, 255), outline=(150, 160, 178, 255), width=k)
    rim = int(H * 0.085)
    iw, ih = W - 2 * rim, H - 2 * rim
    inner = [(x + rim, y + rim) for x, y in _shield_outline(iw, ih)]
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).polygon(inner, fill=255)
    field = Image.new("RGBA", (W, H), SHIELD_BLUE + (255,))
    fd = ImageDraw.Draw(field)
    band = rim + int(ih * 0.24)
    fd.rectangle([0, 0, W, band], fill=SHIELD_RED + (255,))
    fd.rectangle([0, band, W, band + int(H * 0.05)], fill=(255, 255, 255, 255))
    img.paste(field, (0, 0), mask)
    # numerals: bold, squeezed to a condensed width
    font = _font(int(H * 0.47), bold=True)
    tb = font.getbbox(route)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    text = Image.new("L", (tw + 4, th + 4), 0)
    ImageDraw.Draw(text).text((2 - tb[0], 2 - tb[1]), route, font=font, fill=255)
    max_w = iw * 0.80
    nw = int(min(tw * 0.86, max_w)) + 4
    text = text.resize((nw, text.height), Image.LANCZOS)
    top = band + int(H * 0.05)
    cy = top + (H * 0.80 - top) / 2
    img.paste((255, 255, 255, 255), (int(W / 2 - nw / 2), int(cy - text.height / 2)), text)
    return img.resize((W // k, H // k), Image.LANCZOS)


def state_route_shield(route: str, height: int):
    """RGBA image of a state route shield in the Google Maps style: a white rounded rectangle with a
    thin gray border and bold black numerals."""
    from PIL import Image, ImageDraw
    k = 4                                    # drawn at 4x, then shrunk
    H = height * k
    font = _font(int(H * 0.62), bold=True)
    tb = font.getbbox(route)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    nw = int(tw * 0.86)                      # condensed numerals
    W = max(int(H * 1.05), nw + int(H * 0.42))
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([k, k, W - 1 - k, H - 1 - k], radius=int(H * 0.2), fill=(255, 255, 255, 255),
                        outline=STATE_SHIELD_EDGE + (255,), width=int(1.5 * k))
    text = Image.new("L", (tw + 4, th + 4), 0)
    ImageDraw.Draw(text).text((2 - tb[0], 2 - tb[1]), route, font=font, fill=255)
    text = text.resize((nw + 4, text.height), Image.LANCZOS)
    img.paste((30, 30, 30, 255), (int(W / 2 - text.width / 2), int(H / 2 - text.height / 2)), text)
    return img.resize((W // k, H // k), Image.LANCZOS)


def _place_shields(roads, make_icon, taken, size, gap, limit=None):
    """One shield per route, at the visible point of the road nearest the middle of its visible
    stretch that is clear of everything already placed. Routes with the longest visible stretch
    go first. Returns (route, box, icon)."""
    W, H = size
    by_route = {}
    for route, pts in roads:
        by_route.setdefault(route, []).extend(p for p in pts if 0 < p[0] < W and 0 < p[1] < H)
    out = []
    for route, pts in sorted(by_route.items(), key=lambda kv: -len(kv[1])):
        if limit is not None and len(out) >= limit:
            break
        if not route.isdigit() or len(pts) < 2:
            continue
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        icon = make_icon(route)
        sw_s, sh_s = icon.size
        for qx, qy in sorted(pts, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2):
            b = (qx - sw_s / 2, qy - sh_s / 2, qx + sw_s / 2, qy + sh_s / 2)
            if b[0] < gap or b[1] < gap or b[2] > W - gap or b[3] > H - gap:
                continue
            if any(_overlaps(_grow(b, gap), t) for t in taken):
                continue
            taken.append(b)
            out.append((route, b, icon))
            break
    return out


def _hex_rgb(h: str) -> tuple[int, int, int]:
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def _light_relief(crop, meta):
    """Turn the colored relief into a quiet gray one: water found by its color and repainted soft
    blue, land pulled toward gray and lightened so it sits behind the alert."""
    from PIL import Image, ImageChops, ImageFilter, ImageOps
    src = tuple(meta.get("water", (176, 214, 238)))
    diff = ImageChops.difference(crop, Image.new("RGB", crop.size, src))
    r, g, b = diff.split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v < 28 else 0)
    mask = mask.filter(ImageFilter.MedianFilter(5))
    gray = ImageOps.grayscale(crop).convert("RGB")
    land = Image.blend(crop, gray, RELIEF_GRAY)
    land = Image.blend(land, Image.new("RGB", crop.size, PAPER), RELIEF_LIGHTEN)
    land.paste(Image.new("RGB", crop.size, WATER), (0, 0), mask)
    return land


def _nice_miles(target: float) -> int:
    """The largest round distance that fits in the target length."""
    best = 1
    for n in (1, 2, 5, 10, 20, 25, 50, 100, 200):
        if n <= target:
            best = n
    return best


_pillow_tried = False


def ensure_pillow() -> str:
    """Make sure Pillow can be imported. On a GitHub Actions runner (or with AUTO_INSTALL_PILLOW=1)
    a missing Pillow is installed once with pip. Returns "" when Pillow is ready, otherwise why not."""
    global _pillow_tried
    try:
        import PIL.Image  # noqa: F401
        return ""
    except ImportError as exc:
        first = f"{type(exc).__name__}: {exc}"
    auto = os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("AUTO_INSTALL_PILLOW") == "1"
    if not auto:
        return f"Pillow isn't installed ({first})"
    if _pillow_tried:
        return f"Pillow isn't installed and installing it failed ({first})"
    _pillow_tried = True
    import importlib
    import subprocess
    import sys
    print("Pillow missing, installing it with pip", flush=True)
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                            "pillow>=10.1"], capture_output=True, text=True, timeout=180)
    except Exception as exc:
        return f"Pillow isn't installed and pip couldn't run ({type(exc).__name__}: {exc})"
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["no output"]
        return f"Pillow isn't installed and pip failed ({tail[0]})"
    importlib.invalidate_caches()
    try:
        import PIL.Image  # noqa: F401
        print("Pillow installed", flush=True)
        return ""
    except ImportError as exc:
        return f"Pillow was installed but still won't load ({type(exc).__name__}: {exc})"


def _dashed(draw, pts, fill, width, dash, gap):
    """A dashed line along the points, for the sea boundary."""
    on, left = True, dash
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        seg = math.hypot(x2 - x1, y2 - y1)
        pos = 0.0
        while seg > 0 and pos < seg:
            step = min(left, seg - pos)
            a = (x1 + (x2 - x1) * pos / seg, y1 + (y2 - y1) * pos / seg)
            b = (x1 + (x2 - x1) * (pos + step) / seg, y1 + (y2 - y1) * (pos + step) / seg)
            if on:
                draw.line([a, b], fill=fill, width=width)
            pos += step
            left -= step
            if left <= 0:
                on = not on
                left = dash if on else gap


def _old_borders(draw, base, terrain, meta, visible, xy, bw):
    """Borders from the zone outlines, used only when basemap/borders.json is missing."""
    for line in base.get("state_borders", base.get("state_lines", [])):
        if visible(line):
            draw.line([xy(*p) for p in line], fill=STATE_LINE, width=bw, joint="curve")
    for line in base.get("outer_edges", []):
        if not visible(line):
            continue
        if terrain is not None and line[0] == line[-1] and _span(line) < 0.15:
            continue                       # an island: the relief image shows it
        run = []
        for a, b in zip(line, line[1:]):
            mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
            wet = terrain is not None and (_on_coast(mx, my) or
                                           any(_is_water(terrain, meta, mx + dx, my + dy) for dx, dy in NEAR))
            if wet:
                if len(run) > 1:
                    draw.line(run, fill=STATE_LINE, width=bw, joint="curve")
                run = []
                continue
            if not run:
                run = [xy(*a)]
            run.append(xy(*b))
        if len(run) > 1:
            draw.line(run, fill=STATE_LINE, width=bw, joint="curve")


def render_alert_map(alert: dict, color_hex: str, label: str, point: tuple[float, float],
                     place: str, user_agent: str, allow_network: bool = True,
                     times: list[tuple[str, str]] | None = None) -> bytes | None:
    """PNG bytes of the alert area map, or None when there's nothing to draw or drawing fails."""
    global LAST_ERROR
    LAST_ERROR = ""
    problem = ensure_pillow()
    if problem:
        LAST_ERROR = problem
        return None
    from PIL import Image, ImageDraw
    try:
        rings, kind = alert_shapes(alert, user_agent, allow_network)
        rings = [r for r in rings if len(r) >= 3]
        if not rings:
            LAST_ERROR = "no outline was found for the alert's zones"
            return None
        base = _load_basemap()
        west, east, south, north = _extent(rings, point)
        S = SCALE
        W, H = WIDTH * S, MAP_H * S

        def xy(lon, lat):
            return ((lon - west) / (east - west) * W, (north - lat) / (north - south) * H)

        def visible(ring):
            xs = [p[0] for p in ring]
            ys = [p[1] for p in ring]
            return max(xs) >= west and min(xs) <= east and max(ys) >= south and min(ys) <= north

        # ---- basemap: quiet gray relief with soft blue water
        terrain, meta = _load_terrain()
        if terrain is not None:
            box = ((west - meta["west"]) / meta["step"], (meta["north"] - north) / meta["step"],
                   (east - meta["west"]) / meta["step"], (meta["north"] - south) / meta["step"])
            crop = terrain.transform((W, H), Image.Transform.EXTENT, box, resample=Image.BICUBIC,
                                     fillcolor=LAND_FALLBACK)
            img = _light_relief(crop, meta)
        else:
            img = Image.new("RGB", (W, H), BACKGROUND)
            d0 = ImageDraw.Draw(img)
            for code, area in base["areas"].items():
                if code[2] == "C":
                    for ring in area["rings"]:
                        if visible(ring):
                            d0.polygon([xy(*p) for p in ring], fill=LAND)
        lines = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ldraw = ImageDraw.Draw(lines)
        for line in base["county_lines"]:
            if visible(line):
                ldraw.line([xy(*p) for p in line], fill=COUNTY_LINE, width=S)
        img.paste(lines, (0, 0), lines)
        draw = ImageDraw.Draw(img)
        bw = int(1.5 * S)
        borders = _load_borders()
        if borders.get("state") and borders.get("international"):
            # borders drawn on top of the water: across lakes, rivers and bays, as on a printed map
            for line in borders["state"]:
                if visible(line):
                    draw.line([xy(*p) for p in line], fill=STATE_LINE, width=bw, joint="curve")
            for line in borders.get("maritime", []):
                if visible(line):
                    _dashed(draw, [xy(*p) for p in line], STATE_LINE, bw, 6 * S, 4 * S)
            for line in borders["international"]:
                if visible(line):
                    draw.line([xy(*p) for p in line], fill=STATE_LINE, width=2 * S, joint="curve")
        else:
            _old_borders(draw, base, terrain, meta, visible, xy, bw)
        # ---- roads: thin muted lines, state highways under interstates
        roads, state_roads = [], []
        for road in _load_roads():
            target = state_roads if road.get("kind", "interstate") == "state" else roads
            for line in road["lines"]:
                if visible(line):
                    target.append((road["route"], [xy(*p) for p in line]))
        for _, pts in state_roads:
            draw.line(pts, fill=STATE_ROAD, width=S, joint="curve")
        for _, pts in roads:
            draw.line(pts, fill=ROAD, width=int(1.5 * S), joint="curve")
        # ---- alert area: see-through product color with a crisp darker edge
        fill = _hex_rgb(color_hex)
        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)
        for ring in rings:
            odraw.polygon([xy(*p) for p in ring], fill=fill + (FILL_ALPHA,))
        img.paste(overlay, (0, 0), overlay)
        draw = ImageDraw.Draw(img)
        edge = tuple(int(c * 0.72) for c in fill)
        ow = int((2 if kind == "polygon" else 1.6) * S)
        for ring in rings:
            pts = [xy(*p) for p in ring]
            draw.line(pts + [pts[0]], fill=edge, width=ow, joint="curve")
        # ---- labels
        gap = LABEL_GAP * S
        taken = []
        px, py = xy(point[1], point[0])
        r = 5 * S
        home_font = _font(13 * S, weight="semibold")
        home = place_labels(draw, home_font, [(place, px, py, r)], list(taken), (W, H), gap) or \
            [(place, px, py, px + r + 4 * S, py, "lm", draw.textbbox((px + r + 4 * S, py), place, font=home_font, anchor="lm"))]
        taken += [_grow(home[0][6], gap), (px - r, py - r, px + r, py + r)]
        shields = _place_shields(roads, lambda rt: interstate_shield(rt, SHIELD_SIZE * S), taken, (W, H), gap)
        cos_lat = math.cos(math.radians(point[0]))
        towns = []
        for t in _load_towns():
            if t["name"].lower() == place.lower():
                continue
            if not (west < t["lon"] < east and south < t["lat"] < north):
                continue
            dist = math.hypot((t["lat"] - point[0]), (t["lon"] - point[1]) * cos_lat)
            towns.append((t.get("rank", 3), dist, t))
        towns.sort(key=lambda k: (k[0], k[1]))
        groups = {1: [], 2: [], 3: []}
        for rank, _, t in towns:
            tx, ty = xy(t["lon"], t["lat"])
            groups[min(max(rank, 1), 3)].append((t["name"], tx, ty, 2 * S))
        city_font = _font(11 * S, weight="medium")
        town_font = _font(11 * S, weight="regular")
        # cities first, then towns, then state route shields, then the smaller towns
        placed = [(p, city_font) for p in place_labels(draw, city_font, groups[1], taken, (W, H), gap, limit=MAX_TOWN_LABELS)]
        placed += [(p, town_font) for p in place_labels(draw, town_font, groups[2], taken, (W, H), gap,
                                                         limit=MAX_TOWN_LABELS - len(placed))]
        state_shields = _place_shields(state_roads, lambda rt: state_route_shield(rt, STATE_SHIELD_SIZE * S),
                                       taken, (W, H), gap, limit=MAX_STATE_SHIELDS)
        placed += [(p, town_font) for p in place_labels(draw, town_font, groups[3], taken, (W, H), gap,
                                                         limit=MAX_TOWN_LABELS - len(placed))]
        for route, b, icon in state_shields + shields:
            img.paste(icon, (int(b[0]), int(b[1])), icon)
        for (name, tx, ty, lx, ly, anchor, box), f in placed:
            d = 2 * S
            if name.startswith("Mt "):
                draw.polygon([(tx, ty - d * 1.6), (tx - d * 1.5, ty + d), (tx + d * 1.5, ty + d)], fill=TOWN_TEXT)
            else:
                draw.ellipse([tx - d, ty - d, tx + d, ty + d], fill=TOWN_TEXT, outline=HALO, width=max(1, S // 2))
            draw.text((lx, ly), name, font=f, fill=TOWN_TEXT, anchor=anchor, stroke_width=S, stroke_fill=HALO)
        # the marked place: a bullseye, drawn last so it sits on top
        draw.ellipse([px - r, py - r, px + r, py + r], fill=(255, 255, 255), outline=TEXT, width=int(1.8 * S))
        draw.ellipse([px - r / 2.4, py - r / 2.4, px + r / 2.4, py + r / 2.4], fill=TEXT)
        _, _, _, hx, hy, hanchor, _ = home[0]
        draw.text((hx, hy), place, font=home_font, fill=TEXT, anchor=hanchor, stroke_width=S, stroke_fill=HALO)
        LAST_LABELS[:] = [(place, home[0][6])] + [(f"I-{r}", b) for r, b, _ in shields] + \
            [(f"SR-{r}", b) for r, b, _ in state_shields] + [(p[0], p[6]) for p, _ in placed]
        LAST_RESERVED[:] = []

        # ---- full graphic: header band, map, footer band
        HH, FH = HEADER_H * S, FOOTER_H * S
        canvas = Image.new("RGB", (W, HH + H + FH), FOOTER_BG)
        canvas.paste(img, (0, HH))
        cd = ImageDraw.Draw(canvas)
        cd.rectangle([0, 0, W, HH], fill=HEADER_BG)
        cd.rectangle([0, HH - 4 * S, W, HH], fill=fill)          # product color stripe
        x0 = 16 * S
        title_font = _font(19 * S, weight="semibold")
        cd.text((x0, 11 * S), label, font=title_font, fill=HEADER_TEXT, anchor="la")
        issuer = (alert.get("sender_name") or "").strip()
        if issuer:
            cd.text((W - x0, 11 * S + 19 * S * 0.78), issuer, font=_font(int(10.5 * S), weight="medium"),
                    fill=HEADER_MUTED, anchor="rs")
        times = [(k, v) for k, v in (times or []) if v]
        LAST_TIMES[:] = list(times)
        if times:
            for size in (11.5, 11, 10.5, 10, 9.5, 9):
                kf = _font(int(8.5 * S * size / 11.5), weight="semibold")
                vf = _font(int(size * S), weight="medium")
                widths = [cd.textlength(k.upper(), font=kf) + 5 * S + cd.textlength(v, font=vf) for k, v in times]
                if sum(widths) + 18 * S * (len(times) - 1) <= W - 2 * x0:
                    break
            tx = x0
            ty = 43 * S
            for (k, v), w in zip(times, widths):
                cd.text((tx, ty), k.upper(), font=kf, fill=HEADER_MUTED, anchor="ls")
                kw = cd.textlength(k.upper(), font=kf) + 5 * S
                cd.text((tx + kw, ty), v, font=vf, fill=HEADER_TEXT, anchor="ls")
                tx += w + 18 * S
        # footer: scale bar on the left, site credit on the right
        fy = HH + H
        cd.line([0, fy, W, fy], fill=(214, 216, 220), width=S)
        mid_lat = (south + north) / 2
        miles_per_px = (east - west) * 69.17 * math.cos(math.radians(mid_lat)) / W
        miles = _nice_miles(110 * S * miles_per_px)
        bar = miles / miles_per_px
        bx, by = 16 * S, fy + FH / 2
        sfont = _font(int(9.5 * S), weight="medium")
        cd.rectangle([bx, by - 2 * S, bx + bar / 2, by + 2 * S], fill=(60, 64, 72))
        cd.rectangle([bx + bar / 2, by - 2 * S, bx + bar, by + 2 * S], fill=(255, 255, 255), outline=(60, 64, 72), width=S // 2 or 1)
        cd.rectangle([bx, by - 2 * S, bx + bar, by + 2 * S], outline=(60, 64, 72), width=S // 2 or 1)
        cd.text((bx + bar + 6 * S, by), f"{miles} mi", font=sfont, fill=FOOTER_TEXT, anchor="lm")
        credit_lines = [(SITE_CREDIT, _font(int(10 * S), weight="regular"), FOOTER_TEXT)]
        LAST_CREDIT[:] = [t for t, _, _ in credit_lines]
        cd.text((W - 14 * S, by), SITE_CREDIT, font=credit_lines[0][1], fill=FOOTER_TEXT, anchor="rm")
        cd.rectangle([0, 0, W - 1, canvas.height - 1], outline=(190, 192, 196), width=S)
        out = canvas.resize((WIDTH, HEIGHT), Image.LANCZOS)
        buf = BytesIO()
        out.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception as exc:
        LAST_ERROR = f"{type(exc).__name__}: {exc}"
        return None
