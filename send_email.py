"""
Build an HTML email digest of HKEX buyback announcements and send it via SMTP.

Reuses the 163-mail SMTP pattern from hkex-monitor-main/send_email.py:
address via HKEX_EMAIL_SENDER or .email_sender.local, password via HKEX_EMAIL_PASS.
"""

from __future__ import annotations

import html
import os
import re
import smtplib
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

from fetch_buyback import BuybackItem


def _date_only(raw: str) -> str:
    """Strip any trailing HH:MM[:SS] from an HKEX datetime string."""
    if not raw:
        return ""
    s = raw.strip()
    # Drop the first time-looking token and everything after it.
    s = re.split(r"\s+\d{1,2}:\d{2}", s, maxsplit=1)[0]
    return s.strip()


# HKEX DATE_TIME is "DD/MM/YYYY HH:MM[:SS]" — lex-compare is WRONG across
# months / years (e.g. "31/01" > "01/02"). Parse it properly.
_DT_RE = re.compile(
    r"(?P<d>\d{1,2})/(?P<m>\d{1,2})/(?P<y>\d{4})(?:\s+(?P<hh>\d{1,2}):(?P<mm>\d{1,2}))?"
)


def _parse_hkex_dt(s: str) -> datetime:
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

# ---------------------------- Email configuration ----------------------------
SMTP_SERVER = "smtp.163.com"
SMTP_PORT = 465


REPORT_CSS = """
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

  /* ---- Digest (summary) table — matches hkex-monitor-main ---- */
  .digest-table {
    border-collapse: collapse;
    width: 100%;
    background: #ffffff;
    box-shadow: 0 1px 3px rgba(0,0,0,0.08);
    border: 1px solid #d0d4da;
    margin-bottom: 20px;
    font-size: 13px;
  }
  .digest-table thead th {
    background: #e5e8ec;
    color: #1a1a1a;
    font-weight: 600;
    padding: 10px 12px;
    text-align: center;
    border-bottom: 1px solid #c5c9d0;
    white-space: nowrap;
  }
  .digest-table tbody td {
    padding: 8px 12px;
    border-bottom: 1px solid #e6e8ec;
    text-align: center;
    vertical-align: middle;
    white-space: nowrap;
  }
  .digest-table tbody tr:nth-child(even) td { background: #fafbfc; }
  .digest-table tbody tr:hover td { background: #eef4fb; }
  .digest-table td.idx { color: #6b7280; width: 36px; }
  .digest-table td.name { text-align: center; font-weight: 500; }
  .digest-table td.num { text-align: right; font-variant-numeric: tabular-nums; }
  .digest-table td.title {
    text-align: left;
    white-space: normal;
    max-width: 420px;
    line-height: 1.45;
  }
  .digest-table td.code {
    font-family: "SFMono-Regular", Menlo, Consolas, monospace;
    color: #6b7280;
    font-size: 12px;
  }
  .digest-table td.serial a { color: #2563eb; text-decoration: none; }
  .digest-table td.serial a:hover { text-decoration: underline; }
</style>
"""


def _row(idx: int, it: BuybackItem) -> str:
    title_txt = html.escape(it.title or "(无标题)")
    serial_html = ""
    if it.file_link:
        serial_html = (
            f'<a href="{html.escape(it.file_link)}" target="_blank">'
            f'{html.escape(it.news_id or "PDF")}</a>'
        )
    return (
        "<tr>"
        f'<td class="idx">{idx}</td>'
        f'<td>{html.escape(_date_only(it.date_time))}</td>'
        f'<td class="code">{html.escape(it.stock_code)}</td>'
        f'<td class="name">{html.escape(it.stock_name or "")}</td>'
        f'<td class="title">{title_txt}</td>'
        f'<td class="serial">{serial_html}</td>'
        "</tr>"
    )


def build_email_html(
    results: dict[str, list[BuybackItem]],
    start_label: str,
    end_label: str,
) -> tuple[str, int]:
    """Render the digest HTML. Returns (html_body, total_filings_kept)."""
    today_str = datetime.now().strftime("%Y-%m-%d")

    parts = [
        "<html><head><meta charset='utf-8'>",
        f"<title>HKEX 回购公告 — {today_str}</title>",
        REPORT_CSS,
        "</head><body>",
        f"<h1>HKEX 回购公告监控 — {today_str}</h1>",
        f'<div class="meta">窗口：{html.escape(start_label)} → {html.escape(end_label)}</div>',
    ]

    total = 0
    ordered = sorted(results.items(), key=lambda kv: kv[0])
    any_kept = False
    for code, items in ordered:
        if not items:
            continue
        any_kept = True
        total += len(items)
        # newest first
        items_sorted = sorted(items, key=lambda it: _parse_hkex_dt(it.date_time), reverse=True)
        display_name = items_sorted[0].stock_name or ""
        parts.append(f"<h2>{html.escape(display_name)}(股份代號：{html.escape(code)})</h2>")
        parts.append("<table class='digest-table'>")
        parts.append(
            "<thead><tr>"
            "<th>#</th><th>日期</th><th>股份代號</th><th>公司</th>"
            "<th>公告標題</th><th>表格序號</th>"
            "</tr></thead><tbody>"
        )
        for i, it in enumerate(items_sorted, 1):
            parts.append(_row(i, it))
        parts.append("</tbody></table>")

    if not any_kept:
        parts.append('<div class="empty">窗口内无新回购公告。</div>')

    parts.append("</body></html>")
    return "\n".join(parts), total


def send_html_email(html_body: str, subject: str) -> None:
    sender = os.getenv("HKEX_EMAIL_SENDER", "").strip()
    local_sender = Path(__file__).with_name(".email_sender.local")
    if not sender and local_sender.is_file():
        sender = local_sender.read_text(encoding="utf-8").strip()
    if not sender:
        raise RuntimeError("Set HKEX_EMAIL_SENDER or create .email_sender.local.")
    recipients = os.getenv("HKEX_EMAIL_RECEIVERS", "").split(",")
    recipients = [address.strip() for address in recipients if address.strip()] or [sender]
    password = os.getenv("HKEX_EMAIL_PASS")
    if not password:
        raise RuntimeError(
            "Environment variable HKEX_EMAIL_PASS is not set. "
            "Set it to the SMTP app password before running."
        )

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = subject
    msg.set_content(
        "This email contains an HTML-formatted HKEX buyback digest. "
        "Please view it in an HTML-compatible email client."
    )
    msg.add_alternative(html_body, subtype="html")

    if SMTP_PORT == 465:
        with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT) as server:
            server.login(sender, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
            server.starttls()
            server.login(sender, password)
            server.send_message(msg)

    print(f"Email sent to {len(recipients)} recipient(s).")
