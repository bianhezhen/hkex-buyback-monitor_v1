"""
Generate a full-market report using monthly queries to avoid row limits.

CLI:
    # Default window: YTD (本年 1/1 → today)
    python3 generate_all_html.py
    # Explicit date window
    python3 generate_all_html.py --start 2026-01-01 --end 2026-04-11
    # Rolling N-day window
    python3 generate_all_html.py --days 30
    python3 generate_all_html.py --start 2026-01-01 -o custom.html
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, date
from pathlib import Path

from fetch_buyback import fetch_market_window, group_by_stock
from report_dates import periods, resolve_window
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
    window = p.add_mutually_exclusive_group()
    window.add_argument("--period", choices=list(periods(date.today())),
                        help="Quick date range, anchored at --end. Default: ytd.")
    window.add_argument("--start", type=_parse_date,
                   help="Start date (YYYY-MM-DD). Default: Jan 1 of current year.")
    p.add_argument("--end", type=_parse_date,
                   help="End date (YYYY-MM-DD). Default: today.")
    window.add_argument("--days", type=int, help="Number of calendar days including --end.")
    p.add_argument("-o", "--output", type=Path,
                   help="Output HTML path. Default: "
                        "output/hkex_buyback_all_<start>_<end>.html")
    return p


def main() -> int:
    args = _build_arg_parser().parse_args()

    try:
        start, end = resolve_window(args.end or date.today(), period=args.period,
                                    start=args.start, days=args.days)
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2

    print(
        f"[buyback-all] window {start.isoformat()} → {end.isoformat()}, full market"
    )

    items = fetch_market_window(start, end)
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
