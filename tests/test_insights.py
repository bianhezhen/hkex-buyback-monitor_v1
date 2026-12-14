"""Check market statistics independently of the live feed."""

from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from insights import analyze


class InsightsTests(unittest.TestCase):
    def test_duplicate_trade_currency_pause_and_window_rules(self):
        today = date(2026, 12, 14)
        source = "https://www3.hkexnews.hk/reports/sharerepur/documents/SRRPT20261214.xls"
        rows, details = [], {}
        def add(code, offsets, shares=1000, currency="HKD"):
            for offset in offsets:
                day = (today - timedelta(days=offset)).isoformat()
                rows.append([code, day, shares, currency, 2000, code, "ORD"])
                details[f"https://www1.hkexnews.hk/{code}-{day}.pdf"] = {
                    "trade_date": day, "stock_code": code, "method": "於本交易所進行",
                    "issued_shares_opening": 1_000_000, "ytd_pct": 99,
                }

        add("00001", [1, 2, 3, 4, 8, 9, 15, 16, 22, 23])
        rows.append(rows[-1])  # duplicated entry
        add("00002", [7, 8, 9, 10])
        add("00003", [90], shares=10)
        add("00004", [3, 75], currency="USD")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "2026-12.json").write_text(json.dumps({"filings": [], "details": details}))
            result = analyze({source: rows}, folder, today)
        companies = {c["code"]: c for c in result["companies"]}
        self.assertEqual(companies["00001"]["ratio"], 1.0)
        self.assertIn("large", companies["00001"]["signals"])
        self.assertIn("steady", companies["00001"]["signals"])
        self.assertIn("pause", companies["00002"]["signals"])
        self.assertIn("small", companies["00003"]["signals"])
        self.assertIn("start", companies["00004"]["signals"])
        self.assertEqual(result["stats"]["w"]["hkd"], 8000)
        self.assertEqual(result["stats"]["w"]["dates"], 4)
        self.assertEqual(result["stats"]["w"]["other"], 1)
