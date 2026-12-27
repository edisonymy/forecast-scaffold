"""Guards for the content-free staged-journal leak scanner."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import journal_leak_guard as guard  # noqa: E402


def record(**over: object) -> dict[str, object]:
    value: dict[str, object] = {
        "question": "Public question",
        "resolution_criterion": "Public contract",
        "source": {"platform": "manifold"},
        "reasoning": "model-authored analysis",
    }
    value.update(over)
    return value


def test_exact_currency_symbol_allowed_anywhere_in_public_record() -> None:
    symbol = chr(0xA3)
    pattern = symbol
    public = record(
        question=f"Public {symbol} question",
        resolution_criterion=f"Public {symbol} contract",
        reasoning=f"model compares prices in {symbol}",
        nested={"notes": [f"another {symbol} amount"]},
    )
    findings, allowed = guard.scan_added_line(
        pattern, "journal.jsonl", 1, json.dumps(public, ensure_ascii=False)
    )

    assert findings == []
    assert allowed == 4

    private = record(reasoning=f"model wrote {symbol} here", source={"platform": "other"})
    findings, allowed = guard.scan_added_line(
        pattern, "journal.jsonl", 1, json.dumps(private, ensure_ascii=False)
    )
    assert findings == [guard.Finding("journal.jsonl", 1, "reasoning")]
    assert allowed == 0


def test_encoded_currency_symbol_is_allowed_after_json_decode() -> None:
    symbol = chr(0xA3)
    payload = record(reasoning=f"model wrote {symbol} here")

    findings, allowed = guard.scan_added_line(
        symbol, "journal.jsonl", 1, json.dumps(payload, ensure_ascii=True)
    )

    assert findings == []
    assert allowed == 1


def test_currency_plus_sensitive_match_still_blocks_sensitive_field() -> None:
    symbol = chr(0xA3)
    private_marker = "private" + "-marker-739"
    payload = record(reasoning=f"price {symbol}; secret {private_marker}")

    findings, allowed = guard.scan_added_line(
        f"{symbol}|{private_marker}",
        "journal.jsonl",
        2,
        json.dumps(payload, ensure_ascii=False),
    )

    assert findings == [guard.Finding("journal.jsonl", 2, "reasoning")]
    assert allowed == 1


def test_other_private_match_in_public_field_still_blocks() -> None:
    private_marker = "private" + "-marker-739"
    pattern = private_marker
    payload = record(question=f"Public question {private_marker}")

    findings, allowed = guard.scan_added_line(
        pattern, "journal.jsonl", 3, json.dumps(payload)
    )

    assert findings == [guard.Finding("journal.jsonl", 3, "question")]
    assert allowed == 0


def test_non_public_platform_gets_no_currency_exception() -> None:
    symbol = chr(0xA3)
    pattern = symbol
    payload = record(question=f"Question {symbol}", source={"platform": "other"})

    findings, allowed = guard.scan_added_line(
        pattern, "journal.jsonl", 1, json.dumps(payload, ensure_ascii=False)
    )

    assert findings == [guard.Finding("journal.jsonl", 1, "question")]
    assert allowed == 0


def test_patch_scan_reports_locations_without_content() -> None:
    private_marker = "private" + "-marker-739"
    pattern = private_marker
    payload = json.dumps(record(reasoning=private_marker))
    patch = (
        "diff --git a/journal b/journal\n"
        "+++ b/journal\n"
        "@@ -0,0 +1 @@\n"
        f"+{payload}\n"
    )

    findings, additions, allowed = guard.scan_patch(pattern, patch)

    assert findings == (guard.Finding("journal", 1, "reasoning"),)
    assert additions == 1
    assert allowed == 0
    assert private_marker not in repr(findings)


def test_scanner_uses_gnu_ere_not_python_regex() -> None:
    # An unmatched close parenthesis is literal in GNU ERE but raises in Python re.
    findings, allowed = guard.scan_added_line("literal)", "journal.txt", 1, "literal)")
    assert findings == [guard.Finding("journal.txt", 1, "<raw>")]
    assert allowed == 0


def test_cli_reads_staged_diff_and_never_logs_matched_content(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    target = tmp_path / "bot" / "journal" / "manifold.jsonl"
    target.parent.mkdir(parents=True)
    symbol = chr(0xA3)
    private_marker = "private" + "-marker-739"
    target.write_text(
        json.dumps(
            record(question=f"Public {symbol} question", reasoning=private_marker),
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "--", str(target)], cwd=tmp_path, check=True)

    monkeypatch.setenv("LEAK_PATTERNS", symbol)
    assert guard.main(["--root", str(tmp_path), "bot/journal/manifold.jsonl"]) == 0
    allowed_output = capsys.readouterr()
    assert "1 public-record match" in allowed_output.out

    monkeypatch.setenv("LEAK_PATTERNS", private_marker)
    assert guard.main(["--root", str(tmp_path), "bot/journal/manifold.jsonl"]) == 1
    blocked_output = capsys.readouterr()
    assert "reasoning" in blocked_output.err
    assert private_marker not in blocked_output.out + blocked_output.err


def test_cli_can_redact_only_matching_model_output_fields(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    target = tmp_path / "bot" / "journal" / "manifold.jsonl"
    target.parent.mkdir(parents=True)
    private_marker = "private" + "-marker-739"
    historical = json.dumps(record(reasoning="historical public analysis")) + "\n"
    target.write_text(historical, encoding="utf-8")
    subprocess.run(["git", "add", "--", str(target)], cwd=tmp_path, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-qm",
            "historical journal",
        ],
        cwd=tmp_path,
        check=True,
    )
    target.write_text(
        historical
        +
        json.dumps(
            record(
                reasoning=f"analysis includes {private_marker}",
                what_would_change_my_mind=[
                    "a public update",
                    f"private detail {private_marker}",
                ],
            ),
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "--", str(target)], cwd=tmp_path, check=True)
    monkeypatch.setenv("LEAK_PATTERNS", private_marker)

    assert (
        guard.main(
            [
                "--root",
                str(tmp_path),
                "--redact-model-output",
                "bot/journal/manifold.jsonl",
            ]
        )
        == 0
    )
    redaction_output = capsys.readouterr()
    assert "redacted 2 model-output field(s)" in redaction_output.out
    assert "redacted 2 model-output field(s)" in summary.read_text(encoding="utf-8")
    assert private_marker not in summary.read_text(encoding="utf-8")
    assert private_marker not in redaction_output.out + redaction_output.err

    lines = target.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["reasoning"] == "historical public analysis"
    payload = json.loads(lines[1])
    assert payload["reasoning"] == guard.MODEL_OUTPUT_REDACTION
    assert payload["what_would_change_my_mind"] == [
        "a public update",
        guard.MODEL_OUTPUT_REDACTION,
    ]
    assert private_marker not in target.read_text(encoding="utf-8")

    subprocess.run(["git", "add", "--", str(target)], cwd=tmp_path, check=True)
    assert guard.main(["--root", str(tmp_path), "bot/journal/manifold.jsonl"]) == 0


def test_reference_class_is_redactable_in_records_and_traces() -> None:
    """[ADDED 2026-09-09] run 34407276008: a trace was blocked on a reference-class sentence
    made of public tournament vocabulary. The field is model-authored, like reasoning."""
    private_marker = "private" + "-marker-739"
    line = guard.AddedLine("j.jsonl", 1, 1, json.dumps(record(reference_class=private_marker)))
    redacted, count = guard._redact_model_fields(private_marker, line)
    assert count == 1 and json.loads(redacted)["reference_class"] == guard.MODEL_OUTPUT_REDACTION
    doc = trace()
    doc["calls"][0]["reference_class"] = f"class {private_marker}"
    text = json.dumps(doc, ensure_ascii=False, indent=1)
    document = guard.TraceDocument("bot/journal/traces/t.json", 1, len(text.splitlines()), text)
    redacted, count = guard._redact_trace_document(private_marker, document)
    assert count == 1
    assert json.loads(redacted)["calls"][0]["reference_class"] == guard.MODEL_OUTPUT_REDACTION


def test_code_a_run_wrote_is_redactable_in_its_trace() -> None:
    private_marker = "private" + "-marker-739"
    doc = trace()
    doc["calls"][0]["calculations"] = [
        {"ok": True, "code": "print(1)", "output": f"row {private_marker}"}]
    text = json.dumps(doc, ensure_ascii=False, indent=1)
    document = guard.TraceDocument("bot/journal/traces/t.json", 1, len(text.splitlines()), text)
    redacted, count = guard._redact_trace_document(private_marker, document)
    step = json.loads(redacted)["calls"][0]["calculations"][0]
    assert count == 1 and step["output"] == guard.MODEL_OUTPUT_REDACTION
    assert step["code"] == "print(1)"


def test_text_after_an_exotic_line_break_is_still_scanned() -> None:
    private_marker = "private" + "-marker-739"
    for character in ("\x85", "\u2028", "\u2029"):
        doc = trace()
        doc["calls"][0]["dossier"] = f"a page said{character}{private_marker}"
        text = json.dumps(doc, ensure_ascii=False, indent=1)
        patch = new_file_patch("bot/journal/traces/2026-12-22-abcd1234.json", text)
        findings, additions, _ = guard.scan_patch(private_marker, patch)
        assert findings and additions == text.count("\n") + 1
        assert guard._lines(text) == text.split("\n")


def test_model_output_redaction_refuses_protected_fields(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    target = tmp_path / "bot" / "journal" / "manifold.jsonl"
    target.parent.mkdir(parents=True)
    private_marker = "private" + "-marker-739"
    original = (
        json.dumps(
            record(
                question=f"Public question {private_marker}",
                reasoning=f"analysis includes {private_marker}",
            )
        )
        + "\n"
    )
    target.write_text(original, encoding="utf-8")
    subprocess.run(["git", "add", "--", str(target)], cwd=tmp_path, check=True)
    monkeypatch.setenv("LEAK_PATTERNS", private_marker)

    assert (
        guard.main(
            [
                "--root",
                str(tmp_path),
                "--redact-model-output",
                "bot/journal/manifold.jsonl",
            ]
        )
        == 1
    )
    blocked_output = capsys.readouterr()
    assert "question" in blocked_output.err
    assert private_marker not in blocked_output.out + blocked_output.err
    assert target.read_text(encoding="utf-8") == original


def test_raw_currency_and_zero_width_pattern_fail_closed(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    target = tmp_path / "journal.txt"
    target.write_text(f"raw {chr(0xA3)} text\n", encoding="utf-8")
    subprocess.run(["git", "add", "--", str(target)], cwd=tmp_path, check=True)

    monkeypatch.setenv("LEAK_PATTERNS", chr(0xA3))
    assert guard.main(["--root", str(tmp_path), "journal.txt"]) == 1
    assert "<raw>" in capsys.readouterr().err

    monkeypatch.setenv("LEAK_PATTERNS", "a*")
    assert guard.main(["--root", str(tmp_path), "journal.txt"]) == 2
    assert "could not complete safely" in capsys.readouterr().err


def test_workflows_use_content_free_scanner_and_tournament_publish_safely() -> None:
    bot = (ROOT / ".github" / "workflows" / "bot.yml").read_text(encoding="utf-8")
    manifold = (ROOT / ".github" / "workflows" / "manifold.yml").read_text(
        encoding="utf-8"
    )
    assert "--autostash" not in bot
    assert re.search(
        r"^      - uses: actions/checkout@[0-9a-f]{40} +# v4\.\d+\.\d+\n"
        r"        with:\n"
        r"          ref: main$",
        bot,
        re.MULTILINE,
    )
    assert "schedule:" not in bot
    assert "workflow_dispatch:" in bot
    assert "forecast-bot-kicker" in bot
    assert manifold.count("scripts/journal_leak_guard.py") == 3
    assert "--redact-model-output" in manifold
    assert "--quarantine" in manifold
    assert manifold.index("journal-snapshot") < manifold.index("--redact-model-output")
    assert "steps.commit.outputs.quarantined == 'true'" in manifold
    assert "id: commit" in bot and "id: commit" in manifold
    helper = (ROOT / "scripts" / "own_journal_files.sh").read_text(encoding="utf-8")
    assert "grep -niIE" not in manifold + bot + helper
    assert helper.index("--redact-model-output") < helper.index("--quarantine")
    strict = helper.index("python scripts/journal_leak_guard.py bot/journal/")
    assert helper.index("--quarantine") < strict < helper.index("git checkout-index")


def test_nothing_is_published_or_uploaded_before_the_credential_scan() -> None:
    """The scan step runs no bot, so any secret in its env exists only to be searched for. One
    exposed there but not scanned has cost and no benefit; one the bot holds but the scan does
    not know could be published. An artifact of a public repository is public too."""
    for name, publishes in (("bot.yml", 3), ("bot-test.yml", 4)):
        text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        before, after = text.split("- name: Scan for credentials")
        step, *later = after.split("- name:")
        exposed = {
            line.split(":")[0].strip()
            for line in step.split("run: ")[0].splitlines()
            if ": ${{ secrets." in line
        }
        assert exposed == set(step.split(" -- ")[1].split())
        held = {n for n in ("METACULUS_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "OPENROUTER_API_KEY")
                if f"secrets.{n}" in before}
        assert held <= exposed
        assert "upload-artifact" not in before
        gated = [s for s in later if "steps.scan.outcome == 'success'" in s]
        assert len(gated) == publishes
        assert "journal-snapshot" not in text and "withheld-journal" not in text
        assert "id: guard" in gated[0] and "scripts/own_journal_files.sh" in gated[0]
        assert "steps.guard.outcome != 'success'" in after and "report_unpublished" in after
        for s in later:
            if "upload-artifact" in s or "git push" in s or "Show " in s:
                assert s in gated and "steps.guard.outcome == 'success'" in s
            if "upload-artifact" in s:
                assert "path: ${{ runner.temp }}/run-journal/bot/journal/" in s


def test_no_job_that_holds_a_key_builds_a_package() -> None:
    """`pip install -e .` runs the newest setuptools, unpinned, beside the job's secrets."""
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        text = path.read_text(encoding="utf-8")
        jobs = re.split(r"^  (?=[\w-]+:$)", text.split("\njobs:\n")[1], flags=re.M)
        for job in jobs:
            if "secrets." in job:
                assert "pip install -e" not in job, path.name


# --------------------------------------------------------------- [ADDED 2026-09-09] traces


def trace(**over: object) -> dict[str, object]:
    """A tournament trace document as bot/run_bot.write_trace lays it out."""
    value: dict[str, object] = {
        "record_id": "2026-09-07-abcd1234",
        "question": "What will the 54-hole leader's score to par be?",
        "url": "https://www.metaculus.com/questions/1/",
        "source": {"platform": "metaculus"},
        "calls": [
            {
                "run_index": 0,
                "reasoning": "run one reasoning",
                "dossier": "run one dossier",
                "sources": ["https://example.org/a"],
                "reference_class": "leader score",
            },
            {
                "run_index": 1,
                "reasoning": "supervisor reasoning",
                "reconciliation": "what settled it",
                "disagreements": [{"claim": "claim text", "kind": "factual"}],
                "sources": ["https://example.org/b"],
            },
        ],
    }
    value.update(over)
    return value


def new_file_patch(path: str, text: str) -> str:
    lines = text.split("\n")
    return (
        f"diff --git a/{path} b/{path}\n"
        "--- /dev/null\n"
        f"+++ b/{path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n"
        + "".join(f"+{line}\n" for line in lines)
        + "\\ No newline at end of file\n"
    )


def test_trace_file_is_scanned_as_one_document_with_the_currency_exception() -> None:
    symbol = chr(0xA3)
    doc = trace()
    doc["calls"][0]["dossier"] = f"a {symbol}20m redevelopment"
    doc["calls"][1]["disagreements"][0]["claim"] = f"the {symbol}20m plan"
    text = json.dumps(doc, ensure_ascii=False, indent=1)
    patch = new_file_patch("bot/journal/traces/2026-09-07-abcd1234.json", text)

    findings, additions, allowed = guard.scan_patch(symbol, patch)

    assert findings == ()
    assert additions == text.count("\n") + 1
    assert allowed == 2


def test_trace_lines_still_fail_closed_when_the_file_is_not_wholly_new() -> None:
    symbol = chr(0xA3)
    patch = (
        "diff --git a/bot/journal/traces/x.json b/bot/journal/traces/x.json\n"
        "--- a/bot/journal/traces/x.json\n"
        "+++ b/bot/journal/traces/x.json\n"
        "@@ -3,0 +4 @@\n"
        f'+ "dossier": "a {symbol}20m plan",\n'
    )
    findings, _additions, allowed = guard.scan_patch(symbol, patch)
    assert findings == (guard.Finding("bot/journal/traces/x.json", 1, "<raw>"),)
    assert allowed == 0


def test_trace_private_match_reports_the_field_path_and_blocks() -> None:
    private_marker = "private" + "-marker-739"
    doc = trace()
    doc["calls"][1]["reconciliation"] = f"settled by {private_marker}"
    doc["calls"][0]["sources"] = [f"https://example.org/{private_marker}"]
    patch = new_file_patch(
        "bot/journal/traces/t.json", json.dumps(doc, ensure_ascii=False, indent=1)
    )
    findings, _additions, _allowed = guard.scan_patch(private_marker, patch)
    assert findings == (
        guard.Finding("bot/journal/traces/t.json", 1, "calls.[0].sources.[0]"),
        guard.Finding("bot/journal/traces/t.json", 1, "calls.[1].reconciliation"),
    )
    assert private_marker not in repr(findings)


def test_metaculus_record_match_verbatim_in_its_own_question_is_allowed() -> None:
    marker = "net" + " worth"
    pattern = "net.?worth"
    payload = record(
        question=f"Will Elon Musk's {marker} exceed $1T?",
        source={"platform": "metaculus"},
        reasoning=f"Forbes tracks his {marker} daily",
        research={"sources": ["https://example.org/musk-" + marker.replace(" ", "-")]},
    )
    findings, allowed = guard.scan_added_line(
        pattern, "journal.jsonl", 1, json.dumps(payload, ensure_ascii=False)
    )
    assert findings == []
    assert allowed == 3

    # Same record on Manifold: the market text is user-authored, no exception.
    manifold = dict(payload, source={"platform": "manifold"})
    findings, allowed = guard.scan_added_line(
        pattern, "journal.jsonl", 1, json.dumps(manifold, ensure_ascii=False)
    )
    assert {f.field for f in findings} == {"question", "reasoning", "research.sources.[0]"}
    assert allowed == 0


def test_metaculus_match_absent_from_the_question_still_blocks() -> None:
    private_marker = "private" + "-marker-739"
    payload = record(
        question="Public question", source={"platform": "metaculus"},
        reasoning=f"mentions {private_marker}",
    )
    findings, allowed = guard.scan_added_line(
        private_marker, "journal.jsonl", 1, json.dumps(payload)
    )
    assert findings == [guard.Finding("journal.jsonl", 1, "reasoning")]
    assert allowed == 0


def test_cli_redacts_model_authored_trace_text_and_refuses_sources(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    traces = tmp_path / "bot" / "journal" / "traces"
    traces.mkdir(parents=True)
    private_marker = "private" + "-marker-739"
    doc = trace()
    doc["calls"][0]["dossier"] = f"digest mentions {private_marker}"
    doc["calls"][0]["dispersion_basis"] = f"spread mentions {private_marker}"
    doc["calls"][1]["disagreements"][0]["claim"] = f"claim about {private_marker}"
    target = traces / "2026-09-07-abcd1234.json"
    target.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    subprocess.run(["git", "add", "--", "bot/journal/"], cwd=tmp_path, check=True)
    monkeypatch.setenv("LEAK_PATTERNS", private_marker)

    assert guard.main(["--root", str(tmp_path), "bot/journal/"]) == 1
    blocked = capsys.readouterr()
    assert "calls.[0].dossier" in blocked.err
    assert "calls.[0].dispersion_basis" in blocked.err
    assert "calls.[1].disagreements.[0].claim" in blocked.err
    assert private_marker not in blocked.out + blocked.err

    assert guard.main(
        ["--root", str(tmp_path), "--redact-model-output", "bot/journal/"]
    ) == 0
    assert "redacted 3 model-output field(s)" in capsys.readouterr().out
    rewritten = json.loads(target.read_text(encoding="utf-8"))
    assert rewritten["calls"][0]["dossier"] == guard.MODEL_OUTPUT_REDACTION
    assert rewritten["calls"][0]["dispersion_basis"] == guard.MODEL_OUTPUT_REDACTION
    assert rewritten["calls"][1]["disagreements"][0]["claim"] == guard.MODEL_OUTPUT_REDACTION
    assert rewritten["calls"][0]["reasoning"] == "run one reasoning"
    assert private_marker not in target.read_text(encoding="utf-8")
    subprocess.run(["git", "add", "--", "bot/journal/"], cwd=tmp_path, check=True)
    assert guard.main(["--root", str(tmp_path), "bot/journal/"]) == 0

    # A match in a source URL is protected: refuse, leave the file untouched.
    other = traces / "2026-09-07-ffff0000.json"
    doc = trace(record_id="2026-09-07-ffff0000")
    doc["calls"][0]["sources"] = [f"https://example.org/{private_marker}"]
    doc["calls"][0]["reasoning"] = f"also {private_marker}"
    original = json.dumps(doc, ensure_ascii=False, indent=1)
    other.write_text(original, encoding="utf-8")
    subprocess.run(["git", "add", "--", "bot/journal/"], cwd=tmp_path, check=True)
    assert guard.main(
        ["--root", str(tmp_path), "--redact-model-output", "bot/journal/"]
    ) == 1
    assert "calls.[0].sources.[0]" in capsys.readouterr().err
    assert other.read_text(encoding="utf-8") == original


# ------------------------------------------------------------ [ADDED 2026-09-09] quarantine


def test_cli_quarantine_withholds_only_the_blocked_row_and_trace(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    journal = tmp_path / "bot" / "journal"
    traces = journal / "traces"
    traces.mkdir(parents=True)
    private_marker = "private" + "-marker-739"
    clean_row = json.dumps(record(question="Clean question"))
    bad_row = json.dumps(record(id="2026-09-09-cccc0000", question=f"About {private_marker}"))
    (journal / "forecasts.jsonl").write_text(
        clean_row + "\n" + bad_row + "\n" + clean_row + "\n", encoding="utf-8"
    )
    good_trace = traces / "2026-09-09-aaaa0000.json"
    good_trace.write_text(json.dumps(trace(), ensure_ascii=False, indent=1), encoding="utf-8")
    bad = trace(record_id="2026-09-09-bbbb0000")
    bad["calls"][0]["sources"] = [f"https://example.org/{private_marker}"]
    bad_trace = traces / "2026-09-09-bbbb0000.json"
    bad_trace.write_text(json.dumps(bad, ensure_ascii=False, indent=1), encoding="utf-8")
    subprocess.run(["git", "add", "--", "bot/journal/"], cwd=tmp_path, check=True)
    monkeypatch.setenv("LEAK_PATTERNS", private_marker)
    output = tmp_path / "gh-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    alerts = tmp_path / "alerts"
    monkeypatch.setenv("OPS_ALERTS_FILE", str(alerts))

    # A new trace edited after staging used to be unlinked without checking the new text.
    original = bad_trace.read_bytes()
    bad_trace.write_bytes(b'{"changed":true}')
    assert guard.main(["--root", str(tmp_path), "--quarantine", "bot/journal/"]) == 2
    assert bad_trace.read_bytes() == b'{"changed":true}'
    assert bad_row in (journal / "forecasts.jsonl").read_text(encoding="utf-8")
    bad_trace.write_bytes(original)
    assert guard.main(["--root", str(tmp_path), "--quarantine", "bot/journal/"]) == 0
    out = capsys.readouterr()
    assert "quarantined 1 added line(s) and 1 new trace file(s)" in out.out
    assert "::warning::" in out.out
    for text in (out.out, alerts.read_text(encoding="utf-8")):
        assert "2026-09-09-cccc0000" in text and "2026-09-09-bbbb0000" in text
        assert "2026-09-09-aaaa0000" not in text and private_marker not in text
    assert private_marker not in out.out + out.err
    assert output.read_text(encoding="utf-8") == "quarantined=true\n"
    expected = clean_row + "\n" + clean_row + "\n"
    assert (journal / "forecasts.jsonl").read_text(encoding="utf-8") == expected
    assert good_trace.exists() and not bad_trace.exists()

    subprocess.run(["git", "add", "-A", "--", "bot/journal/"], cwd=tmp_path, check=True)
    assert guard.main(["--root", str(tmp_path), "bot/journal/"]) == 0
    assert "clean" in capsys.readouterr().out


def test_failed_check_reports_only_new_ids_and_numbers(monkeypatch, tmp_path, capsys):
    row = record(id="2027-01-25-abcd1234", probability=0.25, reasoning="sensitive")
    patch = "@@ -1,0 +2,2 @@\n+{broken\n+" + json.dumps(row) + "\n"
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: patch)
    alerts = tmp_path / "alerts"
    monkeypatch.setenv("OPS_ALERTS_FILE", str(alerts))
    guard.report_unpublished()
    log = capsys.readouterr().out
    for text in (log, alerts.read_text(encoding="utf-8")):
        assert row["id"] in text and "sensitive" not in text and "broken" not in text
    assert "0.25" in log


def test_quarantine_is_a_no_op_when_nothing_is_blocked(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    target = tmp_path / "bot" / "journal" / "manifold.jsonl"
    target.parent.mkdir(parents=True)
    original = json.dumps(record()) + "\n"
    target.write_text(original, encoding="utf-8")
    subprocess.run(["git", "add", "--", str(target)], cwd=tmp_path, check=True)
    monkeypatch.setenv("LEAK_PATTERNS", "private" + "-marker-739")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    args = ["--root", str(tmp_path), "--quarantine", "bot/journal/manifold.jsonl"]
    assert guard.main(args) == 0
    assert "clean" in capsys.readouterr().out
    assert target.read_text(encoding="utf-8") == original


def test_quarantine_refuses_a_blocked_line_inside_a_modified_trace() -> None:
    import pytest

    private_marker = "private" + "-marker-739"
    patch = (
        "diff --git a/bot/journal/traces/x.json b/bot/journal/traces/x.json\n"
        "--- a/bot/journal/traces/x.json\n"
        "+++ b/bot/journal/traces/x.json\n"
        "@@ -3,0 +4 @@\n"
        f'+ "dossier": "{private_marker}",\n'
    )
    with pytest.raises(guard.GuardError):
        guard.quarantine_staged_additions(private_marker, patch, root=ROOT)
