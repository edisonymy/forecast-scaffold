"""Site checks never touch the network in CI."""
import csv
import io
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
    assert access.matches("json", "*.p", '[{"type":"many"},{"p":0.4}]')
    assert not access.matches("json", "*.p", '[{"type":"many"},{"p":null}]')
    assert not access.matches("json", "*.p", "[]")
    assert not access.matches("json", "events.0.title", '{"events":[]}')
    assert not access.matches("json", "events.0.title", '{"error":"not found"}')
    assert not access.matches("xml", "<item", "<rss><title>Channel</title></rss>")
    assert access.matches("xml", "<entry", "<feed><entry><title>News</title></entry></feed>")
    atom = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title type="xhtml">'
            '<div xmlns="http://www.w3.org/1999/xhtml">{}</div></title></entry></feed>')
    assert access.matches("xml", "<entry", atom.format("Energy <span>statistics</span>"))
    assert not access.matches("xml", "<entry", atom.format(" <span/> "))
    assert access.assess("page", "Shop", "Shop\nRobot Check") == "check"
    assert access.assess("json", "activeStorms.0.name", '{"activeStorms":[]}') == "empty_feed"
    assert access.assess("json", "activeStorms.0.name", '{"error":"bad"}') == "unconfirmed"
    assert access.assess("xml", "<item", "<rss><channel><title>Channel</title>"
                         "</channel></rss>") == "empty_feed"
    assert not access.matches("xml", "<item", "<item></item><title>Elsewhere</title>")
    assert not access.matches("json", "value", '{"value":false}')


def test_page_markers_require_the_record_or_a_loaded_market_list():
    patterns = {name: marker for name, kind, marker, *_ in access.cases() if kind == "page"}
    glossary = "Show glossary\nEligibility criteria\nStudy Record\nTypeError: Failed to fetch"
    assert access.assess("page", patterns["clinical"], glossary) == "unconfirmed"
    study = "ClinicalTrials.gov ID NCT07842107\nParticipation Criteria\nInclusion Criteria:"
    assert access.assess("page", patterns["clinical"], study) == "match"
    sidebar = "Home\nMarkets failed to load. Try again in a moment.\nClosing soon\n53%"
    assert access.assess("page", patterns["market"], sidebar) == "unconfirmed"
    assert access.assess("page", patterns["market"], "Markets\nQuestion\n53%") == "match"


def test_broken_probe_cannot_cancel_its_neighbors(monkeypatch):
    a, b = list(access.cases())[:2]

    def measure(case, net):
        if case == a:
            raise RuntimeError("untrusted response text")
        return (b[0], b[1], "host", "match", "match", "raw", 1, 0, b[-1])

    monkeypatch.setattr(access, "measure", measure)
    stream = io.StringIO()
    access.live([a, b], None, stream)
    errors, ok = list(csv.DictReader(io.StringIO(stream.getvalue())))
    assert errors["unified"] == "probe_error" and ok["unified"] == "match"
    assert "untrusted response" not in stream.getvalue()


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
    active = snapshot("public")
    assert len({r["url"] for r in active}) == 205
    assert sum(r["unified"] == "match" for r in active) == 164
    assert sum(r["unified"] == "empty_feed" for r in active) == 2
    assert sum(r["unified"] == "match" for r in snapshot("no-agents")) == 9
    assert set(access.rt._RELATED.values()) <= set(access.rt.feeds())


def test_registry_retirements_are_not_silently_reintroduced():
    with (access.HERE / "changes-2026-12-27.tsv").open(encoding="utf-8") as file:
        changes = list(csv.DictReader(file, delimiter="\t"))
    with (access.HERE / "local-2026-12-27.csv").open(encoding="utf-8") as file:
        old = {r["case"]: r["url"] for r in csv.DictReader(file)}
    active = {c[-1] for c in access.cases()}
    for row in changes:
        assert row["reason"].strip()
        assert old[row["old_case"]] not in active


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
