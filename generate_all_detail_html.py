"""
Full-market detail buyback report — uses ``stockId=-1`` to fetch the full
market filing list in ONE request, then downloads + parses every PDF.

Much faster than ``generate_detail_html.py`` (which iterates tickers one by
one): Phase 1 here is a single HTTP call (vs. 2000+), so the bottleneck is
only Phase 2 PDF downloads (proportional to actual filings, not ticker
universe size).

Reads ``filter_tickers.txt`` as a whitelist filter — if a filing's stock code
is NOT in the list, the filing is skipped. Pass ``--no-filter`` to include
every filing from every listed company.

CLI:
    # Default: YTD (本年 1/1 → today), filtered by filter_tickers.txt
    python3 generate_all_detail_html.py
    # Explicit date window
    python3 generate_all_detail_html.py --start 2026-03-01 --end 2026-04-11
    # Rolling N-day window
    python3 generate_all_detail_html.py --days 30
    # No ticker filter (truly ALL listed companies)
    python3 generate_all_detail_html.py --no-filter
    # Custom output
    python3 generate_all_detail_html.py -o custom.html
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, date, timedelta
from pathlib import Path

from fetch_buyback import (
    fetch_buyback_all,
    normalize_stock_code,
)
from generate_detail_html import (
    parse_items_to_details,
    render_detail_html,
    _parse_date,
    OUTPUT_DIR,
)
from parse_buyback_pdf import BuybackDetail

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
FILTER_TICKERS_FILE = ROOT / "filter_tickers.txt"


# ── ticker whitelist ──────────────────────────────────────────────
def _load_all_tickers() -> set[str] | None:
    """Load filter_tickers.txt as a set of normalised codes.

    Returns ``None`` (= no filter, keep everything) if the file is
    absent or empty.
    """
    if not FILTER_TICKERS_FILE.exists():
        return None
    codes: set[str] = set()
    for line in FILTER_TICKERS_FILE.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        s = s.split("#", 1)[0].strip()
        if not s:
            continue
        codes.add(normalize_stock_code(s.split()[0]))
    return codes or None


# ── CLI ───────────────────────────────────────────────────────────
def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="generate_all_detail_html.py",
        description="Full-market HKEX buyback detail report (PDF parsing)",
    )
    p.add_argument("--start", type=_parse_date,
                   help="Start date (YYYY-MM-DD). Default: Jan 1 of current year.")
    p.add_argument("--end", type=_parse_date,
                   help="End date (YYYY-MM-DD). Default: today.")
    p.add_argument("--days", type=int,
                   help="Rolling window in days ending at --end. "
                        "Overrides --start when supplied.")
    p.add_argument("--no-filter", action="store_true",
                   help="Skip filter_tickers.txt filter — include every filing.")
    p.add_argument("-o", "--output", type=Path,
                   help="Output HTML path.")
    return p


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = _build_parser().parse_args()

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

    # ── Phase 1: one-shot all-market filing list ──────────────────
    start_s = start.strftime("%Y%m%d")
    end_s = (end + timedelta(days=1)).strftime("%Y%m%d")

    print(f"[all-detail] window {start.isoformat()} → {end.isoformat()}, "
          "full market (stockId=-1)")
    items = fetch_buyback_all(start_s, end_s)
    print(f"[all-detail] fetched {len(items)} filings")

    # ── Optional whitelist filter ─────────────────────────────────
    if not args.no_filter:
        whitelist = _load_all_tickers()
        if whitelist:
            before = len(items)
            items = [it for it in items if it.stock_code in whitelist]
            print(f"[all-detail] filtered by filter_tickers.txt: "
                  f"{before} → {len(items)} filings "
                  f"({len(whitelist)} codes in whitelist)")
    else:
        print("[all-detail] --no-filter: keeping all filings")

    if not items:
        print("[all-detail] no filings after filter — nothing to do")
        return 0

    # ── Phase 2: download + parse PDFs ────────────────────────────
    details = parse_items_to_details(items)
    print(f"[all-detail] parsed {len(details)} buyback reports")

    by_stock: dict[str, list[BuybackDetail]] = {}
    for d in details:
        by_stock.setdefault(normalize_stock_code(d.stock_code), []).append(d)

    html_body = render_detail_html(by_stock, start.isoformat(), end.isoformat())

    out = args.output
    if out is None:
        out = OUTPUT_DIR / (
            f"hkex_buyback_all_detail_{start.strftime('%Y%m%d')}_"
            f"{end.strftime('%Y%m%d')}.html"
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_body, encoding="utf-8")
    print(f"[all-detail] wrote → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
