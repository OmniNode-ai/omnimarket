# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_daily_report_tick_effect: one tick writes the better-than-yesterday report for today (OMN-27562)."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_daily_report_tick_effect.handlers.handler_daily_report_tick import (
    HandlerDailyReportTick,
    MergeReader,
)
from omnimarket.nodes.node_daily_report_tick_effect.models.model_daily_report_tick import (
    ModelDailyReportTickRequest,
)
from omnimarket.nodes.node_daily_report_tick_effect.runtime_daily_report_tick import (
    main,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-14T18:30:00Z"
SECTIONS = [
    "## 1. Milestone",
    "## 2. Better today",
    "## 3. Worse today",
    "## 4. Still broken",
    "## 5. Numbers today vs yesterday",
    "## 6. What should improve tomorrow",
]


class _NoBus:
    """Stands in for the broker publisher so a tick under test reaches no bus."""

    def __init__(self, *_args: object, **_kwargs: object) -> None: ...

    def publish(self, **_kwargs: object) -> bool:
        return True


@pytest.fixture(autouse=True)
def _no_broker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_daily_report_tick_effect.runtime_daily_report_tick.DeclaredBrokerPublisher",
        _NoBus,
    )


def _handler(reader: MergeReader) -> HandlerDailyReportTick:
    handler = HandlerDailyReportTick()
    handler._read_merges = reader
    return handler


def _root(tmp_path: Path, repos: tuple[str, ...] = ("alpha", "beta")) -> Path:
    root = tmp_path / "omni"
    for name in repos:
        (root / name / ".git").mkdir(parents=True)
    (root / "not-a-clone").mkdir()
    return root


def _reader(
    table: dict[tuple[str, str], list[str]],
) -> Callable[[Path, str, str], list[str]]:
    def read(repo: Path, since: str, until: str) -> list[str]:
        return table.get((repo.name, since[:10]), [])

    return read


def _report(root: Path, day: str) -> Path:
    return root / ".claude_scratch" / "reports" / f"better-than-yesterday-{day}.md"


def test_daily_report_phase_one_tick_writes_the_report_for_today(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    reader = _reader(
        {
            ("alpha", "2026-12-14"): ["a (#1)", "b (#2)", "no pr number"],
            ("alpha", "2026-12-13"): ["c (#3)"],
            ("beta", "2026-12-13"): ["d (#4)", "e (#5)"],
        }
    )
    assert not _report(root, "2026-12-14").exists()
    result = _handler(reader).handle(
        ModelDailyReportTickRequest(registry_root=str(root), now=NOW)
    )
    assert (result.state, result.exit_code, result.date) == ("OK", 0, "2026-12-14")
    text = _report(root, "2026-12-14").read_text(encoding="utf-8")
    assert text == result.report_text
    assert text.startswith("# Better than yesterday: 2026-12-14\n")
    positions = [text.index(section) for section in SECTIONS]
    assert positions == sorted(positions)
    assert "| alpha | 1 | 2 |" in text
    assert "| beta | 2 | 0 |" in text
    assert "- alpha: 1 merges yesterday, 2 today" in text.split("## 3.")[0]
    assert "- beta: 2 merges yesterday, 0 today" in text.split("## 4.")[0]
    assert "not-a-clone" not in text


def test_daily_report_phase_missing_days_are_written_and_existing_ones_kept(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    kept = _report(root, "2026-12-13")
    kept.parent.mkdir(parents=True)
    kept.write_text("hand written\n", encoding="utf-8")
    result = _handler(_reader({})).handle(
        ModelDailyReportTickRequest(registry_root=str(root), now=NOW)
    )
    assert kept.read_text(encoding="utf-8") == "hand written\n"
    assert sorted(result.written) == [
        "better-than-yesterday-2026-12-11.md",
        "better-than-yesterday-2026-12-12.md",
        "better-than-yesterday-2026-12-14.md",
    ]
    assert _report(root, "2026-12-11").is_file()
    assert _report(root, "2026-12-12").is_file()


def test_daily_report_phase_today_is_rewritten_by_the_next_tick(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    _handler(_reader({})).handle(
        ModelDailyReportTickRequest(registry_root=str(root), now=NOW)
    )
    _handler(_reader({("alpha", "2026-12-14"): ["x (#9)"]})).handle(
        ModelDailyReportTickRequest(registry_root=str(root), now=NOW)
    )
    assert "| alpha | 0 | 1 |" in _report(root, "2026-12-14").read_text(
        encoding="utf-8"
    )


def test_daily_report_phase_dry_run_writes_nothing(tmp_path: Path) -> None:
    root = _root(tmp_path)
    result = _handler(_reader({})).handle(
        ModelDailyReportTickRequest(registry_root=str(root), now=NOW, dry_run=True)
    )
    assert result.exit_code == 0
    assert result.report_text
    assert not (root / ".claude_scratch").exists()


def test_daily_report_phase_an_unreadable_clone_reads_unread_not_zero(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path, ("alpha",))

    def broken(repo: Path, since: str, until: str) -> list[str]:
        raise OSError("git failed")

    _handler(broken).handle(
        ModelDailyReportTickRequest(registry_root=str(root), now=NOW)
    )
    assert "| alpha | unread | unread |" in _report(root, "2026-12-14").read_text(
        encoding="utf-8"
    )


def test_daily_report_phase_refuses_a_missing_root_and_a_bad_timestamp(
    tmp_path: Path,
) -> None:
    missing = _handler(_reader({})).handle(
        ModelDailyReportTickRequest(registry_root=str(tmp_path / "nope"), now=NOW)
    )
    assert (missing.state, missing.exit_code) == ("REFUSED", 2)
    bad = _handler(_reader({})).handle(
        ModelDailyReportTickRequest(registry_root=str(_root(tmp_path)), now="yesterday")
    )
    assert (bad.state, bad.exit_code) == ("REFUSED", 2)
    assert not (tmp_path / "omni" / ".claude_scratch").exists()


def _git(repo: Path, *args: str, when: str | None = None) -> None:
    dates = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when} if when else {}
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            *args,
        ],
        check=True,
        capture_output=True,
        env=scrub_git_location_env({**os.environ, **dates}),
    )


def test_daily_report_phase_main_counts_real_git_merges_and_writes_evidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Positive control: the default reader counts a real merge subject on origin/dev for the day."""
    root = tmp_path / "omni"
    repo = root / "alpha"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "dev")
    (repo / "f").write_text("x", encoding="utf-8")
    _git(repo, "add", "f")
    stamp = "2026-12-14T10:00:00Z"
    _git(repo, "commit", "-q", "-m", "feat: thing (#42)", when=stamp)
    _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    state = tmp_path / "state"
    code = main(["--omni-home", str(root), "--state-dir", str(state), "--now", NOW])
    assert code == 0
    assert "| alpha | 0 | 1 |" in _report(root, "2026-12-14").read_text(
        encoding="utf-8"
    )
    evidence = json.loads((state / "last-run.json").read_text(encoding="utf-8"))
    assert evidence["date"] == "2026-12-14"
    assert "daily-report: 2026-12-14" in capsys.readouterr().out


def test_daily_report_phase_main_refuses_without_evidence_on_a_missing_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "state"
    code = main(
        ["--omni-home", str(tmp_path / "nope"), "--state-dir", str(state), "--now", NOW]
    )
    assert code == 2
    assert not (state / "last-run.json").exists()
    assert "registry_root is not a directory" in capsys.readouterr().err


def test_daily_report_phase_main_ignores_the_ambient_registry_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNI_HOME", str(_root(tmp_path)))
    with pytest.raises(SystemExit) as raised:
        main(["--state-dir", str(tmp_path / "state"), "--now", NOW])
    assert raised.value.code == 2
    assert not (tmp_path / "state" / "last-run.json").exists()
