"""Build the demo's front page, a static site for GitHub Pages: ``python -m front_page.build --demo-url URL``.

The live demo runs on a free host that sleeps when nobody uses it. This page loads at once, shows a real
report, and wakes the demo while the visitor reads. The report is the demo's finished sample, drawn with the
app's own view model, macros and stylesheet, so the two always look the same.
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from app.artwork import PAGE_LOOKS, poll_look
from app.demo import SAMPLES, load_sample
from app.report_view import load_report, simple_view
from pipeline.config import REPO_ROOT

HERE = Path(__file__).parent
STATIC = REPO_ROOT / "app" / "static"


def check_demo_url(url: str) -> str:
    """The demo's address without a path. Only https, as it goes into links and the security policy."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("the demo URL must look like https://fairtake-demo.onrender.com")
    return f"https://{parts.netloc}"


def build(demo_url: str, out: Path) -> None:
    demo_url = check_demo_url(demo_url)
    sample = load_sample(SAMPLES[0])
    env = Environment(loader=FileSystemLoader([HERE, REPO_ROOT / "app" / "templates"]), autoescape=True,
                      undefined=StrictUndefined)
    html = env.get_template("index.html").render(
        demo_url=demo_url, look=PAGE_LOOKS["home"], sample_look=poll_look(0), answers=sample.responses,
        view=simple_view(load_report(sample.report), sample.question), csrf_field="", csrf_token="")
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(html, encoding="utf-8", newline="\n")
    shutil.copy(HERE / "wake.js", out)
    shutil.copy(STATIC / "favicon.svg", out)
    for folder in ("css", "fonts"):  # the stylesheet finds the fonts beside it
        shutil.copytree(STATIC / folder, out / folder, dirs_exist_ok=True)


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m front_page.build")
    p.add_argument("--demo-url", required=True)
    p.add_argument("--out", type=Path, default=REPO_ROOT / "_site")
    args = p.parse_args()
    try:
        build(args.demo_url, args.out)
    except ValueError as e:
        p.error(str(e))
    print(f"built {args.out}")


if __name__ == "__main__":
    main()
