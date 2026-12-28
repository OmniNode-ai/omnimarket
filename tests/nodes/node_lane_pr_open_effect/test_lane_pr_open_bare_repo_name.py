# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A row's bare repository name reaches every ``onex scm`` verb as OWNER/REPO (OMN-27013).

Each argv is parsed with the CLI's own command, and its target is then checked by the CLI's own
target rule, which the command applies when it runs.
"""

import asyncio
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers.scm import scm_cli
from omnimarket.nodes.node_lane_pr_open_effect.handlers import HandlerLanePrOpen
from omnimarket.nodes.node_lane_pr_open_effect.models import (
    EnumLanePrOpenOutcome,
    ModelLanePrOpenRequest,
    ModelLanePrOpenResult,
)
from omnimarket.nodes.node_lane_pr_open_effect.runtime_lane_pr_open_tick import (
    run_tick,
    scm_pr_exists,
)

pytestmark = pytest.mark.unit

BRANCH = "omn-27110-retire-legacy-member"
PACKAGED = (
    Path(scm_cli.__file__).parents[2]
    / "nodes"
    / "node_dod_closeout_sweep_compute"
    / "overlay.yaml"
)


class NoRegisteredOpener:
    """A container with no opener registered, so the handler uses ``onex scm``."""

    def get_service_optional(self, _protocol: object) -> None:
        return None


@pytest.fixture(autouse=True)
def packaged_list_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """No deployed overlay of this host takes part unless a test names one."""
    for name in (
        "ONEX_LANE",
        "ONEX_SKILL_OVERLAY_ROOTS",
        "OMNIMARKET_CLOSEOUT_SCOPE_OVERLAY",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def argvs(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record every argv run; answer each with an empty listing."""
    seen: list[list[str]] = []

    def fake_run(argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, '{"result": {"prs": []}}\n', "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return seen


def targets(argvs: list[list[str]]) -> dict[str, str]:
    """verb -> target, each argv parsed and its target accepted by the CLI."""
    found: dict[str, str] = {}
    for argv in argvs:
        assert argv[:2] == ["onex", "scm"]
        verb, args = argv[2], argv[3:]
        params = scm_cli.scm_group.commands[verb].make_context(verb, list(args)).params
        scm_cli._target(params["target"], pr=False)
        found[verb] = params["target"]
    return found


def open_row(repo: str, body: Path) -> ModelLanePrOpenResult:
    handler = HandlerLanePrOpen(cast(ModelONEXContainer, NoRegisteredOpener()))
    raw = (
        "2026-12-16T05:00:00Z | MSG | from=q-asking-lane | to=orchestrator | "
        f"ticket=OMN-27110 | needs=pr-open | repo={repo} | branch={BRANCH} | "
        f"body={body} | branch pushed, no PR opened"
    )
    return asyncio.run(handler.handle(ModelLanePrOpenRequest(raw_row=raw)))


def test_bare_repo_name_of_a_msg_row_is_qualified_for_the_handler(
    tmp_path: Path, argvs: list[list[str]]
) -> None:
    body = tmp_path / "pr-body.md"
    body.write_text("Closes OMN-27110\n")

    assert open_row("omnimarket", body).outcome is EnumLanePrOpenOutcome.OPENED

    assert targets(argvs) == {
        "pr-list": "OmniNode-ai/omnimarket",
        "pr-create": "OmniNode-ai/omnimarket",
    }


def test_bare_repo_name_is_qualified_for_the_tick_existence_check(
    argvs: list[list[str]],
) -> None:
    assert scm_pr_exists("omnimarket", BRANCH) is False

    assert targets(argvs) == {
        "pr-list": "OmniNode-ai/omnimarket",
        "pr-heads": "OmniNode-ai/omnimarket",
    }


def test_bare_repo_name_comes_from_the_declared_overlay_list(
    tmp_path: Path, argvs: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    document = yaml.safe_load(PACKAGED.read_text(encoding="utf-8"))
    document["github_owner"] = "example-org"
    document["pr_repositories"] = [
        {"name": "example-repo", "default_branch": "main", "location": "under_registry"}
    ]
    overlay = tmp_path / "node_dod_closeout_sweep_compute" / "overlay.yaml"
    overlay.parent.mkdir()
    overlay.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))

    scm_pr_exists("example-repo", BRANCH)

    assert set(targets(argvs).values()) == {"example-org/example-repo"}


def test_bare_repo_name_not_declared_is_answered_once_and_runs_nothing(
    tmp_path: Path, argvs: list[list[str]]
) -> None:
    body = tmp_path / "pr-body.md"
    body.write_text("x")
    rows = [
        "2026-12-16T05:00:00Z | TERMINAL | lane=q-ended-lane | ticket=OMN-27110 | "
        f"outcome=needs-pr-open | repo=no-such-repo | branch={BRANCH} | "
        f"body={body} | done"
    ]
    appended: list[str] = []

    def append(row: str) -> str:
        appended.append(row)
        return ""

    def tick() -> None:
        run_tick(
            rows=rows + appended,
            pr_exists=scm_pr_exists,
            open_pr=lambda _raw: pytest.fail("nothing is opened"),
            append=append,
            now=datetime.now(UTC),
            state_dir=tmp_path,
        )

    tick()
    tick()

    assert argvs == []
    assert len(appended) == 1
    assert "| re=2026-12-16T05:00:00Z-q-ended-lane |" in appended[0]
    assert "declared repository list" in appended[0]
