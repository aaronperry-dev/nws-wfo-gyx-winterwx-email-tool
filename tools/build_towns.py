#!/usr/bin/env python3
"""Build basemap/towns.json, the town labels for the alert map.

Town names and coordinates come from the NWS gazetteer: it samples
api.weather.gov/points on a grid over the GYX area and keeps the nearest
place each point reports (relativeLocation). Mount Washington comes from
the KMWN station record. Each town gets a rank (1 most important, 3 least)
that the map uses to decide which labels to keep when they would crowd.

Usage: python3 tools/build_towns.py [output path]
"""

import concurrent.futures as cf
import json
import os
import sys
import time
import urllib.request

UA = os.environ.get("USER_AGENT", "gyx-winter-alert-scanner/1.0 (town builder)")
API = "https://api.weather.gov"

# Grid over western and central Maine, New Hampshire and nearby areas.
LAT0, LAT_STEP, LAT_N = 42.8, 0.12, 26
LON0, LON_STEP, LON_N = -72.5, 0.14, 28

# Finer grid around Fryeburg and the Mount Washington Valley, to pick up the small villages there.
FINE = (43.6, 0.05, 19, -71.5, 0.06, 21)

RANK1 = {
    "Portland ME", "Lewiston ME", "Augusta ME", "Bangor ME", "Concord NH", "Manchester NH",
    "Portsmouth NH", "Berlin NH", "Laconia NH", "Conway NH", "North Conway NH", "Keene NH",
}
RANK2 = {
    "Bridgton ME", "Norway ME", "South Paris ME", "Rumford ME", "Bethel ME", "Farmington ME",
    "Waterville ME", "Sanford ME", "Biddeford ME", "Saco ME", "Brunswick ME", "Rockland ME",
    "Gorham NH", "Lincoln NH", "Littleton NH", "Plymouth NH", "Wolfeboro NH", "Rochester NH",
    "Lebanon NH", "Rangeley ME", "Greenville ME", "Skowhegan ME", "Lancaster NH", "Colebrook NH",
    "Kezar Falls ME", "Cornish ME", "Naples ME", "Bartlett NH", "Center Ossipee NH", "North Windham ME",
    "Westbrook ME", "Gorham ME", "Standish ME", "Oxford ME", "Meredith NH", "Camden ME", "Belfast ME",
    "Bath ME", "Kingfield ME", "Wilton ME", "Dixfield ME", "Casco ME", "Gray ME", "Sanbornville NH",
    "Whitefield NH", "Groveton NH", "North Woodstock NH", "Steep Falls ME", "Claremont NH", "Exeter NH",
    "Dover-Foxcroft ME", "Millinocket ME", "Auburn ME",
}


def get(url):
    for i in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/geo+json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except Exception:
            if i == 3:
                return None
            time.sleep(2 + 2 * i)


def nearest_place(pt):
    d = get(f"{API}/points/{pt[0]},{pt[1]}")
    if not d:
        return None
    rl = d["properties"]["relativeLocation"]
    lon, lat = rl["geometry"]["coordinates"]
    return rl["properties"]["city"], rl["properties"]["state"], round(lat, 4), round(lon, 4)


def main(out):
    pts = [(round(LAT0 + i * LAT_STEP, 3), round(LON0 + j * LON_STEP, 3)) for i in range(LAT_N) for j in range(LON_N)]
    la0, las, lan, lo0, los, lon_n = FINE
    pts += [(round(la0 + i * las, 3), round(lo0 + j * los, 3)) for i in range(lan) for j in range(lon_n)]
    places = {}
    with cf.ThreadPoolExecutor(6) as ex:
        for r in ex.map(nearest_place, pts):
            if r:
                places[f"{r[0]} {r[1]}"] = r
    towns = []
    for key, (name, state, lat, lon) in sorted(places.items()):
        rank = 1 if key in RANK1 else 2 if key in RANK2 else 3
        towns.append({"name": name, "state": state, "lat": lat, "lon": lon, "rank": rank})
    st = get(f"{API}/stations/KMWN")
    if st:
        lon, lat = st["geometry"]["coordinates"]
        towns.append({"name": "Mt Washington", "state": "NH", "lat": round(lat, 4), "lon": round(lon, 4),
                      "rank": 1, "peak": True})
    data = {"source": "NWS gazetteer via api.weather.gov points relativeLocation; KMWN station",
            "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "towns": towns}
    with open(out, "w") as fh:
        json.dump(data, fh, indent=0, separators=(",", ":"))
    print(f"wrote {out}: {len(towns)} places", file=sys.stderr)


if __name__ == "__main__":
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "basemap", "towns.json"))
