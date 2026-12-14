"""Local Pages preview: uvicorn app:app --host 0.0.0.0 --port 8888"""

import logging
import re
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import sys
from fastapi import FastAPI
from starlette.responses import FileResponse, PlainTextResponse


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_site import ARCHIVES, build
from collect_market import market_months

PREVIEW = tempfile.TemporaryDirectory(prefix="hkex-site-")
PUBLIC_FILES = {"index.html", "announcements.html", "details.html", "insights.html",
                "report.css", "report.js", *ARCHIVES}


def preview_root():
    months = ROOT / "market-data"
    daily = ROOT / "daily-reports.json"
    # Keep "yesterday" and the rolling windows anchored to the local snapshot.
    now = datetime.fromtimestamp(daily.stat().st_mtime, ZoneInfo("Asia/Hong_Kong")) if daily.is_file() else None
    if now and all((months / f"{m}.json").is_file() for m in market_months(now.date())):
        dest = Path(PREVIEW.name) / "site"
        build(now, months, dest, daily)
        return dest
    if (ROOT / "site/index.html").is_file():
        return ROOT / "site"
    logging.warning("No full local dataset. Showing the two original HTML archives.")
    return ROOT / "docs"


DIRECTORY = preview_root()


app = FastAPI(title="港股回购报告", docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/api/health")
def health():
    return {"status": "ok", "reports": (DIRECTORY / "insights.html").is_file()}


@app.api_route("/{path:path}", methods=["GET", "HEAD"])
async def serve(path: str):
    path = path or "index.html"
    if path in PUBLIC_FILES or re.fullmatch(r"data/(announcements|details)-[0-9]{4}\.json", path):
        file = (DIRECTORY / path).resolve()
        if file.is_file() and file.is_relative_to(DIRECTORY.resolve()):
            return FileResponse(file, headers={"Cache-Control": "no-store"})
    return PlainTextResponse("Not found", status_code=404)
