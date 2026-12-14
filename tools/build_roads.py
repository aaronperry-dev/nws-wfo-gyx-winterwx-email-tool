#!/usr/bin/env python3
"""Build basemap/interstates.json: interstate and state highways around the GYX area, from Natural Earth 1:10m roads.

Natural Earth keeps only the main state routes, so smaller ones are missing.

Natural Earth is public domain. https://www.naturalearthdata.com/
Run once on your own computer; the scanner only reads the finished file.

Usage: python3 tools/build_roads.py [path to an already downloaded ne_10m_roads.geojson]
"""
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "basemap", "interstates.json")
URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_roads.geojson"
UA = "gyx-winter-alert-scanner/1.0 (basemap build)"
WEST, EAST, SOUTH, NORTH = -74.0, -66.8, 42.0, 46.8
TOL = 0.002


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


def main():
    if len(sys.argv) > 1:
        with open(sys.argv[1]) as fh:
            data = json.load(fh)
    else:
        req = urllib.request.Request(URL, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=300) as r:
            data = json.loads(r.read())
    roads = {}
    for f in data["features"]:
        p = f["properties"]
        level = p.get("level")
        if level not in ("Interstate", "State") or p.get("sov_a3") != "USA":
            continue
        route = str(p.get("name") or "").strip()
        if not route.isdigit():
            continue
        g = f["geometry"]
        lines = g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]
        for line in lines:
            if not any(WEST < x < EAST and SOUTH < y < NORTH for x, y in line):
                continue
            pts = simplify([(round(x, 4), round(y, 4)) for x, y in line], TOL)
            roads.setdefault((level.lower(), route), []).append(pts)
    out = {"source": "Natural Earth 1:10m roads (public domain)", "built": time.strftime("%Y-%m-%d"),
           "roads": [{"kind": k[0], "route": k[1], "lines": v} for k, v in sorted(roads.items())]}
    with open(OUT, "w") as fh:
        json.dump(out, fh, separators=(",", ":"))
    names = [f"{'I' if k == 'interstate' else 'State'} {r}" for k, r in sorted(roads)]
    print(f"wrote {OUT}: {', '.join(names)} ({os.path.getsize(OUT)} bytes)")


if __name__ == "__main__":
    main()
