# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hand-over check replays evidence in a fresh home without the job's settings (OMN-28204 AC14)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
    HandlerRsdHandoverCheck,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models import (
    model_rsd_handover_check as models,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    PYTEST,
    _check,
    _contract,
    _repo,
)

pytestmark = pytest.mark.unit

# Named so that only the evidence item runs it: it is not one of the change's test files.
_PROBE = "tests/probe/replay_probe.py"
_SETTING = "ONEX_FIXTURE_JOB_SETTING"
_AT_BASE = {"behaviour.py": "VALUE = 1\n"}
_AT_HEAD = {"behaviour.py": "VALUE = 2\n"}


def _probe(assertion: str) -> str:
    return (
        "import os\nfrom pathlib import Path\n\nfrom behaviour import VALUE\n\n\n"
        f"def test_probe():\n    assert {assertion}\n"
    )


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    assertion: str,
    *,
    extra_item: str = "",
):
    """One check of a change whose evidence is the probe, in a job that holds settings."""
    home = tmp_path / "job-home"
    home.mkdir()
    (home / "job-only").write_text("x", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(_SETTING, "1")
    monkeypatch.delenv("TZ", raising=False)
    contract = _contract().replace("tests/test_value.py", _PROBE) + extra_item
    root = _repo(
        tmp_path,
        contract=contract,
        base_files=_AT_BASE,
        change_files={**_AT_HEAD, _PROBE: _probe(assertion)},
    )
    return _check(root)


@pytest.mark.parametrize(
    "needs",
    [
        f"os.environ.get({_SETTING!r}) == '1'",
        "(Path.home() / 'job-only').exists()",
    ],
    ids=["setting", "home"],
)
def test_evidence_that_needs_the_job_is_not_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, needs: str
) -> None:
    result = _run(tmp_path, monkeypatch, f"VALUE == 2 and {needs}")

    assert result.line == "RSD-HANDOVER NOT-READY item=dod-fixture-value", result


def test_evidence_is_given_an_empty_home_and_what_the_evidence_job_declares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = (
        "VALUE == 2 and list(Path.home().iterdir()) == [] "
        "and os.environ['CI'] == 'true' and 'PATH' in os.environ "
        "and os.environ['DOD_VERIFY_ALLOW_STALE_PRODUCT_CLONE'] == '1' "
        "and 'TZ' not in os.environ "
        "and (Path(os.environ['OMNI_HOME']) / 'omnimarket' / 'behaviour.py')"
        ".read_text() == 'VALUE = 2\\n'"
    )
    result = _run(tmp_path, monkeypatch, given)

    assert result.line == "RSD-HANDOVER READY", result


def test_the_control_on_the_base_has_no_job_setting_either(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Passes on the base only where the setting is absent: the evidence job would refuse it.
    result = _run(
        tmp_path, monkeypatch, f"VALUE == 2 or os.environ.get({_SETTING!r}) != '1'"
    )

    assert result.line == "RSD-HANDOVER NOT-READY item=dod-fixture-value", result
    assert "passes on the merge base" in result.tail


def test_the_control_on_the_base_reads_the_base_tree_under_the_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = (
        "(Path(os.environ['OMNI_HOME']) / 'omnimarket' / 'behaviour.py')"
        ".read_text() == 'VALUE = 2\\n'"
    )
    result = _run(tmp_path, monkeypatch, given)

    assert result.line == "RSD-HANDOVER READY", result


def test_a_checkout_the_contract_declares_is_beside_this_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "job-workspace"
    (workspace / "omnibase_fixture").mkdir(parents=True)
    (workspace / "omnibase_fixture" / "marker").write_text("x", encoding="utf-8")
    (workspace / "not_declared").mkdir()
    monkeypatch.setenv("OMNI_HOME", str(workspace))
    sibling = f"""  - id: "dod-sibling"
    description: "a check of another checkout"
    source: "manual"
    binds_ac: ["AC1"]
    checks:
      - check_type: "test_passes"
        check_value: "{PYTEST} tests -q"
        cwd: "${{OMNI_HOME}}/omnibase_fixture"
      - check_type: "test_passes"
        check_value: "{PYTEST} {_PROBE} -q"
        cwd: "${{OMNI_HOME}}/omnimarket"
"""
    given = (
        "VALUE == 2 and "
        "(Path(os.environ['OMNI_HOME']) / 'omnibase_fixture' / 'marker').exists() "
        "and not (Path(os.environ['OMNI_HOME']) / 'not_declared').exists()"
    )
    result = _run(tmp_path, monkeypatch, given, extra_item=sibling)

    assert result.line == "RSD-HANDOVER READY", result


def test_without_a_job_workspace_no_checkout_is_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OMNI_HOME", raising=False)
    sibling = f"""  - id: "dod-sibling"
    description: "a check of another checkout"
    source: "manual"
    binds_ac: ["AC1"]
    checks:
      - check_type: "test_passes"
        check_value: "{PYTEST} tests -q"
        cwd: "${{OMNI_HOME}}/omnibase_fixture"
"""
    given = (
        "VALUE == 2 and "
        "not (Path(os.environ['OMNI_HOME']) / 'omnibase_fixture').is_symlink()"
    )
    result = _run(tmp_path, monkeypatch, given, extra_item=sibling)

    assert result.line == "RSD-HANDOVER READY", result


def test_the_replay_command_gets_only_the_listed_and_added_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_SETTING, "1")
    monkeypatch.setenv("PATH", os.defpath)
    for name in ("LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM", "USER", "LOGNAME"):
        monkeypatch.delenv(name, raising=False)
    for name in ("SHELL", "TMPDIR", "UV_CACHE_DIR", "OMNI_HOME"):
        monkeypatch.delenv(name, raising=False)
    argv = HandlerRsdHandoverCheck().replayed(
        ["env"],
        tree=tmp_path,
        scratch=tmp_path,
        repository="omnimarket",
        contract="",
        env={"ADDED": "2"},
    )
    given = subprocess.run(argv, capture_output=True, text=True, check=True)

    assert sorted(line.split("=", 1)[0] for line in given.stdout.splitlines()) == [
        "ADDED",
        "CI",
        "DOD_VERIFY_ALLOW_STALE_PRODUCT_CLONE",
        "HOME",
        "OMNI_HOME",
        "PATH",
    ]


def test_a_checkout_named_by_a_folder_inside_it_is_linked_past_odd_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_workspace = tmp_path / "job-workspace"
    (job_workspace / "omnibase_fixture").mkdir(parents=True)
    monkeypatch.setenv("OMNI_HOME", str(job_workspace))
    contract = """dod_evidence:
  - "a note, not an item"
  - id: "dod-no-checks"
  - id: "dod-sibling"
    checks:
      - cwd: "${OMNI_HOME}/omnibase_fixture/inner"
"""

    argv = HandlerRsdHandoverCheck().replayed(
        ["true"],
        tree=tmp_path,
        scratch=tmp_path,
        repository="omnimarket",
        contract=contract,
        env={},
    )
    given = dict(part.split("=", 1) for part in argv[2:-1])

    assert (Path(given["OMNI_HOME"]) / "omnibase_fixture").is_symlink()


def test_the_control_on_the_base_imports_from_the_base_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Passes on the base only where the base tree is on the import path.
    given = (
        "VALUE == 2 or "
        "Path(os.environ.get('PYTHONPATH', '').split(os.pathsep)[-1]) == Path.cwd()"
    )
    result = _run(tmp_path, monkeypatch, given)

    assert result.line == "RSD-HANDOVER NOT-READY item=dod-fixture-value", result
    assert "passes on the merge base" in result.tail


def test_a_misspelled_replay_setting_is_refused() -> None:
    with pytest.raises(ValidationError, match="keep_envs"):
        models.ModelRsdEvidenceReplayPolicy.model_validate(
            {
                "keep_env": [],
                "set_env": {},
                "workspace_env": "OMNI_HOME",
                "keep_envs": [],
            }
        )
