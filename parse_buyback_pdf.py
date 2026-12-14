"""
Parse an HKEX FF305 "翌日披露報表 (股份購回)" PDF into structured fields.

These PDFs follow a rigid two-section template:
  第一章節 A/B — total issued shares / pending-cancellation schedule
  第二章節 A   — today's buyback report (method, high/low/avg price, cancel/treasury split)
  第二章節 B   — authority metadata + YTD-from-resolution counters

We extract the "今日購回 + 自決議至今" fields needed for the detail table:
  date, method, high/low prices, shares, cancel, treasury, total amount,
  YTD-from-resolution shares, YTD-from-resolution percentage.

Unparseable fields return ``None``; the caller decides whether to skip.
"""

from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

# Lazy import so parse_buyback_pdf importable even when pdfplumber missing.
try:
    import pdfplumber  # type: ignore
except ImportError:  # pragma: no cover
    pdfplumber = None

HTTP_TIMEOUT = httpx.Timeout(60.0, read=30.0)
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
}


# ---------------------------- Data model ----------------------------
@dataclass
class BuybackDetail:
    # Primary
    trade_date: Optional[date] = None
    method: str = ""                         # 回購方式 (e.g. 於本交易所進行)
    high_price: Optional[float] = None       # 每股最高購回價
    low_price: Optional[float] = None        # 每股最低購回價
    shares: Optional[int] = None             # 購回股份數目
    total_amount: Optional[float] = None     # 付出的價格總額
    cancel_shares: Optional[int] = None      # 購回股份（擬註銷）數目
    treasury_shares: Optional[int] = None    # 購回股份（擬持作庫存股份）數目

    # Part B — "自決議案通過以來"
    ytd_shares: Optional[int] = None         # 購回授權下本交易所及其他交易所購回數目 (a)
    ytd_pct: Optional[float] = None          # 佔通過決議時股本百分比

    # Section 1 Part A — opening balance of this filing
    issued_shares_opening: Optional[int] = None  # 已發行股份總數（期初結存，含庫存股份）

    currency: str = "HKD"

    # Provenance
    source_url: str = ""
    stock_code: str = ""
    stock_name: str = ""

    # Derived
    @property
    def avg_price(self) -> Optional[float]:
        if self.total_amount and self.shares:
            return self.total_amount / self.shares
        return None


# ---------------------------- Helpers ----------------------------
_NUM = r"([\d,]+(?:\.\d+)?)"


def _to_int(s: str) -> Optional[int]:
    if not s:
        return None
    try:
        return int(s.replace(",", "").split(".")[0])
    except ValueError:
        return None


def _to_float(s: str) -> Optional[float]:
    if not s:
        return None
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None


def _parse_cn_date(s: str) -> Optional[date]:
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _pdf_text(pdf_bytes: bytes) -> str:
    if pdfplumber is None:
        raise RuntimeError("pdfplumber not installed — `pip install pdfplumber`")
    parts: list[str] = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            t = page.extract_text() or ""
            parts.append(t)
    return "\n".join(parts)


# ---------------------------- Parser ----------------------------
# The PDF text extraction glues adjacent columns ("514.5HKD 503HKD 1,000,...")
# so we run tolerant regexes that allow optional whitespace between tokens.
_RE_TX_LINE = re.compile(
    r"\d+\)\.\s*"
    r"(\d{4}年\d{1,2}月\d{1,2}日)\s*"       # 交易日
    r"([\d,]+)\s*"                           # 購回股份數目
    r"(於本交易所進行|於聯交所以外進行|場外[^\s]*|[^\s]{2,10})\s*"  # 購回方式
    r"([A-Z]{3})\s*([\d,\.]+)\s*"            # 最高購回價
    r"[A-Z]{3}\s*([\d,\.]+)\s*"              # 最低購回價
    r"[A-Z]{3}\s*([\d,\.]+)"                 # 付出的價格總額
)

_RE_TOTAL_SHARES = re.compile(r"合共購回股份總數\s*" + _NUM)
_RE_TOTAL_AMOUNT = re.compile(r"合共付出的價格總額[^A-Z]*[A-Z]{3}\s*" + _NUM)
_RE_CANCEL = re.compile(r"購回股份\s*（\s*擬註銷\s*）\s*數目\s*" + _NUM)

# PDF text extraction breaks the treasury line awkwardly into three parts
# because the original PDF has the number in a right-hand cell:
#   購回股份（擬持作庫存股份）
#   <num>
#   數目
# Match that layout first, then fall back to the natural order.
_RE_TREASURY = re.compile(
    r"購回股份\s*（\s*擬持作庫存股份\s*）\s*\n?\s*"
    r"(?:" + _NUM + r"\s*\n?\s*數目"        # reordered layout
    r"|數目\s*" + _NUM + r")",                # natural layout
)

# The ``(a)`` marker appears in boilerplate footnotes too, so anchor on
# the full label "...購回股份的數目 (a) <num>".
_RE_YTD_SHARES = re.compile(
    r"(?:根據購回授權在[^\n]*?購回股份|在貴交易所購回該等證券)的數目\s*\(a\)\s*" + _NUM,
)
_RE_YTD_PCT = re.compile(
    r"(?:佔購回授權的決議獲通過當日|購回的證券佔於普通決議案通過時).*?百分比\s*([\d.]+)\s*%",
    re.S,
)

# Section 1 A opening-balance line, e.g.:
#   於下列日期開始時的結存(註1) 2026年4月8日 9,125,597,636 0 9,125,597,636
# Columns after the date are:
#   issued_excl_treasury, treasury, total_issued
_RE_OPENING_BALANCE = re.compile(
    r"於下列日期開始時的結存[^\n]*?\d{4}年\d{1,2}月\d{1,2}日\s+"
    + _NUM + r"\s+" + _NUM + r"\s+" + _NUM
)


def parse_buyback_pdf_text(text: str) -> Optional[BuybackDetail]:
    """Parse pre-extracted PDF text. Returns None if it's not a buyback form."""
    if "第二章節" not in text or "購回報告" not in text:
        return None

    d = BuybackDetail()

    m_tx = _RE_TX_LINE.search(text)
    if m_tx:
        d.trade_date = _parse_cn_date(m_tx.group(1))
        d.shares = _to_int(m_tx.group(2))
        d.method = m_tx.group(3).strip()
        d.currency = m_tx.group(4)
        d.high_price = _to_float(m_tx.group(5))
        d.low_price = _to_float(m_tx.group(6))
        d.total_amount = _to_float(m_tx.group(7))

    # Totals override (handles multi-row Part A). These match the single-day
    # screenshot layout directly.
    if (m := _RE_TOTAL_SHARES.search(text)):
        d.shares = _to_int(m.group(1)) or d.shares
    if (m := _RE_TOTAL_AMOUNT.search(text)):
        d.total_amount = _to_float(m.group(1)) or d.total_amount
    if (m := _RE_CANCEL.search(text)):
        d.cancel_shares = _to_int(m.group(1))
    if (m := _RE_TREASURY.search(text)):
        d.treasury_shares = _to_int(m.group(1) or m.group(2))
    if (m := _RE_YTD_SHARES.search(text)):
        d.ytd_shares = _to_int(m.group(1))
    if (m := _RE_YTD_PCT.search(text)):
        d.ytd_pct = _to_float(m.group(1))
    if (m := _RE_OPENING_BALANCE.search(text)):
        d.issued_shares_opening = _to_int(m.group(3))

    # If we got nothing actionable, signal unparseable.
    if d.trade_date is None and d.shares is None:
        return None
    return d


def parse_buyback_pdf_bytes(pdf_bytes: bytes) -> Optional[BuybackDetail]:
    return parse_buyback_pdf_text(_pdf_text(pdf_bytes))


# ---------------------------- Download helper ----------------------------
def fetch_and_parse(
    client: httpx.Client,
    url: str,
) -> Optional[BuybackDetail]:
    try:
        resp = client.get(url)
        resp.raise_for_status()
    except httpx.HTTPError as e:
        logger.warning("pdf download failed %s: %s", url, e)
        return None
    try:
        detail = parse_buyback_pdf_bytes(resp.content)
    except Exception as e:
        logger.warning("pdf parse failed %s: %s", url, e)
        return None
    if detail:
        detail.source_url = url
    return detail


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)
    path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/sample_700.pdf"
    with open(path, "rb") as f:
        d = parse_buyback_pdf_bytes(f.read())
    print(d)
