"""Collect the exchange's daily main board and GEM share repurchase reports."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import sys
import time
from zoneinfo import ZoneInfo

import httpx
import xlrd

from fetch_buyback import HEADERS, RateLimiter
from report_dates import month_windows

ROOT = "https://www3.hkexnews.hk/reports/sharerepur/"
BOARDS = [
    ("sbn_c.asp", "documents/SRRPT"),
    ("gem/sbmain_c.asp", "gem/documents/SRGemRpt"),
]


def read_report(blob, published):
    book = xlrd.open_workbook(file_contents=blob)
    sheet = book.sheet_by_index(0)
    if sheet.ncols < 9 or not any("trading date" in str(s).lower() for s in sheet.col_values(3)[:10]):
        raise ValueError(f"Unexpected format on {published}")
    items = []
    for i in range(sheet.nrows):
        row = sheet.row_values(i)
        if str(row[8]).strip().lower() != "exchange":
            continue
        trade = (xlrd.xldate_as_datetime(row[3], book.datemode).date() if isinstance(row[3], float)
                 else datetime.strptime(row[3].strip(), "%Y/%m/%d").date())
        code = str(int(row[1])).zfill(5)
        shares = int(float(str(row[4]).replace(",", "")))
        amount = re.fullmatch(r"([A-Z]{3})\s*([0-9,.]+)", str(row[7]).strip())
        ccy, value = ("", None) if not amount else (amount[1], float(amount[2].replace(",", "")))
        items.append([code, trade.isoformat(), shares, ccy, value, str(row[0]).strip(), str(row[2]).strip()])
    return items


def collect_reports(folder, today):
    folder.mkdir(parents=True, exist_ok=True)
    start = today.replace(month=1, day=1) - timedelta(days=90)
    limiter = RateLimiter(3)
    with httpx.Client(headers=HEADERS, timeout=30) as client:
        def download(url, params=None):
            for attempt in range(4):
                limiter.acquire()
                try:
                    response = client.post(url, data=params) if params else client.get(url)
                    response.raise_for_status()
                    return response.content
                except httpx.HTTPError:
                    if attempt == 3:
                        raise
                    time.sleep(2 ** (attempt + 1))

        def calendar_files(key):
            first, board = key
            month = first.strftime("%Y%m")
            index = folder / f"{month}-{board[1].split('/')[-1]}.json"
            recent = today - timedelta(days=7)
            if index.exists() and month < recent.strftime("%Y%m"):
                return json.loads(index.read_text())
            html = download(ROOT + board[0], {"y": str(first.year), "m": str(first.month)}).decode("utf-8")
            dates = sorted(set(re.findall(r"(?:SRRPT|SRGemRpt)(\d{8})\.xls", html)))
            if any(not d.startswith(month) for d in dates) or (not dates and board == BOARDS[0] and month < today.strftime("%Y%m")):
                raise ValueError(f"Invalid report calendar: {month} {board[0]}")
            urls = [ROOT + board[1] + d + ".xls" for d in dates if d <= today.strftime("%Y%m%d")]
            index.write_text(json.dumps(urls))
            return urls

        def parse_link(url):
            name = url.rsplit("/", 1)[-1]
            path = folder / (name + ".json")
            if path.exists() and name[-12:-4] < (today - timedelta(days=3)).strftime("%Y%m%d"):
                return json.loads(path.read_text())
            rows = read_report(download(url), name[-12:-4])
            path.write_text(json.dumps(rows))
            return rows

        with ThreadPoolExecutor(max_workers=5) as pool:
            parts = pool.map(calendar_files, [(d, board) for d, _ in month_windows(start, today) for board in BOARDS])
            urls = sorted({url for chunk in parts for url in chunk})
            print(f"Checking {len(urls)} main board and GEM reports", flush=True)
            futures = {url: pool.submit(parse_link, url) for url in urls}
        reports = {}
        for url, future in futures.items():
            try:
                reports[url] = future.result()
            except Exception as error:
                print(f"Failed to parse {url}: {error}", flush=True)
        if len(reports) != len(urls):
            raise RuntimeError("Incomplete official repurchase reports")
    if not reports or not any(reports.values()):
        raise ValueError("No usable repurchase reports")
    print(f"Read {sum(map(len, reports.values()))} Exchange rows")
    return reports


if __name__ == "__main__":
    reports = collect_reports(Path("daily-cache"), datetime.now(ZoneInfo("Asia/Hong_Kong")).date())
    Path(sys.argv[1]).write_text(json.dumps(reports, ensure_ascii=False), encoding="utf-8")
