"""
Daily entry-point: fetch a rolling window of HKEX buyback announcements for
the configured ticker universe, dedup against ``data/previous_data.json``,
and email the *new* filings.

CLI:
    python3 run_latest.py           # uses DAYS_BACK default
    python3 run_latest.py 3         # last 3 days
    python3 run_latest.py 1 --market  # entire market, no watchlist
    python3 run_latest.py 7 --all   # force-send all (skip dedup)

Env:
    HKEX_EMAIL_SENDER sender address (or use .email_sender.local)
    HKEX_EMAIL_PASS   SMTP app password (required for send)
    HKEX_DEDUP_KEY    key for storing fingerprints instead of raw IDs in CI
    TICKERS_FILE      override path to tickers.txt (one code per line)
"""

from __future__ import annotations

import hmac
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

from fetch_buyback import BuybackItem, fetch_market_window, fetch_buyback_for_tickers, group_by_stock
from send_email import build_email_html, send_html_email

# ---------------------------- Config ----------------------------
DAYS_BACK = 1  # daily run → yesterday's filings

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)
PREV_FILE = DATA_DIR / "previous_data.json"
TICKERS_FILE = Path(os.getenv("TICKERS_FILE", ROOT / "tickers.txt"))


# ---------------------------- Ticker universe ----------------------------
def load_tickers() -> list[str]:
    if not TICKERS_FILE.exists():
        raise FileNotFoundError(
            f"tickers file not found: {TICKERS_FILE}. "
            "Create it with one HK code per line (e.g. 00700)."
        )
    out: list[str] = []
    for line in TICKERS_FILE.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        # Allow inline comments and optional label after ticker, e.g.
        # "00700 Tencent" or "00700  # Tencent".
        s = s.split("#", 1)[0].strip()
        if not s:
            continue
        code = s.split()[0]
        out.append(code)
    return out


# ---------------------------- Dedup store ----------------------------
def filing_key(news_id: str) -> str:
    key = os.getenv("HKEX_DEDUP_KEY")
    if not key:
        return news_id
    return hmac.new(key.encode(), news_id.encode(), "sha256").hexdigest()


def load_seen() -> set[str]:
    if not PREV_FILE.exists():
        return set()
    try:
        raw = json.loads(PREV_FILE.read_text(encoding="utf-8"))
        return set(raw.get("seen", []))
    except Exception:
        return set()


def save_seen(seen: set[str]) -> None:
    PREV_FILE.write_text(
        json.dumps(
            {"updated": datetime.now().isoformat(timespec="seconds"), "seen": sorted(seen)},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


# ---------------------------- Main ----------------------------
def _parse_args(argv: list[str]) -> tuple[int, bool]:
    days = DAYS_BACK
    force_all = False
    positional: list[str] = []
    for a in argv[1:]:
        if a == "--all":
            force_all = True
        elif a != "--market":
            positional.append(a)
    if positional:
        try:
            days = int(positional[0])
        except ValueError:
            print(f"[warn] invalid days arg {positional[0]!r}, using {DAYS_BACK}")
    return days, force_all


def main() -> int:
    days_back, force_all = _parse_args(sys.argv)

    today = datetime.now().date()
    start = today - timedelta(days=days_back)
    start_s = start.strftime("%Y%m%d")
    # end: tomorrow to cover today's full day of filings
    end_s = (today + timedelta(days=1)).strftime("%Y%m%d")

    if "--market" in sys.argv:
        items = fetch_market_window(start, today)
        results = group_by_stock(item for item in items if not item.withdrawn)
    else:
        tickers = load_tickers()
        if not tickers:
            raise SystemExit("No stock codes in the watchlist.")
        results = fetch_buyback_for_tickers(tickers, start_s, end_s)
    print(f"[buyback] window {start.isoformat()} → {today.isoformat()}")

    # Dedup against previously-seen news IDs.
    seen = set() if force_all else load_seen()
    new_results: dict[str, list[BuybackItem]] = {}
    new_ids: set[str] = set()
    for code, items in results.items():
        for item in items:
            key = filing_key(item.news_id)
            if key not in seen:
                new_results.setdefault(code, []).append(item)
                new_ids.add(key)

    total_new = sum(len(v) for v in new_results.values())
    print(f"[buyback] fetched {sum(len(v) for v in results.values())} items, "
          f"{total_new} new after dedup")

    if total_new == 0:
        print("[buyback] nothing new; skipping email")
        return 0

    html_body, kept = build_email_html(
        new_results, start.isoformat(), today.isoformat()
    )
    label = start.isoformat() if days_back == 1 else f"{start.isoformat()} 至 {today.isoformat()}"
    subject = f"HKEX 回购公告 — {label} ({kept} 条)"

    send_html_email(html_body, subject)

    # persist after successful send
    if not force_all:
        save_seen(seen | new_ids)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
