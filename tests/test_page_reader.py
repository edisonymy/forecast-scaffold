"""Exercise the actual optional reader against a fake sandbox HTTP proxy, offline."""

import base64
import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from bot import research_tools as rt

VENV = Path(os.environ.get("RUNNER_TOOL_CACHE", "/opt")) / "forecast-research"


def test_direct_save_through_proxy(monkeypatch, tmp_path):
    seen = []
    data = b"date,value\n" + b"2026-01-01,3.5\n" * 220_000
    assert len(data) > rt.MAX_BYTES

    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self):
            route = self.path.rsplit("/", 1)[-1]
            seen.append(route)
            if route in ("redirect", "denied"):
                self.send_response(302)
                self.send_header("Location", "http://d.invalid/file.csv" if route == "redirect"
                                 else "http://private.invalid/secret.csv")
                self.end_headers()
                return
            body = {"content": b"PK\x03\x04sample", "short.csv": b"partial",
                    "wrong.csv": b"<html>check</html>",
                    "empty.csv": b"", "big.csv": b"", "file.csv": data}.get(route, b"denied")
            self.send_response(403 if route == "403.csv" else 200)
            length = {"short.csv": 100, "big.csv": rt.FILE_LIMIT + 1}.get(route, len(body))
            ctype = "application/octet-stream" if route == "content" else "text/csv"
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.end_headers()
            self.wfile.write(body)

    monkeypatch.setenv("TMPDIR", str(tmp_path))
    with ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setenv("HTTPS_PROXY", f"http://srt:pass@127.0.0.1:{server.server_port}")
        monkeypatch.setenv("SANDBOX_RUNTIME", "1")
        try:
            config = rt.Server(("private.invalid",), tmp_path / "log", rt.runtime_net())
            for name in ("denied", "empty.csv", "wrong.csv", "short.csv", "big.csv", "403.csv"):
                args = {"url": "http://d.invalid/" + name, "save": True}
                error, ok = rt.call_tool("fetch_raw", args, config)
                assert not ok and "saved " not in error
                assert not list(tmp_path.glob("data-*"))
            assert "secret.csv" not in seen
            result, ok = rt.call_tool("fetch_raw", {"url": "http://d.invalid/data.zip/content",
                                                    "save": True}, config)
            archive, = tmp_path.glob("data-*.zip")
            assert ok and str(archive) in result and archive.read_bytes() == b"PK\x03\x04sample"
            archive.unlink()
            for dest in ("file.csv", "redirect"):
                result, ok = rt.call_tool("fetch_raw", {"url": "http://d.invalid/" + dest,
                                                        "save": True}, config)
                assert ok and "http://d.invalid/file.csv" in result
                saved, = tmp_path.glob("data-*")
                assert saved.read_bytes() == data and str(saved) in result
                saved.unlink()
            log = (tmp_path / "log").read_text().splitlines()
            assert json.loads(log[-1])["download"] == "saved" and "data-" not in log[-1]
        finally:
            server.shutdown()


def test_data_file_size_and_format(monkeypatch, tmp_path):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(rt, "FILE_LIMIT", 8)
    for suffix, sample in [(".csv", b"012345678"), (".zip", b"fake"), (".exe", b"x"),
                           (".pdf", b"plain"), (".xlsx", b"notzip"), (".txt", b"a\x00b")]:
        with pytest.raises(rt.ToolError), rt.data_file(suffix) as out:
            out.write(sample)
        assert not list(tmp_path.iterdir())
    with rt.data_file(".csv") as out:
        out.write(b"01234567")
    assert Path(out.name).read_bytes() == b"01234567"


@pytest.mark.skipif(not all(map(shutil.which, ("pdftotext", "prlimit"))), reason="Linux PDF tools")
def test_real_pdf_table_cell():
    # Generate a one-page fixture without depending on a PDF library or a public server.
    stream = b"BT /F1 14 Tf 50 700 Td (March 17.4%) Tj ET"
    parts = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    pdf = b"%PDF-1.4\n"
    table = b"xref\n0 6\n0000000000 65535 f \n"
    for i, body in enumerate(parts, 1):
        table += b"%010d 00000 n \n" % len(pdf)
        pdf += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    pdf += table + b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % len(pdf)
    assert "March 17.4%" in rt._pdf_text(pdf)


@pytest.mark.skipif(not (VENV / "sharp_fetch.py").exists(), reason="optional Linux reader")
def test_real_reader_via_authenticated_proxy(monkeypatch, tmp_path):
    seen = []

    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append((self.path, self.headers.get("Proxy-Authorization")))
            if self.path.endswith(("/late401", "/late429")):
                status = 403 if "Slackbot" not in self.headers.get("User-Agent", "") else int(
                    self.path[-3:])
                self.send_response(status)
                self.end_headers()
                return
            if (self.path.endswith(("/401", "/429", "/preview"))
                    and "Slackbot" not in self.headers.get("User-Agent", "")):
                self.send_response(403 if self.path.endswith("/preview") else int(self.path[-3:]))
                self.end_headers()
                return
            if self.path.endswith("/large"):
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.end_headers()
                self.wfile.write(b"x" * (2 << 20))
                return
            if "research-fetch" in self.headers.get("User-Agent", ""):
                self.send_response(403)
                self.end_headers()
                return
            if self.path.endswith("/redirect"):
                self.send_response(302)
                self.send_header("Location", "http://www.denied.invalid/final")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<title>Release</title><p>Employment 8.2%</p>")

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("FORECAST_READER_PYTHON", str(VENV / "bin/python"))
    monkeypatch.setenv("HTTPS_PROXY", f"http://srt:pass%2F@127.0.0.1:{httpd.server_port}")
    monkeypatch.setenv("SANDBOX_RUNTIME", "1")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sharp_fetch.py").write_text("raise RuntimeError('imported a run file')")
    url = "http://source.invalid/release"
    try:
        # Use the same stdio tool the model sees. The initial fetch fails and the
        # authenticated sandbox proxy must see the retry, even for an unresolvable name.
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "fetch_raw", "arguments": {"url": url}}}
        log = tmp_path / "calls.jsonl"
        out = subprocess.run([sys.executable, "-I", rt.__file__, "--log", str(log)],
                             input=json.dumps(request) + "\n", text=True, capture_output=True,
                             timeout=20, check=True)
        result = json.loads(out.stdout)["result"]
        text = result["content"][0]["text"]
        assert not result["isError"] and "Sharp Markdown" in text and "Employment 8.2%" in text
        assert "Safari profile" in text
        for code in (401, 429):
            before = len(seen)
            with pytest.raises(rt.ToolError):
                rt._sharp_page(f"http://source.invalid/{code}", ())
            assert len(seen) == before + 1
            before = len(seen)
            with pytest.raises(rt.ToolError):
                rt._sharp_page(f"http://source.invalid/late{code}", ())
            assert len(seen) == before + 2
        with pytest.raises(rt.ToolError):
            rt._sharp_page("http://source.invalid/large", ())
        assert rt._sharp_page("http://source.invalid/preview", ()).note == "Slack link preview"
        assert json.loads(log.read_text())["reader"] == "sharp"
        assert seen[0][0].endswith("/release") and len(seen) >= 2
        with pytest.raises(rt.ToolError):
            rt._sharp_page("http://source.invalid/redirect", ("denied.invalid",))
        assert not any("denied.invalid" in path for path, _ in seen)
        assert {auth for _, auth in seen} == {"Basic " + base64.b64encode(b"srt:pass/").decode()}
        monkeypatch.delenv("SANDBOX_RUNTIME")
        with pytest.raises(rt.ToolError):
            rt._sharp_page(url, ())
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.skipif(not (VENV.parent / "forecast-browser").exists(), reason="optional Chromium")
def test_real_browser_renders_a_script_but_blocks_writes_and_denied_hosts(monkeypatch, tmp_path):
    seen = []
    auth = "Basic " + base64.b64encode(b"srt:pass/").decode()

    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Proxy-Authorization") != auth:
                self.send_response(407)
                self.send_header("Proxy-Authenticate", 'Basic realm="test"')
                self.end_headers()
                return
            seen.append(self.path)
            self.send_response(200)
            if self.path.endswith("/export"):
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Disposition", 'attachment; filename="../../fake.csv"')
                self.end_headers()
                self.wfile.write(b"unit,amount\nsample,20\n")
                return
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"""<title>Dashboard</title><body>Loading<script>
                document.body.innerText = 'Monthly index ' + (17 + 3);
                fetch('http://denied.invalid/hidden');
                fetch('/write', {method:'POST'});
            </script><button onclick="document.getElementById('links').hidden=false">
            Show data</button><div hidden id="links"><a href="/export" download>
            Download CSV</a></div></body>""")

        def do_POST(self):
            seen.append("POST")
            self.send_error(403)

    with ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setenv("FORECAST_READER_PYTHON", str(VENV / "bin/python"))
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(VENV.parent / "forecast-browser"))
        monkeypatch.setenv("HTTPS_PROXY", f"http://srt:pass%2F@127.0.0.1:{server.server_port}")
        monkeypatch.setenv("SANDBOX_RUNTIME", "1")
        monkeypatch.chdir(tmp_path)
        (tmp_path / "browse.py").write_text("raise RuntimeError('untrusted module')")
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        try:
            result = rt.fetch_raw("http://dashboard.invalid/headline", net=rt.runtime_net(),
                                  deny=("denied.invalid",))
            assert "Chromium" in result and "Monthly index 20" in result
            assert [url.replace(":80/", "/") for url in seen] == [
                "http://dashboard.invalid/headline"] * 2
            log = tmp_path / "events"
            server_config = rt.Server(("denied.invalid",), log, rt.runtime_net())
            result, ok = rt.call_tool("fetch_raw", {
                "url": "http://dashboard.invalid/headline", "clicks": ["Show data"],
                "download": "Download CSV"}, server_config)
            event = json.loads(log.read_text())
            assert ok and event["download"] == "saved"
            assert event["clicks_requested"] and event["download_requested"]
            assert "Download CSV" not in log.read_text() and "data-" not in log.read_text()
            saved, = tmp_path.glob("data-*.csv")
            assert str(saved) in result and saved.read_bytes() == b"unit,amount\nsample,20\n"
            assert "Monthly index 20" in result
            result = rt.fetch_raw("http://dashboard.invalid/headline", net=rt.runtime_net(),
                                  deny=("denied.invalid",), clicks=["Missing control"],
                                  download="Download CSV")
            assert "click 1 failed" in result and "Monthly index 20" in result
            assert len(list(tmp_path.glob("data-*.csv"))) == 1
            result = rt.fetch_raw("http://dashboard.invalid/headline", net=rt.runtime_net(),
                                  deny=("denied.invalid",), download="Missing export")
            assert "download failed" in result and "Monthly index 20" in result
            assert all("denied.invalid" not in path and "POST" not in path for path in seen)
        finally:
            server.shutdown()
