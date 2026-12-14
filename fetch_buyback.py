"""
HKEX buyback announcement fetcher.

Queries the HKEX news title-search servlet for "股份购回报表" (share buyback)
announcements via the BUYBACK params taken from:
  annual_report/hkex/HKEXDownloader.py :: HKParams.BUYBACK_PARAMS
  annual_report/reports_downloader_buyback_latest.py

The pipeline, per ticker:
  1. Resolve the HKEX internal ``stockId`` via the prefix.do search API.
  2. POST-style GET the titleSearchServlet.do endpoint with BUYBACK params
     and a ``[fromDate, toDate]`` window (YYYYMMDD).
  3. Parse the returned JSON list into plain dict records:
       {stock_code, stock_name, title, date_time, file_link, news_id}

No PDF download is performed here — this module exists purely to surface
*new* buyback filings for a monitoring email.
"""

from __future__ import annotations

import json
import html
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, asdict
from datetime import date, datetime
from typing import Iterable

import backoff
import httpx

from report_dates import month_windows

logger = logging.getLogger(__name__)

# ---------------------------- HKEX endpoints ----------------------------
SEARCH_PREFIX = "https://www1.hkexnews.hk/search/titleSearchServlet.do"
STOCK_SEARCH_PREFIX = "https://www1.hkexnews.hk/search/prefix.do"
PDF_URL_PREFIX = "https://www1.hkexnews.hk"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
}

# Buyback announcement: 股份购回报表 (mirrors HKParams.BUYBACK_PARAMS)
BUYBACK_PARAMS = {
    "t1code": "50000",
    "t2code": "50100",
    "t2Gcode": "-2",
}

PARAMS_TEMPLATE = {
    "sortDir": "0",
    "sortByOptions": "DateTime",
    "category": "0",
    "market": "SEHK",
    "stockId": "-1",
    "documentType": "-1",
    "title": "",
    "searchType": "1",
    "rowRange": "2000",
    "lang": "zh",
}

HTTP_TIMEOUT = httpx.Timeout(60.0, read=30.0)

# Connection pool limits for the shared Client. HKEX is fine with ~30
# concurrent TCP connections; going higher just gets 429s.
HTTP_LIMITS = httpx.Limits(max_connections=32, max_keepalive_connections=16)

# Default global request rate (requests-per-second). Empirically HKEX's
# titleSearchServlet tolerates ~10rps sustained without 429s.
DEFAULT_RPS = 10.0
DEFAULT_MAX_WORKERS = 20


# ---------------------------- Rate limiter ----------------------------
class RateLimiter:
    """Thread-safe token bucket for the shared httpx Client.

    Smooths bursty traffic to a steady ``rps`` across all worker threads so
    we don't trip HKEX's per-IP rate limit when running 2000+ tickers.
    """

    def __init__(self, rps: float):
        self.interval = 1.0 / max(float(rps), 0.01)
        self._lock = threading.Lock()
        self._next_t = 0.0

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = self._next_t - now
            if wait > 0:
                self._next_t += self.interval
            else:
                self._next_t = now + self.interval
                wait = 0.0
        if wait > 0:
            time.sleep(wait)


# ---------------------------- HTTP primitive ----------------------------
def _is_retryable(exc: Exception) -> bool:
    # httpx transport errors are always retryable.
    if isinstance(exc, (httpx.TransportError, httpx.TimeoutException)):
        return True
    # 429 and 5xx get retried; 4xx (other) bail out.
    if isinstance(exc, httpx.HTTPStatusError):
        sc = exc.response.status_code
        return sc == 429 or 500 <= sc < 600
    return False


@backoff.on_exception(
    backoff.expo,
    Exception,
    max_tries=5,
    max_time=120,
    jitter=backoff.full_jitter,
    giveup=lambda e: not _is_retryable(e),
    base=2,
)
def _rate_limited_get(
    client: httpx.Client,
    limiter: RateLimiter,
    url: str,
    params: dict,
) -> httpx.Response:
    """Rate-limited + retried GET used by both prefix.do and the search servlet."""
    limiter.acquire()
    resp = client.get(url, params=params)
    if resp.status_code == 429:
        # Back off hard on explicit throttling before raising.
        time.sleep(15)
    resp.raise_for_status()
    return resp


# ---------------------------- Data model ----------------------------
@dataclass
class BuybackItem:
    stock_code: str           # e.g. "00700"
    stock_name: str
    title: str
    date_time: str            # HKEX-reported datetime string (raw)
    file_link: str            # absolute URL to the PDF on hkexnews.hk
    news_id: str              # stable per-filing key used for dedup
    withdrawn: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------- Code normalization ----------------------------
def normalize_stock_code(stock_code: str | int) -> str:
    """Normalize to 5-digit HK code ('700' -> '00700', '0700.HK' -> '00700').

    Also handles HKEX multi-counter codes like '00700<BR/>80700' by taking
    the first code before any HTML tag or separator.
    """
    code = str(stock_code).strip().upper()
    # Strip HTML tags (e.g. "00700<BR/>80700" → "00700")
    if "<" in code:
        code = code.split("<")[0].strip()
    if code.endswith(".HK"):
        code = code[:-3]
    if code.isdigit():
        return code.zfill(5)
    return code


# ---------------------------- stockId lookup ----------------------------
_stock_id_cache: dict[str, tuple[str, str]] = {}
_stock_id_cache_lock = threading.Lock()


def get_stockid_and_name(
    client: httpx.Client,
    limiter: RateLimiter,
    stock_code: str,
) -> tuple[str, str]:
    """Resolve (stockId, name) for a HK code via the prefix.do JSONP API."""
    code = normalize_stock_code(stock_code)
    with _stock_id_cache_lock:
        if code in _stock_id_cache:
            return _stock_id_cache[code]

    callback = "callback"
    params = {
        "callback": callback,
        "lang": "ZH",
        "type": "A",
        "name": code,
        "market": "SEHK",
        "_": str(int(time.time() * 1000)),
    }
    resp = _rate_limited_get(client, limiter, STOCK_SEARCH_PREFIX, params)
    text = resp.text.strip()
    if not text.startswith(f"{callback}("):
        raise ValueError(f"Unexpected prefix.do response for {code}: {text[:100]}")
    payload = text[text.find("(") + 1 : text.rfind(")")]
    data = json.loads(payload)

    stock_infos = data.get("stockInfo", [])
    if not stock_infos:
        raise ValueError(f"stockInfo empty for {code}")

    # prefix.do 是前缀/模糊搜索，不能直接取第一条，否则当该代码不存在时会
    # 静默降级到无关股票（例如查 09899 → fallback 到 01810 小米 → 下载错 PDF）
    selected = None
    for info in stock_infos:
        # HKEX prefix.do has returned both "stockCode" and "code" at
        # different times — check both to be resilient.
        raw = info.get("stockCode", "") or info.get("code", "")
        if normalize_stock_code(raw) == code:
            selected = info
            break

    if selected is None:
        returned = ", ".join(
            normalize_stock_code(i.get("stockCode", "") or i.get("code", ""))
            for i in stock_infos[:5]
        )
        raise ValueError(
            f"No exact stockId match for {code} on HKEX prefix.do. "
            f"Got candidates: [{returned}]. "
            f"Check the ticker — may not be a listed SEHK stock."
        )

    stockid = str(selected.get("stockId", "")).strip()
    stock_name = str(selected.get("name", "")).strip()
    if not stockid:
        raise ValueError(f"stockId missing for {code}")

    with _stock_id_cache_lock:
        _stock_id_cache[code] = (stockid, stock_name)
    return stockid, stock_name


# ---------------------------- Buyback query ----------------------------
def _clean_html(raw: str) -> str:
    """Remove HTML tags and entities from raw HKEX fields.

    HKEX returns multi-counter codes like ``00700<BR/>80700`` and names
    with ``<BR/>`` or ``&nbsp;``. This strips all of them.
    """
    if not raw:
        return ""
    import re as _re
    s = _re.sub(r"<[^>]+>", " ", raw)            # <BR/>, <br>, etc.
    s = html.unescape(s)
    return " ".join(s.split()).strip()


def _extract_news_id(item: dict) -> str:
    """Pick the most stable identifier available for dedup."""
    for key in ("NEWS_ID", "FILE_ID", "FILE_LINK"):
        if item.get(key):
            return str(item[key])
    # Fallback: clean raw fields to avoid HTML artefacts in composite ID.
    clean_code = normalize_stock_code(item.get("STOCK_CODE", "?"))
    clean_title = _clean_html(item.get("TITLE", "?"))
    clean_dt = _clean_datetime(str(item.get("DATE_TIME", "?")))
    return f"{clean_code}|{clean_title}|{clean_dt}"


def _clean_datetime(raw: str) -> str:
    if not raw:
        return ""
    import re as _re
    s = _re.sub(r"<br/?>", " ", raw, flags=_re.IGNORECASE)
    return s.replace("\n", " ").strip()


def fetch_buyback_items(
    client: httpx.Client,
    limiter: RateLimiter,
    stock_code: str,
    start_yyyymmdd: str,
    end_yyyymmdd: str,
) -> list[BuybackItem]:
    """Fetch buyback announcements for ``stock_code`` in [start, end]."""
    stockid, resolved_name = get_stockid_and_name(client, limiter, stock_code)

    params = dict(PARAMS_TEMPLATE)
    params.update(BUYBACK_PARAMS)
    params["stockId"] = stockid
    params["fromDate"] = start_yyyymmdd
    params["toDate"] = end_yyyymmdd

    resp = _rate_limited_get(client, limiter, SEARCH_PREFIX, params)

    # Response is JSON whose "result" field is itself a JSON-encoded string.
    outer = json.loads(resp.text)
    data_list = json.loads(outer.get("result", "[]"))
    if not isinstance(data_list, list):
        return []

    code = normalize_stock_code(stock_code)
    items: list[BuybackItem] = []
    for raw in data_list:
        if not isinstance(raw, dict):
            continue
        title = _clean_html(raw.get("TITLE") or "")
        file_link = raw.get("FILE_LINK") or ""
        if file_link and not file_link.startswith("http"):
            file_link = PDF_URL_PREFIX + file_link
        items.append(
            BuybackItem(
                stock_code=code,
                stock_name=resolved_name or _clean_html(raw.get("STOCK_NAME") or ""),
                title=title,
                date_time=_clean_datetime(str(raw.get("DATE_TIME", ""))),
                file_link=file_link,
                news_id=_extract_news_id(raw),
            )
        )
    return items


# ---------------------------- All-market query ----------------------------
def fetch_buyback_all(
    start_yyyymmdd: str,
    end_yyyymmdd: str,
    rps: float = DEFAULT_RPS,
    *,
    strict: bool = False,
) -> list[BuybackItem]:
    """Fetch *every* HKEX buyback filing in [start, end] in one shot.

    Passes ``stockId=-1`` so the servlet returns the full market result.
    Uses ``rowRange=10000`` to avoid the default 2000-row truncation.

    .. warning::

       HKEX's ``titleSearchServlet`` silently truncates results when
       ``TOTAL_COUNT > rowRange``. A full-year window for the entire
       market typically produces 3000–5000 filings. If this function
       logs a WARNING about truncation, either increase ``rowRange``
       or narrow the date window.
    """
    params = dict(PARAMS_TEMPLATE)
    params.update(BUYBACK_PARAMS)
    params["stockId"] = "-1"
    params["rowRange"] = "10000"  # override 2000 default for all-market
    params["fromDate"] = start_yyyymmdd
    params["toDate"] = end_yyyymmdd

    limiter = RateLimiter(rps)
    with _make_shared_client() as client:
        resp = _rate_limited_get(client, limiter, SEARCH_PREFIX, params)

    outer = json.loads(resp.text)
    data_list = json.loads(outer.get("result", "[]"))
    if strict and ("result" not in outer or not isinstance(data_list, list)):
        raise ValueError("Invalid HKEX listing response")
    if not isinstance(data_list, list):
        return []

    # Warn if we hit the limit.
    if data_list:
        total_count = int(data_list[0].get("TOTAL_COUNT", 0))
        if len(data_list) < total_count:
            if strict:
                raise ValueError(f"HKEX returned only {len(data_list)} of {total_count} filings")
            logger.warning(
                "HKEX returned %d / %d rows — results truncated! "
                "Consider narrowing the date window or increasing rowRange.",
                len(data_list), total_count,
            )

    items: list[BuybackItem] = []
    for raw in data_list:
        if not isinstance(raw, dict):
            continue
        code = normalize_stock_code(raw.get("STOCK_CODE", ""))
        file_link = raw.get("FILE_LINK") or ""
        if file_link and not file_link.startswith("http"):
            file_link = PDF_URL_PREFIX + file_link
        items.append(
            BuybackItem(
                stock_code=code,
                stock_name=_clean_html(raw.get("STOCK_NAME") or ""),
                title=_clean_html(raw.get("TITLE") or ""),
                date_time=_clean_datetime(str(raw.get("DATE_TIME", ""))),
                file_link=file_link,
                news_id=_extract_news_id(raw),
                withdrawn="已經作廢" in str(raw.get("SHORT_TEXT", "")),
            )
        )
    logger.info("fetch_buyback_all done: %d / %d filings",
                len(items), int(data_list[0].get("TOTAL_COUNT", 0)) if data_list else 0)
    return items


def fetch_market_window(start: date, end: date) -> list[BuybackItem]:
    items = []
    for first, last in month_windows(start, end):
        items.extend(fetch_buyback_all(first.strftime("%Y%m%d"), last.strftime("%Y%m%d"), strict=True))
    return items


def group_by_stock(items: Iterable[BuybackItem]) -> dict[str, list[BuybackItem]]:
    out: dict[str, list[BuybackItem]] = {}
    for it in items:
        out.setdefault(it.stock_code, []).append(it)
    return out


# ---------------------------- Parallel driver ----------------------------
def _make_shared_client() -> httpx.Client:
    return httpx.Client(
        headers=HEADERS,
        timeout=HTTP_TIMEOUT,
        limits=HTTP_LIMITS,
        http2=False,
    )


def _prefetch_stock_ids(
    client: httpx.Client,
    limiter: RateLimiter,
    codes: list[str],
    max_workers: int,
    progress_every: int = 200,
) -> None:
    """Resolve stockIds for every code up front, in parallel.

    Failures are swallowed here — the per-ticker call below will re-raise
    the same failure (after cache miss) and it gets logged as a skip.
    """
    todo = [c for c in codes if c not in _stock_id_cache]
    if not todo:
        return

    logger.info("Prefetching %d stockIds...", len(todo))
    done = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(get_stockid_and_name, client, limiter, c): c for c in todo}
        for fut in as_completed(futs):
            code = futs[fut]
            try:
                fut.result()
            except Exception as e:
                logger.warning("stockId prefetch failed for %s: %s", code, e)
            done += 1
            if done % progress_every == 0:
                logger.info("  stockIds %d/%d", done, len(todo))


def fetch_buyback_for_tickers(
    tickers: Iterable[str],
    start_yyyymmdd: str,
    end_yyyymmdd: str,
    max_workers: int = DEFAULT_MAX_WORKERS,
    rps: float = DEFAULT_RPS,
    progress_every: int = 200,
) -> dict[str, list[BuybackItem]]:
    """Fetch buyback items for many tickers concurrently.

    Uses one shared ``httpx.Client`` (connection pooling) and a global
    ``RateLimiter`` shared across all worker threads, so 2000+ tickers
    stay under HKEX's effective rate limit.

    Args:
        max_workers: thread pool size. 20 is safe for HKEX.
        rps: global requests-per-second cap across ALL threads.
        progress_every: log a line every N completed tickers.
    """
    codes = [normalize_stock_code(t) for t in tickers]
    limiter = RateLimiter(rps)
    out: dict[str, list[BuybackItem]] = {}

    with _make_shared_client() as client:
        _prefetch_stock_ids(client, limiter, codes, max_workers, progress_every)

        def _one(code: str) -> tuple[str, list[BuybackItem]]:
            try:
                return code, fetch_buyback_items(
                    client, limiter, code, start_yyyymmdd, end_yyyymmdd
                )
            except Exception as e:
                logger.warning("fetch failed for %s: %s", code, e)
                return code, []

        logger.info(
            "Fetching buyback filings for %d tickers (workers=%d, rps=%s)",
            len(codes), max_workers, rps,
        )
        t0 = time.time()
        done = 0
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(_one, c) for c in codes]
            for fut in as_completed(futures):
                code, items = fut.result()
                out[code] = items
                done += 1
                if done % progress_every == 0:
                    logger.info("  fetched %d/%d  (%.1fs)", done, len(codes), time.time() - t0)
        logger.info("Done: %d tickers in %.1fs", len(codes), time.time() - t0)

    return out


# ---------------------------- Manual test ----------------------------
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    today = datetime.now().strftime("%Y%m%d")
    # last ~3 months window
    start = (datetime.now().replace(day=1)).strftime("%Y%m01")
    results = fetch_buyback_for_tickers(["00700", "09988", "03306"], start, today)
    for code, items in results.items():
        print(f"\n== {code}: {len(items)} filings ==")
        for it in items[:5]:
            print(f"  {it.date_time}  {it.title}")
            print(f"    {it.file_link}")
