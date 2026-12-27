"""bot/research_tools.py: raw fetch and the SSRF guards. No network."""

from __future__ import annotations

import base64
import contextlib
import gzip
import json
import re
import subprocess
import sys
import threading
import time
import tracemalloc
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlunsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))
import research_tools as rt  # noqa: E402

PUBLIC = "93.184.215.14"
Reply = tuple[int, dict[str, str], bytes]


class FakeNet:
    """Scripted resolver/sender; records every request sent."""

    def __init__(self, routes: dict[str, Reply | list[Reply]],
                 dns: dict[str, list[str]] | None = None) -> None:
        self.routes = routes
        self.dns = dns or {}
        self.sent: list[tuple[str, str, int, str, str, dict[str, str]]] = []

    def resolve(self, host: str, port: int) -> list[str]:
        return self.dns.get(host, [PUBLIC])

    def send(self, scheme: str, ip: str, port: int, host: str, target: str,
             headers: dict[str, str]) -> Reply:
        self.sent.append((scheme, ip, port, host, target, headers))
        reply = self.routes[f"{scheme}://{host}{target}".split("?")[0]]
        return reply.pop(0) if isinstance(reply, list) else reply

    def net(self, **kw: Any) -> rt.Net:
        return rt.Net(self.resolve, self.send, **kw)


def ok(body: str | bytes, ctype: str = "text/html; charset=utf-8") -> Reply:
    data = body.encode() if isinstance(body, str) else body
    return 200, {"content-type": ctype}, data


def redirect(location: str, status: int = 302) -> Reply:
    return status, {"location": location}, b""


PAGE = """<html><head><title> GDP  Report </title><style>p{color:red}</style>
<script>var secret = 1;</script></head><body><nav>Menu</nav>
<h1>Quarterly GDP</h1><p>Growth was <b>2.4%</b>.</p><p></p><p></p><p></p>
<table><tr><th>Quarter</th><th>Growth<br>(%)</th></tr>
<tr><td>Q1</td><td>1.9</td></tr><tr><td>Q2</td><td>2.4</td></tr></table>
<noscript>enable js</noscript><svg><title>icon</title><text>chart</text></svg>
<ul><li>one</li><li>two &amp; three</li></ul></body></html>"""


class TestHtmlToText:
    def test_title_first_scripts_dropped_table_readable(self) -> None:
        text = rt.html_to_text(PAGE)
        assert text.splitlines()[0] == "GDP Report"
        assert "Quarter\tGrowth (%)\nQ1\t1.9\nQ2\t2.4" in text
        assert "Growth was 2.4%." in text
        for gone in ("secret", "color:red", "enable js", "icon", "chart"):
            assert gone not in text
        assert "- two & three" in text
        assert "\n\n\n" not in text

    def test_page_without_title_or_closing_head(self) -> None:
        assert rt.html_to_text("<head><meta x><body><p>Hi</p>") == "Hi"


class TestFind:
    def test_windows_merge_and_carry_offsets(self) -> None:
        text = "a" * 1000 + "Target" + "b" * 100 + "TARGET" + "c" * 2000 + "target" + "d" * 50
        out = rt.find_windows(text, "target")
        assert "3 match(es)" in out
        assert out.count("[@") == 2  # first two merged, third separate
        assert "[@600]" in out and f"[@{1000 + 6 + 100 + 6 + 2000 - 400}]" in out

    def test_no_match_and_cap(self) -> None:
        assert "no match" in rt.find_windows("abc", "zzz")
        many = ("x" * 1000 + "hit") * 20
        out = rt.find_windows(many, "hit")
        assert "20 match(es)" in out and out.count("[@") == rt.MAX_MATCHES

    def test_later_matches_are_reachable_by_offset(self) -> None:
        many = "".join("x" * 1000 + f"hit{i:02d}" for i in range(20))
        first = rt.find_windows(many, "hit")
        assert "showing 1 to 8; for later ones use offset=" in first and "hit08" not in first
        seen, offset = set(re.findall(r"hit(\d\d)", first)), 0
        while more := re.search(r"use offset=(\d+)", first):
            assert int(more[1]) > offset
            offset = int(more[1])
            first = rt._windows(many, "hit", offset)[0]
            seen |= set(re.findall(r"hit(\d\d)", first))
        assert len(seen) == 20 and "showing 17 to 20]" in first
        assert "none from offset" in rt._windows(many, "hit", len(many) - 1)[0]

    def test_a_dense_file_costs_no_memory_per_match(self) -> None:
        text = "a" * 300_000
        tracemalloc.start()
        try:
            out, hits = rt._windows(text, "a")
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert hits == 300_000 and "showing 1 to 8; for later ones use offset=8]" in out
        assert peak < 1_000_000

    def test_a_small_limit_shows_fewer_matches_and_skips_none(self) -> None:
        many = "".join("x" * 1000 + f"hit{i:02d}" for i in range(6))
        out, hits = rt._windows(many, "hit", 0, 2000)
        assert hits == 6 and len(out) <= 2000 and "showing 1 to 2" in out
        assert "hit02" in rt._windows(many, "hit", int(re.search(r"offset=(\d+)", out)[1]), 2000)[0]

    def test_tiny_window_keeps_the_match_before_advancing(self) -> None:
        page = "λ" * 1000 + "Founded in 1694." + "x" * 1000 + "From 1694."
        out = rt._excerpt("page", page, "1694", 0, 350, {})
        assert len(out.partition("\n")[2]) <= 350 and "Founded in 1694." in out
        offset = int(re.search(r"offset=(\d+)", out)[1])
        assert offset == page.rindex("1694")
        assert "From 1694." in rt._excerpt("page", page, "1694", offset, 350, {})
        with pytest.raises(rt.ToolError, match="max_chars"):
            rt._excerpt("page", page, "1694", 0, 3, {})


class TestMenusComeLast:
    def test_a_short_read_starts_with_the_page_itself(self) -> None:
        menu = "<nav><ul>" + "<li><a href='/m'>Menu item</a></li>" * 200 + "</ul></nav>"
        page = (f"<title>Rate</title><body><header>{menu}</header><main><h1>Bank Rate</h1>"
                "<p>Current Bank Rate 4%</p></main><footer>Contact us</footer>")
        text = rt.html_to_text(page)
        assert text.startswith("Rate\n\nBank Rate\n\nCurrent Bank Rate 4%")
        assert text.index("[Menus and footer]") < text.index("Menu item") < text.index("Contact us")
        assert text.count("Menu item") == 200  # moved, never dropped
        assert "Menu item\thttps://e.org/m" in rt.html_to_text(page, "https://e.org/")

    @pytest.mark.parametrize("page", [
        "<nav>Menu<p>Figure 3.6</p>", "</footer><p>Figure 3.6</p>",
        "<nav><nav>Menu</nav></nav></nav><p>Figure 3.6</p>",
        "<table><tr><td><nav>Menu</nav>Figure 3.6</td></tr></table>",
        "<p>Intro</p><svg><nav></svg><p>Figure 3.6</p>",
    ])
    def test_broken_markup_loses_no_text(self, page: str) -> None:
        assert "Figure 3.6" in rt.html_to_text(page)


class TestFetchRaw:
    def test_links_resolve_on_final_page_and_results_can_be_paged(self) -> None:
        page = ('<head><base href="/reports/"></head><a href="x.csv"><b>GDP</b> file</a>'
                '<a href="x.csv">again</a><a href="#more">here</a>'
                '<a href="javascript:void()">go</a><a href="https://u:p@bad.net">bad</a>'
                '<a href="//data.org/s?a=1&amp;b=2">series</a>')
        url = "https://e.org/start"
        net = FakeNet({url: redirect("https://f.org/index"), "https://f.org/index": ok(page)}).net()
        links = rt.fetch_raw(url, links=True, net=net).split("\n", 1)[1]
        assert links == "GDP file\thttps://f.org/reports/x.csv\nseries\thttps://data.org/s?a=1&b=2"
        assert "offset=10" in rt.fetch_raw(url, links=True, max_chars=10, net=net)
        assert rt.fetch_raw(url, links=True, offset=10, net=net).endswith(links[10:])
        with pytest.raises(rt.ToolError, match="offset"):
            rt.fetch_raw(url, offset=-1, net=net)

    @pytest.mark.parametrize("response", [
        (403, {}, b""), ok("<script>show()</script>"),
        ok("<title>Reddit</title><body><app-root></app-root></body>"),
        ok("<title>Shop</title><p>Click the button below to continue shopping</p>"),
        ok("<h1>Just a moment...</h1><p>Enable JavaScript and cookies to continue</p>"),
    ])
    def test_automatic_second_reader_keeps_one_tool_and_one_result(self, response) -> None:
        url, final = "https://example.org/", "https://example.org/item"
        fake = FakeNet({url: redirect("/item"), final: response})
        attempts = []

        def sharp(address, deny):
            attempts.append((address, deny))
            return final, "Report\nMeasure 3.14"

        metrics = {}
        text = rt.fetch_raw(url, find="measure", deny=("x.org",), net=fake.net(sharp=sharp),
                            _metrics=metrics)
        assert "Sharp" in text and "3.14" in text
        assert attempts == [(final, ("x.org",))]
        assert metrics == {"result": "text", "reader": "sharp"}

    def test_never_retries_denials_rate_limits_or_ordinary_responses(self) -> None:
        url = "https://e.org/"
        fake = FakeNet({url: [ok("fine"), ok("{}", "application/json"), redirect("https://x.org"),
                              (404, {}, b"gone"), (401, {}, b"login"), (429, {}, b"busy")]})
        net = fake.net(sharp=lambda *_: pytest.fail("unexpected second request"))
        assert rt.fetch_raw(url, net=net).endswith("fine")
        assert "no match" in rt.fetch_raw(url, find="abc", net=net)
        for error in ("deny-list", "404", "401", "429"):
            with pytest.raises(rt.ToolError, match=error):
                rt.fetch_raw(url, deny=("x.org",), net=net)

    def test_unavailable_second_reader_keeps_failure_visible(self) -> None:
        url = "https://e.org/"
        fake = FakeNet({url: (403, {}, b"missing")})
        metrics = {}
        net = fake.net(sharp=lambda *_: ("https://sub.x.org/", "unwanted"))
        with pytest.raises(rt.ToolError, match="HTTP 403"):
            rt.fetch_raw(url, net=net, deny=("x.org",), _metrics=metrics)
        assert metrics == {"reader": "sharp_failed", "result": "http_other"}

    def test_links_on_recovered_page_resolve_relative_to_its_final_url(self) -> None:
        url = "https://e.org/"
        fake = FakeNet({url: (403, {}, b"")})
        net = fake.net(sharp=lambda *_: ("https://f.org/dir/list", "[series](a_(final)_v2.csv)"))
        result = rt.fetch_raw(url, links=True, net=net)
        assert result.endswith("series\thttps://f.org/dir/a_(final)_v2.csv")

    def test_pdf_only_when_installed_and_never_parse_partial_downloads(self) -> None:
        url = "https://e.org/report"
        fake = FakeNet({url: [ok(b"%PDF-1.6", "application/pdf"),
                              ok(b"%PDF-" + b"x" * rt.MAX_BYTES, "application/pdf")]})
        net = fake.net(pdf=lambda _: "January    18%")
        metrics = {}
        assert "18%" in rt.fetch_raw(url, find="january", net=net, _metrics=metrics)
        assert metrics == {"reader": "pdf", "result": "text"}
        with pytest.raises(rt.ToolError, match="exceeds"):
            rt.fetch_raw(url, net=net)

    def test_html_with_header_and_truncation_note(self) -> None:
        fake = FakeNet({"https://example.org/": ok(PAGE)})
        out = rt.fetch_raw("https://example.org/", max_chars=30, net=fake.net())
        first = out.splitlines()[0]
        assert first.startswith("https://example.org/ | HTTP 200 | text/html | full text ")
        assert "[truncated: showing 30 of " in out

    def test_json_verbatim_and_find(self) -> None:
        body = json.dumps({"series": [{"date": "2026-10", "value": 4.1}]})
        fake = FakeNet({"https://api.example.org/v1": ok(body, "application/json")})
        out = rt.fetch_raw("https://api.example.org/v1?id=X", net=fake.net())
        assert out.splitlines()[1] == body
        assert fake.sent[0][4] == "/v1?id=X"
        assert "4.1" in rt.fetch_raw("https://api.example.org/v1", find="VALUE",
                                     net=fake.net())

    def test_declared_charset_and_bad_charset(self) -> None:
        fake = FakeNet({"https://e.org/a": ok("café".encode("latin-1"),
                                               "text/plain; charset=iso-8859-1"),
                        "https://e.org/b": ok(b"ok\xff", "text/plain; charset=bogus")})
        assert rt.fetch_raw("https://e.org/a", net=fake.net()).endswith("café")
        assert rt.fetch_raw("https://e.org/b", net=fake.net()).endswith("ok�")

    @pytest.mark.parametrize("ctype", ["image/png", "application/pdf", "application/zip",
                                       "video/mp4", "application/octet-stream"])
    def test_non_text_refused(self, ctype: str) -> None:
        fake = FakeNet({"https://e.org/f": ok(b"\x89PNG\x00", ctype)})
        with pytest.raises(rt.ToolError, match="not text"):
            rt.fetch_raw("https://e.org/f", net=fake.net())

    @pytest.mark.parametrize(("path", "delimiter"), [
        ("rates.csv", ","), ("rates.tsv", "\t"), ("generator?format=csv&uri=/rates", ","),
    ])
    def test_generic_mime_with_real_table(self, path, delimiter):
        body = 'date,value\r\n"2026 NOV",3.6\r\n'.replace(",", delimiter)
        url = "https://e.org/" + path
        net = FakeNet({url.split("?")[0]: ok(body.encode("utf-8-sig"),
                                             "application/octet-stream")}).net()
        assert rt.fetch_raw(url, net=net).endswith(body)
        assert "2026 NOV" in rt.fetch_raw(url, net=net, find="NOV")

    @pytest.mark.parametrize("body", [
        b"PK\x03\x04\x00,x\na,b", b"no,data\nhtml", b"x,y\na,b\x00", b"a,b\nc,\xff",
        b"<html>login,here\na,b", b"a,b\nc,d,e", b"data", b"'a',b\n\"unfinished,b",
    ])
    def test_generic_download_does_not_turn_binary_or_error_into_csv(self, body):
        url = "https://e.org/file.csv"
        with pytest.raises(rt.ToolError, match="not text"):
            rt.fetch_raw(url, net=FakeNet({url: ok(body, "application/octet-stream")}).net())

    def test_compressed_feeds_are_bounded(self, monkeypatch):
        monkeypatch.setattr(rt, "MAX_BYTES", 512)
        url = "https://e.org/feed"

        def read(payload):
            return rt.fetch_raw(url, net=FakeNet({url: ok(payload, "application/rss+xml")}).net())

        news = b"<rss><channel><item><title>News</title></item></channel></rss>"
        assert read(gzip.compress(news)).endswith(news.decode())
        for data in (gzip.compress(news)[:-4], gzip.compress(b"x"*513),
                     gzip.compress(news) + b"trailing", b"\x1f\x8b\x08invalid"):
            with pytest.raises(rt.ToolError, match="gzip"):
                read(data)

    def test_reddit_thread_requires_discussion_text(self):
        url = "https://www.reddit.com/r/example/comments/fixture/title/"
        msg = "Your user agent has been identified as a social crawler. Submit a bug report."
        for reply in [ok(msg), (403, {"content-type": "text/html"}, b"unavailable")]:
            net = FakeNet({url: reply}).net(sharp=lambda *_: pytest.fail("no preview for refusal"))
            with pytest.raises(rt.ToolError, match="No discussion text"):
                rt.fetch_raw(url, net=net)
        assert rt._blocked(msg)
        assert not rt._blocked("A discussion of interest rates and loan terms.")

    @pytest.mark.parametrize("notice", [
        "Vercel Security Checkpoint\n\nWe're verifying your browser\n\nWebsite owner?",
        "# Verifying your browser\n\nThis takes a few seconds.", "**Just a moment...**",
        "Making sure you're not a bot!\n\nLoading...\nAnubis could not load its JavaScript.",
    ])
    def test_a_browser_check_is_never_source_text(self, notice):
        assert rt._blocked(notice)
        assert not rt._blocked("How sites go about verifying your browser, explained")
        assert not rt._blocked("Making sure you're not a bot! A guide to web verification.")
        url = "https://ex.com/records"
        html = "".join(f"<p>{line}</p>" for line in notice.splitlines())
        initial = FakeNet({url: (202, {"content-type": "text/html"}, html.encode())})
        with pytest.raises(rt.ToolError, match="verification page"):
            rt.fetch_raw(url, net=initial.net())
        net = FakeNet({url: (403, {"content-type": "application/json"}, b"{}")}).net(
            sharp=lambda address, deny: (address, notice))
        with pytest.raises(rt.ToolError, match="HTTP 403"):
            rt.fetch_raw(url, net=net)

    def test_preview_block_is_not_evidence(self):
        url = "https://e.org/source"
        msg = "Your user agent has been identified as a social crawler."
        net = FakeNet({url: (403, {}, b"")}).net(sharp=lambda *_: (url, msg))
        with pytest.raises(rt.ToolError, match="HTTP 403"):
            rt.fetch_raw(url, net=net)

    def test_http_error_is_tool_error(self) -> None:
        fake = FakeNet({"https://e.org/x": (404, {"content-type": "text/plain"}, b"nope")})
        with pytest.raises(rt.ToolError, match="HTTP 404"):
            rt.fetch_raw("https://e.org/x", net=fake.net())

    def test_connects_to_vetted_ip_with_generic_headers(self) -> None:
        fake = FakeNet({"https://e.org/": ok("x", "text/plain")})
        rt.fetch_raw("https://e.org/", net=fake.net())
        scheme, ip, port, host, _, headers = fake.sent[0]
        assert (scheme, ip, port, host) == ("https", PUBLIC, 443, "e.org")
        assert headers["Host"] == "e.org"
        assert headers["User-Agent"] == "Mozilla/5.0 (compatible; research-fetch/1.0)"
        assert not {"Cookie", "Authorization", "Referer"} & set(headers)
        rt.fetch_raw("https://e.org/", net=fake.net(user_agent="bot/1 (ops@x.test)"))
        assert fake.sent[1][5]["User-Agent"] == "bot/1 (ops@x.test)"


class TestAddressAndUrlChecks:
    @pytest.mark.parametrize("addr", [
        "127.0.0.1", "127.8.9.10", "10.1.2.3", "172.16.0.1", "192.168.1.1",
        "169.254.169.254", "0.0.0.0", "100.64.0.1", "224.0.0.1", "240.0.0.1",
        "::1", "::", "fe80::1", "fc00::1", "ff02::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1",
        "not-an-ip",
        "168.63.129.16", "fec0::1", "2002:0808:0808::1", "2606:4700:4700::1111%eth0",
        "64:ff9b::a00:1",
    ])
    def test_non_public_refused(self, addr: str) -> None:
        with pytest.raises(rt.ToolError, match="refused"):
            rt.check_address(addr)

    @pytest.mark.parametrize("addr", [PUBLIC, "8.8.8.8", "2606:4700:4700::1111"])
    def test_public_allowed(self, addr: str) -> None:
        rt.check_address(addr)

    def test_host_resolving_to_any_private_address_refused(self) -> None:
        fake = FakeNet({}, dns={"sneaky.example": [PUBLIC, "10.0.0.5"]})
        with pytest.raises(rt.ToolError, match="10.0.0.5 is not a public"):
            rt.fetch_raw("https://sneaky.example/", net=fake.net())
        assert fake.sent == []

    @pytest.mark.parametrize("url", ["http://127.0.0.1:8080/v1", "http://[::1]/",
                                     "http://localhost/", "http://2130706433/"])
    def test_loopback_forms_refused(self, url: str) -> None:
        dns = {"127.0.0.1": ["127.0.0.1"], "::1": ["::1"], "localhost": ["127.0.0.1", "::1"],
               "2130706433": ["127.0.0.1"]}
        fake = FakeNet({}, dns=dns)
        with pytest.raises(rt.ToolError, match="refused"):
            rt.fetch_raw(url, net=fake.net())
        assert fake.sent == []

    def test_redirect_to_private_address_refused(self) -> None:
        fake = FakeNet({"https://e.org/r": redirect("http://metadata.internal/latest")},
                       dns={"metadata.internal": ["169.254.169.254"]})
        with pytest.raises(rt.ToolError, match="169.254.169.254"):
            rt.fetch_raw("https://e.org/r", net=fake.net())
        assert len(fake.sent) == 1

    def test_redirect_followed_and_rechecked(self) -> None:
        fake = FakeNet({"https://e.org/old": redirect("/new", 301),
                        "https://e.org/new": redirect("https://www.e.org/final"),
                        "https://www.e.org/final": ok("done", "text/plain")})
        out = rt.fetch_raw("https://e.org/old", net=fake.net())
        assert out.startswith("https://www.e.org/final | HTTP 200") and out.endswith("done")
        with pytest.raises(rt.ToolError, match="deny-list"):
            rt.fetch_raw("https://e.org/old", deny=("www.e.org",), net=fake.net())

    @pytest.mark.parametrize("target", [
        "http://127.0.0.1/", "http://[::1]/", "http://[::ffff:127.0.0.1]/",
        "https://127.1/", "http://localhost./", "http://0x7f000001/",
        "https://e.org:0/", "http://foo%2etest/", "https://e.org\\path",
        "https://bad host/", "https://e.org/\nnext", "http://168.63.129.16/",
    ])
    def test_refused_before_proxy_on_followup(self, target: str) -> None:
        sent = []

        def send(*args):
            sent.append(args)
            return redirect(target)

        with pytest.raises(rt.ToolError, match="refused"):
            rt.safe_get("https://e.org/start", (), rt.Net(None, send))
        assert len(sent) == 1

    def test_public_urls_still_work(self) -> None:
        assert rt.check_url("\thttps://e.org/a?q=x\\y\n", ())[3] == "/a?q=x%5Cy"
        for url in ("https://8.8.8.8/", "https://[2606:4700:4700::1111]/",
                    "https://e.org:8443/path%20here?q=%25", "https://bücher.example/"):
            assert rt.check_url(url, ())[0] == "https"

    def test_too_many_redirects(self) -> None:
        fake = FakeNet({"https://e.org/loop": redirect("/loop")})
        with pytest.raises(rt.ToolError, match="redirects"):
            rt.fetch_raw("https://e.org/loop", net=fake.net())
        assert len(fake.sent) == rt.MAX_REDIRECTS + 1

    @pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://e.org/x", "javascript:alert(1)",
                                     "gopher://e.org/", "e.org/no-scheme"])
    def test_scheme_refused(self, url: str) -> None:
        with pytest.raises(rt.ToolError, match="only http and https"):
            rt.check_url(url, ())

    @pytest.mark.parametrize("url", ["https://user:pw@e.org/", "https://user@e.org/",
                                     "https://e.org@evil.example/"])
    def test_credentials_refused(self, url: str) -> None:
        with pytest.raises(rt.ToolError, match="credentials"):
            rt.check_url(url, ())

    def test_deny_list_suffix_match(self) -> None:
        deny = ("polymarket.com", "metaculus.com")
        assert rt.host_denied("polymarket.com", deny)
        assert rt.host_denied("gamma-api.polymarket.com", deny)
        assert rt.host_denied("WWW.Metaculus.com.", deny)
        assert not rt.host_denied("notpolymarket.com", deny)
        assert not rt.host_denied("polymarket.com.evil.example", deny)
        with pytest.raises(rt.ToolError, match="denied"):
            rt.check_url("https://x.polymarket.com/markets", deny)


def test_save_is_sandbox_only_and_exclusive():
    fake = FakeNet({})
    for options in ({}, {"find": "x"}, {"render": True}, {"links": True}, {"offset": 1},
                    {"clicks": ["control"]}, {"download": "Export"}):
        with pytest.raises(rt.ToolError, match="save"):
            rt.fetch_raw("feed:claims-us", net=fake.net(), save=True, **options)
    assert not fake.sent


def test_mirrors_are_related_suggestions_only():
    source = rt.feeds()["climate"][1]
    assert "feed:climate-mirror" in rt._feed_hint(source, ())
    assert not rt._feed_hint(source, ("datahub.io",))
    assert not rt._feed_hint("https://gml.noaa.gov/unrelated", ())
    for feed in ("gdacs", "earth"):
        assert "feed:disasters" in rt._feed_hint(rt.feeds()[feed][1], ())
    spx = "https://www.investing.com/indices/us-spx-500"
    assert "feed:sp500" in rt._feed_hint(spx, ())
    assert not rt._feed_hint(spx, ("stlouisfed.org",))
    assert not rt._feed_hint("https://www.investing.com/indices/other", ())
    assert "feed:wastewater-flu-us" in rt._feed_hint("https://data.wastewaterscan.org/", ())
    assert "feed:politico-headlines" in rt._feed_hint("https://www.politico.com/", ())


def test_feed_directory_works_offline_and_filters_denied_hosts():
    fake = FakeNet({})
    full = rt.fetch_raw("feeds", net=fake.net())
    assert "[truncated:" not in full
    assert all(f"feed:{k}\t" in full for k in rt.feeds())
    assert "[truncated:" in rt.fetch_raw("feeds", max_chars=500, net=fake.net())
    result = rt.fetch_raw("feeds", find="overnight", net=fake.net())
    assert "feed:sofr" in result and "feed:unemployment-us" not in result
    deny = ("newyorkfed.org",)
    assert "feed:sofr" not in rt.fetch_raw("feeds", deny=deny, net=fake.net())
    for bad in ("feed:sofr", "feed:sofr?extra", "feed:../secrets"):
        with pytest.raises(rt.ToolError, match="unavailable feed"):
            rt.fetch_raw(bad, deny=deny, net=fake.net())
    assert not fake.sent


def test_unknown_feed_names_the_close_ones_and_no_denied_ones():
    fake = FakeNet({})
    with pytest.raises(rt.ToolError, match=r"feed:inflation-uk \(ONS"):
        rt.fetch_raw("feed:inflatio", net=fake.net())
    with pytest.raises(rt.ToolError) as denied:
        rt.fetch_raw("feed:inflatio", net=fake.net(), deny=("ons.gov.uk",))
    assert "inflation-uk" not in str(denied.value) and "inflation-euro" in str(denied.value)


def test_related_and_former_feed_names_lead_to_real_feeds():
    names = set(rt.feeds())
    assert set(rt._RELATED.values()) <= names and set(rt._FORMER.values()) <= names
    root = Path(rt.__file__).resolve().parents[1]
    docs = [p for d in ("bot", "bench", "docs", "skills") for p in (root / d).rglob("*.md")
            if "journal" not in p.parts]
    named = {n for p in docs for n in re.findall(r"\bfeed:([a-z0-9][a-z0-9-]*)",
                                                 p.read_text(encoding="utf-8"))}
    assert "sofr" in named and named - {"name"} <= names
    assert not set(rt._FORMER) & names  # a name never means two things


@pytest.mark.parametrize(("asked", "renamed", "others"), [
    ("inflation-us", "breakeven-us", ["cpi-us"]),
    ("inflation", "inflation-euro", ["inflation-uk", "inflation-germany", "cpi-us"]),
    ("UK-inflation-latest", "", ["inflation-uk"]),
    ("unemployment", "", ["unemployment-germany", "unemployment-us"]),
])
def test_unclear_feed_name_lists_choices_and_opens_nothing(asked, renamed, others):
    fake = FakeNet({})
    with pytest.raises(rt.ToolError, match="Unknown or unavailable feed") as caught:
        rt.fetch_raw(f"feed:{asked}", net=fake.net())
    text = str(caught.value)
    assert (f"now feed:{renamed} (" in text) if renamed else ("is now" not in text)
    assert all(f"feed:{name} (" in text for name in others) and not fake.sent
    assert "feed:inflation-germany" in rt.fetch_raw("feeds", find="EuroCPI", net=fake.net())


def test_a_cut_series_points_to_its_newest_end():
    text = "\n".join(f"{year},{year}" for year in range(1000, 2027))
    out = rt._excerpt("s", text, "", 0, 100, {})
    end = int(re.search(r"jump to the end with offset=(\d+)", out)[1])
    tail = rt._excerpt("s", text, "", end, 100, {})
    assert tail.endswith("2026,2026") and "truncated" not in tail
    assert "jump" not in rt._excerpt("s", text[:150], "", 0, 100, {})


def test_named_feed_returns_citable_url_and_checks_redirects():
    url = rt.feeds()["sofr"][1]
    fake = FakeNet({url: [ok('{"percentRate":2.55}', "application/json"),
                          redirect("https://denied.test/data")]})
    metrics = {}
    result = rt.fetch_raw("feed:sofr", find="percentRate", net=fake.net(), _metrics=metrics)
    assert result.startswith(url) and "2.55" in result
    assert metrics == {"result": "text", "reader": "feed"}
    with pytest.raises(rt.ToolError, match="deny-list"):
        rt.fetch_raw("feed:sofr", net=fake.net(), deny=("denied.test",))
    assert len(fake.sent) == 2


def test_related_feed_is_a_suggestion_and_never_fetches_a_different_record():
    url = "https://www.congress.gov/bill/119th-congress/senate-bill/99"
    fake = FakeNet({url: (403, {}, b"")})
    with pytest.raises(rt.ToolError, match="Related example feed:bills"):
        rt.fetch_raw(url, net=fake.net())
    with pytest.raises(rt.ToolError, match="HTTP 403") as denied:
        rt.fetch_raw(url, net=fake.net(), deny=("govinfo.gov",))
    assert "feed:bills" not in str(denied.value)
    assert [r[3] for r in fake.sent] == ["www.congress.gov"] * 2


def test_script_shell_renders_and_plain_match_is_preserved():
    url = "https://dashboard.test/"
    fake = FakeNet({url: ok("<title>Series</title><p>Chart</p><script>start()</script>")})
    calls = []

    def render(address, deny, links):
        calls.append((address, deny, links))
        return "https://dashboard.test/view", "Series\nChart\nLatest reading 76.2"

    net = fake.net(browser=render)
    metrics = {}
    assert "Chart" in rt.fetch_raw(url, net=net, find="chart")
    assert not calls
    result = rt.fetch_raw(url, net=net, deny=("denied.test",), find="reading", _metrics=metrics)
    assert result.startswith("https://dashboard.test/view") and "76.2" in result
    assert calls == [(url, ("denied.test",), False)]
    assert metrics == {"reader": "browser", "result": "text"}


def test_browser_never_receives_denials_interstitials_json_or_login_responses():
    url = "https://dashboard.test/"
    fake = FakeNet({url: [ok("{}", "application/json"), ok("Checking your browser - reCAPTCHA"),
                          (429, {}, b""), (401, {}, b""), (404, {}, b""),
                          redirect("https://denied.test")]})
    net = fake.net(browser=lambda *_: pytest.fail("unexpected render"))
    assert rt.fetch_raw(url, net=net, render=True).endswith("{}")
    for error in ("verification", "429", "401", "404", "deny-list"):
        with pytest.raises(rt.ToolError, match=error):
            rt.fetch_raw(url, deny=("denied.test",), net=net, render=True)
    with pytest.raises(rt.ToolError, match="render must be boolean"):
        rt.fetch_raw(url, net=net, render=1)


def test_render_is_explicit_for_long_pages_and_fails_back_to_the_plain_text():
    url = "https://dashboard.test/"
    html = "Chart" * 200 + "<script>draw()</script>"
    fake = FakeNet({url: ok(html)})
    net = fake.net(browser=lambda *_: ("https://denied.test/", "wrong"))
    assert "rendering" not in rt.fetch_raw(url, net=net)
    result = rt.fetch_raw(url, render=True, net=net, deny=("denied.test",))
    assert "rendering failed" in result and "Chart" in result and "wrong" not in result
    net = fake.net(browser=lambda *_: (url, "Data point 10"))
    assert rt.fetch_raw(url, render=True, net=net).endswith("Data point 10")


def test_optional_readers_degrade_independently():
    url = "https://example.org/"
    fake = FakeNet({url: ok("<title>only title</title><script>start()</script>")})
    net = fake.net(sharp=lambda *_: pytest.fail("preview preempted the browser"),
                   browser=lambda *_: (url, "Rendered series 3.14"))
    assert "Rendered series 3.14" in rt.fetch_raw(url, net=net)

    def broken(*args):
        raise OSError("worker missing")

    net = fake.net(sharp=broken, browser=lambda *_: (url, "Usable rendered data"))
    assert "Usable rendered data" in rt.fetch_raw(url, net=net)
    net = fake.net(browser=broken,
                   sharp=lambda *_: rt.Rendered(url, "Alternative", "Safari profile"))
    assert "Safari profile" in rt.fetch_raw(url, net=net)
    fake = FakeNet({url: ok("<p>Real figure 7.5</p>")})
    for fallback in (broken, None):
        result = rt.fetch_raw(url, clicks=["Series"], download="CSV",
                              net=fake.net(browser=fallback))
        assert "Real figure 7.5" in result and "rendering" in result and "saved" not in result
    result = rt.fetch_raw(url, render=True, find="7.5",
                          net=fake.net(browser=lambda *_: (url, "Navigation only")))
    assert "7.5" in result and "Real figure" in result


def test_timeout_suggests_same_article_without_replacing_the_requested_source():
    def timeout(*_):
        raise TimeoutError

    net = rt.Net(lambda *_: [PUBLIC], timeout)
    with pytest.raises(rt.ToolError, match=r"pmc.ncbi.nlm.nih.gov/articles/PMC13868716"):
        rt.fetch_raw("feed:full-forecast", net=net)
    with pytest.raises(rt.ToolError) as err:
        rt.fetch_raw("feed:full-forecast", net=net, deny=("nih.gov",))
    assert "nih.gov" not in str(err.value)


def test_invalid_actions_never_make_requests():
    fake = FakeNet({})
    for args in ({"clicks": "abc"}, {"clicks": [""]}, {"clicks": ["x"] * 4},
                 {"download": 2}, {"download": "CSV", "offset": 1}):
        with pytest.raises(rt.ToolError):
            rt.fetch_raw("https://example.org", net=fake.net(), **args)
    assert not fake.sent


class TestJsonRpc:
    def server(self, fake: FakeNet, log: Path | None = None) -> rt.Server:
        return rt.Server(("polymarket.com",), log, fake.net())

    def test_handshake(self) -> None:
        srv = self.server(FakeNet({}))
        init = rt.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                  "params": {"protocolVersion": "2025-06-18"}}, srv)
        assert init is not None
        assert init["result"]["protocolVersion"] == "2025-06-18"
        assert init["result"]["capabilities"] == {"tools": {}}
        assert rt.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"},
                                 srv) is None
        assert rt.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"},
                                 srv) == {"jsonrpc": "2.0", "id": 2, "result": {}}
        tools = rt.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, srv)
        assert tools is not None
        assert [t["name"] for t in tools["result"]["tools"]] == ["fetch_raw"]
        bad = rt.handle_message({"jsonrpc": "2.0", "id": 4, "method": "resources/list"}, srv)
        assert bad is not None and bad["error"]["code"] == -32601

    def test_descriptions_name_only_fred(self) -> None:
        text = json.dumps(rt.TOOL_DEFS).lower()
        assert "fredgraph.csv" in text
        for banned in ("wikipedia", "yahoo", "google"):
            assert banned not in text

    def call(self, srv: rt.Server, name: str, args: object) -> dict[str, Any]:
        resp = rt.handle_message({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                                  "params": {"name": name, "arguments": args}}, srv)
        assert resp is not None
        return resp

    def test_tools_call_round_trip_and_errors(self) -> None:
        srv = self.server(FakeNet({"https://e.org/": ok("hello", "text/plain")}))
        res = self.call(srv, "fetch_raw", {"url": "https://e.org/"})["result"]
        assert res["isError"] is False and res["content"][0]["text"].endswith("hello")
        res = self.call(srv, "fetch_raw", {"url": "https://polymarket.com/"})["result"]
        assert res["isError"] is True and res["content"][0]["text"].startswith("denied")
        res = self.call(srv, "fetch_raw", {"url": "https://e.org/", "deny": []})["result"]
        assert res["isError"] is True and "unknown argument" in res["content"][0]["text"]
        res = self.call(srv, "fetch_raw", {"url": "https://e.org/", "max_chars": "lots"})
        assert res["result"]["isError"] is True
        assert self.call(srv, "fetch_raw", {})["result"]["isError"] is True
        assert self.call(srv, "nope", {})["error"]["code"] == -32602
        assert self.call(srv, "fetch_raw", [1])["error"]["code"] == -32602

    def test_telemetry_allow_list(self, tmp_path: Path) -> None:
        log = tmp_path / "calls.jsonl"
        fake = FakeNet({"https://e.org/p": ok("SECRET BODY", "text/plain")})
        srv = rt.Server((), log, fake.net())
        self.call(srv, "fetch_raw", {"url": "https://e.org/p?token=abc", "find": "SECRET"})
        self.call(srv, "fetch_raw", {"url": "file:///x"})
        events = [json.loads(line) for line in log.read_text().splitlines()]
        keys = {"tool", "ok", "chars", "host"}
        assert [set(e) for e in events] == [keys | {"result"}, keys]
        assert events[0]["result"] == "text"
        assert events[0]["host"] == "e.org" and events[0]["ok"] is True
        assert events[1]["ok"] is False
        assert "SECRET" not in log.read_text() and "token" not in log.read_text()

    def test_results_are_measured_before_truncation_without_trusting_page_text(
        self, tmp_path: Path,
    ) -> None:
        url = "https://e.org/"
        log = tmp_path / "calls.jsonl"
        fake = FakeNet({url: [
            ok("<script>SECRET</script>"), ok("  \n", "text/plain"), ok("irrelevant"),
            ok("[find 'x': no match]"), (404, {}, b"missing"), (503, {}, b"busy"),
        ]})
        srv = self.server(fake, log)
        for i, needle in enumerate(["SECRET", "", "SECRET", "", "", ""]):
            args = {"url": url, "find": needle, "max_chars": 1}
            result = self.call(srv, "fetch_raw", args)["result"]
            assert result["isError"] == (i >= 4)
        events = [json.loads(line) for line in log.read_text().splitlines()]
        assert [e["result"] for e in events] == [
            "empty", "empty", "no_match", "text", "http_404", "http_other",
        ]
        assert "SECRET" not in log.read_text()
        forged = self.call(srv, "fetch_raw", {"url": url, "_metrics": {"result": "text"}})
        assert forged["result"]["isError"] and len(fake.sent) == 6
        assert "result" not in json.loads(log.read_text().splitlines()[-1])


def test_stdio_loop() -> None:
    script = Path(__file__).resolve().parents[1] / "bot" / "research_tools.py"
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"}]
    stdin = "\n".join(json.dumps(m) for m in lines) + "\nnot json\n"
    proc = subprocess.run([sys.executable, str(script), "--deny-domains", "a.com"],
                          input=stdin, capture_output=True, text=True, timeout=30)
    out = [json.loads(line) for line in proc.stdout.splitlines()]
    assert out[0]["result"]["serverInfo"]["name"] == "research-tools"
    assert out[1]["error"]["code"] == -32700 and len(out) == 2


def test_default_sender_speaks_http_to_the_given_ip() -> None:
    """The real transport (bypassing the address check, which would refuse loopback)."""
    seen: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            seen.update(self.headers.items())
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"x" * 100)

        def log_message(self, *args: object) -> None:
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        port = httpd.server_address[1]
        status, headers, body = rt._send("http", "127.0.0.1", port, "e.org", "/p",
                                         {"Host": "e.org", "User-Agent": rt.DEFAULT_UA})
    finally:
        httpd.shutdown()
    assert (status, headers["content-type"], body) == (200, "text/plain", b"x" * 100)
    assert seen["Host"] == "e.org" and "Cookie" not in seen


def test_default_sender_gives_up_on_a_response_that_drips(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Each socket read is quick, so the per-read timeout never fires: the whole response
    has its own limit, or one tarpit page would hold the server until the run is killed."""
    monkeypatch.setattr(rt, "TOTAL_TIMEOUT", 0.2)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            with contextlib.suppress(OSError):
                for _ in range(200):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.02)

        def log_message(self, *args: object) -> None:
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            rt._send("http", "127.0.0.1", httpd.server_address[1], "e.org", "/",
                     {"Host": "e.org"})
        assert time.monotonic() - started < 2.0
    finally:
        httpd.shutdown()


def test_initialize_with_malformed_params_still_answers() -> None:
    srv = rt.Server((), None, rt.DEFAULT_NET)
    reply = rt.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                               "params": ["not", "an", "object"]}, srv)
    assert reply is not None and reply["result"]["protocolVersion"] == rt.PROTOCOL_FALLBACK


def test_inside_the_box_the_proxy_looks_names_up_and_the_deny_list_still_holds(monkeypatch):
    seen = {}

    def exchange(conn, target, headers, sink=None):
        assert sink is None
        seen.update(host=(conn.host, conn.port), target=target, headers=headers,
                    tunnel=getattr(conn, "_tunnel_host", None))
        return 200, {"content-type": "text/plain"}, b"hello"

    word = uuid.uuid4().hex + "/"
    proxy = urlunsplit(("http", f"srt:{quote(word, safe='')}@localhost:3128", "", "", ""))
    monkeypatch.setenv("HTTPS_PROXY", proxy)
    monkeypatch.setattr(rt, "_exchange", exchange)
    net = rt.Net(None, rt._send_by_proxy)
    assert "hello" in rt.fetch_raw("https://a.org/x", net=net)
    assert seen["host"] == ("localhost", 3128) and seen["tunnel"] == "a.org"
    assert "Proxy-Authorization" not in seen["headers"]  # that is for the proxy, not the site
    rt.fetch_raw("http://a.org/x", net=net)
    assert seen["target"] == "http://a.org:80/x"
    assert seen["headers"]["Proxy-Authorization"] == (
        "Basic " + base64.b64encode(f"srt:{word}".encode()).decode())
    with pytest.raises(rt.ToolError, match="deny-list"):
        rt.fetch_raw("https://www.metaculus.com/", deny=("metaculus.com",), net=net)
