"""
Detail buyback report — downloads every announcement PDF in the window,
parses the FF305 "翌日披露報表" form, and renders the per-stock detail
table matching the reference screenshot:

  日期 | 回購方式 | 最高價 | 最低價 | 成交均價 | 回購股數 |
  回購用於註銷 | 回購作為庫存股 | 總金額 |
  本年内至今在交易所購回的股數 | 本年内至今在交易所購回金額 |
  自決議通過以來回購股數佔通過決議時股本百分比

Filings that can't be parsed (non-buyback forms, old layouts) are skipped
silently. The "本年内至今購回金額" column is computed as a running sum
of 總金額 sorted ascending by trade_date within each stock — HKEX's PDFs
only report the YTD SHARES counter, not the amount.

CLI:
    # Default window: YTD (本年 1/1 → today), all tickers from tickers.txt
    python3 generate_detail_html.py
    # Explicit date window
    python3 generate_detail_html.py --start 2026-01-01 --end 2026-04-11
    python3 generate_detail_html.py --start 2026-03-01 00700
    # Rolling N-day window (overrides default YTD)
    python3 generate_detail_html.py --days 30
    python3 generate_detail_html.py --days 30 00700 09988
    python3 generate_detail_html.py --start 2026-01-01 -o custom.html
"""

from __future__ import annotations

import argparse
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Iterable

import httpx

from fetch_buyback import (
    BuybackItem,
    HEADERS,
    HTTP_LIMITS,
    HTTP_TIMEOUT,
    DEFAULT_MAX_WORKERS,
    DEFAULT_RPS,
    RateLimiter,
    _rate_limited_get,
    fetch_buyback_for_tickers,
    normalize_stock_code,
)
from parse_buyback_pdf import BuybackDetail, parse_buyback_pdf_bytes
from run_latest import load_tickers

logger = logging.getLogger(__name__)

# ---------------------------- Config ----------------------------
OUTPUT_DIR = Path.home() / "HK_Reports" / "hkex-buyback-monitor"


WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


# ---------------------------- PDF batch ----------------------------
def _download_pdf(
    client: httpx.Client,
    limiter: RateLimiter,
    url: str,
) -> bytes | None:
    try:
        resp = _rate_limited_get(client, limiter, url, {})
        return resp.content
    except Exception as e:
        logger.warning("pdf download failed %s: %s", url, e)
        return None


def parse_items_to_details(
    items: list[BuybackItem],
    max_workers: int = DEFAULT_MAX_WORKERS,
    rps: float = DEFAULT_RPS,
    *,
    unparsed_urls: set[str] | None = None,
) -> list[BuybackDetail]:
    """Download + parse the FF305 PDFs for every BuybackItem in parallel."""
    pdf_items = [it for it in items if it.file_link]
    if not pdf_items:
        return []

    limiter = RateLimiter(rps)
    out: list[BuybackDetail] = []

    with httpx.Client(
        headers=HEADERS, timeout=HTTP_TIMEOUT, limits=HTTP_LIMITS,
    ) as client:
        def _one(it: BuybackItem) -> BuybackDetail | None:
            content = _download_pdf(client, limiter, it.file_link)
            if not content:
                return None
            try:
                detail = parse_buyback_pdf_bytes(content)
            except Exception as e:
                logger.warning("pdf parse failed %s: %s", it.file_link, e)
                return None
            if not detail:
                if unparsed_urls is not None:
                    unparsed_urls.add(it.file_link)
                return None
            return replace(
                detail,
                source_url=it.file_link,
                stock_code=it.stock_code,
                stock_name=it.stock_name,
            )

        logger.info("Downloading + parsing %d PDFs (workers=%d, rps=%s)",
                    len(pdf_items), max_workers, rps)
        done = 0
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = [pool.submit(_one, it) for it in pdf_items]
            for fut in as_completed(futs):
                d = fut.result()
                if d:
                    out.append(d)
                done += 1
                if done % 50 == 0:
                    logger.info("  parsed %d/%d", done, len(pdf_items))

    return out


# ---------------------------- Formatting ----------------------------
def _fmt_cn_amount(v: float | None, currency: str = "") -> str:
    if v is None:
        return "—"
    a = abs(v)
    suffix = currency  # e.g. "港幣" / "美元"; empty for HKEX-default
    if a >= 1e8:
        return f"{v/1e8:.2f}億{suffix}"
    if a >= 1e4:
        return f"{v/1e4:.2f}萬{suffix}"
    return f"{v:,.0f}{suffix}"


def _fmt_cn_shares(v: int | None) -> str:
    if v is None:
        return "—"
    a = abs(v)
    if a >= 1e8:
        return f"{v/1e8:.2f}億"
    if a >= 1e4:
        return f"{v/1e4:.2f}萬"
    return f"{v:,}"


def _fmt_price(v: float | None, currency: str = "") -> str:
    if v is None:
        return "—"
    return f"{v:,.3f}{currency}"


# HKEX currency code → Chinese suffix. Only non-HKD buybacks get labelled;
# HKD trades on SEHK are the default and shown bare.
_CCY_CN = {
    "HKD": "港幣",
    "USD": "美元",
    "CNY": "人民幣",
    "RMB": "人民幣",
    "GBP": "英鎊",
    "EUR": "歐元",
    "SGD": "新加坡元",
    "JPY": "日圓",
}


def _currency_label(method: str, ccy: str) -> str:
    """Return the suffix to append to numeric cells.

    "於本交易所進行" + HKD → "" (bare). Anything else (非港股交易所回購
    或以非港幣結算) → the Chinese currency label.
    """
    is_sehk_hkd = ("本交易所" in (method or "")) and (ccy or "HKD") == "HKD"
    if is_sehk_hkd:
        return ""
    return _CCY_CN.get(ccy or "", ccy or "")


def _fmt_pct(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v:.3f}%"


def _fmt_date(d: date | None) -> str:
    if d is None:
        return "—"
    return f"{d.isoformat()} ({WEEKDAY_CN[d.weekday()]})"


# ---------------------------- HTML ----------------------------
DETAIL_CSS = """
<style>
  body {
    font-family: "PingFang TC", "Microsoft JhengHei", "Helvetica Neue", Arial, sans-serif;
    background: #f5f6f8;
    color: #222;
    margin: 24px;
    font-size: 13px;
  }
  h1 { font-size: 20px; margin-bottom: 4px; }
  h2 { font-size: 16px; margin-top: 28px; color: #1a365d; }
  .meta { color: #6b7280; font-size: 12px; margin: 4px 0 16px; }
  .empty { color: #888; font-style: italic; }

  .detail-table {
    border-collapse: collapse;
    width: 100%;
    background: #ffffff;
    box-shadow: 0 1px 3px rgba(0,0,0,0.08);
    border: 1px solid #d0d4da;
    margin-bottom: 20px;
    font-size: 12px;
  }
  .detail-table thead th {
    background: #e5e8ec;
    color: #1a1a1a;
    font-weight: 600;
    padding: 8px 10px;
    text-align: center;
    border-bottom: 1px solid #c5c9d0;
    white-space: normal;
    vertical-align: middle;
    line-height: 1.35;
  }
  .detail-table tbody td {
    padding: 8px 10px;
    border-bottom: 1px solid #e6e8ec;
    text-align: center;
    vertical-align: middle;
    white-space: nowrap;
  }
  .detail-table tbody tr:nth-child(even) td { background: #fafbfc; }
  .detail-table tbody tr:hover td { background: #eef4fb; }
  .detail-table td.date { font-family: "SFMono-Regular", Menlo, Consolas, monospace; color: #444; }
  .detail-table td.num { text-align: right; font-variant-numeric: tabular-nums; }
  .detail-table td.num.green { color: #17a672; }
  .detail-table td.num.red   { color: #d0021b; }
  .detail-table td.pct.red   { color: #d0021b; font-variant-numeric: tabular-nums; }
</style>
"""


def _dedup_rows(rows: list[BuybackDetail]) -> list[BuybackDetail]:
    """Deduplicate rows that come from multiple PDFs for the same day.

    When a company buys back on both SEHK and an overseas exchange on the
    same day, it files multiple 翌日披露報表 PDFs. Each PDF reports ALL
    transactions (domestic + foreign), so the same (date, method, shares,
    amount) tuple can appear from different PDFs. We keep only the first
    occurrence per unique key.
    """
    seen: set[tuple] = set()
    out: list[BuybackDetail] = []
    for r in rows:
        key = (r.trade_date, r.method, r.shares, r.total_amount)
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def _render_stock_table(code: str, name: str, rows: list[BuybackDetail]) -> str:
    """Render one per-stock detail table matching the screenshot layout.

    ``rows`` must be sorted descending by date (newest first) for display,
    but we compute running YTD-amount against an ascending scan first.
    """
    # Dedup: multiple PDFs for the same day can produce identical rows.
    rows = _dedup_rows(rows)

    # Ascending scan to build cumulative amount + cumulative shares within
    # the query window. The cumulative SHARES is what we want for the
    # 年内回購比例 column — NOT the PDF's (a) field, because (a) counts
    # from the resolution date (months earlier) and would inflate ratios
    # near the start of the calendar year.
    asc = sorted(rows, key=lambda r: r.trade_date or date.min)
    cum_amt_by_url: dict[str, float] = {}
    cum_shares_by_url: dict[str, int] = {}
    running_amt = 0.0
    running_shares = 0
    for r in asc:
        if r.total_amount is not None:
            running_amt += r.total_amount
        if r.shares is not None:
            running_shares += r.shares
        cum_amt_by_url[r.source_url] = running_amt
        cum_shares_by_url[r.source_url] = running_shares

    # Divisor for 年内回購比例: 已發行股份總數 of the earliest filing in the window.
    issued_at_start: int | None = None
    for r in asc:
        if r.issued_shares_opening:
            issued_at_start = r.issued_shares_opening
            break

    rows_desc = sorted(rows, key=lambda r: r.trade_date or date.min, reverse=True)

    html_parts: list[str] = []
    html_parts.append(f"<h2>{name}(股份代號：{code})</h2>")
    html_parts.append("<table class='detail-table'><thead><tr>")
    for h in [
        "日期", "回購方式", "最高價", "最低價", "成交均價",
        "回購股數", "回購用於註銷", "回購作為庫存股", "總金額",
        "本年内至今（自決議案通過以來）在交易所購回的股數",
        "本年内至今（自決議案通過以來）在交易所購回金額",
        "自決議通過以來回購股數佔通過決議時股本百分比",
        "本年内累計回購股數<br>(窗口內逐日累加)",
        "年内回購比例<br>(累計回購股數 / 窗口起始已發行股份)",
    ]:
        html_parts.append(f"<th>{h}</th>")
    html_parts.append("</tr></thead><tbody>")

    for r in rows_desc:
        cum_amt = cum_amt_by_url.get(r.source_url)
        cum_shares = cum_shares_by_url.get(r.source_url)
        ccy = _currency_label(r.method, r.currency)
        ytd_ratio: float | None = None
        if cum_shares and issued_at_start:
            ytd_ratio = cum_shares / issued_at_start * 100
        cells = [
            ("date", _fmt_date(r.trade_date)),
            ("", r.method or "—"),
            ("num", _fmt_price(r.high_price, ccy)),
            ("num", _fmt_price(r.low_price, ccy)),
            ("num green", _fmt_price(r.avg_price, ccy)),
            ("num", _fmt_cn_shares(r.shares)),
            ("num green", _fmt_cn_shares(r.cancel_shares)),
            ("num", _fmt_cn_shares(r.treasury_shares) if r.treasury_shares is not None else "—"),
            ("num red", _fmt_cn_amount(r.total_amount, ccy)),
            ("num", _fmt_cn_shares(r.ytd_shares)),
            ("num red", _fmt_cn_amount(cum_amt, ccy)),
            ("pct red", _fmt_pct(r.ytd_pct)),
            ("num red", _fmt_cn_shares(cum_shares)),
            ("pct red", _fmt_pct(ytd_ratio)),
        ]
        html_parts.append("<tr>")
        for cls, val in cells:
            cls_attr = f" class='{cls}'" if cls else ""
            html_parts.append(f"<td{cls_attr}>{val}</td>")
        html_parts.append("</tr>")

    html_parts.append("</tbody></table>")
    return "\n".join(html_parts)


def render_detail_html(
    by_stock: dict[str, list[BuybackDetail]],
    start_label: str,
    end_label: str,
) -> str:
    today_str = datetime.now().strftime("%Y-%m-%d")
    parts = [
        "<html><head><meta charset='utf-8'>",
        f"<title>HKEX 回購詳情 — {today_str}</title>",
        DETAIL_CSS,
        "</head><body>",
        f"<h1>HKEX 回購詳情 — {today_str}</h1>",
        f'<div class="meta">窗口：{start_label} → {end_label}</div>',
    ]
    any_kept = False
    for code in sorted(by_stock):
        rows = by_stock[code]
        if not rows:
            continue
        any_kept = True
        name = next((r.stock_name for r in rows if r.stock_name), "")
        parts.append(_render_stock_table(code, name, rows))
    if not any_kept:
        parts.append("<div class='empty'>窗口內無可解析的回購詳情公告。</div>")
    parts.append("</body></html>")
    return "\n".join(parts)


# ---------------------------- Main ----------------------------
def _parse_date(s: str) -> date:
    """Accept YYYY-MM-DD, YYYY/MM/DD, or YYYYMMDD."""
    s = s.strip().replace("/", "-")
    if "-" not in s and len(s) == 8:
        s = f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return datetime.strptime(s, "%Y-%m-%d").date()


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="generate_detail_html.py",
        description="HKEX buyback detail report (per-stock FF305 parsing)",
    )
    p.add_argument("--start", type=_parse_date,
                   help="Start date (YYYY-MM-DD). Default: Jan 1 of current year.")
    p.add_argument("--end", type=_parse_date,
                   help="End date (YYYY-MM-DD). Default: today.")
    p.add_argument("--days", type=int,
                   help="Rolling window in days ending at --end. "
                        "Overrides --start when supplied.")
    p.add_argument("-o", "--output", type=Path,
                   help="Output HTML path. Default: output/hkex_buyback_detail_<start>_<end>.html")
    p.add_argument("tickers", nargs="*",
                   help="HK stock codes to include. Default: load from tickers.txt.")
    return p


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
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

    tickers = args.tickers or load_tickers()
    start_s = start.strftime("%Y%m%d")
    # +1 day so HKEX covers filings on the end day itself
    end_s = (end + timedelta(days=1)).strftime("%Y%m%d")

    print(f"[buyback-detail] window {start.isoformat()} → {end.isoformat()} "
          f"({len(tickers)} tickers)")

    # Phase 1 — list of announcements via existing fetcher
    results = fetch_buyback_for_tickers(tickers, start_s, end_s)
    items = [it for items in results.values() for it in items]
    print(f"[buyback-detail] found {len(items)} filings")

    # Phase 2 — download PDFs + parse FF305 form
    details = parse_items_to_details(items)
    print(f"[buyback-detail] parsed {len(details)} buyback reports")

    by_stock: dict[str, list[BuybackDetail]] = {}
    for d in details:
        by_stock.setdefault(normalize_stock_code(d.stock_code), []).append(d)

    html_body = render_detail_html(by_stock, start.isoformat(), end.isoformat())

    out = args.output
    if out is None:
        out = OUTPUT_DIR / (
            f"hkex_buyback_detail_{start.strftime('%Y%m%d')}_"
            f"{end.strftime('%Y%m%d')}.html"
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_body, encoding="utf-8")
    print(f"[buyback-detail] wrote → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
