"""Render a Markdown document to PDF with headless Chrome or Edge.

    python scripts/md_to_pdf.py reports/research_paper.md

Writes an HTML file next to the input (and the PDF beside it) unless --html-only
is passed. No third-party service and no LaTeX install are required: markdown-it-py
produces the HTML, and the browser that is already installed prints it.
"""

import argparse
import html as html_mod
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

BROWSER_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]

CSS = """
@page { size: A4; margin: 17mm 15mm; }
* { box-sizing: border-box; }
body {
  font-family: Georgia, "Times New Roman", serif;
  font-size: 10.5pt; line-height: 1.5; color: #111; margin: 0;
  -webkit-print-color-adjust: exact; print-color-adjust: exact;
}
h1 { font-size: 19pt; line-height: 1.25; text-align: center; margin: 0 0 6pt; }
h2 {
  font-size: 13pt; margin: 20pt 0 6pt; padding-bottom: 3pt;
  border-bottom: 1px solid #c8c8c8; page-break-after: avoid;
}
h3 { font-size: 11.5pt; margin: 15pt 0 4pt; page-break-after: avoid; }
p { margin: 0 0 7pt; text-align: justify; }
.meta { text-align: center; font-size: 9.5pt; color: #444; margin: 0 0 14pt; }
.meta .row { display: block; }
a { color: #14507d; text-decoration: none; word-break: break-word; }
code {
  font-family: Consolas, "Courier New", monospace; font-size: 9pt;
  background: #f2f2f2; padding: 0 2pt; border-radius: 2px;
}
pre {
  background: #f6f6f6; border: 1px solid #ddd; border-radius: 3px;
  padding: 8pt 10pt; font-size: 9pt; line-height: 1.4;
  page-break-inside: avoid; overflow-wrap: break-word; white-space: pre-wrap;
}
pre code { background: none; padding: 0; }
blockquote {
  margin: 8pt 0; padding: 2pt 0 2pt 10pt; border-left: 3px solid #c8c8c8; color: #333;
}
table {
  border-collapse: collapse; width: 100%; margin: 9pt 0;
  font-size: 9pt; page-break-inside: avoid;
}
th, td { border: 1px solid #9a9a9a; padding: 3.5pt 5pt; text-align: left; vertical-align: top; }
th { background: #efefef; font-weight: bold; }
td:first-child, th:first-child { white-space: nowrap; }
tbody tr:nth-child(even) { background: #fafafa; }
img {
  display: block; max-width: 74%; height: auto; margin: 10pt auto;
  page-break-inside: avoid; border: 1px solid #e0e0e0;
}
ul, ol { margin: 0 0 7pt; padding-left: 18pt; }
li { margin-bottom: 3pt; text-align: justify; }
hr { border: 0; border-top: 1px solid #ccc; margin: 14pt 0; }
"""


def find_browser(explicit: str | None) -> str:
    if explicit:
        return explicit
    for name in ("chrome", "google-chrome", "chromium", "msedge", "microsoft-edge"):
        found = shutil.which(name)
        if found:
            return found
    for path in BROWSER_CANDIDATES:
        if Path(path).exists():
            return path
    raise SystemExit("No Chrome or Edge found. Pass --browser <path to chrome.exe or msedge.exe>.")


def markdown_to_html(text: str) -> str:
    from markdown_it import MarkdownIt

    md = MarkdownIt("commonmark")
    md.enable("table")
    md.enable("strikethrough")

    # Lift the title metadata out of the body so it can be centred under the title.
    meta_pattern = re.compile(r"^\*\*(Authors|Artifact|Version):\*\*\s*(.+)$", re.M)
    meta = meta_pattern.findall(text)
    text = meta_pattern.sub("", text)

    body = md.render(text)
    if meta:
        rows = "".join(
            f'<span class="row"><strong>{html_mod.escape(k)}:</strong> {html_mod.escape(v.strip())}</span>'
            for k, v in meta
        )
        block = f'<div class="meta">{rows}</div>'
        body = body.replace("</h1>", "</h1>\n" + block, 1)
    return body


def build_html(md_path: Path, html_path: Path) -> Path:
    text = md_path.read_text(encoding="utf-8")
    title = next(
        (line.lstrip("# ").strip() for line in text.splitlines() if line.startswith("# ")),
        md_path.stem,
    )
    document = (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{html_mod.escape(title)}</title>\n"
        f"<style>{CSS}</style>\n</head>\n<body>\n"
        f"{markdown_to_html(text)}\n</body>\n</html>\n"
    )
    html_path.write_text(document, encoding="utf-8")
    return html_path


def to_pdf(browser: str, html_path: Path, pdf_path: Path) -> None:
    # Keep the scratch profile inside the working tree: restricted environments
    # deny writes to the default profile location.
    log_path = pdf_path.with_suffix(".browser.log")
    with tempfile.TemporaryDirectory(prefix=".md2pdf-", dir=str(pdf_path.parent)) as profile:
        url = html_path.resolve().as_uri()
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-extensions",
            "--no-pdf-header-footer",
            "--allow-file-access-from-files",
            f"--user-data-dir={profile}",
            f"--print-to-pdf={pdf_path.resolve()}",
            url,
        ]
        # Redirect to a file rather than a pipe: confined environments can refuse
        # the named pipes that subprocess capture would create.
        with open(log_path, "wb") as log:
            subprocess.run(cmd, stdout=log, stderr=log, timeout=180)
        if not pdf_path.exists():
            with open(log_path, "wb") as log:
                subprocess.run(
                    [c.replace("--headless=new", "--headless") for c in cmd],
                    stdout=log,
                    stderr=log,
                    timeout=180,
                )
    if not pdf_path.exists():
        detail = log_path.read_text(encoding="utf-8", errors="replace").strip()
        raise SystemExit(f"Browser did not produce {pdf_path}\n{detail}")
    log_path.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("markdown", type=Path)
    ap.add_argument("-o", "--output", type=Path, help="PDF path (default: beside the input)")
    ap.add_argument("--html-only", action="store_true", help="stop after writing the HTML")
    ap.add_argument("--browser", help="path to chrome.exe or msedge.exe")
    args = ap.parse_args()

    md_path = args.markdown.resolve()
    if not md_path.is_file():
        raise SystemExit(f"Not found: {md_path}")

    pdf_path = args.output.resolve() if args.output else md_path.with_suffix(".pdf")
    html_path = md_path.with_suffix(".html")
    build_html(md_path, html_path)
    print(f"HTML  {html_path}")
    if args.html_only:
        return 0

    to_pdf(find_browser(args.browser), html_path, pdf_path)
    print(f"PDF   {pdf_path}  ({pdf_path.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
