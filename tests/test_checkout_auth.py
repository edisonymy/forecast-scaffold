"""Verify the journal publish credential locally. Never contact an actual remote."""

import base64
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_workflows_do_not_store_checkout_tokens():
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        workflow = path.read_text(encoding="utf-8-sig")
        for step in workflow.split("\n      - "):
            if "uses: actions/checkout@" in step:
                assert re.search(r"^          persist-credentials: false\b", step, re.M), path
            if "git push" in step:
                assert "PUSH_TOKEN: ${{ github.token }}" in step, path
                assert step.index("source scripts/journal_git_auth.sh") < step.index("git push")
        assert "https://x-access-token:" not in workflow


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("git"), reason="Ubuntu runner")
def test_publish_auth_is_ephemeral_and_scoped(tmp_path):
    env = {"HOME": str(tmp_path), "PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
           "GITHUB_REPOSITORY": "sample/test", "PUSH_TOKEN": "fixture"}
    script = ROOT / "scripts/journal_git_auth.sh"
    result = subprocess.run(
        ["bash", "-ec", """
        git init -q
        git remote add origin https://github.com/sample/test
        source "$1"
        test -z "${PUSH_TOKEN:-}"
        git config --get-urlmatch http.extraheader "$(git remote get-url origin)/info/refs"
        ! git config --get-urlmatch http.extraheader https://github.com/sample/other.git
        ! git config --get-urlmatch http.extraheader https://unrelated.invalid/sample/test.git
        """, "test", str(script)], cwd=tmp_path, env=env, check=True, capture_output=True,
        text=True,
    )
    encoded = base64.b64encode(b"x-access-token:fixture").decode()
    expected = [f"::add-mask::{encoded}", f"AUTHORIZATION: basic {encoded}"]
    assert result.stdout.splitlines() == expected
    config = (tmp_path / ".git/config").read_text()
    assert "fixture" not in config and encoded not in config and "extraheader" not in config
