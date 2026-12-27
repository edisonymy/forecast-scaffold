"""Sharp Search's page reader, run once inside the research sandbox with no model login.

The MCP server starts this file with the research Python in isolated mode. The verified
upstream module is installed by scripts/install_sharp.sh. No hosted connector, personal
session, separate search engine or JavaScript challenge executable is needed here.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit


def main() -> None:
    proxy = os.environ.get("HTTPS_PROXY", "")
    address = urlsplit(proxy)
    if (os.environ.get("SANDBOX_RUNTIME") != "1" or address.scheme != "http"
            or address.hostname not in ("localhost", "127.0.0.1") or not address.port):
        raise RuntimeError("no sandbox proxy")
    # Both locations are read-only inside the box. Never import code from a run's cwd.
    sys.path[:0] = [str(Path(__file__).parent), sys.prefix]
    import research_tools
    import sharp_fetch

    request = json.load(sys.stdin)
    deny = tuple(request["deny"])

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
