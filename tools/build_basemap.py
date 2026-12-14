#!/usr/bin/env python3
"""Build basemap/gyx_basemap.json from api.weather.gov zone geometry.

Run once (or whenever NWS redraws zones). The scanner reads the result so
the 5-minute runs don't have to download county and zone outlines.

It saves:
  - county outlines for ME, NH, VT and MA, split into county lines and
    state or coast lines (edges shared by counties in different states,
    or used by only one county),
  - polygons for every county and every GYX forecast zone, simplified,
    so the map can shade the zones an alert covers.

Usage: python3 tools/build_basemap.py [output path]
"""

import json
import os
import sys
import time
import urllib.request

UA = os.environ.get("USER_AGENT", "gyx-winter-alert-scanner/1.0 (basemap builder)")
API = "https://api.weather.gov"
STATES = ["ME", "NH", "VT", "MA"]
OFFICE = "GYX"
TOL = 0.002   # simplification tolerance in degrees (about 200 m)
Q = 4         # decimal places kept


def get(url):
    for i in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/geo+json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception as exc:
            if i == 3:
                raise
            time.sleep(2 + 2 * i)


def rings(geom):
    if not geom:
        return []
    if geom["type"] == "Polygon":
        return [geom["coordinates"][0]]
    if geom["type"] == "MultiPolygon":
        return [p[0] for p in geom["coordinates"]]
    if geom["type"] == "GeometryCollection":
        return [r for g in geom["geometries"] for r in rings(g)]
    return []


def simplify(pts, tol=TOL):
    """Douglas-Peucker."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = pts[a]
        bx, by = pts[b]
        dx, dy = bx - ax, by - ay
        norm = (dx * dx + dy * dy) ** 0.5
        best, idx = -1.0, None
        for i in range(a + 1, b):
            px, py = pts[i]
            d = abs(dy * px - dx * py + bx * ay - by * ax) / norm if norm else ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
            if d > best:
                best, idx = d, i
        if idx is not None and best > tol:
            keep[idx] = True
            stack += [(a, idx), (idx, b)]
    return [p for p, k in zip(pts, keep) if k]


def q(pt):
    return (round(pt[0], 6), round(pt[1], 6))


def chain(segments):
    """Join undirected segments into polylines."""
    adj = {}
    for a, b in segments:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    used = set()
    lines = []
    def walk(start):
        line = [start]
        cur = start
        while True:
            nxt = None
            for n in adj[cur]:
                key = (min(cur, n), max(cur, n))
                if key not in used:
                    used.add(key)
                    nxt = n
                    break
            if nxt is None:
                return line
            line.append(nxt)
            cur = nxt
    # start at ends first so lines are not split in the middle
    for node in sorted(adj, key=lambda n: len(adj[n]) != 1):
        while any((min(node, n), max(node, n)) not in used for n in adj[node]):
            lines.append(walk(node))
    return lines


def span(line):
    xs = [p[0] for p in line]
    ys = [p[1] for p in line]
    return max(max(xs) - min(xs), max(ys) - min(ys))


MIN_SPAN = 0.02  # drop islands and slivers smaller than about 2 km


def rnd(line):
    return [[round(x, Q), round(y, Q)] for x, y in line]


def main(out):
    counties, zones = {}, {}
    for st in STATES:
        for f in get(f"{API}/zones?type=county&area={st}")["features"]:
            zid = f["properties"]["id"]
            g = get(f"{API}/zones/county/{zid}")
            counties[zid] = {"name": g["properties"]["name"], "state": st, "rings": rings(g["geometry"])}
            print(zid, len(counties[zid]["rings"]), file=sys.stderr)
    for st in ["ME", "NH"]:
        for f in get(f"{API}/zones?type=forecast&area={st}")["features"]:
            p = f["properties"]
            if OFFICE not in (p.get("cwa") or []):
                continue
            g = get(f"{API}/zones/forecast/{p['id']}")
            zones[p["id"]] = {"name": g["properties"]["name"], "rings": rings(g["geometry"])}
            print(p["id"], file=sys.stderr)

    # Classify county edges.
    owners = {}
    for zid, c in counties.items():
        for ring in c["rings"]:
            for a, b in zip(ring, ring[1:]):
                a, b = q(a), q(b)
                if a == b:
                    continue
                key = (min(a, b), max(a, b))
                owners.setdefault(key, set()).add(c["state"])
    count = {}
    for zid, c in counties.items():
        for ring in c["rings"]:
            for a, b in zip(ring, ring[1:]):
                a, b = q(a), q(b)
                if a != b:
                    key = (min(a, b), max(a, b))
                    count[key] = count.get(key, 0) + 1
    # county lines: shared by two counties of one state. state borders: shared across states.
    # outer edges: used by one county only, so the coast, islands and the borders with Canada, NY, CT and RI.
    county_lines, state_borders, outer_edges = [], [], []
    for key, n in count.items():
        if n >= 2 and len(owners[key]) == 1:
            county_lines.append(key)
        elif n >= 2:
            state_borders.append(key)
        else:
            outer_edges.append(key)

    data = {
        "source": "api.weather.gov zone geometry",
        "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "county_lines": [rnd(simplify(l)) for l in chain(county_lines)],
        "state_borders": [rnd(simplify(l)) for l in chain(state_borders)],
        "outer_edges": [rnd(simplify(l)) for l in chain(outer_edges) if span(l) >= MIN_SPAN],
        "areas": {},
    }
    for zid, c in list(counties.items()) + list(zones.items()):
        data["areas"][zid] = {
            "name": c["name"],
            "rings": [rnd(simplify(r)) for r in c["rings"] if len(r) > 3 and span(r) >= MIN_SPAN],
        }
    with open(out, "w") as fh:
        json.dump(data, fh, separators=(",", ":"))
    print(f"wrote {out}: {os.path.getsize(out)} bytes, {len(data['areas'])} areas", file=sys.stderr)


if __name__ == "__main__":
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "basemap", "gyx_basemap.json"))
