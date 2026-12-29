# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One closer run with no ``sprint_closer_running_image`` record (OMN-26906, AC4).

Two tickets go through ``run-once``: the first merged into the repository the running image speaks for, the second
into a repository that the running image does not speak for. The cluster and the registry would answer if they were
asked, and a lab-pass receipt covers each merge.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    ModelRuntimeReceipt,
)
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.models import ModelTicketOutcome
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelTicketSelection,
)
from tests.nodes.node_sprint_closer_effect import closeout_seam, closer_seam
from tests.nodes.node_sprint_closer_effect.test_running_image_settings_from_store import (
    RECORD,
    RETIRED_VALUES,
    _Seam,
)

pytestmark = pytest.mark.unit

OTHER_TICKET = "OMN-2"
OTHER_REPOSITORY = "invented_tool"


class _Dod:
    """The verifier's passing run, answered for whichever ticket is asked."""

    def __init__(self, revision: str) -> None:
        self.passing = closeout_seam.Dod(revision)

    def run(self, ticket_id: str, deadline: float | None = None) -> Any:
        return self.passing.run(ticket_id)

    def verdict_state(self, ticket_id: str) -> dict[str, Any]:
        return {**self.passing.state, "ticket_id": ticket_id}


@dataclass
class _Run:
    exit_code: int
    outcomes: dict[str, ModelTicketOutcome]
    linear: closeout_seam.Linear
    seam: _Seam


class _LabPasses:
    """The unnamed lab-pass receipt of the dev build and one that names the second repository."""

    def __init__(self, sha: str, other: str) -> None:
        self.unnamed = closeout_seam.LabPass(sha)
        self.other = other

    def read(self) -> tuple[ModelRuntimeReceipt, ...]:
        (receipt,) = self.unnamed.read()
        named = receipt.model_copy(
            update={"revision": self.other, "repository": OTHER_REPOSITORY}
        )
        return (receipt, named)


def _other_repository(world: closeout_seam.World) -> str:
    """A second repository whose merged pull request names the other ticket; answers its merge."""
    clone = world.home / OTHER_REPOSITORY
    clone.mkdir()
    closeout_seam._git(clone, "init", "-q")
    subject = f"fix({OTHER_TICKET}): the other work (#8)"
    closeout_seam._git(clone, "commit", "-q", "--allow-empty", "-m", subject)
    sha = closeout_seam._git(clone, "rev-parse", "HEAD")
    closeout_seam._git(clone, "update-ref", "refs/remotes/origin/dev", sha)
    scope = yaml.safe_load(world.scope_path.read_text(encoding="utf-8"))
    scope["pr_repositories"].append(
        {
            "name": OTHER_REPOSITORY,
            "default_branch": "dev",
            "location": "under_registry",
            "running_receipt": "lab_pass",
        }
    )
    world.scope_path.write_text(yaml.safe_dump(scope), encoding="utf-8")
    world.watcher(
        closeout_seam.watcher_pr(7, "MERGED", f"fix({closeout_seam.TICKET}): the work"),
        closeout_seam.watcher_pr(
            8, "MERGED", f"fix({OTHER_TICKET}): the other work", OTHER_REPOSITORY
        ),
    )
    return sha


@pytest.fixture
def run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> _Run:
    world = closeout_seam.World(tmp_path, monkeypatch)
    other_sha = _other_repository(world)
    seam = _Seam(monkeypatch)
    seam.store.documents.clear()
    # What configured the single-deployment read before the settings store held it.
    for name, (_field, value) in RETIRED_VALUES.items():
        monkeypatch.setenv(name, value)

    tickets = [closeout_seam.TICKET, OTHER_TICKET]
    linear = closeout_seam.Linear()
    sources = world.sources(linear, live_image=True)
    sources.linear.run.approval = closer_seam.approval_of(*tickets)
    assert sources.closeout is not None
    sources.closeout.running.lab_pass = _LabPasses(world.sha, other_sha)
    sources.dod = _Dod(world.sha)
    sources.list_tickets = lambda _plan: ModelTicketSelection(ticket_ids=tuple(tickets))
    sources.publish_readings_owed = lambda _owed: None
    monkeypatch.setattr(runtime_sprint_closer, "live_sources", lambda _home: sources)
    monkeypatch.setenv(
        str(runtime_sprint_closer.load_config()["owner_assignees_env"]),
        closer_seam.OWNER,
    )
    capsys.readouterr()
    exit_code = runtime_sprint_closer.main(
        ["run-once", "--live", "--omni-home", str(world.home)]
    )
    outcomes = [
        ModelTicketOutcome.model_validate_json(line)
        for line in capsys.readouterr().out.strip().splitlines()
    ]
    return _Run(exit_code, {o.ticket_id: o for o in outcomes}, linear, seam)


def test_running_image_settings_from_store_unset_run_holds_and_names_the_setting(
    run: _Run,
) -> None:
    held = run.outcomes[closeout_seam.TICKET]
    assert held.state_set is None
    text = "\n".join(held.missing)
    assert RECORD in text, text
    assert "not read" in text, text


def test_running_image_settings_from_store_unset_run_judges_the_other_ticket(
    run: _Run,
) -> None:
    assert run.exit_code == 0
    assert list(run.outcomes) == [closeout_seam.TICKET, OTHER_TICKET]
    other = run.outcomes[OTHER_TICKET]
    assert other.state_set == "Done", (other.missing, other.error)


def test_running_image_settings_from_store_unset_run_has_no_single_deployment_fallback(
    run: _Run,
) -> None:
    assert run.seam.commands == []
    assert run.seam.registries == []
    assert run.outcomes[closeout_seam.TICKET].state_set is None
