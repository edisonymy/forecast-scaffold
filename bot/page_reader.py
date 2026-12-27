"""Single-use Sharp or Chromium reader inside the research sandbox with no model login.

The MCP server starts this file with the research Python in isolated mode. The verified
upstream module is installed by scripts/install_sharp.sh. No hosted connector, personal
session, separate search engine or JavaScript challenge executable is needed here.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


def save_data(download, deny):
    """Keep only an explicitly requested data file in the run's disposable directory."""
    import research_tools as rt

    rt.check_url(download.url.removeprefix("blob:"), deny)
    suffix = Path(download.suggested_filename).suffix.lower()
    if suffix not in {".csv", ".tsv", ".json", ".jsonl", ".xml", ".txt", ".xlsx", ".pdf"}:
        raise ValueError("unsupported data file")
    file = download.path()
    if not file or not 0 < file.stat().st_size <= 20 * 1024 * 1024:
        raise ValueError("empty or oversized download")
    data = file.read_bytes()
    head = data[:1024].lstrip().lower()
    if head.startswith((b"<!doctype html", b"<html", b"mz", b"\x7felf")):
        raise ValueError("unexpected file type")
    if suffix == ".pdf" and not data.startswith(b"%PDF-"):
        raise ValueError("invalid PDF")
    if suffix == ".xlsx" and not data.startswith(b"PK\x03\x04"):
        raise ValueError("invalid spreadsheet")
    if suffix not in (".pdf", ".xlsx") and b"\x00" in head:
        raise ValueError("not a text download")
    with tempfile.NamedTemporaryFile(prefix="data-", suffix=suffix, dir=os.environ["TMPDIR"],
                                     delete=False) as out:
        out.write(data)
    return f"saved {len(data)} bytes to {out.name}"


def rendered(url, deny, links, clicks, download):
    """Use a fresh browser, with optional read-only navigation and a final download."""
    import browse
    import research_tools as rt
    from playwright.sync_api import sync_playwright

    rt.check_url(url, deny)
    remaining = 120

    def allow(route):
        nonlocal remaining
        req = route.request
        remaining -= 1
        try:
            rt.check_url(req.url, deny)
        except rt.ToolError:
            return route.abort()
        if (remaining < 0 or req.method not in ("GET", "HEAD", "OPTIONS")
                or req.resource_type in ("image", "media", "font", "ping")):
            return route.abort()
        # The box's proxy also checks each connection, including redirected requests.
        route.continue_()

    # The driver looks up HOME during startup, even before launching Chromium.
    with contextlib.ExitStack() as stack:
        home = stack.enter_context(tempfile.TemporaryDirectory())
        os.environ.update(HOME=home, BROWSER_IN_SANDBOX="1")
        play = stack.enter_context(sync_playwright())
        browser = browse.launch(play)
        try:
            context = browser.new_context(service_workers="block", accept_downloads=bool(download))
            context.route("**/*", allow)
            context.route_web_socket("**/*", lambda ws: ws.close())
            page = context.new_page()
            response = page.goto(url, wait_until="domcontentloaded", timeout=17500)
            if not response or not 200 <= response.status < 300:
                raise ValueError("page unavailable")
            with contextlib.suppress(Exception):
                page.wait_for_load_state("networkidle", timeout=4500)
            rt.check_url(page.url, deny)
            note = ""

            def control(label):
                by_label = page.get_by_role("button", name=label, exact=True).or_(
                    page.get_by_role("link", name=label, exact=True))
                return by_label if by_label.count() else page.get_by_text(label, exact=True)

            for index, label in enumerate(clicks):
                try:
                    control(label).click(timeout=4000)
                    rt.check_url(page.url, deny)
                    with contextlib.suppress(Exception):
                        page.wait_for_load_state("networkidle", timeout=2200)
                except Exception:
                    note = f"click {index + 1} failed, remaining actions skipped"
                    break
            if download and not note:
                try:
                    with page.expect_download(timeout=9000) as pending:
                        control(download).click(timeout=4000)
                    note = save_data(pending.value, deny)
                except Exception:
                    note = "download failed or unsupported, no file saved"
            rt.check_url(page.url, deny)
            if links:
                listing = rt._TextExtractor(page.url)
                for label, href in page.eval_on_selector_all(
                    "a[href]", "a => a.slice(0,1000).map(e => [e.innerText || '', e.href])"
                ):
                    listing.add_link(label, href)
                body = listing.listing()
            else:
                body = page.evaluate(browse.TEXT) or ""
                for frame in page.frames[1:9]:
                    with contextlib.suppress(Exception):
                        rt.check_url(frame.url, deny)
                        inner = frame.evaluate(browse.TEXT)
                        if inner and len(inner) > 200:
                            body += f"\n\n[frame {frame.url[:150]}]\n{inner}"
            return {"url": page.url, "title": "" if links else page.title()[:500], "note": note,
                    "text": body[:rt.MAX_BYTES], "status": response.status}
        finally:
            browser.close()


def main() -> None:
    proxy = os.environ.get("HTTPS_PROXY", "")
    address = urlsplit(proxy)
    if (os.environ.get("SANDBOX_RUNTIME") != "1" or address.scheme != "http"
            or address.hostname not in ("localhost", "127.0.0.1") or not address.port):
        raise RuntimeError("no sandbox proxy")
    # Both locations are read-only inside the box. Never import code from a run's cwd.
    root = Path(__file__).resolve().parent
    sys.path[:0] = [str(root), sys.prefix]
    if not (root / "browse.py").exists() and root.name == "bot":
        sys.path.append(str(root.parent / "skills" / "forecast" / "scripts"))
    import research_tools

    request = json.load(sys.stdin)
    deny = tuple(request["deny"])
    if request.get("browser"):
        json.dump(rendered(request["url"], deny, request["links"], request["clicks"],
                           request["download"]), sys.stdout)
        return

    import sharp_fetch

    def via_box(session, url: str) -> None:
        # Upstream calls pin before EVERY request, including redirects. The box has no DNS
        # or direct sockets. Its authenticated proxy resolves and vets destinations instead.
        research_tools.check_url(url, deny)
        if "\\" in url or "%" in urlsplit(url).netloc:
            raise ValueError("ambiguous URL")
        session.curl_options = {sharp_fetch.CurlOpt.PROXY: proxy.encode(),
                                sharp_fetch.CurlOpt.NOPROXY: b""}

    sharp_fetch.pin = via_box
    if os.environ.get("FORECAST_NO_PREVIEW_AGENTS") == "1":
        sharp_fetch.AGENTS = ()
    page = research_tools.read_sharp(sharp_fetch, request["url"])
    research_tools.check_url(page["url"], deny)
    json.dump(page, sys.stdout)


if __name__ == "__main__":
    main()
