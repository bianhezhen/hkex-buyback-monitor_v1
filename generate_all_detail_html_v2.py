"""
Full-market detail buyback report (v2) — per-ticker mode.

Unlike ``generate_all_detail_html.py`` (which uses a single ``stockId=-1``
query that can hit HKEX's rowRange truncation), this script reads
``all_tickers.txt`` and queries each ticker individually via
``fetch_buyback_for_tickers``. No truncation risk regardless of how many
filings exist — each per-stock query comfortably fits within the 2000-row
default.

Trade-off: more HTTP requests (~2× ticker count: 1 stockId lookup + 1
buyback query per ticker), but the shared Client + RateLimiter keeps it
efficient (2400 tickers ≈ 8 min at 10 rps).

CLI:
    # Default: YTD (本年 1/1 → today), all tickers from all_tickers.txt
    python3 generate_all_detail_html_v2.py
    # Explicit date window
    python3 generate_all_detail_html_v2.py --start 2026-03-01 --end 2026-04-11
    # Rolling N-day window
    python3 generate_all_detail_html_v2.py --days 30
    # Custom output
    python3 generate_all_detail_html_v2.py -o custom.html
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, date, timedelta
from pathlib import Path

from fetch_buyback import (
    fetch_buyback_for_tickers,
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
ALL_TICKERS_FILE = ROOT / "all_tickers.txt"


# ── ticker loader ─────────────────────────────────────────────────
def _load_all_tickers() -> list[str]:
    """Load all_tickers.txt as a list of normalised codes."""
    if not ALL_TICKERS_FILE.exists():
        raise FileNotFoundError(
            f"all_tickers.txt not found: {ALL_TICKERS_FILE}. "
            "Create it with one HK code per line."
        )
    out: list[str] = []
    for line in ALL_TICKERS_FILE.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        s = s.split("#", 1)[0].strip()
        if not s:
            continue
        out.append(normalize_stock_code(s.split()[0]))
    if not out:
        raise ValueError("all_tickers.txt is empty — no tickers to process.")
    return out


# ── CLI ───────────────────────────────────────────────────────────
def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="generate_all_detail_html_v2.py",
        description="Full-market HKEX buyback detail (per-ticker, no truncation risk)",
    )
    p.add_argument("--start", type=_parse_date,
                   help="Start date (YYYY-MM-DD). Default: Jan 1 of current year.")
    p.add_argument("--end", type=_parse_date,
                   help="End date (YYYY-MM-DD). Default: today.")
    p.add_argument("--days", type=int,
                   help="Rolling window in days ending at --end. "
                        "Overrides --start when supplied.")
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

    tickers = _load_all_tickers()
    start_s = start.strftime("%Y%m%d")
    end_s = (end + timedelta(days=1)).strftime("%Y%m%d")

    print(f"[all-detail-v2] window {start.isoformat()} → {end.isoformat()}, "
          f"{len(tickers)} tickers (per-ticker mode)")

    # ── Phase 1: per-ticker announcement list ─────────────────────
    results = fetch_buyback_for_tickers(tickers, start_s, end_s)
    items = [it for lst in results.values() for it in lst]
    stocks_with_filings = sum(1 for lst in results.values() if lst)
    print(f"[all-detail-v2] found {len(items)} filings across "
          f"{stocks_with_filings} stocks (skipped "
          f"{len(tickers) - stocks_with_filings} with no buyback)")

    if not items:
        print("[all-detail-v2] no filings found — nothing to do")
        return 0

    # ── Phase 2: download + parse PDFs ────────────────────────────
    details = parse_items_to_details(items)
    print(f"[all-detail-v2] parsed {len(details)} buyback reports")

    by_stock: dict[str, list[BuybackDetail]] = {}
    for d in details:
        by_stock.setdefault(normalize_stock_code(d.stock_code), []).append(d)

    html_body = render_detail_html(by_stock, start.isoformat(), end.isoformat())

    out = args.output
    if out is None:
        out = OUTPUT_DIR / (
            f"hkex_buyback_all_detail_v2_{start.strftime('%Y%m%d')}_"
            f"{end.strftime('%Y%m%d')}.html"
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_body, encoding="utf-8")
    print(f"[all-detail-v2] wrote → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
