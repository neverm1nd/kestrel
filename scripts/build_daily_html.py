"""
Build the HTML daily report from the files the chart-trader skill writes:

    python scripts/build_daily_html.py --date 2026-12-04

Reads   reports/daily/<date>.md            the written view
        reports/daily/<date>_data.md       the level table (from chart_trader_report.py)
        reports/daily/<date>_ideas.json    trade ideas: headline, dek, kpis, ideas[]
        reports/daily/charts/<date>/*.png
Writes  reports/daily/<date>_trades.json   ideas priced and ranked by scanner/trade_quality.py
        reports/daily/<date>.html          the page, served at /reports/file/<date>.html

Pricing needs a Kite login for the day (quotes only; nothing is placed). With --reuse it rebuilds
the page from an existing <date>_trades.json without calling Kite.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

REPORTS = ROOT / "reports" / "daily"
TEMPLATE = ROOT / "reports" / "template" / "daily.html"


def _inline(t: str) -> str:
    t = html.escape(t, quote=False)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?!\w)", r"<i>\1</i>", t)
    return t


def md_to_html(md: str) -> str:
    """Small Markdown subset used by the reports: headings, bullets, bold, italics, code, rules, paragraphs."""
    out, para, in_list = [], [], False

    def flush():
        nonlocal para
        if para:
            out.append("<p>" + _inline(" ".join(para)) + "</p>")
            para = []

    for line in md.splitlines():
        s = line.rstrip()
        bullet = re.match(r"^\s*[-*]\s+(.*)", s)
        if bullet:
            flush()
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append("<li>" + _inline(bullet.group(1)) + "</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        h = re.match(r"^(#{1,4})\s+(.*)", s)
        if h:
            flush()
            lvl = min(len(h.group(1)) + 1, 4)          # page owns h1
            out.append(f"<h{lvl}>{_inline(h.group(2))}</h{lvl}>")
        elif s.strip() in ("---", "***"):
            flush()
            out.append("<hr>")
        elif not s.strip():
            flush()
        else:
            para.append(s.strip())
    flush()
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def parse_levels(md: str) -> list[list[str]]:
    rows = []
    for line in md.splitlines():
        if line.startswith("|") and not line.startswith("|---") and "Symbol" not in line:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            rows.append([("" if c in ("nan", "%", "nan%") else c) for c in cells])
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="Build the HTML daily report")
    ap.add_argument("--date", required=True, help="report date YYYY-MM-DD")
    ap.add_argument("--reuse", action="store_true", help="use the existing <date>_trades.json, no Kite calls")
    args = ap.parse_args()
    day = args.date
    report_md = REPORTS / f"{day}.md"
    if not report_md.exists():
        print(f"Missing {report_md}")
        return 1
    ideas_path, trades_path = REPORTS / f"{day}_ideas.json", REPORTS / f"{day}_trades.json"
    meta = json.loads(ideas_path.read_text(encoding="utf-8")) if ideas_path.exists() else {"ideas": []}

    if args.reuse and trades_path.exists():
        priced = json.loads(trades_path.read_text(encoding="utf-8"))
    elif meta.get("ideas"):
        from kite.auth import KiteAuth
        from scanner import trade_quality as tq
        auth = KiteAuth()
        if not auth.is_authenticated:
            print("Not logged in to Kite today. Log in from the dashboard first, or use --reuse.")
            return 1
        priced = tq.evaluate_ideas(auth.get_kite(), meta["ideas"])
        trades_path.write_text(json.dumps(priced, indent=1, default=str), encoding="utf-8")
    else:
        priced = {"ideas": []}

    data_md = REPORTS / f"{day}_data.md"
    charts = sorted(p.stem for p in (REPORTS / "charts" / day).glob("*.png")) if (REPORTS / "charts" / day).exists() else []
    page = {
        "date": day, "headline": meta.get("headline") or f"Daily chart report, {day}",
        "dek": meta.get("dek", ""), "kpis": meta.get("kpis", []), "notes": meta.get("notes", []),
        "report_html": md_to_html(report_md.read_text(encoding="utf-8")),
        "levels": parse_levels(data_md.read_text(encoding="utf-8")) if data_md.exists() else [],
        "charts": charts, "priced": priced,
    }
    blob = json.dumps(page, default=str).replace("</", "<\\/")
    out = TEMPLATE.read_text(encoding="utf-8").replace("/*__DATA__*/null", blob)
    out = out.replace("__TITLE__", html.escape(f"Daily chart report, {day}"))
    (REPORTS / f"{day}.html").write_text(out, encoding="utf-8")
    n = len(priced.get("ideas", []))
    picked = sum(1 for i in priced.get("ideas", []) if i.get("selected"))
    print(f"Wrote {REPORTS / (day + '.html')}: {n} ideas priced, {picked} selected")
    return 0


if __name__ == "__main__":
    sys.exit(main())
