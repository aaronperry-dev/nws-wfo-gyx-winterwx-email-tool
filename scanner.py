#!/usr/bin/env python3
"""GYX winter alert scanner for Fryeburg, Maine.

Polls api.weather.gov (active alerts plus recent alert history) and the NWS
CAP file feed on tgftp.nws.noaa.gov, keeps winter alerts issued by NWS Gray
(GYX) that cover Fryeburg, and emails each new message once: new alerts,
updates, extensions, upgrades, cancellations and expirations.

Standard library only. Configure with environment variables (see README).

Usage:
  python3 scanner.py                 # scan and send email for anything new
  python3 scanner.py --dry-run       # scan and print the email instead of sending
  python3 scanner.py --test-email    # send a sample email to check the Gmail setup
  python3 scanner.py --fixture F...  # run against saved alert files (implies --dry-run)
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import smtplib
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from zoneinfo import ZoneInfo

try:
    import alert_map
    ALERT_MAP_ERROR = ""
except Exception as _exc:  # the map is optional; the email still goes out without it
    alert_map = None
    ALERT_MAP_ERROR = f"alert_map.py didn't load ({type(_exc).__name__}: {_exc})"

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

LOCATION_NAME = os.environ.get("LOCATION_NAME", "Fryeburg")
OFFICE = os.environ.get("NWS_OFFICE", "GYX").upper()          # three letter WFO id
STATE_AREA = (os.environ.get("STATE_AREA") or "ME,NH").upper()  # api.weather.gov area filter

# Area watched: western and southern Maine plus central and southern New Hampshire.
# Forecast zones and counties, with their NWS names (api.weather.gov, 2026-12-14).
DEFAULT_AREAS = {
    # Western Maine: Oxford and Franklin
    "MEZ007": "Northern Oxford", "MEZ012": "Southern Oxford",
    "MEZ008": "Northern Franklin", "MEZ013": "Southern Franklin",
    # Southern Maine: York, Cumberland, Androscoggin, Sagadahoc
    "MEZ018": "Interior York", "MEZ023": "Coastal York",
    "MEZ019": "Central Interior Cumberland", "MEZ033": "Interior Cumberland Highlands",
    "MEZ024": "Coastal Cumberland", "MEZ020": "Androscoggin", "MEZ025": "Sagadahoc",
    # Central and southern New Hampshire: everything south of Coos County
    "NHZ003": "Northern Grafton", "NHZ005": "Southern Grafton",
    "NHZ004": "Northern Carroll", "NHZ006": "Southern Carroll",
    "NHZ007": "Sullivan", "NHZ008": "Merrimack", "NHZ009": "Belknap", "NHZ010": "Strafford",
    "NHZ011": "Cheshire", "NHZ012": "Eastern Hillsborough", "NHZ015": "Western and Central Hillsborough",
    "NHZ013": "Interior Rockingham", "NHZ014": "Coastal Rockingham",
    # Counties, for county based products such as Snow Squall Warnings
    "MEC001": "Androscoggin County", "MEC005": "Cumberland County", "MEC007": "Franklin County",
    "MEC017": "Oxford County", "MEC023": "Sagadahoc County", "MEC031": "York County",
    "NHC001": "Belknap County", "NHC003": "Carroll County", "NHC005": "Cheshire County",
    "NHC009": "Grafton County", "NHC011": "Hillsborough County", "NHC013": "Merrimack County",
    "NHC015": "Rockingham County", "NHC017": "Strafford County", "NHC019": "Sullivan County",
}
ZONES = {z.strip().upper() for z in (os.environ.get("ZONES") or ",".join(DEFAULT_AREAS)).split(",") if z.strip()}
AREA_NAME = os.environ.get("AREA_NAME") or "western and southern Maine and central and southern New Hampshire"
HOME_ZONES = {z.strip().upper() for z in (os.environ.get("HOME_ZONES") or "MEZ012,MEC017").split(",") if z.strip()}
_pt = os.environ.get("POINT", "44.0176,-70.9806").split(",")
POINT_LAT, POINT_LON = float(_pt[0]), float(_pt[1])
FIRE_ZONE = os.environ.get("FIRE_ZONE", "MEZ109")
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
USER_AGENT = os.environ.get("USER_AGENT") or "gyx-winter-alert-scanner/1.0 (GitHub Actions)"
# VTEC actions to stay quiet about, comma separated, for example "CON,EXP".
SKIP_ACTIONS = {a.strip().upper() for a in os.environ.get("SKIP_ACTIONS", "").split(",") if a.strip()}
MAPS = os.environ.get("MAPS", "on").lower() not in {"off", "0", "false", "no"}
MAX_AGE_HOURS = float(os.environ.get("MAX_AGE_HOURS", "24"))   # never email messages older than this
HISTORY_HOURS = float(os.environ.get("HISTORY_HOURS", "6"))    # look-back for the history and CAP feeds
PRUNE_DAYS = 14

EASTERN = ZoneInfo("America/New_York")
API = "https://api.weather.gov"
CAP_DIR = "https://tgftp.nws.noaa.gov/SL.us008001/DF.xml/DC.cap/"

# VTEC phenomena that count as winter hazards, with display names.
WINTER_PHEN = {
    "WS": "Winter Storm", "WW": "Winter Weather", "BZ": "Blizzard", "IS": "Ice Storm",
    "ZR": "Freezing Rain", "LE": "Lake Effect Snow", "EC": "Extreme Cold",
    "CW": "Cold Weather", "WC": "Wind Chill", "SQ": "Snow Squall",
}
# Event names, current and retired, in case an alert arrives without VTEC.
WINTER_EVENTS = {
    "Winter Storm Watch", "Winter Storm Warning", "Winter Weather Advisory",
    "Blizzard Watch", "Blizzard Warning", "Ice Storm Warning", "Freezing Rain Advisory",
    "Lake Effect Snow Watch", "Lake Effect Snow Warning", "Lake Effect Snow Advisory",
    "Extreme Cold Watch", "Extreme Cold Warning", "Cold Weather Advisory",
    "Wind Chill Watch", "Wind Chill Warning", "Wind Chill Advisory", "Snow Squall Warning",
}
# Alerts that are polygon based: tested against the Fryeburg point, not just the county.
POLYGON_PHEN = {"SQ"}
POLYGON_EVENTS = {"Snow Squall Warning"}

# NWS hazard map colors, from https://www.weather.gov/help-map (checked 2026-12-14):
# event -> (color name, hex, NWS display priority). Lower priority numbers draw on top.
# Retired products are no longer on that page; they keep their last official NWS color,
# and their priority numbers here only place them next to their replacements.
NWS_HAZARD_COLORS = {
    "Blizzard Warning":          ("Orangered",       "#FF4500", 22),
    "Snow Squall Warning":       ("Mediumvioletred", "#C71585", 23),
    "Ice Storm Warning":         ("Darkmagenta",     "#8B008B", 24),
    "Winter Storm Warning":      ("Hotpink",         "#FF69B4", 26),
    "Lake Effect Snow Warning":  ("Darkcyan",        "#008B8B", 27),
    "Extreme Cold Warning":      ("Blue",            "#0000FF", 50),
    "Winter Weather Advisory":   ("Mediumslateblue", "#7B68EE", 60),
    "Cold Weather Advisory":     ("Paleturquoise",   "#AFEEEE", 62),
    "Winter Storm Watch":        ("Steelblue",       "#4682B4", 82),
    "Extreme Cold Watch":        ("CadetBlue",       "#5F9EA0", 94),
    # Retired products
    "Wind Chill Warning":        ("Lightsteelblue",  "#B0C4DE", 51),
    "Freezing Rain Advisory":    ("Orchid",          "#DA70D6", 61),
    "Lake Effect Snow Advisory": ("Mediumturquoise", "#48D1CC", 61),
    "Wind Chill Advisory":       ("Paleturquoise",   "#AFEEEE", 63),
    "Blizzard Watch":            ("Greenyellow",     "#ADFF2F", 81),
    "Lake Effect Snow Watch":    ("Lightskyblue",    "#87CEFA", 83),
    "Wind Chill Watch":          ("CadetBlue",       "#5F9EA0", 95),
}
NEUTRAL_COLOR = ("Gray", "#9E9E9E", 999)   # cancelled, upgraded and expiring messages
UNKNOWN_COLOR = ("Gray", "#757575", 998)   # a winter product missing from the table

ACTION_WORDS = {
    "NEW": "issued", "CON": "updated", "EXT": "extended", "EXA": "expanded",
    "EXB": "extended and expanded", "UPG": "upgraded", "CAN": "cancelled",
    "EXP": "expiring", "COR": "corrected", "ROU": "issued",
}
# Ranking used to pick the email subject when several changes arrive together.
ACTION_RANK = {"NEW": 0, "UPG": 1, "EXA": 2, "EXB": 2, "EXT": 3, "COR": 4, "CON": 5, "CAN": 6, "EXP": 7, "ROU": 8}

VTEC_RE = re.compile(
    r"/(?P<cls>[OTEX])\.(?P<act>[A-Z]{3})\.(?P<office>[A-Z]{4})\.(?P<phen>[A-Z]{2})\.(?P<sig>[A-Z])\."
    r"(?P<etn>\d{4})\.(?P<start>\d{6}T\d{4}Z)-(?P<end>\d{6}T\d{4}Z)/"
)
CAP_FILE_RE = re.compile(
    r"(T_\w+?_C_KWBC_(?P<ts>\d{14})_(?P<id>urn:oid:[0-9a-f.]+)-(?P<cls>[OTEX])-(?P<act>[A-Z]{3})-"
    r"K(?P<office>[A-Z]{3})-(?P<phen>[A-Z]{2})-(?P<sig>[A-Z])-(?P<etn>\d{4})\.xml)"
)
CAP_NS = {"cap": "urn:oasis:names:tc:emergency:cap:1.2"}


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

def http_get(url: str, accept: str = "application/geo+json", tries: int = 3, timeout: int = 20) -> bytes:
    last: Exception | None = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last = exc
            if attempt < tries - 1:
                time.sleep(2 + 3 * attempt)
    raise RuntimeError(f"GET {url} failed: {last}")


def normalize_api(feature: dict, source: str) -> dict:
    p = feature.get("properties", {})
    params = p.get("parameters") or {}
    rings = []
    geom = feature.get("geometry")
    if geom and geom.get("type") == "Polygon":
        rings = [geom["coordinates"][0]]
    elif geom and geom.get("type") == "MultiPolygon":
        rings = [poly[0] for poly in geom["coordinates"]]
    return {
        "id": p.get("id") or feature.get("id", "").rsplit("/", 1)[-1],
        "source": source,
        "status": p.get("status", ""),
        "msg_type": p.get("messageType", ""),
        "event": p.get("event", ""),
        "sender_name": p.get("senderName", ""),
        "headline": p.get("headline") or "",
        "nws_headline": (params.get("NWSheadline") or [""])[0],
        "description": p.get("description") or "",
        "instruction": p.get("instruction") or "",
        "area_desc": p.get("areaDesc", ""),
        "sent": p.get("sent"),
        "effective": p.get("effective"),
        "onset": p.get("onset"),
        "expires": p.get("expires"),
        "ends": p.get("ends") or (params.get("eventEndingTime") or [None])[0],
        "ugc": list((p.get("geocode") or {}).get("UGC") or []),
        "polygon": rings,  # list of rings of [lon, lat]
        "vtec": list(params.get("VTEC") or []),
        "awips": (params.get("AWIPSidentifier") or [""])[0],
        "references": [r.get("identifier") for r in (p.get("references") or []) if r.get("identifier")],
    }


def normalize_cap(xml_bytes: bytes, source: str = "cap") -> dict:
    root = ET.fromstring(xml_bytes)
    t = lambda node, tag: (node.findtext(f"cap:{tag}", default="", namespaces=CAP_NS) or "").strip()
    info = root.find("cap:info", CAP_NS)
    params: dict[str, list[str]] = {}
    for prm in info.findall("cap:parameter", CAP_NS):
        params.setdefault(t(prm, "valueName"), []).append(t(prm, "value"))
    ugc, rings, area_desc = [], [], []
    for area in info.findall("cap:area", CAP_NS):
        area_desc.append(t(area, "areaDesc"))
        for gc in area.findall("cap:geocode", CAP_NS):
            if t(gc, "valueName") == "UGC":
                ugc.append(t(gc, "value"))
        for poly in area.findall("cap:polygon", CAP_NS):
            pts = []
            for pair in (poly.text or "").split():
                lat, lon = pair.split(",")
                pts.append([float(lon), float(lat)])
            if pts:
                rings.append(pts)
    refs = []
    for ref in (root.findtext("cap:references", default="", namespaces=CAP_NS) or "").split():
        parts = ref.split(",")
        if len(parts) >= 2:
            refs.append(parts[1])
    return {
        "id": t(root, "identifier"),
        "source": source,
        "status": t(root, "status"),
        "msg_type": t(root, "msgType"),
        "event": t(info, "event"),
        "sender_name": t(info, "senderName"),
        "headline": t(info, "headline"),
        "nws_headline": (params.get("NWSheadline") or [""])[0],
        "description": t(info, "description"),
        "instruction": t(info, "instruction"),
        "area_desc": "; ".join(a for a in area_desc if a),
        "sent": t(root, "sent"),
        "effective": t(info, "effective") or None,
        "onset": t(info, "onset") or None,
        "expires": t(info, "expires") or None,
        "ends": (params.get("eventEndingTime") or [None])[0],
        "ugc": ugc,
        "polygon": rings,
        "vtec": params.get("VTEC") or [],
        "awips": (params.get("AWIPSidentifier") or [""])[0],
        "references": refs,
    }


def fetch_api(now: datetime) -> list[dict]:
    alerts = []
    url = f"{API}/alerts/active?area={STATE_AREA}&status=actual"
    data = json.loads(http_get(url))
    alerts += [normalize_api(f, "api-active") for f in data.get("features", [])]
    start = (now - timedelta(hours=HISTORY_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    url = f"{API}/alerts?area={STATE_AREA}&status=actual&start={start}"
    for _ in range(4):  # a few pages at most
        data = json.loads(http_get(url))
        alerts += [normalize_api(f, "api-history") for f in data.get("features", [])]
        nxt = (data.get("pagination") or {}).get("next")
        if not nxt or not data.get("features"):
            break
        url = nxt
    return alerts


def fetch_cap(now: datetime, seen: set[str]) -> list[dict]:
    listing = http_get(CAP_DIR + "ls-lt", accept="text/plain", timeout=40).decode("utf-8", "replace")
    cutoff = now - timedelta(hours=HISTORY_HOURS)
    alerts = []
    for m in CAP_FILE_RE.finditer(listing):
        if m["office"] != OFFICE or m["phen"] not in WINTER_PHEN:
            continue
        ts = datetime.strptime(m["ts"], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        if ts < cutoff or m["id"] in seen:
            continue
        try:
            alerts.append(normalize_cap(http_get(CAP_DIR + m.group(1), accept="application/xml")))
        except Exception as exc:  # one bad file should not stop the scan
            log(f"CAP file {m.group(1)} skipped: {exc}")
    return alerts


# --------------------------------------------------------------------------
# Filtering
# --------------------------------------------------------------------------

def vtecs(alert: dict) -> list[dict]:
    return [m.groupdict() for v in alert.get("vtec", []) for m in [VTEC_RE.search(v)] if m]


def point_in_ring(lat: float, lon: float, ring: list) -> bool:
    inside = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i][0], ring[i][1]
        x2, y2 = ring[(i + 1) % n][0], ring[(i + 1) % n][1]
        if (y1 > lat) != (y2 > lat):
            x_cross = x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
            if lon < x_cross:
                inside = not inside
    return inside


def is_from_office(alert: dict) -> bool:
    if any(v["office"] == "K" + OFFICE for v in vtecs(alert)):
        return True
    return alert.get("awips", "").upper().endswith(OFFICE)


def is_winter(alert: dict) -> bool:
    v = vtecs(alert)
    if v:
        return any(x["phen"] in WINTER_PHEN for x in v)
    return alert.get("event") in WINTER_EVENTS


def _polygon_based(alert: dict) -> bool:
    return alert.get("event") in POLYGON_EVENTS or any(x["phen"] in POLYGON_PHEN for x in vtecs(alert))


def covers_home(alert: dict) -> bool:
    """True when the alert includes Fryeburg: its polygon holds the point, or it lists the home zone."""
    if _polygon_based(alert) and alert.get("polygon"):
        return any(point_in_ring(POINT_LAT, POINT_LON, ring) for ring in alert["polygon"])
    return bool(HOME_ZONES & {u.upper() for u in alert.get("ugc", [])})


def covers_location(alert: dict) -> bool:
    """True when the alert lists any watched zone or county, or its polygon holds Fryeburg."""
    return bool(ZONES & {u.upper() for u in alert.get("ugc", [])}) or covers_home(alert)


def watched_areas(alert: dict) -> list[str]:
    """Names of the watched zones and counties in the alert, in the order the alert lists them."""
    codes = [u.upper() for u in alert.get("ugc", []) if u.upper() in ZONES]
    return [DEFAULT_AREAS.get(c, c) for c in codes]


def place_phrase(alert: dict) -> str:
    """Where the alert is, for the subject: Fryeburg when it's included, otherwise up to two area names."""
    if covers_home(alert):
        return LOCATION_NAME
    names = watched_areas(alert)
    if not names:
        return "your area"
    if len(names) <= 2:
        return " and ".join(names)
    return f"{names[0]}, {names[1]} and {len(names) - 2} more"


def wanted(alert: dict) -> bool:
    if (alert.get("status") or "").lower() != "actual":
        return False
    if any(v["cls"] != "O" for v in vtecs(alert)):
        return False
    return is_from_office(alert) and is_winter(alert) and covers_location(alert)


def primary_action(alert: dict) -> str:
    v = [x for x in vtecs(alert) if x["phen"] in WINTER_PHEN] or vtecs(alert)
    if v:
        return v[0]["act"]
    return {"Alert": "NEW", "Update": "CON", "Cancel": "CAN"}.get(alert.get("msg_type"), "NEW")


def in_effect(alert: dict, now: datetime) -> bool:
    if primary_action(alert) in {"CAN", "EXP", "UPG"}:
        return False
    end = parse_time(alert.get("ends")) or parse_time(alert.get("expires"))
    return end is None or end > now


# --------------------------------------------------------------------------
# Email
# --------------------------------------------------------------------------

DAY_WORDS = r"MONDAY|TUESDAY|WEDNESDAY|THURSDAY|FRIDAY|SATURDAY|SUNDAY|JANUARY|FEBRUARY|MARCH|APRIL|JUNE|JULY|AUGUST|SEPTEMBER|OCTOBER|NOVEMBER|DECEMBER"
KEEP_UPPER = {"EST", "EDT", "CST", "CDT", "MST", "MDT", "PST", "PDT", "AKST", "AKDT", "AM", "PM", "NWS", "UTC", "US", "ME", "NH", "VT"}


def sentence_case(text: str) -> str:
    """Turn an all-caps NWS headline into sentence case, keeping names readable."""
    if not text or text != text.upper():
        return text
    out = re.sub(r"\.\.\.\s*\.\.\.", ". ", text).strip(" .")
    out = out.lower()
    out = re.sub(r"\b(" + DAY_WORDS.lower() + r")\b", lambda m: m.group(1).capitalize(), out)
    out = re.sub(r"\b([a-z]+)\b", lambda m: m.group(1).upper() if m.group(1).upper() in KEEP_UPPER else m.group(1), out)
    for name in sorted(WINTER_EVENTS, key=len, reverse=True):
        out = re.sub(re.escape(name.lower()), name, out)
    return out[:1].upper() + out[1:]


def fmt_time(value: str | None) -> str:
    dt = parse_time(value)
    if not dt:
        return ""
    local = dt.astimezone(EASTERN)
    return local.strftime("%a %b %-d, %-I:%M %p %Z")


def map_time(value: str | None) -> str:
    """Short Eastern time for the map image, like 'Mon 12/15 4:00 PM EST'."""
    dt = parse_time(value)
    if not dt:
        return ""
    local = dt.astimezone(EASTERN)
    return f"{local:%a} {local.month}/{local.day} {local:%-I:%M %p %Z}"


def map_times(alert: dict) -> list[tuple[str, str]]:
    """Rows of the time box drawn on the map: issued, starts and ends, or how the alert ended."""
    action = primary_action(alert)
    rows = [("Issued", map_time(alert.get("sent")))]
    if action in {"CAN", "UPG"}:
        rows.append(("Status", "Cancelled" if action == "CAN" else "Upgraded"))
    else:
        if action != "EXP":
            rows.append(("Starts", map_time(alert.get("onset") or alert.get("effective"))))
        rows.append(("Ends", map_time(alert.get("ends") or alert.get("expires"))))
    return [(k, v) for k, v in rows if v]


def event_title(alert: dict) -> str:
    action = primary_action(alert)
    return f"{alert.get('event') or 'Winter alert'} {ACTION_WORDS.get(action, 'issued')}"


def text_paragraphs(text: str) -> list[str]:
    """Unwrap NWS hard-wrapped text into paragraphs."""
    paras = []
    for block in re.split(r"\n\s*\n", (text or "").strip()):
        line = " ".join(s.strip() for s in block.splitlines() if s.strip())
        if line:
            paras.append(line)
    return paras


def para_html(p: str) -> str:
    m = re.match(r"^\*\s*([A-Z][A-Z /]+?)\.\.\.(.*)$", p)
    if m:
        label = m.group(1).strip().capitalize()
        return f"<p style=\"margin:0 0 10px 0\"><b>{html.escape(label)}:</b> {html.escape(m.group(2).strip())}</p>"
    return f"<p style=\"margin:0 0 10px 0\">{html.escape(p)}</p>"


def para_text(p: str) -> str:
    m = re.match(r"^\*\s*([A-Z][A-Z /]+?)\.\.\.(.*)$", p)
    if m:
        return f"{m.group(1).strip().capitalize()}: {m.group(2).strip()}"
    return p


def hazard_link(alert: dict) -> str:
    q = urllib.parse.urlencode({
        "warnzone": sorted(z for z in HOME_ZONES if z[2] == "Z")[0] if any(z[2] == "Z" for z in HOME_ZONES) else "",
        "warncounty": sorted(z for z in HOME_ZONES if z[2] == "C")[0] if any(z[2] == "C" for z in HOME_ZONES) else "",
        "firewxzone": FIRE_ZONE,
        "local_place1": f"{LOCATION_NAME} ME",
        "product1": alert.get("event", ""),
    })
    return f"https://forecast.weather.gov/showsigwx.php?{q}"


def _luminance(hex_color: str) -> float:
    def chan(c: int) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * chan(r) + 0.7152 * chan(g) + 0.0722 * chan(b)


def text_color_for(bg: str) -> str:
    """Black or white, whichever has the higher WCAG contrast on this background."""
    lum = _luminance(bg)
    return "#000000" if (lum + 0.05) / 0.05 >= 1.05 / (lum + 0.05) else "#FFFFFF"


def hazard_color(alert: dict) -> tuple[str, str, int]:
    return NWS_HAZARD_COLORS.get(alert.get("event"), UNKNOWN_COLOR)


def timing_rows(alert: dict) -> list[tuple[str, str]]:
    rows = [("Issued", fmt_time(alert.get("sent")))]
    starts_now = any(v["start"] == "000000T0000Z" for v in vtecs(alert))
    if primary_action(alert) not in {"CAN", "EXP", "UPG"}:
        rows.append(("Begins", "In effect now" if starts_now else fmt_time(alert.get("onset") or alert.get("effective"))))
        rows.append(("Ends", fmt_time(alert.get("ends"))))
    rows.append(("Message expires", fmt_time(alert.get("expires"))))
    return [(k, v) for k, v in rows if v]


def home_line(alert: dict) -> str:
    if covers_home(alert):
        return f"{LOCATION_NAME} is in this alert."
    names = watched_areas(alert)
    where = ", ".join(names) if names else "nearby areas"
    return f"{LOCATION_NAME} is not in this alert. It covers {where}."


def alert_section_html(alert: dict, map_cid: str | None = None) -> str:
    action = primary_action(alert)
    ended = action in {"CAN", "EXP", "UPG"}
    name, color, _ = hazard_color(alert)
    bg = NEUTRAL_COLOR[1] if ended else color
    fg = text_color_for(bg)
    title = html.escape(event_title(alert))
    headline = html.escape(sentence_case(alert.get("nws_headline")) or alert.get("headline", ""))
    rows = "".join(
        f"<tr><td style=\"padding:4px 10px 4px 0;color:#555555;white-space:nowrap;vertical-align:top\">{html.escape(k)}</td>"
        f"<td style=\"padding:4px 0;color:#111111\">{html.escape(v)}</td></tr>"
        for k, v in timing_rows(alert)
    )
    desc = "".join(para_html(p) for p in text_paragraphs(alert.get("description")))
    instr = "".join(para_html(p) for p in text_paragraphs(alert.get("instruction")))
    parts = [
        f"<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" style=\"border-collapse:collapse;margin:0 0 18px 0;border:1px solid #DDDDDD\">",
        f"<tr><td bgcolor=\"{bg}\" style=\"background-color:{bg};padding:12px 14px\">"
        f"<font color=\"{fg}\" style=\"color:{fg};font-size:19px;font-weight:bold\">{title}</font></td></tr>",
        f"<tr><td bgcolor=\"{color}\" height=\"6\" style=\"background-color:{color};height:6px;line-height:6px;font-size:0\">&nbsp;</td></tr>"
        if ended else "",
        f"<tr><td style=\"padding:12px 14px;font-size:15px;line-height:1.45;color:#111111\">",
        f"<p style=\"margin:0 0 10px 0;font-weight:bold\">{headline}</p>" if headline else "",
        f"<p style=\"margin:0 0 10px 0\">{html.escape(home_line(alert))}</p>",
        f"<table role=\"presentation\" cellpadding=\"0\" cellspacing=\"0\" style=\"border-collapse:collapse;margin:0 0 12px 0;font-size:15px\">{rows}</table>",
        (f"<img src=\"cid:{map_cid}\" width=\"100%\" alt=\"Map of the {html.escape(alert.get('event', 'alert'))} area\" "
         f"style=\"display:block;width:100%;max-width:640px;height:auto;border:0;margin:0 0 12px 0\">") if map_cid else "",
        f"<p style=\"margin:0 0 6px 0;font-weight:bold;text-decoration:underline\">Details</p>{desc}" if desc else "",
        f"<p style=\"margin:8px 0 6px 0;font-weight:bold;text-decoration:underline\">What to do</p>{instr}" if instr else "",
        f"<p style=\"margin:8px 0 0 0;font-size:14px\"><a href=\"{html.escape(hazard_link(alert))}\">Read it on weather.gov</a>"
        f" &nbsp;&nbsp; <a href=\"{API}/alerts/{html.escape(alert['id'])}\">Raw alert</a></p>",
        f"<p style=\"margin:8px 0 0 0;font-size:12px;color:#777777\">{html.escape(alert.get('area_desc', ''))}</p>",
        "</td></tr></table>",
    ]
    return "".join(parts)


def alert_section_text(alert: dict) -> str:
    lines = [event_title(alert).upper(), ""]
    hl = sentence_case(alert.get("nws_headline")) or alert.get("headline", "")
    if hl:
        lines += [hl, ""]
    lines += [home_line(alert), ""]
    lines += [f"{k}: {v}" for k, v in timing_rows(alert)]
    desc = text_paragraphs(alert.get("description"))
    if desc:
        lines += ["", "Details"] + [para_text(p) for p in desc]
    instr = text_paragraphs(alert.get("instruction"))
    if instr:
        lines += ["", "What to do"] + [para_text(p) for p in instr]
    lines += ["", f"Read it on weather.gov: {hazard_link(alert)}", f"Raw alert: {API}/alerts/{alert['id']}"]
    return "\n".join(lines)


def sort_key(alert: dict):
    action = primary_action(alert)
    return (ACTION_RANK.get(action, 9), hazard_color(alert)[2], alert.get("sent") or "")


def build_email(alerts: list[dict], test: bool = False, maps: dict | None = None,
                map_note: str = "") -> tuple[str, str, str]:
    maps = maps or {}
    alerts = sorted(alerts, key=sort_key)
    lead = alerts[0]
    subject = f"{event_title(lead)} for {place_phrase(lead)}"
    if len(alerts) > 1:
        subject += f", plus {len(alerts) - 1} more change" + ("s" if len(alerts) > 2 else "")
    if test:
        subject = "Test: " + subject
    intro = (
        "This is a test of your winter alert scanner. The alert below is a sample, not a real alert."
        if test else
        f"{lead.get('sender_name') or 'The NWS'} just sent {'a winter alert' if len(alerts) == 1 else str(len(alerts)) + ' winter alert changes'} for your area."
    )
    if test and map_note:
        intro += " " + map_note
    body_html = (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"></head>"
        "<body style=\"margin:0;padding:0;background-color:#FFFFFF\">"
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\"><tr><td style=\"padding:12px;font-family:Arial,Helvetica,sans-serif\">"
        f"<p style=\"margin:0 0 14px 0;font-size:15px;color:#333333\">{html.escape(intro)}</p>"
        + "".join(alert_section_html(a, maps.get(a["id"])) for a in alerts)
        + f"<p style=\"margin:4px 0 0 0;font-size:12px;color:#777777\">Watching {html.escape(AREA_NAME)}. "
        "Sent by your GYX winter alert scanner.</p>"
        "</td></tr></table></body></html>"
    )
    body_text = intro + "\n\n" + "\n\n----------\n\n".join(alert_section_text(a) for a in alerts) + "\n"
    return subject, body_text, body_html


MAP_PROBLEM = ""


def make_maps(alerts: list[dict], allow_network: bool = True) -> dict[str, tuple[str, bytes]]:
    """Map PNG for each alert that has a polygon or known zones: {alert id: (content id, png bytes)}."""
    global MAP_PROBLEM
    MAP_PROBLEM = ""
    if not MAPS:
        MAP_PROBLEM = "maps are turned off by the MAPS variable"
        return {}
    if alert_map is None:
        MAP_PROBLEM = ALERT_MAP_ERROR or "alert_map.py didn't load"
        log(f"map skipped: {MAP_PROBLEM}")
        return {}
    out = {}
    for i, a in enumerate(alerts):
        ended = primary_action(a) in {"CAN", "EXP", "UPG"}
        color = NEUTRAL_COLOR[1] if ended else hazard_color(a)[1]
        label = f"{a.get('event') or 'Winter alert'}" + (f" ({ACTION_WORDS.get(primary_action(a))})" if ended else "")
        try:
            png = alert_map.render_alert_map(a, color, label, (POINT_LAT, POINT_LON), LOCATION_NAME,
                                             USER_AGENT, allow_network=allow_network, times=map_times(a))
        except Exception as exc:
            png = None
            MAP_PROBLEM = f"{type(exc).__name__}: {exc}"
        if not png:
            MAP_PROBLEM = MAP_PROBLEM or getattr(alert_map, "LAST_ERROR", "") or "the map couldn't be drawn"
            log(f"map skipped: {MAP_PROBLEM}")
        if png:
            out[a["id"]] = (f"alertmap{i}.{int(time.time())}@gyx-winter-alert-scanner", png)
    return out


def build_message(subject: str, body_text: str, body_html: str, images: list | None = None) -> EmailMessage:
    sender = os.environ.get("GMAIL_ADDRESS", "").strip()
    password = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    recipients = [r.strip() for r in os.environ.get("ALERT_RECIPIENT", "").split(",") if r.strip()]
    if not (sender and password and recipients):
        raise RuntimeError("GMAIL_ADDRESS, GMAIL_APP_PASSWORD and ALERT_RECIPIENT must all be set")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"GYX winter alerts <{sender}>"
    msg["To"] = ", ".join(recipients)
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain="gyx-winter-alert-scanner")
    msg.set_content(body_text)
    msg.add_alternative(body_html, subtype="html")
    html_part = msg.get_payload()[1]
    for n, (cid, png) in enumerate(images or []):
        html_part.add_related(png, "image", "png", cid=f"<{cid}>", disposition="inline", filename=f"alert-map-{n + 1}.png")
    return msg


def send_email(subject: str, body_text: str, body_html: str, images: list | None = None) -> None:
    msg = build_message(subject, body_text, body_html, images)
    sender = msg["From"].addresses[0].addr_spec
    password = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    last = None
    for attempt in range(3):
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=30) as s:
                s.login(sender, password)
                s.send_message(msg)
            return
        except smtplib.SMTPAuthenticationError:
            raise
        except Exception as exc:
            last = exc
            time.sleep(3 + 5 * attempt)
    raise RuntimeError(f"email send failed: {last}")


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

def load_state(path: str) -> dict | None:
    try:
        with open(path) as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


def save_state(path: str, state: dict, now: datetime) -> None:
    cutoff = now - timedelta(days=PRUNE_DAYS)
    state["seen"] = {k: v for k, v in state["seen"].items() if (parse_time(v) or now) >= cutoff}
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def select_new(candidates: list[dict], state: dict | None, now: datetime) -> tuple[list[dict], list[dict]]:
    """Return (to_email, all_matching). On a first run only alerts still in effect are emailed."""
    seen = set((state or {}).get("seen", {}))
    by_id: dict[str, dict] = {}
    for a in candidates:
        if a.get("id") and wanted(a) and a["id"] not in by_id:
            by_id[a["id"]] = a
    matching = list(by_id.values())
    fresh = []
    for a in matching:
        if a["id"] in seen:
            continue
        sent = parse_time(a.get("sent"))
        if state is None:
            if in_effect(a, now):
                fresh.append(a)
            continue
        if sent and now - sent > timedelta(hours=MAX_AGE_HOURS):
            continue
        if primary_action(a) in SKIP_ACTIONS:
            continue
        fresh.append(a)
    return fresh, matching


def write_preview(path: str | None, body: str, maps: dict) -> None:
    """Save the HTML email, with each map saved next to it as a PNG file it points to."""
    if not path:
        return
    base = os.path.splitext(path)[0]
    for n, (aid, (cid, png)) in enumerate(maps.items()):
        img_path = f"{base}_map{n + 1}.png"
        with open(img_path, "wb") as fh:
            fh.write(png)
        body = body.replace(f"cid:{cid}", os.path.basename(img_path))
    with open(path, "w") as fh:
        fh.write(body)


def run(args) -> int:
    now = parse_time(args.now) if args.now else utcnow()
    state = None if args.fixture else load_state(STATE_FILE)
    seen = set((state or {}).get("seen", {}))

    if args.test_email:
        sample = normalize_cap(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests", "fixtures", "sample_winter_storm_warning.xml"), "rb").read())
        maps = make_maps([sample], allow_network=not args.dry_run)
        if maps:
            note = "The map below is what a real alert email looks like."
            log("Test email map: attached")
        else:
            note = f"The map was left off this test because {MAP_PROBLEM or 'it could not be drawn'}."
            log(f"::warning::Test email map left off: {MAP_PROBLEM or 'unknown reason'}")
        subject, text, body = build_email([sample], test=True, maps={k: v[0] for k, v in maps.items()}, map_note=note)
        if args.dry_run:
            print(subject, text, sep="\n\n")
            write_preview(args.html_out, body, maps)
        else:
            send_email(subject, text, body, list(maps.values()))
            log("Test email sent.")
        return 0

    candidates: list[dict] = []
    if args.fixture:
        for path in args.fixture:
            raw = open(path, "rb").read()
            if raw.lstrip().startswith(b"<"):
                candidates.append(normalize_cap(raw, "fixture"))
            else:
                data = json.loads(raw)
                feats = data.get("features") or ([data] if data.get("properties") else list(data.values()))
                candidates += [normalize_api(f, "fixture") for f in feats]
    else:
        failures = 0
        if args.source in ("all", "api"):
            try:
                got = fetch_api(now)
                log(f"api.weather.gov: {len(got)} messages for {STATE_AREA}")
                candidates += got
            except Exception as exc:
                failures += 1
                log(f"api.weather.gov failed: {exc}")
        if args.source in ("all", "cap"):
            try:
                got = fetch_cap(now, seen)
                log(f"tgftp CAP feed: {len(got)} new {OFFICE} winter files")
                candidates += got
            except Exception as exc:
                failures += 1
                log(f"tgftp CAP feed failed: {exc}")
        expected = 2 if args.source == "all" else 1
        if failures == expected:
            log("Every source failed; nothing checked this run.")
            return 2

    fresh, matching = select_new(candidates, state, now)
    log(f"{len(matching)} matching {OFFICE} winter messages for the watched area, {len(fresh)} to email")

    if state is None:
        state = {"seen": {}}
        log("No state file yet: this run records what is already out and only emails alerts still in effect.")

    if fresh:
        maps = make_maps(fresh, allow_network=not args.fixture)
        subject, text, body = build_email(fresh, maps={k: v[0] for k, v in maps.items()})
        if args.dry_run or args.fixture:
            print(f"Subject: {subject}\n\n{text}")
            write_preview(args.html_out, body, maps)
        else:
            send_email(subject, text, body, list(maps.values()))
            log(f"Emailed: {subject}")

    if not args.fixture and not args.dry_run:
        stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        changed = False
        for a in matching:
            if a["id"] not in state["seen"]:
                state["seen"][a["id"]] = stamp
                changed = True
        if changed or not os.path.exists(STATE_FILE):
            save_state(STATE_FILE, state, now)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print the email instead of sending, and leave state alone")
    ap.add_argument("--test-email", action="store_true", help="send a sample email to check the Gmail setup")
    ap.add_argument("--source", choices=["all", "api", "cap"], default="all")
    ap.add_argument("--fixture", nargs="+", help="saved api.weather.gov JSON or CAP XML files to scan instead of the live feeds")
    ap.add_argument("--now", help="pretend the current time is this ISO time (for testing)")
    ap.add_argument("--html-out", help="with --dry-run, also write the HTML email to this file")
    args = ap.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
