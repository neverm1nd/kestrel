"""Turn a daily review markdown file into a simple HTML page for the dashboard's /reports/file route.

Usage: md_to_html.py IN.md OUT.html
Handles headings, bullets, pipe tables, bold and paragraphs. Text is escaped; no scripts are emitted.
"""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path


def _inline(s: str) -> str:
    s = html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<![\w*])_(.+?)_(?![\w*])", r"<i>\1</i>", s)
    return s


def convert(md: str, title: str) -> str:
    out, para, lst, table = [], [], False, []

    def flush_para():
        nonlocal para
        if para:
            out.append("<p>" + _inline(" ".join(para)) + "</p>")
            para = []

    def flush_list():
        nonlocal lst
        if lst:
            out.append("</ul>")
            lst = False

    def flush_table():
        nonlocal table
        if table:
            rows = [r for r in table if not re.match(r"^\|?\s*-+", r)]
            cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
            out.append("<table>")
            for i, row in enumerate(cells):
                tag = "th" if i == 0 else "td"
                out.append("<tr>" + "".join(f"<{tag}>{_inline(c)}</{tag}>" for c in row) + "</tr>")
            out.append("</table>")
            table = []

    for raw in md.splitlines():
        line = raw.rstrip()
        if line.startswith("|"):
            flush_para(); flush_list(); table.append(line); continue
        flush_table()
        if not line.strip():
            flush_para(); flush_list(); continue
        m = re.match(r"^(#{1,3}) (.*)", line)
        if m:
            flush_para(); flush_list()
            n = len(m.group(1))
            out.append(f"<h{n}>{_inline(m.group(2))}</h{n}>")
            continue
        if line.startswith("- "):
            flush_para()
            if not lst:
                out.append("<ul>"); lst = True
            out.append("<li>" + _inline(line[2:]) + "</li>")
            continue
        flush_list()
        para.append(line.strip())
    flush_para(); flush_list(); flush_table()
    body = "\n".join(out)
    return (
        "<!doctype html><html><head><meta charset='utf-8'><title>" + html.escape(title) + "</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:760px;margin:24px auto;padding:0 16px;"
        "background:#111;color:#eee;line-height:1.5}h1,h2{color:#fff}table{border-collapse:collapse;width:100%}"
        "th,td{border-bottom:1px solid #333;padding:6px;text-align:left}li{margin:4px 0}</style>"
        "</head><body>\n" + body + "\n</body></html>\n"
    )


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__); raise SystemExit(2)
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    text = src.read_text(encoding="utf-8")
    first = next((l for l in text.splitlines() if l.startswith("# ")), src.stem)
    dst.write_text(convert(text, first[2:]), encoding="utf-8")
    print(f"wrote {dst}")
