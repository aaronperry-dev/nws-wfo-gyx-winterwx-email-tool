"""Offline tests for scanner.py. Run with: python3 -m unittest discover -s tests"""

import copy
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import scanner  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
NOW = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)


def cap(name):
    with open(os.path.join(FIX, name), "rb") as fh:
        return scanner.normalize_cap(fh.read())


def live():
    with open(os.path.join(FIX, "live_samples_2026-12-14.json")) as fh:
        return json.load(fh)


def as_gyx(feature, zones=("MEZ012",)):
    """Re-label a real alert from another office as a GYX alert for the given zones."""
    f = copy.deepcopy(feature)
    p = f["properties"]
    office = p["parameters"]["VTEC"][0].split(".")[2]
    p["parameters"]["VTEC"] = [v.replace(office, "KGYX") for v in p["parameters"]["VTEC"]]
    p["parameters"]["AWIPSidentifier"] = ["WSWGYX"]
    p["senderName"] = "NWS Gray ME"
    p["geocode"]["UGC"] = list(zones)
    p["sent"] = "2026-12-15T04:00:00-05:00"
    p["id"] = p["id"] + ".gyxtest"
    return f


class FilterTests(unittest.TestCase):
    def test_sample_wsw_matches(self):
        a = cap("sample_winter_storm_warning.xml")
        self.assertTrue(scanner.wanted(a))
        self.assertEqual(scanner.primary_action(a), "NEW")

    def test_live_wsw_relabelled_matches(self):
        a = scanner.normalize_api(as_gyx(live()["winter_storm_warning_other_office"]), "t")
        self.assertTrue(scanner.wanted(a))
        self.assertEqual(scanner.primary_action(a), "CON")

    def test_live_watch_county_code_matches(self):
        a = scanner.normalize_api(as_gyx(live()["winter_storm_watch_other_office"], zones=("MEC017",)), "t")
        self.assertTrue(scanner.wanted(a))

    def test_other_office_rejected(self):
        for key in ("winter_storm_warning_other_office", "caribou_wwa_cancel"):
            a = scanner.normalize_api(live()[key], "t")
            self.assertFalse(scanner.wanted(a), key)

    def test_gyx_wind_advisory_rejected(self):
        a = scanner.normalize_api(live()["gyx_wind_advisory"], "t")
        self.assertFalse(scanner.wanted(a))

    def test_gyx_winter_outside_the_area_rejected(self):
        # Kennebec, Lincoln and northern Coos are outside the watched area
        a = scanner.normalize_api(as_gyx(live()["winter_storm_warning_other_office"], zones=("MEZ021", "MEZ026", "NHZ001")), "t")
        self.assertFalse(scanner.wanted(a))

    def test_gyx_winter_elsewhere_in_the_area_matches(self):
        for zones in (("MEZ018", "MEZ023"), ("NHZ008",), ("MEZ007",), ("NHZ014",)):
            a = scanner.normalize_api(as_gyx(live()["winter_storm_warning_other_office"], zones=zones), "t")
            self.assertTrue(scanner.wanted(a), zones)
            self.assertFalse(scanner.covers_home(a), zones)

    def test_default_area(self):
        self.assertIn("MEZ012", scanner.ZONES)
        self.assertIn("NHZ012", scanner.ZONES)
        self.assertNotIn("NHZ001", scanner.ZONES)
        self.assertNotIn("NHZ002", scanner.ZONES)
        self.assertIn("NH", scanner.STATE_AREA)

    def test_gyx_high_wind_cap_rejected(self):
        self.assertFalse(scanner.wanted(cap("gyx_high_wind_warning_cap.xml")))

    def test_snow_squall_polygon(self):
        self.assertTrue(scanner.wanted(cap("sample_snow_squall_fryeburg.xml")))
        self.assertTrue(scanner.covers_home(cap("sample_snow_squall_fryeburg.xml")))
        # a squall elsewhere in Oxford County is in the watched area, but not over Fryeburg
        away = cap("sample_snow_squall_elsewhere.xml")
        self.assertTrue(scanner.wanted(away))
        self.assertFalse(scanner.covers_home(away))
        away["ugc"] = ["MEC011"]   # Kennebec County, outside the watched area
        self.assertFalse(scanner.wanted(away))

    def test_cancel_relabelled_matches(self):
        a = scanner.normalize_api(as_gyx(live()["caribou_wwa_cancel"]), "t")
        self.assertTrue(scanner.wanted(a))
        self.assertEqual(scanner.primary_action(a), "CAN")
        self.assertIn("cancelled", scanner.event_title(a))

    def test_test_and_exercise_messages_rejected(self):
        a = cap("sample_winter_storm_warning.xml")
        a["status"] = "Test"
        self.assertFalse(scanner.wanted(a))


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.wsw = cap("sample_winter_storm_warning.xml")

    def test_new_alert_is_sent_once(self):
        fresh, matching = scanner.select_new([self.wsw, self.wsw], {"seen": {}}, NOW)
        self.assertEqual(len(fresh), 1)
        state = {"seen": {a["id"]: "2026-12-15T10:00:00Z" for a in matching}}
        fresh, _ = scanner.select_new([self.wsw], state, NOW)
        self.assertEqual(fresh, [])

    def test_old_message_not_sent(self):
        later = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
        fresh, _ = scanner.select_new([self.wsw], {"seen": {}}, later)
        self.assertEqual(fresh, [])

    def test_first_run_sends_only_alerts_in_effect(self):
        cancel = scanner.normalize_api(as_gyx(live()["caribou_wwa_cancel"]), "t")
        fresh, matching = scanner.select_new([self.wsw, cancel], None, NOW)
        self.assertEqual([a["id"] for a in fresh], [self.wsw["id"]])
        self.assertEqual(len(matching), 2)

    def test_skip_actions(self):
        con = scanner.normalize_api(as_gyx(live()["winter_storm_warning_other_office"]), "t")
        with mock.patch.object(scanner, "SKIP_ACTIONS", {"CON"}):
            fresh, _ = scanner.select_new([con], {"seen": {}}, NOW)
        self.assertEqual(fresh, [])


class EmailTests(unittest.TestCase):
    def test_email_content(self):
        a = cap("sample_winter_storm_warning.xml")
        subject, text, body = scanner.build_email([a])
        self.assertEqual(subject, "Winter Storm Warning issued for Fryeburg")
        self.assertIn("Winter Storm Warning in effect from 7 PM this evening to 1 PM EST Wednesday", text)
        self.assertIn("Begins: Tue Dec 15, 7:00 PM EST", text)
        self.assertIn("Ends: Wed Dec 16, 1:00 PM EST", text)
        self.assertIn("What: Heavy snow.", text)
        self.assertIn("#FF69B4", body)
        self.assertNotIn(" / ", text)
        self.assertIn("Fryeburg is in this alert.", text)

    def test_subject_names_the_areas_when_fryeburg_is_left_out(self):
        a = scanner.normalize_api(as_gyx(live()["winter_storm_warning_other_office"], zones=("MEZ023", "MEZ024", "NHZ014")), "t")
        subject, text, _ = scanner.build_email([a])
        self.assertTrue(subject.endswith("for Coastal York, Coastal Cumberland and 1 more"), subject)
        self.assertIn("Fryeburg is not in this alert. It covers Coastal York, Coastal Cumberland, Coastal Rockingham.", text)

    def test_pillow_check(self):
        import subprocess
        import sys as _sys
        import alert_map
        self.assertEqual(alert_map.ensure_pillow(), "")
        with mock.patch.dict(_sys.modules, {"PIL": None, "PIL.Image": None}):
            with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "", "AUTO_INSTALL_PILLOW": ""}):
                self.assertIn("isn't installed", alert_map.ensure_pillow())
            failed = subprocess.CompletedProcess([], 1, "", "ERROR: no network")
            with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
                    mock.patch.object(alert_map, "_pillow_tried", False), \
                    mock.patch("subprocess.run", return_value=failed) as run:
                self.assertIn("pip failed (ERROR: no network)", alert_map.ensure_pillow())
                self.assertIn("pillow>=10.1", run.call_args[0][0])

    def test_test_email_says_why_a_map_is_missing(self):
        a = cap("sample_winter_storm_warning.xml")
        with mock.patch.object(scanner, "alert_map", None), mock.patch.object(scanner, "ALERT_MAP_ERROR", "alert_map.py didn't load (missing)"):
            maps = scanner.make_maps([a], allow_network=False)
        self.assertEqual(maps, {})
        self.assertIn("didn't load", scanner.MAP_PROBLEM)
        with mock.patch.object(scanner.alert_map, "_load_basemap", side_effect=OSError("no basemap")):
            maps = scanner.make_maps([a], allow_network=False)
        self.assertEqual(maps, {})
        self.assertIn("no basemap", scanner.MAP_PROBLEM)

    def test_subject_with_several_changes(self):
        a = cap("sample_winter_storm_warning.xml")
        sq = cap("sample_snow_squall_fryeburg.xml")
        subject, _, _ = scanner.build_email([sq, a])
        self.assertEqual(subject, "Snow Squall Warning issued for Fryeburg, plus 1 more change")


class ColorTests(unittest.TestCase):
    # Values from https://www.weather.gov/help-map, 2026-12-14.
    HELP_MAP = {
        "Blizzard Warning": "#FF4500", "Snow Squall Warning": "#C71585", "Ice Storm Warning": "#8B008B",
        "Winter Storm Warning": "#FF69B4", "Lake Effect Snow Warning": "#008B8B",
        "Extreme Cold Warning": "#0000FF", "Winter Weather Advisory": "#7B68EE",
        "Cold Weather Advisory": "#AFEEEE", "Winter Storm Watch": "#4682B4", "Extreme Cold Watch": "#5F9EA0",
    }

    def test_colors_match_nws_help_map(self):
        for event, hex_color in self.HELP_MAP.items():
            self.assertEqual(scanner.NWS_HAZARD_COLORS[event][1], hex_color, event)

    def test_every_watched_event_has_a_color(self):
        self.assertEqual(scanner.WINTER_EVENTS - set(scanner.NWS_HAZARD_COLORS), set())

    def test_text_is_readable_on_every_color(self):
        for event, (_, hex_color, _) in scanner.NWS_HAZARD_COLORS.items():
            fg = scanner.text_color_for(hex_color)
            lb, lf = scanner._luminance(hex_color), scanner._luminance(fg)
            ratio = (max(lb, lf) + 0.05) / (min(lb, lf) + 0.05)
            self.assertGreaterEqual(ratio, 4.5, event)

    def test_band_uses_bgcolor_attribute_and_font_color(self):
        _, _, body = scanner.build_email([cap("sample_winter_storm_warning.xml")])
        self.assertIn('bgcolor="#FF69B4"', body)
        self.assertIn('<font color="#000000"', body)

    def test_cancel_uses_neutral_band_with_product_swatch(self):
        a = scanner.normalize_api(as_gyx(live()["caribou_wwa_cancel"]), "t")
        _, _, body = scanner.build_email([a])
        self.assertIn('bgcolor="#9E9E9E"', body)
        self.assertIn('bgcolor="#7B68EE"', body)


class MapTests(unittest.TestCase):
    def test_zone_alert_gets_a_map(self):
        a = cap("sample_winter_storm_warning.xml")
        maps = scanner.make_maps([a], allow_network=False)
        cid, png = maps[a["id"]]
        self.assertTrue(png.startswith(b"\x89PNG"))
        from PIL import Image
        from io import BytesIO
        self.assertEqual(Image.open(BytesIO(png)).size, (640, 480))
        _, _, body = scanner.build_email([a], maps={a["id"]: cid})
        self.assertIn(f'src="cid:{cid}"', body)

    def test_polygon_alert_uses_its_polygon(self):
        import alert_map
        rings, kind = alert_map.alert_shapes(cap("sample_snow_squall_fryeburg.xml"), "test", allow_network=False)
        self.assertEqual(kind, "polygon")
        self.assertEqual(len(rings), 1)

    def test_zone_alert_uses_zone_outlines(self):
        import alert_map
        rings, kind = alert_map.alert_shapes(cap("sample_winter_storm_warning.xml"), "test", allow_network=False)
        self.assertEqual(kind, "zones")
        self.assertGreaterEqual(len(rings), 3)

    def test_unknown_area_offline_has_no_map(self):
        a = cap("sample_winter_storm_warning.xml")
        a["ugc"] = ["XXZ999"]
        self.assertEqual(scanner.make_maps([a], allow_network=False), {})

    def test_map_failure_still_builds_the_email(self):
        a = cap("sample_winter_storm_warning.xml")
        with mock.patch.object(scanner.alert_map, "render_alert_map", side_effect=RuntimeError("boom")):
            maps = scanner.make_maps([a], allow_network=False)
        self.assertEqual(maps, {})
        _, _, body = scanner.build_email([a], maps={})
        self.assertNotIn("cid:", body)

    def test_town_labels_never_overlap_and_fryeburg_always_shows(self):
        import alert_map
        def apart(a, b):
            return a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]
        for name in ("sample_winter_storm_warning.xml", "sample_snow_squall_fryeburg.xml", "sample_snow_squall_elsewhere.xml"):
            a = cap(name)
            self.assertTrue(scanner.make_maps([a], allow_network=False), name)
            labels = alert_map.LAST_LABELS
            self.assertEqual(labels[0][0], "Fryeburg", name)
            self.assertGreaterEqual(len(labels), 10, name)
            towns = [n for n, _ in labels[1:] if not n.startswith(("I-", "SR-"))]
            self.assertLessEqual(len(towns), alert_map.MAX_TOWN_LABELS, name)
            for i, (n1, b1) in enumerate(labels):
                self.assertGreaterEqual(b1[0], 0, n1)
                for box in alert_map.LAST_RESERVED:
                    self.assertTrue(apart(b1, box), f"{name}: {n1} overlaps the legend or credit")
                self.assertGreaterEqual(b1[1], 0, n1)
                for n2, b2 in labels[i + 1:]:
                    self.assertTrue(apart(b1, b2), f"{name}: {n1} overlaps {n2}")

    def test_state_route_shields_show_and_stay_within_the_cap(self):
        import alert_map
        a = cap("sample_winter_storm_warning.xml")
        self.assertTrue(scanner.make_maps([a], allow_network=False))
        state = [n for n, _ in alert_map.LAST_LABELS if n.startswith("SR-")]
        self.assertGreaterEqual(len(state), 1)
        self.assertLessEqual(len(state), alert_map.MAX_STATE_SHIELDS)
        self.assertEqual(len(state), len(set(state)))
        icon = alert_map.state_route_shield("113", 36)
        self.assertEqual(icon.mode, "RGBA")
        self.assertGreater(icon.width, icon.height)

    def test_borders_run_across_lakes_and_water(self):
        import alert_map
        borders = alert_map._load_borders()
        self.assertTrue(borders.get("state"))
        self.assertTrue(borders.get("international"))
        terrain, meta = alert_map._load_terrain()
        wet = 0
        for line in borders["state"]:
            for a, b in zip(line, line[1:]):
                if alert_map._is_water(terrain, meta, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2):
                    wet += 1
        self.assertGreater(wet, 0)      # e.g. New York - Vermont down Lake Champlain

    def test_map_shows_issued_start_and_end_times(self):
        import alert_map
        a = cap("sample_winter_storm_warning.xml")
        self.assertTrue(scanner.make_maps([a], allow_network=False))
        rows = dict(alert_map.LAST_TIMES)
        self.assertEqual(list(rows), ["Issued", "Starts", "Ends"])
        for v in rows.values():
            self.assertRegex(v, r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d{1,2}/\d{1,2} \d{1,2}:\d{2} (AM|PM) (EST|EDT)$")
        self.assertEqual(rows["Issued"], scanner.map_time(a["sent"]))
        self.assertEqual(rows["Ends"], scanner.map_time(a.get("ends") or a["expires"]))

    def test_cancelled_map_shows_issued_time_and_status(self):
        import alert_map
        a = scanner.normalize_api(as_gyx(live()["caribou_wwa_cancel"]), "t")
        self.assertTrue(scanner.make_maps([a], allow_network=False))
        rows = dict(alert_map.LAST_TIMES)
        self.assertEqual(rows["Status"], "Cancelled")
        self.assertIn("Issued", rows)
        self.assertNotIn("Starts", rows)

    def test_map_time_format(self):
        self.assertEqual(scanner.map_time("2026-12-15T21:00:00Z"), "Tue 12/15 4:00 PM EST")
        self.assertEqual(scanner.map_time("2026-07-04T16:30:00Z"), "Sat 7/4 12:30 PM EDT")
        self.assertEqual(scanner.map_time(None), "")

    def test_terrain_basemap_has_water_and_land(self):
        import alert_map
        img, meta = alert_map._load_terrain()
        self.assertIsNotNone(img)
        self.assertTrue(alert_map._is_water(img, meta, -69.5, 43.4))       # Gulf of Maine
        self.assertTrue(alert_map._is_water(img, meta, -70.57, 43.85))     # Sebago Lake
        self.assertFalse(alert_map._is_water(img, meta, -71.303, 44.271))  # Mount Washington
        self.assertFalse(alert_map._is_water(img, meta, -70.98, 44.02))    # Fryeburg
        routes = {r["route"] for r in alert_map._load_roads() if r.get("kind", "interstate") == "interstate"}
        self.assertTrue({"93", "95", "295"} <= routes)
        state = {r["route"] for r in alert_map._load_roads() if r.get("kind") == "state"}
        self.assertTrue({"16", "113", "302"} & state or {"16", "25"} <= state)

    def test_credit_is_only_the_site(self):
        import alert_map
        self.assertTrue(scanner.make_maps([cap("sample_winter_storm_warning.xml")], allow_network=False))
        self.assertEqual(alert_map.LAST_CREDIT[-1], "aaronperry-dev.github.io")
        text = " ".join(alert_map.LAST_CREDIT)
        self.assertEqual(alert_map.LAST_CREDIT, ["aaronperry-dev.github.io"])
        self.assertNotIn("3DEP", text)
        self.assertNotIn("Alert zones", text)

    def test_town_list_is_ranked(self):
        import alert_map
        towns = alert_map._load_towns()
        names = {t["name"] for t in towns}
        for must in ("Portland", "North Conway", "Bridgton", "Mt Washington"):
            self.assertIn(must, names)
        self.assertTrue(all(t["rank"] in (1, 2, 3) for t in towns))

    def test_maps_can_be_turned_off(self):
        with mock.patch.object(scanner, "MAPS", False):
            self.assertEqual(scanner.make_maps([cap("sample_winter_storm_warning.xml")], allow_network=False), {})

    def test_message_embeds_map_inline(self):
        a = cap("sample_winter_storm_warning.xml")
        maps = scanner.make_maps([a], allow_network=False)
        subject, text, body = scanner.build_email([a], maps={k: v[0] for k, v in maps.items()})
        env = {"GMAIL_ADDRESS": "sender@example.com", "GMAIL_APP_PASSWORD": "x", "ALERT_RECIPIENT": "to@example.com"}
        with mock.patch.dict(os.environ, env):
            msg = scanner.build_message(subject, text, body, list(maps.values()))
        images = [p for p in msg.walk() if p.get_content_type() == "image/png"]
        self.assertEqual(len(images), 1)
        cid = images[0]["Content-ID"].strip("<>")
        html_part = next(p for p in msg.walk() if p.get_content_type() == "text/html")
        self.assertIn(f"cid:{cid}", html_part.get_content())
        self.assertEqual(images[0].get_content_disposition(), "inline")


class RunTests(unittest.TestCase):
    """Whole run with the network and Gmail mocked out."""

    def test_run_sends_then_stays_quiet_and_retries_after_send_failure(self):
        wsw = cap("sample_winter_storm_warning.xml")
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "state.json")
            with open(state_path, "w") as fh:
                json.dump({"seen": {}}, fh)
            args = scanner.argparse.Namespace(dry_run=False, test_email=False, source="all", fixture=None,
                                              now="2026-12-15T10:00:00Z", html_out=None)
            with mock.patch.object(scanner, "STATE_FILE", state_path), \
                 mock.patch.object(scanner, "fetch_api", return_value=[wsw]), \
                 mock.patch.object(scanner, "fetch_cap", return_value=[wsw]):
                with mock.patch.object(scanner, "send_email", side_effect=RuntimeError("smtp down")):
                    with self.assertRaises(RuntimeError):
                        scanner.run(args)
                with open(state_path) as fh:
                    self.assertEqual(json.load(fh)["seen"], {})
                with mock.patch.object(scanner, "send_email") as send:
                    self.assertEqual(scanner.run(args), 0)
                    self.assertEqual(send.call_count, 1)
                with mock.patch.object(scanner, "send_email") as send:
                    self.assertEqual(scanner.run(args), 0)
                    self.assertEqual(send.call_count, 0)

    def test_all_sources_failing_returns_error(self):
        args = scanner.argparse.Namespace(dry_run=True, test_email=False, source="all", fixture=None,
                                          now=None, html_out=None)
        with mock.patch.object(scanner, "fetch_api", side_effect=RuntimeError("x")), \
             mock.patch.object(scanner, "fetch_cap", side_effect=RuntimeError("y")):
            self.assertEqual(scanner.run(args), 2)


if __name__ == "__main__":
    unittest.main()
