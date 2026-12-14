"""Build a static five-year site from the complete monthly public artifacts."""

import json
import shutil
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from collect_market import market_months
from insights import write_insights
from report_dates import periods

ROOT = Path(__file__).resolve().parent
ARCHIVES = ("hkex_buyback_detail_20260301_20260331.html", "hkex_buyback_20260404_20260411.html")
LABELS = {"announcements": "回购公告汇总", "details": "回购明细"}


def market_rows(folder, months, earliest, latest):
    filings = {}
    trades = {}
    for month in months:
        data = json.loads((folder / f"{month}.json").read_text(encoding="utf-8"))
        for item in data["filings"]:
            url = item["file_link"]
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.netloc != "www1.hkexnews.hk":
                raise ValueError("Invalid disclosure URL")
            published = datetime.strptime(item["date_time"][:10], "%d/%m/%Y").date().isoformat()
            if not earliest <= published <= latest:
                continue
            code, name = item["stock_code"], item["stock_name"]
            prefix = "【已作废】" if item["withdrawn"] else ""
            stamp = published + item["date_time"][10:16]
            filings[item["news_id"]] = [stamp, code, name, prefix + item["title"], item["news_id"], url]
            d = data["details"].get(url)
            if item["withdrawn"] or not d or not d["trade_date"]:
                continue
            trade = d["trade_date"]
            if not earliest <= trade <= latest:
                continue
            # Different announcements can report the same underlying repurchase.
            key = (code, trade, d["method"], d["currency"], d["shares"], d["total_amount"])
            row = [trade, code, name, d["method"], d["currency"], d["high_price"],
                   d["low_price"], d["shares"], d["total_amount"], d["cancel_shares"],
                   d["treasury_shares"], d["ytd_shares"], d["ytd_pct"], published, url]
            if key not in trades or trades[key][-2] < published:
                trades[key] = row
    return {"announcements": list(filings.values()), "details": list(trades.values())}


def build(now, folder, dest, daily_reports=Path("daily-reports.json")):
    today = now.date()
    ranges = periods(today)
    earliest, latest = ranges["5y"]
    rows = market_rows(folder, market_months(today), earliest.isoformat(), latest.isoformat())
    if not all(rows.values()):
        raise ValueError("No usable five-year report data. Retaining previous deployment.")
    # A fresh directory prevents accidental inclusion of raw artifacts or unrelated files.
    dest.mkdir(parents=True, exist_ok=False)
    write_insights(daily_reports, folder, dest / "insights.html", today)
    (dest / "data").mkdir()
    for filename in ARCHIVES:
        source = ROOT / "docs" / filename
        if source.is_symlink() or not source.stat().st_size:
            raise ValueError(f"Missing archive: {filename}")
        shutil.copyfile(source, dest / filename)
    for file in ("report.css", "report.js"):
        shutil.copyfile(ROOT / "templates" / file, dest / file)

    stamp = now.strftime("%Y-%m-%d %H:%M")
    template = (ROOT / "templates/report.html").read_text(encoding="utf-8")
    links = ['<a href="insights.html"><span><strong>回购洞察</strong>'
             '<small>启动与恢复、高比例、持续性、停顿和小额回购</small></span>'
             '<span class="dates">今年 · 30 天 · 7 天</span></a>']
    for kind, records in rows.items():
        by_year = defaultdict(list)
        for row in records:
            by_year[row[0][:4]].append(row)
        for year in range(earliest.year, latest.year + 1):
            entries = sorted(by_year[str(year)], key=lambda r: (r[0], r[1]), reverse=True)
            path = dest / "data" / f"{kind}-{year}.json"
            path.write_text(json.dumps(entries, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                            encoding="utf-8")
        label = LABELS[kind]
        unit = "份公告" if kind == "announcements" else "条回购记录"
        count = len(by_year[str(today.year)])
        links.append(f'<a href="{kind}.html"><span><strong>{label}</strong>'
                     f'<small>今年以来 · {count:,} {unit}</small></span>'
                     '<span class="dates">可查近 5 年</span></a>')
        meta = {"kind": kind, "ranges": ranges, "stamp": stamp, "version": now.strftime("%Y%m%d%H%M%S")}
        page = template.replace("{{kind}}", kind).replace("{{title}}", label).replace("{{config}}", json.dumps(meta, default=str))
        (dest / f"{kind}.html").write_text(page, encoding="utf-8")
        print(f"{kind}: {count:,} year-to-date, {len(records):,} over five years")
    index = (ROOT / "docs/index.html").read_text(encoding="utf-8")
    index = index.replace("<!-- updated -->", f" · 更新于 {stamp}（香港时间）")
    index = index.replace("<!-- latest -->", '<nav class="latest" aria-label="全市场动态报告">'
                          + "".join(links) + "</nav>")
    (dest / "index.html").write_text(index, encoding="utf-8")


if __name__ == "__main__":
    build(datetime.now(ZoneInfo("Asia/Hong_Kong")), Path("market-data"),
          Path(sys.argv[1] if len(sys.argv) > 1 else "site"))
