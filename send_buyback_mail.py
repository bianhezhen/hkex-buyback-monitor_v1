"""
Monitor HKEX buyback filings for tickers in tickers.txt and send email
notifications only when there are new filings in the window.

Mirrors the pattern of ``hkex-shareholders-equity-change-monitor/send_change_email.py``:
  - default window is latest 1 day
  - only tickers with filings in the window are included
  - if no filings are found, no email is sent (unless --force-send)
  - when filings are found, each ticker's latest-date FF305 PDF is parsed
    and a detail section (see generate_detail_html.py) is appended

Usage:
  python3 send_buyback_mail.py
  python3 send_buyback_mail.py --days 1
  python3 send_buyback_mail.py --days 7
  python3 send_buyback_mail.py --force-send
"""

from __future__ import annotations

import argparse
import re
from datetime import datetime, timedelta

from fetch_buyback import (
    BuybackItem,
    fetch_buyback_for_tickers,
    normalize_stock_code,
)


# HKEX DATE_TIME is "DD/MM/YYYY HH:MM[:SS]" — lex-compare is WRONG
# (e.g. "31/01/2026" > "01/02/2026" but is actually earlier). Parse it.
_DT_RE = re.compile(
    r"(?P<d>\d{1,2})/(?P<m>\d{1,2})/(?P<y>\d{4})(?:\s+(?P<hh>\d{1,2}):(?P<mm>\d{1,2}))?"
)


def _parse_hkex_dt(s: str) -> datetime:
    """Parse HKEX's 'DD/MM/YYYY HH:MM' → datetime. Fallback: datetime.min."""
    if not s:
        return datetime.min
    m = _DT_RE.search(s)
    if not m:
        return datetime.min
    try:
        return datetime(
            int(m.group("y")), int(m.group("m")), int(m.group("d")),
            int(m.group("hh") or 0), int(m.group("mm") or 0),
        )
    except ValueError:
        return datetime.min
from generate_detail_html import (
    DETAIL_CSS,
    parse_items_to_details,
    _render_stock_table,
)
from parse_buyback_pdf import BuybackDetail
from run_latest import load_tickers
from send_email import build_email_html, send_html_email


DEFAULT_DAYS_BACK = 1


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Monitor HKEX buybacks and send email for recent window."
    )
    p.add_argument(
        "--days",
        type=int,
        default=DEFAULT_DAYS_BACK,
        help=f"Rolling window days back. Default: {DEFAULT_DAYS_BACK}.",
    )
    p.add_argument(
        "--force-send",
        action="store_true",
        help="Send email even when no filings are found in the window.",
    )
    return p


def _latest_per_ticker(
    filtered: dict[str, list[BuybackItem]],
) -> list[BuybackItem]:
    """Pick the newest-dated filing for each ticker."""
    latest: list[BuybackItem] = []
    for items in filtered.values():
        if not items:
            continue
        newest = max(items, key=lambda it: _parse_hkex_dt(it.date_time))
        latest.append(newest)
    return latest


def _build_detail_section(details: list[BuybackDetail]) -> str:
    """Render per-stock detail tables as an inline HTML section."""
    if not details:
        return ""
    by_stock: dict[str, list[BuybackDetail]] = {}
    for d in details:
        by_stock.setdefault(normalize_stock_code(d.stock_code), []).append(d)

    parts = [DETAIL_CSS, "<h1>回購公告詳情（最新一筆）</h1>"]
    for code in sorted(by_stock):
        rows = by_stock[code]
        name = next((r.stock_name for r in rows if r.stock_name), "")
        parts.append(_render_stock_table(code, name, rows))
    return "\n".join(parts)


def _merge_html(summary_html: str, detail_html: str) -> str:
    """Splice the detail section right before </body>."""
    if not detail_html:
        return summary_html
    marker = "</body>"
    if marker in summary_html:
        return summary_html.replace(marker, detail_html + "\n" + marker, 1)
    return summary_html + "\n" + detail_html


def main() -> int:
    args = _build_arg_parser().parse_args()
    days_back = args.days
    if days_back < 0:
        raise SystemExit("[error] days must be >= 0")

    tickers = load_tickers()
    if not tickers:
        raise SystemExit("[error] no tickers loaded from tickers.txt")

    today = datetime.now().date()
    start = today - timedelta(days=days_back)
    start_s = start.strftime("%Y%m%d")
    # include full current day
    end_s = (today + timedelta(days=1)).strftime("%Y%m%d")

    print(
        f"[buyback] window {start.isoformat()} → {today.isoformat()} "
        f"({days_back}d back), {len(tickers)} tickers"
    )

    results = fetch_buyback_for_tickers(tickers, start_s, end_s)
    filtered = {code: items for code, items in results.items() if items}
    total = sum(len(v) for v in filtered.values())
    print(f"[buyback] found {total} filings across {len(filtered)} tickers")

    if total == 0 and not args.force_send:
        print("[buyback] no buybacks in window; skip sending email")
        return 0

    summary_html, kept = build_email_html(
        filtered, start.isoformat(), today.isoformat()
    )

    # Parse PDF for the newest filing per ticker and append detail tables.
    detail_html = ""
    if filtered:
        latest_items = _latest_per_ticker(filtered)
        print(f"[buyback] parsing {len(latest_items)} latest PDF(s) for detail")
        details = parse_items_to_details(latest_items)
        print(f"[buyback] parsed {len(details)} detail report(s)")
        detail_html = _build_detail_section(details)

    html_body = _merge_html(summary_html, detail_html)

    label = (
        start.isoformat()
        if days_back == 1
        else f"{start.isoformat()} 至 {today.isoformat()}"
    )
    subject = f"HKEX 回购公告监控 — {label} ({kept} 条)"

    send_html_email(html_body, subject)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
