#!/usr/bin/env python3
"""Build basemap/terrain.jpg: shaded relief, tinted with an elevation color ramp, with lakes and ocean in light blue.

Run once on your own computer; the scanner only reads the finished image. Needs numpy and Pillow.

Sources
- Elevation: AWS Terrain Tiles (Terrarium format), from USGS 3DEP and NED in the US, CDEM in Canada and
  bathymetry offshore. https://registry.opendata.aws/terrain-tiles/
- Lakes: lakes in 3DEP are flattened to one height, so any area flat over about half a kilometer is a lake.
  Natural Earth 1:10m lakes (public domain) fill in the large lakes in Canada. https://www.naturalearthdata.com/
- Ocean: elevation at or below sea level.

Usage: python3 tools/build_terrain.py [tile cache folder]
"""
import json
import math
import os
import sys
import time
import urllib.request
from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_IMG = os.path.join(HERE, "..", "basemap", "terrain.jpg")
OUT_META = os.path.join(HERE, "..", "basemap", "terrain.json")
UA = "gyx-winter-alert-scanner/1.0 (basemap build)"

WEST, EAST, SOUTH, NORTH = -74.0, -66.8, 42.0, 46.8
STEP = 0.0018          # degrees per pixel in the finished image
ZOOM = 10              # Terrarium zoom, about 110 m per pixel here
TILE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
LAKES_URLS = [
    "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_lakes.geojson",
    "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_lakes_north_america.geojson",
]

WATER = (176, 214, 238)
# elevation color ramp in meters: green lowlands, yellow and tan hills, brown mountains, light gray summits
RAMP = [
    (-1, (150, 190, 130)),
    (0, (150, 190, 130)),
    (150, (178, 208, 140)),
    (300, (214, 222, 158)),
    (450, (234, 220, 160)),
    (650, (222, 194, 142)),
    (900, (196, 160, 120)),
    (1200, (170, 136, 108)),
    (1500, (188, 176, 168)),
    (1900, (236, 234, 232)),
]
MUTE = 0.35            # share of white mixed into the ramp, so alert colors stand out
SHADE_MIN = 0.62       # darkest hillshade multiplier


def get(url, tries=4):
    for n in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception:
            if n == tries - 1:
                raise
            time.sleep(2 * (n + 1))


def tile_xy(lon, lat, z):
    n = 2 ** z
    x = (lon + 180) / 360 * n
    y = (1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def mosaic(cache):
    x0, y0 = tile_xy(WEST, NORTH, ZOOM)
    x1, y1 = tile_xy(EAST, SOUTH, ZOOM)
    tx0, ty0, tx1, ty1 = int(x0), int(y0), int(x1), int(y1)
    cols, rows = tx1 - tx0 + 1, ty1 - ty0 + 1
    elev = np.zeros((rows * 256, cols * 256), dtype=np.float32)
    for j in range(rows):
        for i in range(cols):
            x, y = tx0 + i, ty0 + j
            path = os.path.join(cache, f"{ZOOM}_{x}_{y}.png")
            if not os.path.exists(path):
                data = get(TILE_URL.format(z=ZOOM, x=x, y=y))
                with open(path, "wb") as f:
                    f.write(data)
            a = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32)
            elev[j * 256:(j + 1) * 256, i * 256:(i + 1) * 256] = a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768
        print(f"row {j + 1} of {rows}", flush=True)
    return elev, tx0, ty0


def shift_min_max(a, r):
    """Max minus min over a (2r+1) square window, by shifting (edges repeat)."""
    p = np.pad(a, r, mode="edge")
    h, w = a.shape
    lo = a.copy()
    hi = a.copy()
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            s = p[r + dy:r + dy + h, r + dx:r + dx + w]
            np.minimum(lo, s, out=lo)
            np.maximum(hi, s, out=hi)
    return hi - lo


def grow(mask, r):
    p = np.pad(mask, r)
    h, w = mask.shape
    out = mask.copy()
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            if dx * dx + dy * dy <= r * r:
                out |= p[r + dy:r + dy + h, r + dx:r + dx + w]
    return out


def main():
    cache = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, ".tile_cache")
    os.makedirs(cache, exist_ok=True)
    elev, tx0, ty0 = mosaic(cache)
    # lakes: hydro-flattened areas (flat across a 3x3 window, in a 3x3 block that is all flat), grown to the shore
    flat = (shift_min_max(elev, 1) == 0) & (elev > 1)
    core = flat & (shift_min_max(flat.astype(np.float32), 1) == 0)
    lakes = grow(core, 2)
    # output grid, plain latitude and longitude
    W = int(round((EAST - WEST) / STEP))
    H = int(round((NORTH - SOUTH) / STEP))
    lons = WEST + (np.arange(W) + 0.5) * STEP
    lats = NORTH - (np.arange(H) + 0.5) * STEP
    px = np.array([tile_xy(lo, 45, ZOOM)[0] for lo in lons]) * 256 - tx0 * 256
    py = np.array([tile_xy(-70, la, ZOOM)[1] for la in lats]) * 256 - ty0 * 256
    # bilinear elevation
    x0 = np.clip(np.floor(px - 0.5).astype(int), 0, elev.shape[1] - 2)
    y0 = np.clip(np.floor(py - 0.5).astype(int), 0, elev.shape[0] - 2)
    fx = np.clip(px - 0.5 - x0, 0, 1)[None, :]
    fy = np.clip(py - 0.5 - y0, 0, 1)[:, None]
    Y0, X0 = y0[:, None], x0[None, :]
    z = (elev[Y0, X0] * (1 - fx) * (1 - fy) + elev[Y0, X0 + 1] * fx * (1 - fy)
         + elev[Y0 + 1, X0] * (1 - fx) * fy + elev[Y0 + 1, X0 + 1] * fx * fy)
    water = lakes[np.clip(np.round(py - 0.5).astype(int), 0, elev.shape[0] - 1)[:, None],
                  np.clip(np.round(px - 0.5).astype(int), 0, elev.shape[1] - 1)[None, :]]
    water |= z <= 0
    print(f"lake share {lakes.mean():.4f}", flush=True)
    # Natural Earth lakes
    lake_img = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(lake_img)
    for url in LAKES_URLS:
        for f in json.loads(get(url))["features"]:
            g = f["geometry"]
            polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
            for poly in polys:
                outer = poly[0]
                if not any(WEST < p[0] < EAST and SOUTH < p[1] < NORTH for p in outer):
                    continue
                d.polygon([((p[0] - WEST) / STEP, (NORTH - p[1]) / STEP) for p in outer], fill=255)
                for hole in poly[1:]:
                    d.polygon([((p[0] - WEST) / STEP, (NORTH - p[1]) / STEP) for p in hole], fill=0)
    water |= np.asarray(lake_img) > 0
    # hillshade, sun from the northwest, slight vertical exaggeration
    m_lat = STEP * 111320
    m_lon = (STEP * 111320 * np.cos(np.radians(lats)))[:, None]
    zs = np.where(water, np.maximum(z, 0), z) * 1.6
    dzdx = (np.roll(zs, -1, 1) - np.roll(zs, 1, 1)) / (2 * m_lon)
    dzdy = (np.roll(zs, 1, 0) - np.roll(zs, -1, 0)) / (2 * m_lat)
    slope = np.arctan(np.hypot(dzdx, dzdy))
    aspect = np.arctan2(dzdy, -dzdx)
    az, alt = math.radians(315), math.radians(45)
    hs = np.sin(alt) * np.cos(slope) + np.cos(alt) * np.sin(slope) * np.cos(math.radians(90) - az - aspect)
    hs = np.clip(hs / math.sin(alt), 0, 1.15)   # 1.0 on flat ground
    shade = np.clip(SHADE_MIN + (1 - SHADE_MIN) * hs, 0, 1.08)
    # tint
    ks = [k for k, _ in RAMP]
    rgb = np.stack([np.interp(z, ks, [c[i] for _, c in RAMP]) for i in range(3)], axis=-1)
    rgb = rgb * (1 - MUTE) + 255 * MUTE
    rgb = rgb * shade[..., None]
    rgb[water] = WATER
    img = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB")
    img.save(OUT_IMG, quality=90, optimize=True)
    with open(OUT_META, "w") as f:
        json.dump({"west": WEST, "east": EAST, "south": SOUTH, "north": NORTH, "step": STEP,
                   "water": list(WATER),
                   "source": "Elevation: AWS Terrain Tiles (USGS 3DEP, CDEM). Lakes: 3DEP and Natural Earth.",
                   "built": time.strftime("%Y-%m-%d")}, f, indent=1)
    print(f"wrote {OUT_IMG} ({os.path.getsize(OUT_IMG)} bytes, {W}x{H}), water share {water.mean():.3f}")


if __name__ == "__main__":
    main()
