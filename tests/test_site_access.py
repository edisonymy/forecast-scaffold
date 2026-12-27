"""Site checks never touch the network in CI."""
import csv
import re
from pathlib import Path

from bench import site_access as access
from bot import run_bot


def test_cases_are_unique_and_cover_every_catalog_entry():
    cases = list(access.cases())
    assert len({c[0] for c in cases}) == len(cases)
    assert {c[0] for c in cases if c[3].startswith("feed:")} == set(access.rt.feeds())
    for name, kind, pattern, target, url in cases:
        assert re.fullmatch(r"[a-z0-9-]+", name)
        assert access.rt.check_url(url, ())[0] == "https"
        assert target in (f"feed:{name}", url)
        assert kind in ("page", "xml", "json", "text")
        if kind != "json":
            re.compile(pattern)


def test_marker_checks_distinguish_tiny_feeds_and_false_successes():
    assert access.matches("json", "bitcoin.usd", '{"bitcoin":{"usd":0}}')
    assert not access.matches("json", "value.*", '{"value":{}}')
    assert not access.matches("json", "events.0.title", '{"events":[]}')
    assert not access.matches("json", "events.0.title", '{"error":"not found"}')
    assert not access.matches("xml", "<item", "<rss><title>Channel</title></rss>")
    assert access.matches("xml", "<entry", "<feed><entry><title>News</title></entry></feed>")
    assert access.assess("page", "Shop", "Shop\nRobot Check") == "check"


def test_paired_read_uses_one_download_and_no_page_text_in_results():
    calls = []

    def send(*args):
        calls.append(args)
        return 200, {"content-type": "text/html"}, b"<title>Only title</title>"

    net = access.rt.Net(lambda *_: ["93.184.215.14"], send,
                        sharp=lambda url, _: (url, "A distinctive marker"))
    url = "https://example.org/"
    result = access.measure(("test", "page", "marker", url, url), net)
    assert result[3:6] == ("unconfirmed", "match", "sharp")
    assert "distinctive" not in repr(result)
    assert len(calls) == 1


def test_snapshots_do_not_drop_failures_or_unmeasured_cases():
    def snapshot(name):
        with (access.HERE / f"{name}-2026-12-27.csv").open(encoding="utf-8") as file:
            return list(csv.DictReader(file))
    historical = snapshot("runner")
    assert len({r["url"] for r in historical}) == 317
    assert sum(r["route"] == "unmeasured" for r in historical) == 3
    local = snapshot("local")
    assert len({r["case"] for r in local}) == len(local)
    assert all(r["plain"] and r["unified"] for r in local)
    measured = {r["url"] for r in local if r["unified"] == "match"}
    assert len({r["url"] for r in local}) == 200
    assert len(measured) == 149
    assert set(access.rt._RELATED.values()) <= set(access.rt.feeds())


def test_offline_report_escapes_external_content(tmp_path):
    source = tmp_path / "demo.csv"
    source.write_text("url,case\nhttps://example.org/,</script><script>test\n")
    destination = tmp_path / "index.html"
    access.report(source, destination)
    result = destination.read_text(encoding="utf-8")
    assert "</script><script>test" not in result and "/*DATA*/" not in result


def test_catalog_is_not_counted_as_a_successful_request(tmp_path: Path):
    log = tmp_path / "calls.jsonl"
    access.rt.call_tool("fetch_raw", {"url": "feeds"}, access.rt.Server(log=log))
    assert run_bot.take_tool_calls(log) == {"fetch_raw": 0, "feed_lookups": 1}
