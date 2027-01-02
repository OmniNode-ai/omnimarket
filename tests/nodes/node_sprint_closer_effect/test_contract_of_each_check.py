# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer asks of each lab check whether its own contract commit is merged (OMN-28577)."""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.criterion_reading.model_recorded_check_run import (
    EnumRecordedRunReason,
    ModelRecordedCheckRun,
    ModelRecordedRunSettings,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_lab_reading as lab_reading,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_recorded_run as recorded,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_sources as sources,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_eligibility import (
    decide_eligibility,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelChangeContainment,
    ModelMergedChange,
    ModelMergedState,
    ModelTicketEvidence,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-1"
MARKET = "OmniNode-ai/omnimarket"
INFRA = "OmniNode-ai/omnibase_infra"
MERGE = "b" * 40
REVISION = "a" * 40
NOW = datetime(2026, 1, 2, tzinfo=UTC)
SETTINGS = ModelRecordedRunSettings(recorded_run_max_age_s=3600)
COMMAND = (
    f"onex lab-work run --bus-lane dev --repo {MARKET} "
    '--sha "$(git rev-parse HEAD)" --lane x -- uv run pytest tests/x.py'
)


def _item(evidence_id: str, **origin: Any) -> dict[str, Any]:
    return {
        "evidence_id": evidence_id,
        "status": "skipped",
        "binds_ac": ["AC1"],
        "lab_commands": [COMMAND],
        **origin,
    }


def _pair(repository: str, commit: str) -> dict[str, str]:
    return {"contract_repository": repository, "contract_commit_sha": commit}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _commit(repo: Path, text: str) -> str:
    (repo / "x.py").write_text(text)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", text)
    return _git(repo, "rev-parse", "HEAD")


def _clone(path: Path) -> tuple[str, str]:
    """A clone with one commit on its base branch and one that is not merged."""
    path.mkdir()
    _git(path, "init", "-q", "-b", "dev")
    merged = _commit(path, "1")
    _git(path, "update-ref", "refs/remotes/origin/dev", merged)
    _git(path, "checkout", "-qb", "open")
    return merged, _commit(path, "2")


@pytest.mark.parametrize("infra_merged", [False, True])
def test_own_contract_decides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, infra_merged: bool
) -> None:
    market_merged, _ = _clone(tmp_path / "omnimarket")
    infra_on_base, infra_open = _clone(tmp_path / "omnibase_infra")
    infra_commit = infra_on_base if infra_merged else infra_open
    _, _, checks = sources.map_dod_checks(
        {
            "checks": [
                _item("omnimarket:dod-proof", **_pair(MARKET, market_merged)),
                _item("omnibase_infra:dod-proof", **_pair(INFRA, infra_commit)),
            ]
        }
    )
    change = ModelMergedChange(
        repository="omnimarket",
        name="omnimarket#1",
        commit=market_merged,
        merged_at=NOW,
    )
    runs = tuple(
        ModelRecordedCheckRun(
            ticket_id=TICKET,
            label="AC1",
            evidence_id=check.evidence_id,
            command=COMMAND,
            repository="omnimarket",
            revision=market_merged,
            host="a-lab-host",
            started_at=datetime.now(UTC) - timedelta(seconds=60),
            ended_at=datetime.now(UTC) - timedelta(seconds=10),
            exit_code=0,
            producer_lane="recorder-lane",
        )
        for check in checks
    )
    monkeypatch.setattr(lab_reading, "clone_path", lambda home, repo: home / repo.name)
    monkeypatch.setattr(sources, "merged_changes_of", lambda *_: (change,))
    monkeypatch.setattr(sources, "read_recorded_runs", lambda *_: runs)
    monkeypatch.setattr(sources, "read_recorded_run_settings", lambda: (SETTINGS, None))
    live: Any = object.__new__(sources.LiveSprintCloserSources)
    live.recorded_runs = lambda _window_s: ((), ())
    live.limits = SimpleNamespace(projection_read_timeout_s=1.0)
    live.closeout = SimpleNamespace(home_root=tmp_path)
    live.overlay = SimpleNamespace(
        pr_repositories=tuple(
            SimpleNamespace(name=name, default_branch="dev")
            for name in ("omnimarket", "omnibase_infra")
        )
    )

    answers = live._recorded_facts(TICKET, checks, ("omnimarket#1",))

    infra = "answered" if infra_merged else "contract_not_merged"
    assert {a.evidence_id: a.reason.value for a in answers} == {
        "omnimarket:dod-proof": "answered",
        "omnibase_infra:dod-proof": infra,
    }
    missing = str(
        decide_eligibility(
            ModelTicketEvidence(
                ticket_id=TICKET,
                criteria=("AC1",),
                checks=checks,
                recorded_runs=answers,
            )
        ).missing
    )
    assert "omnimarket:dod-proof" not in missing
    assert ("omnibase_infra:dod-proof" in missing) is not infra_merged


@pytest.mark.parametrize(
    ("evidence_id", "origin"),
    [
        ("omnimarket:dod-proof", {}),
        ("omnimarket:dod-proof", {"contract_repository": MARKET}),
        ("omnimarket:dod-proof", {"contract_commit_sha": MERGE}),
        ("omnimarket:dod-proof", _pair("", MERGE)),
        ("omnimarket:dod-proof", _pair("OmniNode-ai/", MERGE)),
        ("omnimarket:dod-proof", _pair(MARKET, "")),
        ("omnimarket:dod-proof", _pair(MARKET, "abc123")),
        ("omnimarket:dod-proof", _pair(INFRA, MERGE)),
    ],
)
def test_missing_pair_is_never_guessed(
    evidence_id: str, origin: dict[str, str]
) -> None:
    """The ticket and a sibling check both state a pair; neither is lent to this check."""
    _, _, (sibling, check) = sources.map_dod_checks(
        {
            **_pair(MARKET, MERGE),
            "checks": [
                _item("omnibase_infra:dod-other", **_pair(INFRA, MERGE)),
                _item(evidence_id, **origin),
            ],
        }
    )
    assert sibling.contract_revision == ("omnibase_infra", MERGE)
    assert check.contract_revision is None
    (answer,) = recorded.recorded_run_answers(
        ticket_id=TICKET,
        checks=(check,),
        runs=(_record(evidence_id),),
        records_error=None,
        changes=(),
        containments=(),
        settings=SETTINGS,
        limit_error=None,
        merged_states=(_state(MERGE),),
        now=NOW,
    )
    assert answer.reason is EnumRecordedRunReason.CONTRACT_MERGE_UNREAD
    eligibility = decide_eligibility(
        ModelTicketEvidence(
            ticket_id=TICKET,
            criteria=("AC1",),
            checks=(check,),
            recorded_runs=(answer,),
        )
    )
    assert evidence_id in str(eligibility.missing)


def _state(revision: str, merged: bool | None = True) -> ModelMergedState:
    return ModelMergedState(
        repository="omnimarket",
        revision=revision,
        merged=merged,
        commit=revision if merged else None,
    )


def _record(evidence_id: str = "dod-proof", **changes: Any) -> ModelRecordedCheckRun:
    return ModelRecordedCheckRun.model_validate(
        {
            "ticket_id": TICKET,
            "label": "AC1",
            "evidence_id": evidence_id,
            "command": COMMAND,
            "repository": "omnimarket",
            "revision": REVISION,
            "host": "a-lab-host",
            "started_at": NOW - timedelta(seconds=60),
            "ended_at": NOW - timedelta(seconds=10),
            "exit_code": 0,
            "producer_lane": "recorder-lane",
            **changes,
        }
    )


CHANGE = ModelMergedChange(
    repository="omnimarket", name="omnimarket#1", commit=MERGE, merged_at=NOW
)
OTHER_CHANGE = ModelMergedChange(
    repository="omnibase_infra", name="omnibase_infra#1", commit=MERGE, merged_at=NOW
)

# What each reason needs, as changes to the inputs of a run that answers.
CASES: dict[str, dict[str, Any]] = {
    "answered": {},
    "records_unread": {"records_error": "boom"},
    "no_recorded_result": {"runs": ()},
    "other_command": {"runs": (_record(command="other"),)},
    "nonzero_exit": {"runs": (_record(exit_code=1),)},
    "contract_merge_unread": {"merged_states": (_state(REVISION),)},
    "contract_not_merged": {"merged_states": (_state(REVISION), _state(MERGE, False))},
    "changes_unread": {"changes": None},
    "no_merged_change": {"changes": ()},
    "no_revision": {"changes": (OTHER_CHANGE,)},
    "revision_merge_unread": {"merged_states": (_state(MERGE),)},
    "revision_not_merged": {"merged_states": (_state(REVISION, False), _state(MERGE))},
    "revision_lacks_change": {"contained": False},
    "containment_unread": {"contained": None},
    "limit_unread": {"settings": None},
    "too_old": {"now": NOW + timedelta(days=1)},
}


def test_one_contract_unchanged_cases_cover_every_reason() -> None:
    assert set(CASES) == {reason.value for reason in EnumRecordedRunReason}


@pytest.mark.parametrize("reason", sorted(CASES))
def test_one_contract_unchanged(reason: str) -> None:
    """A result written before the change and one written after it answer alike."""
    case = {
        "runs": (_record(),),
        "records_error": None,
        "changes": (CHANGE,),
        "contained": True,
        "settings": SETTINGS,
        "merged_states": (_state(REVISION), _state(MERGE)),
        "now": NOW,
        **CASES[reason],
    }
    contained = case.pop("contained")
    before = {**_pair(MARKET, MERGE), "checks": [_item("dod-proof")]}
    after = {"checks": [_item("dod-proof", **_pair(MARKET, MERGE))]}
    for state in (before, after):
        _, _, checks = sources.map_dod_checks(state)
        (answer,) = recorded.recorded_run_answers(
            ticket_id=TICKET,
            checks=checks,
            limit_error=None,
            containments=(
                ModelChangeContainment(
                    repository="omnimarket",
                    commit=MERGE,
                    revision=REVISION,
                    contained=contained,
                ),
            ),
            **case,
        )
        assert answer.reason.value == reason
