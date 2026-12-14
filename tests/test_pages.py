"""Offline regression checks for the all-market reports."""

import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from build_site import ARCHIVES, build
from collect_market import collect, market_months, months_to_fetch
from fetch_buyback import BuybackItem, fetch_market_window
from parse_buyback_pdf import BuybackDetail
from report_dates import month_windows, periods, resolve_window


class DateTests(unittest.TestCase):
    def test_inclusive_presets(self):
        end = date(2026, 12, 14)
        preset = periods(end)
        self.assertEqual(preset["ytd"], (date(2026, 1, 1), end))
        self.assertEqual(preset["yesterday"], (date(2026, 12, 13),) * 2)
        self.assertEqual(preset["1w"], (date(2026, 12, 8), end))
        self.assertEqual(preset["30d"], (date(2026, 11, 15), end))
        self.assertEqual(preset["6m"], (date(2026, 6, 14), end))
        self.assertEqual(preset["3y"], (date(2023, 12, 14), end))
        self.assertEqual(preset["5y"], (date(2021, 12, 14), end))
        self.assertEqual(resolve_window(end, days=1), (end, end))
        self.assertEqual(resolve_window(end, days=30), preset["30d"])
        self.assertEqual(resolve_window(end), preset["ytd"])
        self.assertEqual(resolve_window(end, period="yesterday"), preset["yesterday"])
        with self.assertRaises(ValueError):
            resolve_window(end, days=0)
        with self.assertRaises(ValueError):
            resolve_window(end, start=date(2027, 1, 1))

    def test_year_and_leap_boundaries(self):
        self.assertEqual(periods(date(2026, 1, 1))["yesterday"][0], date(2025, 12, 31))
        self.assertEqual(periods(date(2024, 2, 29))["5y"][0], date(2019, 2, 28))
        self.assertEqual(periods(date(2024, 8, 31))["6m"][0], date(2024, 2, 29))
        windows = list(month_windows(date(2024, 1, 31), date(2024, 3, 1)))
        self.assertEqual(windows[1], (date(2024, 2, 1), date(2024, 2, 29)))
        with patch("fetch_buyback.fetch_buyback_all", return_value=[]) as fetch:
            fetch_market_window(date(2024, 1, 31), date(2024, 3, 1))
            self.assertEqual([call.args for call in fetch.call_args_list],
                             [("20240131", "20240131"), ("20240201", "20240229"), ("20240301", "20240301")])


class BuildTests(unittest.TestCase):
    def test_publish_and_trade_dates_differ(self):
        today = date(2026, 1, 3)
        months = market_months(today)
        self.assertEqual((len(months), months[0], months[-1]), (61, "2026-01", "2021-01"))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for m in months:
                (root / f"{m}.json").write_text('{"filings":[],"details":{}}')
            self.assertEqual(months_to_fetch(today, root), ["2026-01", "2025-12"])
            url = "https://www1.hkexnews.hk/test.pdf"
            filing = BuybackItem("00700", "Example", "Report", "02/01/2026 19:17", url, "10")
            trade = BuybackDetail(trade_date=date(2025, 12, 31), shares=42, source_url=url)
            with patch("fetch_buyback.fetch_buyback_all", return_value=[filing]), \
                    patch("generate_detail_html.parse_items_to_details", return_value=[trade]) as parse:
                collect("2026-01", today, root)
                collect("2026-01", today, root)
                parse.assert_called_once()
            site = root / "site"
            daily = root / "daily.json"
            daily.write_text(json.dumps({
                "https://www3.hkexnews.hk/reports/sharerepur/documents/SRRPT20260102.xls":
                [["00700", "2025-12-31", 42, "HKD", 100, "Example", "ORD"]]
            }))
            build(datetime(2026, 1, 3, 7), root, site, daily)
            def rows(name):
                return json.loads((site / "data" / (name + ".json")).read_text())
            self.assertEqual(rows("announcements-2026")[0][0], "2026-01-02 19:17")
            self.assertEqual(rows("details-2025")[0][0], "2025-12-31")
            self.assertEqual(rows("details-2026"), [])
            for f in ARCHIVES:
                self.assertEqual((site / f).read_bytes(), (Path("docs") / f).read_bytes())
            self.assertEqual({f.name for f in site.iterdir()},
                             {*ARCHIVES, "index.html", "announcements.html", "details.html", "insights.html",
                              "report.css", "report.js", "data"})

    def test_incomplete_download_does_not_publish(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with self.assertRaises(FileNotFoundError):
                build(datetime(2026, 1, 1), root, root / "site")
            self.assertFalse((root / "site").exists())


if __name__ == "__main__":
    unittest.main()
