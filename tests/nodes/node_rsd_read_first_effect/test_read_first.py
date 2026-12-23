# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_rsd_read_first_effect on real git worktrees running real pytest (OMN-28203)."""

from __future__ import annotations

import asyncio
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_rsd_read_first_effect.handlers import (
    handler_rsd_read_first,
)
from omnimarket.nodes.node_rsd_read_first_effect.handlers.handler_rsd_read_first import (
    HandlerRsdReadFirst,
    load_read_first_settings,
)
from omnimarket.nodes.node_rsd_read_first_effect.models import (
    EnumReadFirstVerdict,
    ModelReadFirstRequest,
    ModelReadFirstResult,
)
from omnimarket.nodes.node_rsd_read_first_effect.runtime_rsd_read_first import (
    main,
    render,
)

pytestmark = pytest.mark.unit

RUNNERS = (("python", "-m", "pytest"),)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            *args,
        ],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


def _worktree(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "pytest.ini").write_text("[pytest]\n")
    (repo / "tests" / "test_done.py").write_text(
        "import pytest\n\n\n"
        "def test_built():\n    print('built-marker')\n\n\n"
        "def test_broken():\n    assert False\n\n\n"
        "@pytest.mark.skip(reason='x')\ndef test_skipped():\n    pass\n\n\n"
        "def test_slow():\n    import time\n\n    time.sleep(30)\n"
    )
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    return repo


def _line(label: str, falsifier: str) -> str:
    return f"> - [ ] {label}: the thing works -- falsifier: {falsifier}\n"


def _command(selector: str, target: str = "tests/test_done.py") -> str:
    return f"`python -m pytest {target} -q -s -k {selector}` fails at the merge base"


def _store(document: dict[str, object] | None = None) -> InMemoryOverlayStore:
    """A settings store, holding this node's record when a document is given."""
    store = InMemoryOverlayStore()
    if document is not None:
        asyncio.run(
            store.write_version(
                {
                    "overlay_id": "node_rsd_read_first_effect",
                    "document": document,
                    "loaded_at": datetime.now(tz=UTC).isoformat(),
                }
            )
        )
    return store


def _declare(patch: pytest.MonkeyPatch, store: InMemoryOverlayStore) -> None:
    """Make ``store`` the store the process declares, whatever this host declares."""
    patch.setattr(
        handler_rsd_read_first, "resolve_declared_overlay_store", lambda _: store
    )


def _run(
    tmp_path: Path,
    lines: str,
    labels: tuple[str, ...] = ("AC1",),
    *,
    repo: Path | None = None,
    time_limit: float = 120,
) -> ModelReadFirstResult:
    repo = repo or _worktree(tmp_path)
    criteria = tmp_path / "criteria.txt"
    criteria.write_text(f"ticket-criteria: OMN-1\n{lines}")
    request = ModelReadFirstRequest(
        ticket="OMN-1",
        labels=labels,
        criteria_file=str(criteria),
        worktree=str(repo),
    )
    store = _store(
        {"time_limit_seconds": time_limit, "allowed_runners": [list(RUNNERS[0])]}
    )
    with pytest.MonkeyPatch.context() as patch:
        _declare(patch, store)
        return HandlerRsdReadFirst().handle(request)


def _assert_proceed(result: ModelReadFirstResult, *needles: str) -> None:
    assert result.verdict is EnumReadFirstVerdict.PROCEED
    assert render(result).startswith("RSD-READ-FIRST PROCEED reason=")
    assert "NOTHING-CHANGED" not in render(result)
    for needle in needles:
        assert needle in result.reason


def test_already_met_answers_nothing_changed_with_readings(tmp_path: Path) -> None:
    lines = _line("AC1", _command("built")) + _line("AC2", _command("built"))
    result = _run(tmp_path, lines, ("AC1", "AC2"))

    assert result.verdict is EnumReadFirstVerdict.NOTHING_CHANGED, result.reason
    assert [r.label for r in result.readings] == ["AC1", "AC2"]
    assert all(r.exit_code == 0 for r in result.readings)
    assert "built-marker" in result.readings[0].output_tail
    text = render(result)
    assert text.startswith("RSD-READ-FIRST NOTHING-CHANGED")
    assert "command=python -m pytest tests/test_done.py -q -s -k built" in text
    assert "exit=0" in text


def test_proceed_no_runnable_falsifier(tmp_path: Path) -> None:
    _assert_proceed(
        _run(tmp_path, _line("AC1", "read the TERMINAL row")),
        "AC1",
        "no runnable command",
    )


def test_proceed_command_outside_the_runner_list(tmp_path: Path) -> None:
    repo = _worktree(tmp_path)
    marker = tmp_path / "ran"
    result = _run(tmp_path, _line("AC1", f"`touch {marker}` passes"), repo=repo)

    _assert_proceed(result, "AC1", "not an allowed test runner")
    assert not marker.exists()


@pytest.mark.parametrize(
    "arguments",
    [
        "tests/test_done.py && touch x",
        "tests/test_done.py --basetemp=tests",
        "tests/test_done.py -p evil",
        "tests/test_done.py --co",
        "../outside.py",
        "-q",
    ],
)
def test_proceed_refused_arguments(tmp_path: Path, arguments: str) -> None:
    result = _run(tmp_path, _line("AC1", f"`python -m pytest {arguments}` passes"))

    _assert_proceed(result, "AC1")
    assert result.readings == ()


def test_proceed_selects_no_test(tmp_path: Path) -> None:
    _assert_proceed(
        _run(tmp_path, _line("AC1", _command("absent_name"))), "AC1", "selects no test"
    )


def test_proceed_every_selected_test_skipped(tmp_path: Path) -> None:
    _assert_proceed(_run(tmp_path, _line("AC1", _command("skipped"))), "AC1", "skipped")


def test_proceed_missing_test_file(tmp_path: Path) -> None:
    lines = _line("AC1", _command("built", "tests/test_absent.py"))
    _assert_proceed(_run(tmp_path, lines), "AC1", "missing file tests/test_absent.py")


def test_proceed_non_zero_exit_names_the_failing_criterion(tmp_path: Path) -> None:
    lines = _line("AC1", _command("built")) + _line("AC2", _command("broken"))
    result = _run(tmp_path, lines, ("AC1", "AC2"))

    _assert_proceed(result, "AC2", "exit 1")
    assert [r.exit_code for r in result.readings] == [0, 1]


def test_proceed_label_not_quoted(tmp_path: Path) -> None:
    _assert_proceed(
        _run(tmp_path, _line("AC1", _command("built")), ("AC1", "AC9")), "AC9"
    )


def test_proceed_dirty_worktree(tmp_path: Path) -> None:
    repo = _worktree(tmp_path)
    (repo / "new.txt").write_text("x")
    _assert_proceed(
        _run(tmp_path, _line("AC1", _command("built")), repo=repo), "not clean"
    )


def test_proceed_head_is_not_the_default_branch_head(tmp_path: Path) -> None:
    repo = _worktree(tmp_path)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "ahead")
    _assert_proceed(
        _run(tmp_path, _line("AC1", _command("built")), repo=repo),
        "default branch head",
    )


def test_time_limit_stops_the_run_and_names_the_limit(tmp_path: Path) -> None:
    started = datetime.now(tz=UTC)
    result = _run(tmp_path, _line("AC1", _command("slow")), time_limit=3)

    assert (datetime.now(tz=UTC) - started).total_seconds() < 20
    _assert_proceed(result, "AC1", "time limit of 3s")


def test_time_limit_has_a_contract_default_with_no_store_record() -> None:
    settings = load_read_first_settings(environ={}, store=_store())

    assert settings.time_limit_seconds == 540
    assert ("uv", "run", "pytest") in (settings.allowed_runners or ())


def test_time_limit_has_a_contract_default_with_no_store() -> None:
    assert load_read_first_settings(environ={}).time_limit_seconds == 540


def test_time_limit_settings_store_override_replaces_the_default() -> None:
    settings = load_read_first_settings(
        environ={}, store=_store({"time_limit_seconds": 7})
    )

    assert settings.time_limit_seconds == 7
    assert ("uv", "run", "pytest") in (settings.allowed_runners or ())


def test_proceed_settings_record_is_invalid(tmp_path: Path) -> None:
    _assert_proceed(
        _run(tmp_path, _line("AC1", _command("built")), time_limit=-1),
        "settings could not be read",
    )


def test_already_met_command_line_reads_the_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _declare(monkeypatch, _store({"allowed_runners": [list(RUNNERS[0])]}))
    repo = _worktree(tmp_path)
    criteria = tmp_path / "criteria.txt"
    criteria.write_text(_line("AC1", _command("built")))

    code = main(
        [
            "--ticket",
            "OMN-1",
            "--labels",
            "AC1",
            "--criteria-file",
            str(criteria),
            "--worktree",
            str(repo),
        ]
    )

    assert code == 0
    assert capsys.readouterr().out.startswith("RSD-READ-FIRST NOTHING-CHANGED")
