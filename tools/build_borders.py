#!/usr/bin/env python3
"""Build basemap/borders.json: state, province and international borders around the GYX area,
from Natural Earth 1:10m boundary lines.

These lines run across lakes, rivers and bays, unlike the zone and county outlines, which stop at
the shore, so the map can draw every border on top of the water.

Natural Earth is public domain. https://www.naturalearthdata.com/
Run once on your own computer; the scanner only reads the finished file.

Usage: python3 tools/build_borders.py [folder holding already downloaded Natural Earth geojson files]
"""
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "basemap", "borders.json")
BASE = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/"
UA = "gyx-winter-alert-scanner/1.0 (basemap build)"
WEST, EAST, SOUTH, NORTH = -76.0, -65.5, 41.0, 48.0
TOL = 0.001
FILES = {
    "state": "ne_10m_admin_1_states_provinces_lines",
    "international": "ne_10m_admin_0_boundary_lines_land",
    "maritime": "ne_10m_admin_0_boundary_lines_maritime_indicator",
}


def simplify(pts, tol):
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = pts[a], pts[b]
        dx, dy = x2 - x1, y2 - y1
        norm = (dx * dx + dy * dy) ** 0.5 or 1e-12
        best, idx = 0.0, None
        for i in range(a + 1, b):
            d = abs(dy * pts[i][0] - dx * pts[i][1] + x2 * y1 - y2 * x1) / norm
            if d > best:
                best, idx = d, i
        if idx is not None and best > tol:
            keep[idx] = True
            stack += [(a, idx), (idx, b)]
    return [p for p, k in zip(pts, keep) if k]


def load(name, folder):
    if folder:
        with open(os.path.join(folder, name + ".geojson")) as fh:
            return json.load(fh)
    req = urllib.request.Request(BASE + name + ".geojson", headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read())


def keep(kind, props):
    cla = props.get("FEATURECLA") or props.get("featurecla") or ""
    if kind == "state":
        # Natural Earth files some real borders (New York - Vermont, Quebec - New Brunswick) as
        # "statistical", so every Admin-1 class is kept for the US and Canada
        return cla.startswith("Admin-1") and props.get("ADM0_A3") in ("USA", "CAN")
    if kind == "international":
        return cla.startswith("International boundary")
    return True


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else None
    out = {"source": "Natural Earth 1:10m boundary lines (public domain)", "built": time.strftime("%Y-%m-%d")}
    for kind, name in FILES.items():
        lines = []
        for f in load(name, folder)["features"]:
            g = f["geometry"]
            if not g or not keep(kind, f["properties"]):
                continue
            parts = g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]
            for line in parts:
                if any(WEST < x < EAST and SOUTH < y < NORTH for x, y in line):
                    lines.append(simplify([(round(x, 4), round(y, 4)) for x, y in line], TOL))
        out[kind] = lines
        print(f"{kind}: {len(lines)} lines, {sum(len(l) for l in lines)} points")
    with open(OUT, "w") as fh:
        json.dump(out, fh, separators=(",", ":"))
    print(f"wrote {OUT} ({os.path.getsize(OUT)} bytes)")


if __name__ == "__main__":
    main()
