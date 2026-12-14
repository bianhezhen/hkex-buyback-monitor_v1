"""
Generate an HKEX buyback HTML report and write to local file instead of
sending an email.

Mirrors ``run_latest.py`` but with no SMTP side effects. Useful for terminal
runs, previewing the digest before emailing, or archiving daily snapshots
to disk.

CLI:
    # Default window: YTD (本年 1/1 → today), all tickers from tickers.txt
    python3 generate_html.py
    # Explicit date window
    python3 generate_html.py --start 2026-01-01 --end 2026-04-11
    python3 generate_html.py --start 2026-03-01 00700
    # Rolling N-day window (overrides default YTD)
    python3 generate_html.py --days 30
    python3 generate_html.py --days 30 00700 09988
    python3 generate_html.py --start 2026-01-01 -o custom.html
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from fetch_buyback import fetch_buyback_for_tickers
from run_latest import load_tickers
from send_email import build_email_html

OUTPUT_DIR = Path.home() / "HK_Reports" / "hkex-buyback-monitor"


def _parse_date(s: str) -> date:
    """Accept YYYY-MM-DD, YYYY/MM/DD, or YYYYMMDD."""
    s = s.strip().replace("/", "-")
    if "-" not in s and len(s) == 8:
        s = f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return datetime.strptime(s, "%Y-%m-%d").date()


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="generate_html.py",
        description="HKEX buyback summary report (HTML output only)",
    )
    p.add_argument("--start", type=_parse_date,
                   help="Start date (YYYY-MM-DD). Default: Jan 1 of current year.")
    p.add_argument("--end", type=_parse_date,
                   help="End date (YYYY-MM-DD). Default: today.")
    p.add_argument("--days", type=int,
                   help="Rolling window in days ending at --end. "
                        "Overrides --start when supplied.")
    p.add_argument("-o", "--output", type=Path,
                   help="Output HTML path. Default: output/hkex_buyback_<start>_<end>.html")
    p.add_argument("tickers", nargs="*",
                   help="HK stock codes to include. Default: load from tickers.txt.")
    return p


def generate_html_report(
    tickers: list[str],
    start: date,
    end: date,
    output_path: Path,
) -> int:
    start_s = start.strftime("%Y%m%d")
    end_s = (end + timedelta(days=1)).strftime("%Y%m%d")

    print(
        f"[buyback-html] window {start.isoformat()} → {end.isoformat()} "
        f"({len(tickers)} tickers)"
    )

    results = fetch_buyback_for_tickers(tickers, start_s, end_s)
    total = sum(len(v) for v in results.values())
    print(f"[buyback-html] fetched {total} filings")

    html_body, kept = build_email_html(
        results, start.isoformat(), end.isoformat()
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_body, encoding="utf-8")
    print(f"[buyback-html] wrote {kept} filings → {output_path}")
    return kept


def main() -> int:
    args = _build_arg_parser().parse_args()

    today = datetime.now().date()
    end = args.end or today
    if args.days is not None:
        start = end - timedelta(days=args.days)
    elif args.start is not None:
        start = args.start
    else:
        start = date(today.year, 1, 1)

    if start > end:
        print(f"[error] start {start} is after end {end}", file=sys.stderr)
        return 2

    tickers = args.tickers or load_tickers()
    out = args.output

    if out is None:
        out = OUTPUT_DIR / (
            f"hkex_buyback_{start.strftime('%Y%m%d')}_"
            f"{end.strftime('%Y%m%d')}.html"
        )

    generate_html_report(tickers, start, end, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
