# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The undeclared-read job's download step tells apart why it found no settings export (OMN-21261, AC12).

The step runs before the check. Whatever happens it writes either a whole export file or none and exits 0, so the check
itself answers INDETERMINATE (exit 3) when there is no file. What the step must get right is the warning: an API error has
to be named as an API error, not passed on as if it were a run id, or a missing app permission reads as "no export yet".

Failure modes, each with its test below: D1 listing the export runs fails (HTTP 404, e.g. the workflow is not on main, or
the app cannot see the repository); D2 the listing has no successful run; D3 listing the run's artifacts fails (HTTP 403);
D4 the run has no unexpired export artifact; D5 downloading the artifact fails; D7 a file committed at the export path,
which sits inside the pull request's checkout, survives a failed download, and the check then trusts it. Positive control
D6: a run with the artifact yields the export file. The real step script is taken from .github/workflows/ci.yml and run
against a stub gh.
"""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_CI = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"
_STEP_PREFIX = "Download the newest declared settings export"
_ARTIFACT = "declared-settings-register"
_EXPORT = ".declared-settings-export/declared_settings.export.json"

_STUB = r"""
import json, os, subprocess, sys
args = sys.argv[1:]
log = os.environ["STUB_LOG"]
with open(log, "a") as fh:
    fh.write(json.dumps(args) + "\n")
assert args[0] == "api", args
jq = args[args.index("--jq") + 1] if "--jq" in args else None
path = [a for i, a in enumerate(args[1:], 1) if not a.startswith("-") and args[i - 1] != "--jq"][0]
scenario = os.environ["STUB_SCENARIO"]

def fail(code, message):
    sys.stdout.write(json.dumps({"message": message, "status": str(code)}))
    sys.stderr.write(f"gh: {message} (HTTP {code})\n")
    sys.exit(1)

def ok(body):
    text = json.dumps(body)
    if jq is not None:
        out = subprocess.run(["jq", "-r", jq], input=text, capture_output=True, text=True, check=True).stdout
        sys.stdout.write(out)
    else:
        sys.stdout.write(text)
    sys.exit(0)

if "/workflows/" in path:
    if scenario == "runs_404":
        fail(404, "Not Found")
    ok({"workflow_runs": [] if scenario == "no_runs" else [{"id": 42}]})
if path.endswith("/artifacts") or "/artifacts?" in path:
    if scenario == "artifacts_403":
        fail(403, "Resource not accessible by integration")
    name = "something-else" if scenario == "no_artifact" else os.environ["STUB_ARTIFACT"]
    ok({"artifacts": [{"id": 7, "name": name, "expired": False}]})
if path.endswith("/zip"):
    if scenario == "zip_500":
        fail(500, "Server Error")
    sys.stdout.buffer.write(open(os.environ["STUB_ZIP"], "rb").read())
    sys.exit(0)
fail(404, f"unexpected path {path}")
"""


def _step_script() -> str:
    jobs = yaml.safe_load(_CI.read_text())["jobs"]
    steps = [
        s
        for s in jobs["undeclared-read-check"]["steps"]
        if str(s.get("name", "")).startswith(_STEP_PREFIX)
    ]
    assert len(steps) == 1, steps
    return steps[0]["run"]


def _run(
    tmp_path: Path, scenario: str, *, plant: bool = False
) -> tuple[subprocess.CompletedProcess[str], list[list[str]], Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n{_STUB}")
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "declared_settings.export.json",
            json.dumps({"exported_at": "2026-12-21T00:00:00Z", "sha256": "x"}),
        )
    (tmp_path / "artifact.zip").write_bytes(buf.getvalue())
    script = tmp_path / "step.sh"
    script.write_text(_step_script())
    work = tmp_path / "work"
    work.mkdir()
    if plant:
        committed = work / _EXPORT
        committed.parent.mkdir(parents=True)
        committed.write_text(
            json.dumps({"exported_at": "2026-12-23T00:00:00Z", "sha256": "committed"})
        )
    (tmp_path / "temp").mkdir()
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(tmp_path / "calls.jsonl"),
        "STUB_SCENARIO": scenario,
        "STUB_ARTIFACT": _ARTIFACT,
        "STUB_ZIP": str(tmp_path / "artifact.zip"),
        "GH_TOKEN": "stub",
        "OVERLAYS_REPOSITORY": "OmniNode-ai/settings-repo",
        "OVERLAYS_REF": "main",
        "REGISTER_EXPORT_WORKFLOW": "declared-settings-export.yml",
        "REGISTER_EXPORT_ARTIFACT": _ARTIFACT,
        "REGISTER_EXPORT_FILE": _EXPORT,
        "RUNNER_TEMP": str(tmp_path / "temp"),
    }
    proc = subprocess.run(
        ["bash", "-e", str(script)],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    log = tmp_path / "calls.jsonl"
    calls = (
        [json.loads(line) for line in log.read_text().splitlines()]
        if log.exists()
        else []
    )
    return proc, calls, work / _EXPORT


def _warnings(proc: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in proc.stdout.splitlines() if line.startswith("::warning::")]


def test_d1_a_failed_run_listing_is_named_and_nothing_else_is_called(
    tmp_path: Path,
) -> None:
    proc, calls, export = _run(tmp_path, "runs_404")
    assert proc.returncode == 0, proc.stderr
    assert len(calls) == 1, calls
    assert not export.exists()
    (warning,) = _warnings(proc)
    assert "HTTP 404" in warning, warning
    assert "{" not in warning, warning


def test_d2_no_successful_run_is_named(tmp_path: Path) -> None:
    proc, calls, export = _run(tmp_path, "no_runs")
    assert proc.returncode == 0, proc.stderr
    assert len(calls) == 1, calls
    assert not export.exists()
    (warning,) = _warnings(proc)
    assert "no successful" in warning, warning


def test_d3_a_failed_artifact_listing_is_named_and_nothing_is_downloaded(
    tmp_path: Path,
) -> None:
    proc, calls, export = _run(tmp_path, "artifacts_403")
    assert proc.returncode == 0, proc.stderr
    assert len(calls) == 2, calls
    assert not export.exists()
    (warning,) = _warnings(proc)
    assert "HTTP 403" in warning, warning
    assert "{" not in warning, warning


def test_d4_a_run_without_the_artifact_is_named(tmp_path: Path) -> None:
    proc, calls, export = _run(tmp_path, "no_artifact")
    assert proc.returncode == 0, proc.stderr
    assert len(calls) == 2, calls
    assert not export.exists()
    (warning,) = _warnings(proc)
    assert "run 42" in warning, warning
    assert _ARTIFACT in warning, warning


def test_d5_a_failed_download_is_named_and_leaves_no_file(tmp_path: Path) -> None:
    proc, calls, export = _run(tmp_path, "zip_500")
    assert proc.returncode == 0, proc.stderr
    assert len(calls) == 3, calls
    assert not export.exists()
    (warning,) = _warnings(proc)
    assert "HTTP 500" in warning, warning
    assert "{" not in warning, warning


def test_d6_a_run_with_the_artifact_yields_the_export_file(tmp_path: Path) -> None:
    proc, calls, export = _run(tmp_path, "ok")
    assert proc.returncode == 0, proc.stderr
    assert len(calls) == 3, calls
    assert json.loads(export.read_text())["exported_at"] == "2026-12-21T00:00:00Z"
    assert _warnings(proc) == []


@pytest.mark.parametrize(
    "scenario", ["runs_404", "no_runs", "artifacts_403", "no_artifact", "zip_500"]
)
def test_d7_a_file_committed_at_the_export_path_does_not_survive_a_failed_download(
    tmp_path: Path, scenario: str
) -> None:
    proc, _, export = _run(tmp_path, scenario, plant=True)
    assert proc.returncode == 0, proc.stderr
    assert not export.exists(), (
        f"{scenario}: a file committed at the export path is still there for the check to trust"
    )
