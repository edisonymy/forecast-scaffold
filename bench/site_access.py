"""Repeatable, model-free public source checks. Offline by default. See bench/access/README.md."""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))
import research_tools as rt  # noqa: E402

HERE = Path(__file__).with_name("access")
FIELDS = ["case", "kind", "host", "plain", "unified", "reader", "chars", "seconds", "url"]


def cases():
    directory = rt.feeds()
    seen = set()
    for row in (HERE / "cases.tsv").read_text(encoding="utf-8").splitlines():
        name, kind, pattern, target = row.split("\t")
        url = directory[target[5:]][1] if target.startswith("feed:") else target
        if name in seen or url in seen or not pattern.strip():
            raise ValueError(f"duplicate URL, duplicate case or missing check for {name}")
        seen.update((name, url))
        if rt.check_url(url, ())[0] != "https" or kind not in {"page", "xml", "json", "text"}:
            raise ValueError(f"unexpected scheme or format for {name}")
        if kind != "json":
            re.compile(pattern)
        yield name, kind, pattern, target, url


def matches(kind, pattern, text):
    """Markers are maintained with the panel. Never execute expressions from a response."""
    if kind == "json":
        try:
            node, keys = json.loads(text.lstrip("\ufeff")), pattern.split(".")
            for i, key in enumerate(keys):
                if key == "*" and isinstance(node, list):  # any row, as rows can differ in type
                    rest = ".".join(keys[i + 1:])
                    return any(matches(kind, rest, json.dumps(row)) for row in node)
                if key == "*":
                    return isinstance(node, dict) and any(
                        v is not None and v != "" for v in node.values())
                node = node[int(key)] if isinstance(node, list) else node[key]
            return (type(node) in (float, int)
                    or isinstance(node, str) and bool(node.strip()))
        except (ValueError, KeyError, TypeError, IndexError, RecursionError):
            return False
    if kind == "xml" and pattern in ("<item", "<entry"):
        tag = pattern[1:]
        if "<!ENTITY" in text:
            return False
        try:
            root = ET.fromstring(text.lstrip("\ufeff"))
        except (ValueError, ET.ParseError):
            return False
        # Some Atom publishers wrap the title in XHTML elements (Statistics Canada).
        return any("".join(title.itertext()).strip()
                   for title in root.iterfind(f".//{{*}}{tag}/{{*}}title"))
    return bool(re.search(pattern, text, re.I | re.M))


def assess(kind, pattern, text):
    if not text.strip():
        return "empty"
    if rt._blocked(text) or (kind == "page" and len(text) < 4000 and re.search(
            r"(?i)enable javascript|access denied|robot check|captcha|unusual traffic",
            text[:1000])):
        return "check"
    if matches(kind, pattern, text):
        return "match"
    # An empty storm season is a valid observation, never evidence of a named storm.
    if kind == "json" and pattern in {"activeStorms.0.name", "features.0.properties.event",
                                      "games.0.id", "items.0.severity", "events.0.name"}:
        try:
            obj = json.loads(text)
            if (isinstance(obj, dict) and obj.get(pattern.split(".")[0]) == []
                    and not obj.get("error")):
                return "empty_feed"
        except (ValueError, RecursionError):
            pass
    if kind == "xml" and pattern == "<item" and "<!ENTITY" not in text:
        try:
            root = ET.fromstring(text.lstrip("\ufeff"))
            if root.find("channel/title") is not None and root.find("channel/item") is None:
                return "empty_feed"
        except (ValueError, ET.ParseError):
            pass
    return "unconfirmed"


def error_code(exc):
    if "RemoteDisconnected" in str(exc):
        return "disconnect"
    if m := re.search(r"\bHTTP ([45]\d\d)\b", str(exc).split("\n", 1)[0]):
        return "http" + m[1]
    for term, code in (("verification page", "check"), ("content type", "nontext"),
                       ("Timeout", "timeout"), ("DNS", "dns"), ("SSL", "tls")):
        if term in str(exc):
            return code
    return "error"


def measure(case, net):
    name, kind, pattern, target, url = case
    start = time.monotonic()
    wire = {}
    alternate = ""
    metrics = {}
    size = 0

    def once(scheme, ip, port, host, path, headers):
        key = scheme, host, port, path
        if key not in wire:
            wire[key] = net.send(scheme, ip, port, host, path, headers)
        return wire[key]

    def sharp(address, deny):
        nonlocal alternate
        view = net.sharp(address, deny)
        alternate = view[1]
        return view

    # One initial download shared between both readings, including all redirect hops.
    # Each call still performs its own deny checks. Nothing is cached across cases.
    paired = net._replace(send=once, sharp=sharp if net.sharp else None)
    raw = ""
    resp = None
    try:
        resp = rt.safe_get(url, (), paired)
    except rt.ToolError as exc:
        plain = error_code(exc)
    else:
        html = resp.ctype in ("text/html", "application/xhtml+xml")
        if resp.status >= 400:
            plain = f"http{resp.status}"
        elif not rt.is_text_type(resp.ctype, resp.body):
            plain = "nontext"
        else:
            raw = rt.decode(resp.body, resp.charset)
            if html:
                raw = rt.html_to_text(raw)
            plain = assess(kind, pattern, raw[:rt.HARD_CAP] if kind == "page" else raw)
            if html or resp.clipped:
                raw = ""
    unified = plain
    if resp is not None:
        try:
            output = rt.fetch_raw(target, net=paired, max_chars=rt.HARD_CAP, _metrics=metrics)
            body = output.partition("\n")[2]
            # Validate the full feed, including records past the first MCP excerpt, only
            # when the tool delivered the identical prefix of that reader's full text.
            if metrics.get("reader") == "sharp":
                raw = alternate
            if (kind != "page" and len(raw) > rt.HARD_CAP
                    and body.startswith(raw[:rt.HARD_CAP])):
                body = raw
            size = len(body)
            unified = assess(kind, pattern, body)
        except rt.ToolError as exc:
            unified = error_code(exc)
    return (name, kind, urlsplit(url).hostname, plain, unified, metrics.get("reader", "raw"),
            size, round(time.monotonic() - start, 2), url)


def live(panel, net, output):
    groups = defaultdict(list)
    for case in panel:
        groups[urlsplit(case[-1]).hostname].append(case)

    def serial(group):
        rows = []
        for case in group:
            try:
                rows.append(measure(case, net))
            except Exception as exc:
                # Keep the error visible but never print exception text or response bodies.
                name, kind, _, _, url = case
                print(f"{name} probe failed ({type(exc).__name__})", file=sys.stderr)
                rows.append((name, kind, urlsplit(url).hostname, "probe_error",
                             "probe_error", "none", 0, 0, url))
        return rows

    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(FIELDS)
    with ThreadPoolExecutor(4) as pool:
        for rows in pool.map(serial, groups.values()):
            writer.writerows(rows)
            output.flush()


def report(path, destination):
    """Make an offline, searchable copy. No remote resources or embedded page bodies."""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    with (HERE / "runner-2026-12-27.csv").open(encoding="utf-8", newline="") as stream:
        history = list(csv.DictReader(stream))
    names = {url: (key, label) for key, (label, url) in rt.feeds().items()}
    for row in rows:
        row["alias"], row["label"] = names.get(row["url"], ("", row["case"]))
    data = json.dumps([rows, history], ensure_ascii=True).replace("<", r"\u003c")
    template = (HERE / "report.html").read_text(encoding="utf-8")
    date = re.search(r"\d{4}-\d\d-\d\d", path.name)
    template = template.replace("/*DATE*/", date[0] if date else "SNAPSHOT")
    destination.write_text(template.replace("/*DATA*/", data), encoding="utf-8")


def summary(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    for title, subset in (("Pages", [r for r in rows if r["kind"] == "page"]),
                          ("Feeds", [r for r in rows if r["kind"] != "page"])):
        added = Counter(r["reader"] for r in subset if r["plain"] != "match"
                        and r["unified"] == "match")
        lost = [r["case"] for r in subset if r["plain"] == "match" and r["unified"] != "match"]
        counts = [sum(r[k] == "match" for r in subset) for k in ("plain", "unified")]
        print(title, len(subset), "plain", counts[0], "unified", counts[1],
              "gains", dict(added), "losses", lost,
              "empty feeds", sum(r["unified"] == "empty_feed" for r in subset))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="send public GETs, output CSV")
    parser.add_argument("--no-preview-agents", action="store_true",
                        help="disable Sharp's additional link-preview identities for this run")
    parser.add_argument("--only", choices=["feeds", "pages", "catalog"])
    parser.add_argument("--report", type=Path, default=HERE / "public-2026-12-27.csv")
    parser.add_argument("--html", type=Path, help="write a searchable offline inventory")
    args = parser.parse_args()
    if not args.live:
        summary(args.report)
        if args.html:
            report(args.report, args.html)
        return
    if args.no_preview_agents:
        os.environ["FORECAST_NO_PREVIEW_AGENTS"] = "1"
    panel = [c for c in cases() if not args.only or
             (c[3].startswith("feed:") if args.only == "catalog"
              else (c[1] == "page") == (args.only == "pages"))]
    live(panel, rt.runtime_net(), sys.stdout)


if __name__ == "__main__":
    main()
