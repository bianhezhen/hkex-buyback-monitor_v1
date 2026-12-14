"""Daily on-exchange activity from HKEX repurchase reports and FF305 share counts."""

from collections import defaultdict
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo


def capital_history(months, year):
    """Use an issuer's first usable in-year SEHK opening balance, not the mandate ratio."""
    names = {}
    history = defaultdict(list)
    for path in sorted(months.glob(f"{year}-??.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for item in data["filings"]:
            if item["stock_name"]:
                names[item["stock_code"]] = item["stock_name"].split(" ")[0] if item["stock_name"].endswith("Ｒ") and " " in item["stock_name"] else item["stock_name"]
        for url, item in data["details"].items():
            if not item or not item["issued_shares_opening"] or not item["trade_date"]:
                continue
            if not item["trade_date"].startswith(str(year)) or "本交易所" not in item["method"]:
                continue
            if url.startswith("https://www1.hkexnews.hk/"):
                history[item["stock_code"]].append((item["trade_date"], url, item["issued_shares_opening"]))
    return names, history


def analyze(reports, months, today):
    start = today.replace(month=1, day=1)
    week, month = today - timedelta(days=6), today - timedelta(days=29)
    names, balances = capital_history(months, today.year)
    unique = {}
    for url, rows in sorted(reports.items()):
        if not url.startswith("https://www3.hkexnews.hk/reports/sharerepur/"):
            raise ValueError("Unexpected source for the official report")
        for code, day, shares, ccy, amount, issuer, share_type in rows:
            if not shares or day > today.isoformat():
                continue
            unique[(code, day, shares, ccy, amount)] = (url, issuer, share_type)
    groups = defaultdict(list)
    for (code, day, shares, currency, amount), (url, name, security) in unique.items():
        groups[code].append((date.fromisoformat(day), shares, currency, amount, url, name, security))

    def window(rows, first, last=today):
        subset = [r for r in rows if first <= r[0] <= last]
        return {"days": len({r[0] for r in subset}), "shares": sum(r[1] for r in subset),
                "hkd": round(sum(r[3] or 0 for r in subset if r[2] == "HKD"), 2),
                "other": sum(r[2] != "HKD" or r[3] is None for r in subset)}

    companies = []
    stats = {k: {"companies": 0, "hkd": 0, "other": 0} for k in ("y", "m", "w", "prevWeek", "prevMonth")}
    active_days = {day for code, day, shares, ccy, amount in unique if ccy == "HKD" and amount}
    stats["w"]["dates"] = sum(day >= week.isoformat() for day in active_days)
    stats["prevWeek"]["dates"] = sum((week - timedelta(days=7)).isoformat() <= day < week.isoformat()
                                     for day in active_days)
    for code, rows in sorted(groups.items()):
        rows.sort(key=lambda r: r[0])
        samples = {"y": window(rows, start), "m": window(rows, month), "w": window(rows, week),
                   "prevWeek": window(rows, week - timedelta(days=7), week - timedelta(days=1)),
                   "prevMonth": window(rows, month - timedelta(days=30), month - timedelta(days=1))}
        for k, sub in samples.items():
            stats[k]["companies"] += int(sub["days"] > 0)
            stats[k]["hkd"] += sub["hkd"]
            stats[k]["other"] += sub["other"]
        if not any(samples[k]["days"] for k in ("y", "m", "w")):
            continue
        y, m, w = samples["y"], samples["m"], samples["w"]
        days = sorted({r[0] for r in rows})
        last = days[-1]
        first = next((d for d in days if d >= start), None)
        age = (today - last).days
        bases = sorted(balances[code])
        base = bases[0][2] if bases else None
        unstable = bool(bases and max(b[2] for b in bases) > 1.25 * min(b[2] for b in bases))
        ratio = (100 * y["shares"] / base) if base and not unstable and y["days"] else None
        # Distinct trading dates prevent multiple fills on one day from counting as persistence.
        buckets = {(today - d).days // 7 for d in days if 0 <= (today - d).days < 28}
        preceding = sum(0 <= (last - d).days < 30 for d in days)
        signals = {}
        event = None
        for i, d in enumerate(days):
            if d < month:
                continue
            gap = (d - days[i-1]).days if i else None
            if gap is None or gap >= 60:
                event = d
                signals["start"] = f"{d:%m-%d} " + ("前90天未见" if gap is None else f"间隔{gap}天恢复")
        if ratio is not None and ratio >= 1:
            signals["large"] = f"年内回购 {ratio:.2f}%"
        if m["days"] >= 8 and w["days"] and len(buckets) >= 3:
            signals["steady"] = f"近4周覆盖{len(buckets)}周"
        if age >= 7 and preceding >= 4:
            signals["pause"] = f"{age}天未见 · 此前{preceding}天有回购"
        if (first and (today - first).days >= 30 and y["days"] <= 3 and ratio is not None
                and 0 < ratio < 0.01 and not y["other"] and 0 < y["hkd"] <= 1_000_000):
            signals["small"] = f"年内仅{y['days']}天"
        companies.append(dict(code=code, name=names.get(code) or rows[-1][5], security=rows[-1][6],
                              first=first, last=last, event=event, age=age, ratio=ratio, base=base,
                              baseDay=bases[0][0] if bases else None, baseUrl=bases[0][1] if bases else None,
                              unstable=unstable, source=rows[-1][4], signals=signals, y=y, m=m, w=w,
                              months=len({d.month for d in days if d >= start}),
                              ticks=[(today - d).days for d in days if d >= month]))
    if not companies:
        raise ValueError("No current market transactions available")
    newest = max(url[-12:-4] for url in reports)
    return {"date": today, "printed": datetime.strptime(newest, "%Y%m%d").date(),
            "latest": max(c["last"] for c in companies), "stats": stats, "companies": companies,
            "week": week, "month": month, "start": start}


def write_insights(reports_path, months, output, today):
    reports = json.loads(reports_path.read_text(encoding="utf-8"))
    result = analyze(reports, months, today)
    payload = json.dumps(result, ensure_ascii=False, separators=(",", ":"), default=str, allow_nan=False)
    templates = Path(__file__).resolve().parent / "templates"
    html = (templates / "insights.html").read_text(encoding="utf-8")
    html = html.replace("/* SCRIPT */", (templates / "insights.js").read_text(encoding="utf-8"))
    output.write_text(html.replace("{{data}}", payload.replace("<", r"\u003c")), encoding="utf-8")
    print(f"Insights: {len(result['companies'])} stocks. Latest transaction: {result['latest']}")


if __name__ == "__main__":
    write_insights(Path("daily-reports.json"), Path(sys.argv[1]), Path(sys.argv[2]),
                   datetime.now(ZoneInfo("Asia/Hong_Kong")).date())
