"""Both historical paired reports use categorical peer units for binaries."""

import json
import math
import runpy
import statistics
import sys
from pathlib import Path

import pytest

from bench.analysis import research_vs_lenses


@pytest.mark.parametrize(("yes", "p"), [(True, 0.8), (False, 0.2)])
def test_binary_gain_holding_the_other_forecasters_fixed(tmp_path, monkeypatch, capsys, yes, p):
    def journal(name, probability):
        doc = {"source": {"question_id": 1}, "question_type": "binary",
               "probability": probability, "cost_usd": 1}
        path = tmp_path / name
        path.write_text(json.dumps(doc), encoding="utf-8")
        return str(path)

    overlay = tmp_path / "outcomes"
    overlay.write_text(json.dumps({"question_id": 1, "status": "resolved", "outcome": yes}),
                       encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "research_vs_lenses", "--production", journal("control", 0.4 if yes else 0.6),
        "--candidate", journal("candidate", p), "--overlay", str(overlay),
    ])
    assert research_vs_lenses.main() == 0
    result = capsys.readouterr().out
    # Twice the mass on the realized side, +100 ln(2) points regardless of peers.
    assert "mean +0.6931" in result
    assert "+69.31/q CI90 [+69.31, +69.31]" in result


def test_historical_ab_reports_binary_points_separately(capsys):
    path = (Path(__file__).resolve().parents[1] / "bench" / "analysis" /
            "design-ab-2026-09-03" / "score_ab.py")
    namespace = runpy.run_path(str(path))
    result = capsys.readouterr().out
    ratios = [(new / old if y else (1 - new) / (1 - old))
              for _, kind, old, new, y, _ in namespace["rows"] if kind == "binary"]
    expected = 100 * statistics.mean(map(math.log, ratios))
    assert f"binary spot-peer points (x100): {expected:+.2f}/q" in result
    assert f"Binary subset (n={len(ratios)})" in result
