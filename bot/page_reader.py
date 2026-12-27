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


def rendered(url, deny, links):
    """Use the skill's browser in a disposable context. No clicks or downloaded files."""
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

    with tempfile.TemporaryDirectory() as home, sync_playwright() as play:
        os.environ.update(HOME=home, BROWSER_IN_SANDBOX="1")
        browser = browse.launch(play)
        try:
            context = browser.new_context(service_workers="block", accept_downloads=False)
            context.route("**/*", allow)
            context.route_web_socket("**/*", lambda ws: ws.close())
            page = context.new_page()
            response = page.goto(url, wait_until="domcontentloaded", timeout=17500)
            if not response or not 200 <= response.status < 300:
                raise ValueError("page unavailable")
            with contextlib.suppress(Exception):
                page.wait_for_load_state("networkidle", timeout=4500)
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
            return {"url": page.url, "title": "" if links else page.title()[:500],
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
        json.dump(rendered(request["url"], deny, request["links"]), sys.stdout)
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
    sharp_fetch.ROUNDS = 0  # no execution of page scripts here
    page = sharp_fetch.fetch(request["url"])
    research_tools.check_url(page["url"], deny)
    json.dump(page, sys.stdout)


if __name__ == "__main__":
    main()
