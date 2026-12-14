"""
Generate an HKEX buyback HTML report for the *entire market* in one shot.

Unlike ``generate_html.py`` (which iterates tickers from ``tickers.txt``),
this script issues a single HKEX servlet query with ``stockId=-1`` — the
servlet returns every buyback filing from every listed company in the
requested date window. We then group by stock code and render the same
digest table.

CLI (mirrors generate_detail_html.py):
    # Default window: YTD (本年 1/1 → today)
    python3 generate_all_html.py
    # Explicit date window
    python3 generate_all_html.py --start 2026-01-01 --end 2026-04-11
    # Rolling N-day window (overrides --start when supplied)
    python3 generate_all_html.py --days 30
    python3 generate_all_html.py --start 2026-01-01 -o custom.html
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, date, timedelta
from pathlib import Path

from fetch_buyback import fetch_buyback_all, group_by_stock
from send_email import build_email_html

# ---------------------------- Config ----------------------------
OUTPUT_DIR = Path.home() / "HK_Reports" / "hkex-buyback-monitor"


def _parse_date(s: str) -> date:
    """Accept YYYY-MM-DD, YYYY/MM/DD, or YYYYMMDD."""
    s = s.strip().replace("/", "-")
    if "-" not in s and len(s) == 8:
        s = f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return datetime.strptime(s, "%Y-%m-%d").date()


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="generate_all_html.py",
        description="HKEX full-market buyback digest report",
    )
    p.add_argument("--start", type=_parse_date,
                   help="Start date (YYYY-MM-DD). Default: Jan 1 of current year.")
    p.add_argument("--end", type=_parse_date,
                   help="End date (YYYY-MM-DD). Default: today.")
    p.add_argument("--days", type=int,
                   help="Rolling window in days ending at --end. "
                        "Overrides --start when supplied.")
    p.add_argument("-o", "--output", type=Path,
                   help="Output HTML path. Default: "
                        "output/hkex_buyback_all_<start>_<end>.html")
    return p


def main() -> int:
    args = _build_arg_parser().parse_args()

    today = datetime.now().date()
    end = args.end or today
    if args.days is not None:
        start = end - timedelta(days=args.days)
    elif args.start is not None:
        start = args.start
    else:
        # Default: YTD from 1 Jan of current year
        start = date(today.year, 1, 1)

    if start > end:
        print(f"[error] start {start} is after end {end}", file=sys.stderr)
        return 2

    start_s = start.strftime("%Y%m%d")
    # +1 day so HKEX covers filings on the end day itself
    end_s = (end + timedelta(days=1)).strftime("%Y%m%d")

    print(
        f"[buyback-all] window {start.isoformat()} → {end.isoformat()}, full market"
    )

    items = fetch_buyback_all(start_s, end_s)
    results = group_by_stock(items)
    print(f"[buyback-all] fetched {len(items)} filings across {len(results)} stocks")

    html_body, kept = build_email_html(
        results, start.isoformat(), end.isoformat()
    )

    out = args.output
    if out is None:
        out = OUTPUT_DIR / (
            f"hkex_buyback_all_{start.strftime('%Y%m%d')}_"
            f"{end.strftime('%Y%m%d')}.html"
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_body, encoding="utf-8")
    print(f"[buyback-all] wrote {kept} filings → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
