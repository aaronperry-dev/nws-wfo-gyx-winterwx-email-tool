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

    def test_gyx_winter_other_zone_rejected(self):
        a = scanner.normalize_api(as_gyx(live()["winter_storm_warning_other_office"], zones=("MEZ018", "MEZ019")), "t")
        self.assertFalse(scanner.wanted(a))

    def test_gyx_high_wind_cap_rejected(self):
        self.assertFalse(scanner.wanted(cap("gyx_high_wind_warning_cap.xml")))

    def test_snow_squall_polygon(self):
        self.assertTrue(scanner.wanted(cap("sample_snow_squall_fryeburg.xml")))
        self.assertFalse(scanner.wanted(cap("sample_snow_squall_elsewhere.xml")))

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

    def test_subject_with_several_changes(self):
        a = cap("sample_winter_storm_warning.xml")
        sq = cap("sample_snow_squall_fryeburg.xml")
        subject, _, _ = scanner.build_email([sq, a])
        self.assertEqual(subject, "Snow Squall Warning issued for Fryeburg, plus 1 more change")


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
