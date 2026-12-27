#!/usr/bin/env python3
"""Open a web page in a headless browser and print what a person would see.

For pages whose numbers only appear once their scripts have run: dashboards, charts, live tables,
results behind a button. It also saves the data files the page loaded (the JSON or CSV behind a
chart), which often hold the whole series.

    python browse.py URL [--click TEXT]... [--find TEXT] [--wait SECONDS] [--save DIR] [--shot]

Needs the ``playwright`` package and a browser: its own (``playwright install chromium``) or
Chrome. Says so and exits 3 without them. For forms, menus or scrolling, write a short Playwright
script that starts the browser with ``launch``. It tells every site what it is and does not try to
get past robot checks.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

DATA = re.compile(r"json|csv|xml|event-stream|excel|spreadsheet", re.I)
#: Data files that are about the visitor or the site, not its subject.
NOISE = re.compile(r"google-analytics|googletagmanager|doubleclick|cookie|consent|onetrust|privacy|"
                   r"sentry|segment\.(io|com)|hotjar|newrelic|nr-data|datadog|piwik|matomo|"
                   r"amplitude|optimizely|adservice|manifest\.json|/load\.php|/locales?/|i18n|"
                   r"translations?|\.svg|/fonts?/", re.I)
MAX_FILE, MAX_FILES = 20_000_000, 40
#: Seconds before a page that never answers is given up.
GIVE_UP = 100
#: innerText leaves out what sits inside web components.
TEXT = """() => {
  const seen = [document.body ? document.body.innerText : ''];
  const inside = root => root.querySelectorAll('*').forEach(e => {
    if (!e.shadowRoot) return;
    for (const c of e.shadowRoot.children)
      if (c.innerText && !/^(STYLE|SCRIPT)$/.test(c.tagName)) seen.push(c.innerText);
    inside(e.shadowRoot);
  });
  inside(document);
  return seen.join('\\n');
}"""


def proxy() -> dict[str, str] | None:
    """The proxy the environment names, the way Playwright takes it."""
    url = urlsplit(os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or "")
    if not url.hostname:
        return None
    found = {"server": f"{url.scheme}://{url.hostname}:{url.port or 80}"}
    if url.username:
        found |= {"username": unquote(url.username), "password": unquote(url.password or "")}
    return found


def launch(play: Any) -> Any:
    """Playwright's own browser, else the machine's Chrome."""
    options = {"proxy": proxy(), "args": ["--disable-dev-shm-usage"],
               # Chrome's own sandbox cannot start inside another one, which then is the wall.
               "chromium_sandbox": not os.environ.get("BROWSER_IN_SANDBOX")}
    try:
        return play.chromium.launch(**options)
    except Exception as own:  # noqa: BLE001 - whatever is wrong with it, try the other
        try:
            return play.chromium.launch(channel="chrome", **options)
        except Exception as chrome:
            raise RuntimeError(f"{first_line(own)}; Chrome: {first_line(chrome)}") from chrome


def first_line(error: Exception) -> str:
    return str(error).strip().split("\n")[0][:200]


def view(browser: Any, url: str, clicks: list[str], wait: float, save: Path,
         shot: bool = False) -> dict[str, Any]:
    """The page's text and the data files it loaded. ``wait``: most seconds to let it settle."""
    context = browser.new_context(viewport={"width": 1400, "height": 2400},
                                  service_workers="block")
    page = context.new_page()
    page.set_default_timeout(15_000)
    loaded: list[Any] = []

    def keep(response: Any) -> None:
        if (len(loaded) < MAX_FILES and response.status < 400 and not NOISE.search(response.url)
                and DATA.search(response.headers.get("content-type", ""))):
            loaded.append(response)

    def settle() -> None:
        with contextlib.suppress(Exception):  # a live page never goes quiet: read it as it is
            page.wait_for_load_state("networkidle", timeout=wait * 1000)

    page.on("response", keep)
    first = page.goto(url, wait_until="domcontentloaded", timeout=45_000)
    settle()
    notes = []
    for label in clicks:
        try:
            page.get_by_text(label).first.click(timeout=8000)
            settle()
        except Exception as exc:  # noqa: BLE001 - say so, and show the page anyway
            notes.append(f"could not click {label!r}: {first_line(exc)}")
    text = page.evaluate(TEXT) or ""
    for frame in page.frames[1:]:
        try:
            inner = (frame.evaluate(TEXT) or "").strip()
        except Exception:  # noqa: BLE001 - a frame can go away while it is read
            continue
        if len(inner) > 200:
            text += f"\n\n[frame {frame.url[:150]}]\n{inner}"
    files = []
    save.mkdir(parents=True, exist_ok=True)
    for response in loaded:
        try:
            body = response.body()
        except Exception:  # noqa: BLE001 - the browser may have dropped it
            continue
        if 200 <= len(body) <= MAX_FILE:
            kind = "csv" if "csv" in response.headers["content-type"] else "json"
            path = save / f"data{len(files)}.{kind}"
            path.write_bytes(body)
            files.append((response.url, len(body), path))
    if shot:
        page.screenshot(path=str(save / "page.png"))
    return {"url": page.url, "status": first.status if first else 0, "title": page.title(),
            "text": re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip(), "files": files,
            "notes": notes}


def report(seen: dict[str, Any], find: str | None, max_chars: int) -> str:
    text, status = seen["text"], seen["status"]
    lines = [f"{seen['url']} | HTTP {status} | {seen['title']} | {len(text)} characters",
             *(f"note: {note}" for note in seen["notes"])]
    if status >= 400:
        lines.append("note: the site refused this browser or has no such page. "
                     "references/data-sources.md lists open data addresses for some sites.")
    elif not text:
        lines.append("note: no visible text. A longer --wait may help, or --shot to see the page.")
    if find:
        rows = text.split("\n")
        near = sorted({j for i, row in enumerate(rows) if find.lower() in row.lower()
                       for j in range(max(0, i - 4), min(len(rows), i + 5))})
        text = "\n".join(rows[j] for j in near) or f"({find!r} is not on the page)"
    lines.append(text[:max_chars])
    if len(text) > max_chars:
        lines.append(f"[cut at {max_chars} of {len(text)} characters: --find or --max-chars]")
    if seen["files"]:
        lines.append("\nData files the page loaded:")
        lines += [f"  {path} | {size} bytes | {url[:300]}"
                  for url, size, path in sorted(seen["files"], key=lambda f: -f[1])]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read a page in a headless browser.")
    parser.add_argument("url")
    parser.add_argument("--click", action="append", default=[], metavar="TEXT",
                        help="click the first thing with this text (repeatable, in order)")
    parser.add_argument("--find", metavar="TEXT", help="print only the lines around this text")
    parser.add_argument("--wait", type=float, default=10, help="most seconds to let it settle")
    parser.add_argument("--save", type=Path, default=Path("page-data"),
                        help="folder for the data files the page loaded")
    parser.add_argument("--shot", action="store_true", help="also save page.png there")
    parser.add_argument("--max-chars", type=int, default=30_000)
    args = parser.parse_args(argv)
    if not args.url.startswith(("http://", "https://")):
        parser.error("only http(s) addresses")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("no browser here: the playwright package is not installed", file=sys.stderr)
        return 3

    def give_up() -> None:
        print(f"the page did not open: no answer in {GIVE_UP} seconds", file=sys.stderr, flush=True)
        os._exit(1)

    timer = threading.Timer(GIVE_UP, give_up)
    timer.daemon = True
    timer.start()
    with sync_playwright() as play:
        try:
            browser = launch(play)
        except RuntimeError as exc:
            print(f"no browser here: {exc}", file=sys.stderr)
            return 3
        try:
            seen = view(browser, args.url, args.click, args.wait, args.save, args.shot)
        except Exception as exc:  # noqa: BLE001
            advice = (" (this address is a file: download it with curl)"
                      if "Download is starting" in str(exc) else "")
            print(f"the page did not open: {first_line(exc)}{advice}", file=sys.stderr)
            return 1
        print(report(seen, args.find, args.max_chars), flush=True)
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
