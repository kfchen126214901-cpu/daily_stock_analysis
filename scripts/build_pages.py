#!/usr/bin/env python3
"""將 reports/ 內的每日分析報告生成靜態網站（輸出到 site/）。

輸入檔名格式（由 main.py 產生）：
  reports/report_YYYYMMDD.md          個股決策儀表板
  reports/market_review_YYYYMMDD.md   大盤回顧

安全：只讀取 reports/*.md；輸出前會遮蔽疑似金鑰／Webhook 的字串，
並跳脫報告中的原始 HTML。不會讀取 .env 或任何環境變數。

用法：python scripts/build_pages.py [--reports reports] [--out site]
"""
from __future__ import annotations

import argparse
import html
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    import markdown2
except ImportError:  # pragma: no cover
    sys.exit("缺少 markdown2，請先執行 pip install markdown2")

try:  # 選用：將簡體轉為台灣繁體
    from opencc import OpenCC

    _CC = OpenCC("s2twp")
except Exception:  # pragma: no cover
    _CC = None

FILE_RE = re.compile(r"^(report|market_review)_(\d{8})\.md$")

# 疑似機密字串，輸出前一律遮蔽
SECRET_PATTERNS = [
    re.compile(r"https://(?:discord(?:app)?\.com)/api/webhooks/\S+"),
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\btvly-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|webhook[_-]?url)\s*[:=]\s*\S+"),
]

CSS = """
:root{--bg:#f6f7f9;--panel:#fff;--fg:#1f2933;--mut:#6b7785;--line:#e3e7ec;--acc:#2563eb;--side:#fff}
@media(prefers-color-scheme:dark){:root{--bg:#0e1116;--panel:#161b22;--fg:#e6edf3;--mut:#8b949e;--line:#2a313c;--acc:#58a6ff;--side:#12161d}}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--fg);line-height:1.75;
font-family:-apple-system,BlinkMacSystemFont,"Noto Sans TC","PingFang TC","Microsoft JhengHei",sans-serif}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
.layout{display:flex;min-height:100vh}
aside{width:240px;flex:none;background:var(--side);border-right:1px solid var(--line);padding:1.2rem 1rem;position:sticky;top:0;height:100vh;overflow:auto}
aside h1{font-size:1.05rem;margin:0 0 1rem}
aside a{display:block;padding:.4rem .7rem;border-radius:8px;color:var(--fg);font-size:.95rem}
aside a:hover{background:var(--bg);text-decoration:none}
aside a.cur{background:var(--acc);color:#fff}
main{flex:1;min-width:0;max-width:920px;margin:0 auto;padding:1.5rem 1.2rem 4rem}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:1rem 1.4rem;margin:1rem 0}
.meta{color:var(--mut);font-size:.9rem}
h1,h2,h3{line-height:1.35}
table{border-collapse:collapse;width:100%;display:block;overflow-x:auto;margin:1rem 0}
th,td{border:1px solid var(--line);padding:.45rem .7rem;text-align:left}th{background:var(--bg)}
blockquote{margin:1rem 0;padding:.1rem 1rem;border-left:4px solid var(--acc);color:var(--mut)}
code{background:var(--bg);padding:.1rem .35rem;border-radius:4px}
pre{overflow-x:auto;background:var(--bg);padding:1rem;border-radius:8px}
footer{color:var(--mut);font-size:.85rem;text-align:center;margin-top:2rem}
.dates{display:flex;flex-wrap:wrap;gap:.5rem;margin:.5rem 0 1rem}
.dates a{border:1px solid var(--line);border-radius:999px;padding:.2rem .8rem;font-size:.9rem;background:var(--panel)}
.dates a.cur{background:var(--acc);border-color:var(--acc);color:#fff}
@media(max-width:800px){.layout{display:block}aside{display:none}}
@media(min-width:801px){.dates.mobile{display:none}}
"""

PAGE = """<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{title} ｜台股日報</title>
<link rel="stylesheet" href="{root}style.css"></head>
<body><div class="layout">
<aside><h1>📈 台股日報</h1>{side}</aside>
<main>
<div class="dates mobile">{chips}</div>
{body}
<footer>內容由 AI 自動產生，僅供參考，不構成投資建議。建置時間：{built}</footer>
</main></div></body></html>"""


def conv(text: str) -> str:
    return _CC.convert(text) if _CC else text


def redact(text: str) -> str:
    for pat in SECRET_PATTERNS:
        text = pat.sub("［已遮蔽］", text)
    return text


def render_md(text: str) -> str:
    text = redact(conv(text))
    text = text.replace("<", "&lt;")  # 不信任報告中的原始 HTML
    out = markdown2.markdown(
        text, extras=["tables", "fenced-code-blocks", "break-on-newline", "cuddled-lists"]
    )
    return re.sub(r'(?i)href="\s*(javascript|data|vbscript):[^"]*"', 'href="#"', out)


def pretty(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:]}"


def extract_summary(md: str) -> str:
    """取出「分析結果摘要」段落（個股決策總覽）。找不到則回傳前 15 行。"""
    m = re.search(r"(?ms)^##\s*[^\n]*(?:摘要|摘要)[^\n]*\n(.*?)(?=^##\s|\Z)", conv(md))
    if m:
        return m.group(0).strip()
    return "\n".join(md.splitlines()[:15])


def collect(reports: Path) -> dict[str, dict[str, Path]]:
    days: dict[str, dict[str, Path]] = {}
    for f in sorted(reports.glob("*.md")):
        m = FILE_RE.match(f.name)
        if not m:
            continue
        try:
            datetime.strptime(m.group(2), "%Y%m%d")
        except ValueError:
            continue
        days.setdefault(m.group(2), {})[m.group(1)] = f
    return days


def sidebar(dates: list[str], cur: str | None, root: str, home_cur: bool) -> tuple[str, str]:
    side = [f'<a href="{root}index.html" class="{"cur" if home_cur else ""}">🏠 最新總覽</a>']
    chips = [f'<a href="{root}index.html" class="{"cur" if home_cur else ""}">最新</a>']
    for d in dates:
        c = "cur" if d == cur else ""
        side.append(f'<a href="{root}daily/{d}.html" class="{c}">{pretty(d)}</a>')
        chips.append(f'<a href="{root}daily/{d}.html" class="{c}">{pretty(d)}</a>')
    return "\n".join(side), "".join(chips)


def day_body(d: str, files: dict[str, Path], overview_only: bool = False) -> str:
    parts = [f'<h1>{pretty(d)} 台股日報</h1>']
    report = files.get("report")
    review = files.get("market_review")
    if overview_only and report:
        text = report.read_text("utf-8")
        parts.append(f'<div class="card">{render_md(extract_summary(text))}'
                     f'<p><a href="daily/{d}.html">查看完整個股報告 →</a></p></div>')
    elif report:
        parts.append(f'<div class="card">{render_md(report.read_text("utf-8"))}</div>')
    if review:
        parts.append(f'<div class="card">{render_md(review.read_text("utf-8"))}</div>')
    if not report and not review:
        parts.append('<div class="card">當日無報告。</div>')
    return "\n".join(parts)


def build(reports: Path, out: Path) -> int:
    days = collect(reports)
    dates = sorted(days, reverse=True)
    if out.exists():
        shutil.rmtree(out)
    (out / "daily").mkdir(parents=True)
    (out / "style.css").write_text(CSS, encoding="utf-8")
    (out / ".nojekyll").write_text("")
    built = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lang = "zh-Hant" if _CC else "zh"

    for d in dates:
        side, chips = sidebar(dates, d, "../", False)
        (out / "daily" / f"{d}.html").write_text(
            PAGE.format(lang=lang, title=pretty(d), root="../", side=side, chips=chips,
                        body=day_body(d, days[d]), built=built), encoding="utf-8")

    side, chips = sidebar(dates, None, "", True)
    if dates:
        body = day_body(dates[0], days[dates[0]], overview_only=True)
        title = f"{pretty(dates[0])} 決策總覽"
    else:
        body = '<h1>台股日報</h1><div class="card">尚無報告，請等待首次排程執行。</div>'
        title = "首頁"
    (out / "index.html").write_text(
        PAGE.format(lang=lang, title=title, root="", side=side, chips=chips, body=body, built=built),
        encoding="utf-8")
    return len(dates)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reports", default="reports")
    ap.add_argument("--out", default="site")
    a = ap.parse_args()
    n = build(Path(a.reports), Path(a.out))
    print(f"已產生 {n} 天報告 -> {a.out}/index.html（繁體轉換：{'開' if _CC else '關'}）")


if __name__ == "__main__":
    main()
