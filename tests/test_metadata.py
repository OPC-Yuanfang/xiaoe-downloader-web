import unittest

from webapp.metadata import live_metadata, normalize_datetime


class MetadataTests(unittest.TestCase):
    def test_official_dates_are_normalized_with_beijing_timezone(self):
        expected = "2026-07-07T12:00:00+00:00"
        for value in (1783425600, "1783425600", 1783425600000,
                      "2026-07-07 20:00:00", "2026-07-07T20:00:00+08:00"):
            with self.subTest(value=value):
                self.assertEqual(normalize_datetime(value), expected)

    def test_invalid_and_placeholder_dates_are_ignored(self):
        for value in (None, True, False, "", 0, -1, "0000-00-00 00:00:00", "invalid", {}, float('inf')):
            with self.subTest(value=value):
                self.assertEqual(normalize_datetime(value), "")

    def test_live_room_time_wins_over_other_product_dates(self):
        payload = {"data": {"alive_info": {"zb_start_at": 1783425600,
                                           "pushzb_start_at": "2026-07-08 20:00:00"},
                            "updated_at": "2026-11-17 12:00:00"}}
        self.assertEqual(live_metadata(payload), {"live_started_at": "2026-07-07T12:00:00+00:00"})
        payload["data"]["alive_info"]["zb_start_at"] = 0
        self.assertEqual(live_metadata(payload), {"live_started_at": "2026-07-08T12:00:00+00:00"})
        for value in ({"data": {"start_at": 1783425600}}, {"data": []}, [], None):
            self.assertEqual(live_metadata(value), {})
