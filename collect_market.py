"""Collect a month of public filings. Cache parsed fields, never the PDFs."""

import calendar
import json
import logging
import os
import sys
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

def market_months(today: date) -> list[str]:
    """Whole months covering a rolling five-year range, including both ends."""
    current = today.year * 12 + today.month - 1
    return [f"{m // 12}-{m % 12 + 1:02d}" for m in range(current, current - 61, -1)]


def months_to_fetch(today: date, folder: Path) -> list[str]:
    # Check recent amendments. Older months are already in the site cache.
    months = market_months(today)
    return [m for m in months if m in months[:2] or not (folder / f"{m}.json").is_file()]


def collect(month: str, today: date, folder: Path = Path("market-data")) -> None:
    from fetch_buyback import fetch_buyback_all
    from generate_detail_html import parse_items_to_details

    start = date.fromisoformat(month + "-01")
    end = min(today, start.replace(day=calendar.monthrange(start.year, start.month)[1]))
    if start > end:
        raise ValueError("Month is in the future")
    path = folder / f"{month}.json"
    previous = json.loads(path.read_text()) if path.exists() else {}
    items = fetch_buyback_all(start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), strict=True)
    if not items and (previous.get("filings") or end < today):
        raise RuntimeError(f"{month}: no filings returned for a previously populated or closed month")

    pdfs = {}
    for item in items:
        url = urlsplit(item.file_link)
        if url.scheme != "https" or url.hostname != "www1.hkexnews.hk":
            raise ValueError("Unexpected HKEX file link")
        if not item.withdrawn and url.path.lower().endswith(".pdf"):
            pdfs[item.file_link] = item

    cache = {k: v for k, v in previous.get("details", {}).items() if k in pdfs}
    pending = [item for link, item in pdfs.items() if link not in cache]
    print(f"{month}: {len(items)} filings, {len(cache)} cached, {len(pending)} to parse", flush=True)
    unparsed = set()
    if pending:
        details = parse_items_to_details(pending, max_workers=6, rps=3.5, unparsed_urls=unparsed)
        cache.update({d.source_url: asdict(d) for d in details})
        # A downloaded report with no recognised transaction is different from
        # a network failure. Retry the latter on the next run.
        cache.update(dict.fromkeys(unparsed))
    parsed = sum(value is not None for value in cache.values())
    missing = len(pdfs) - len(cache)
    print(f"{month}: {parsed} parsed, {len(cache)-parsed} unrecognised, {missing} pending")
    if pdfs and (missing > max(2, len(pdfs) * 0.05) or parsed == 0):
        raise RuntimeError("Too many missing PDF results to replace the published report")
    data = {"filings": [asdict(item) for item in items], "details": cache}
    folder.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data, default=str, ensure_ascii=False, sort_keys=True), encoding="utf-8")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    today = datetime.now(ZoneInfo("Asia/Hong_Kong")).date()
    if sys.argv[1] == "--months":
        months = months_to_fetch(today, Path("market-data"))
        if os.getenv("HISTORY_ONLY") == "true":
            months = [month for month in months if not month.startswith(str(today.year))]
        print(json.dumps(months))
    else:
        collect(sys.argv[1], today)
