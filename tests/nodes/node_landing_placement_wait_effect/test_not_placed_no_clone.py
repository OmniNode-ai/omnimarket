# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A worker that could not be run is not_placed with its cause, not an empty result."""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from omnimarket.nodes.node_landing_placement_wait_effect import (
    NodeLandingPlacementWaitEffect,
)
from omnimarket.nodes.node_landing_placement_wait_effect.handlers import (
    handler_landing_placement_wait as pw,
)
from omnimarket.nodes.node_landing_placement_wait_effect.models import (
    ModelLandingPlacementWaitRequest,
    ModelLandingPlacementWaitResult,
)
from omnimarket.nodes.node_pr_landing_worker_lease_effect.handlers.handler_worker_lease import (
    HandlerWorkerLease,
)
from omnimarket.nodes.node_pr_landing_worker_lease_effect.models.model_worker_lease import (
    ModelStartRecord,
    ModelWorkerLeaseRequest,
    ModelWorkerLeaseResult,
)

pytestmark = pytest.mark.unit
START = "2030-01-01T00:00:00Z"
DEADLINE = "2030-01-01T00:45:00Z"
ENDED = "2030-01-01T00:01:00Z"
READINGS = "host-a load=0.1,ADMISSION-REFUSED(disk 0.1G free < 10G); host-b load=0.2"
NO_CLONE = "landing_worker_run: cannot run remotely (clone=None, head_ref='topic')"


def classify(
    path: Path, log: str, host: str | None, rc: int = 70
) -> ModelLandingPlacementWaitResult:
    (path / "lease.json").write_text(
        json.dumps({"argv": ["python3", "landing_worker_run.py"]})
    )
    if host:
        (path / "placement.json").write_text(json.dumps({"host": host}))
    return NodeLandingPlacementWaitEffect().handle(
        ModelLandingPlacementWaitRequest(
            worker_dir=path,
            lease={"dispatched_at": START, "deadline_at": DEADLINE},
            engine_rc=rc,
            now=ENDED,
            log_text=log,
        )
    )


@pytest.mark.parametrize("rc", [70, 86])
def test_no_clone_is_not_placed_though_a_host_was_picked(
    tmp_path: Path, rc: int
) -> None:
    got = classify(tmp_path, f"{READINGS}\n{NO_CLONE}\n\n", "host-b", rc)
    assert (got.kind, got.cause, got.detail) == ("not_placed", "no-clone", NO_CLONE)


def test_placement_refused_not_placed_is_not_empty(tmp_path: Path) -> None:
    got = classify(tmp_path, READINGS, None, 255)
    assert (got.kind, got.cause) == ("not_placed", "placement-refused")
    assert got.detail == READINGS


@pytest.mark.parametrize(
    "log",
    [
        READINGS,
        f"{NO_CLONE}\nthe engine went on after quoting it",
        "",
    ],
)
def test_a_placed_worker_is_not_reclassified(tmp_path: Path, log: str) -> None:
    got = classify(tmp_path, log, "host-b")
    assert (got.kind, got.cause) == ("", "")


def gate(cause: str) -> dict[str, str]:
    return {"kind": "not_placed", "cause": cause, "at": START}


def test_no_clone_gate_holds_until_the_repository_is_cloned(tmp_path: Path) -> None:
    entries = {"absent#1": gate("no-clone"), "other#2": gate("no-clone")}
    days_later = "2030-01-03T00:00:00Z"
    assert pw.settle_gate_records(entries, tmp_path, days_later) == entries
    assert pw.settle_gate_records(
        entries, tmp_path, days_later, cloned_repos={"other"}
    ) == {"absent#1": entries["absent#1"]}


def test_placement_refused_gate_ages_out(tmp_path: Path) -> None:
    entries = {"repo#1": gate("placement-refused")}
    assert pw.settle_gate_records(entries, tmp_path, "2030-01-01T01:59:59Z") == entries
    assert pw.settle_gate_records(entries, tmp_path, "2030-01-01T02:00:00Z") == {}


R = "landing_worker_run: "
NO_CANONICAL = f"{R}no canonical clone of omnimarket under /srv/home or its parent"
# One row per line the runner (and the two helpers it calls) prints when no engine starts.
NEVER_RAN = [
    (NO_CLONE, "no-clone"),
    (NO_CANONICAL, "no-clone"),
    (f"{R}transport worktree for omnimarket#1 failed: {NO_CANONICAL}", "no-clone"),
    (
        f"{R}transport worktree for cause:o/r:0123456789ab failed: {NO_CANONICAL}",
        "no-clone",
    ),
    (f"{R}cannot run remotely (clone=/srv/repo, head_ref='')", "no-head"),
    (f"{R}transport worktree for omnimarket#1 failed: exit 128", "worktree-failed"),
    (f"{R}setup on host-b rc=1 no space left", "host-setup-failed"),
    (f"{R}seeding host-b failed: bundle refused", "host-setup-failed"),
    (f"{R}worktree on host-b rc=128 fatal", "host-setup-failed"),
    (f"{R}prompt upload to host-b failed: closed", "host-setup-failed"),
    (f"{R}LEDGER-RELAY-REFUSED the CLAIM for landing-L1: refused", "claim-refused"),
    (
        f"{R}no pool host had headroom before the lease deadline; blocked result written",
        "no-capacity",
    ),
    (
        f"{R}no engine start: under 600s of engine time left within the lease cap",
        "no-capacity",
    ),
    ("LANDING-WORKER-HELD pr=r#1 reasons=hold: no engine, held result", "held"),
    (f"{R}malformed cause brief: base: a plain branch name is required", "bad-brief"),
    (f"{R}cause repo 'x' is not <owner>/<repo>", "bad-brief"),
    (
        f"{R}the Codex engine runs on a lab host only (choose_codex never places it here)",
        "bad-engine",
    ),
    (f"{R}unknown engine 'x'", "bad-engine"),
    (f"{R}cannot start the engine: [Errno 2] claude", "engine-start-failed"),
]


@pytest.mark.parametrize("wrapped", [False, True], ids=["bare", "wrapped"])
@pytest.mark.parametrize(("line", "cause"), NEVER_RAN)
def test_every_runner_refusal_is_not_placed(
    tmp_path: Path, line: str, cause: str, wrapped: bool
) -> None:
    said = f"SystemExit: {line}" if wrapped else line
    log = f"{R}placement {{}}\n{said}\n" if wrapped else said
    got = classify(tmp_path, log, "host-b")
    assert (got.kind, got.cause, got.detail) == ("not_placed", cause, said)


@pytest.mark.parametrize(
    ("line", "cause"),
    [row for row in NEVER_RAN if row[1] in ("host-setup-failed", "claim-refused")],
)
def test_a_refusal_with_a_multi_line_error_and_cleanup_noise_is_read(
    tmp_path: Path, line: str, cause: str
) -> None:
    log = f"{line}\nssh: second line of the error\n{R}guard stop on host-b failed: x"
    got = classify(tmp_path, log, "host-b")
    assert (got.kind, got.cause, got.detail) == ("not_placed", cause, line)


@pytest.mark.parametrize("wrapped", [False, True], ids=["bare", "wrapped"])
@pytest.mark.parametrize(
    "line",
    [
        f"{R}remote engine claude_sonnet on host-b exited 1",
        f"{R}result fix_submitted written from host-b",
        f"{R}no result from host-b (head 0123456789ab)",
        f"{R}FIX-NOT-PUSHED a fix_submitted with no new head on host-b; x",
        f"{R}LEDGER-RELAY-REFUSED the TERMINAL for landing-L1: refused",
        f"{R}guard stop on host-b failed: timeout",
        f"{R}pool full; probing again in 60s (waited 0s of 600s)",
        f"{R}CI context for r#1 not written: x",
        f"{R}codex receipt relay failed: OSError: x",
        f"{R}HOST-CLAUDE-LIMITED host-b takes no worker until later",
    ],
)
def test_a_line_that_refuses_no_placement_is_not_reclassified(
    tmp_path: Path, line: str, wrapped: bool
) -> None:
    log = f"{R}remote engine e on h exited 0\n{line}" if wrapped else line
    got = classify(tmp_path, log, "host-b")
    assert (got.kind, got.cause) == ("", "")


def test_admission_refusal_names_the_cause_over_the_no_capacity_line(
    tmp_path: Path,
) -> None:
    line = f"{R}no pool host had headroom before the lease deadline; blocked result written"
    got = classify(tmp_path, f"{READINGS}\n{line}", None, 75)
    assert (got.kind, got.cause) == ("not_placed", "placement-refused")


@pytest.mark.parametrize("cause", sorted({c for _, c in NEVER_RAN if c != "no-clone"}))
def test_every_other_not_placed_gate_ages_out(tmp_path: Path, cause: str) -> None:
    entries = {"repo#1": gate(cause)}
    assert pw.settle_gate_records(entries, tmp_path, "2030-01-01T02:00:00Z") == {}


class Ports:
    """The lease store and the detached starter of the worker lease node."""

    def __init__(self) -> None:
        self.briefs: list[int] = []
        self.started: list[int] = []

    def write_brief(self, lease_id: int, brief: dict[str, object]) -> None:
        self.briefs.append(lease_id)

    def find_resume_patch(self, short: str, head_sha: str, lease_id: int) -> None:
        return None

    def start(self, lease_id: int, subject: str) -> ModelStartRecord:
        self.started.append(lease_id)
        return ModelStartRecord(pid=4242)


def send(
    subject: str, brief: dict[str, str], cloned_repos: list[str] | None
) -> tuple[ModelWorkerLeaseResult, Ports]:
    ports = Ports()
    container = MagicMock()
    container.get_service.return_value = ports
    request = ModelWorkerLeaseRequest(
        operation="dispatch_worker",
        tick=1,
        subject=subject,
        head_sha="a" * 40,
        lease_id=1,
        brief=brief,
        cloned_repos=cloned_repos,
    )
    return HandlerWorkerLease(container).handle(request), ports


SUBJECTS = [
    ("OmniNode-ai/widget#7", {}),
    ("cause:OmniNode-ai/widget:0123456789ab", {"repo": "OmniNode-ai/widget"}),
]


@pytest.mark.parametrize(("subject", "brief"), SUBJECTS, ids=["pr", "cause"])
def test_no_worker_is_sent_to_a_target_without_a_clone(
    subject: str, brief: dict[str, str]
) -> None:
    got, ports = send(subject, brief, ["other"])
    assert (got.row.outcome, got.row.detail) == (
        "not_placed",
        "no-clone: the target holds no clone of widget",
    )
    assert (ports.briefs, ports.started) == ([], [])


@pytest.mark.parametrize("cloned", [["widget"], None], ids=["cloned", "not-read"])
@pytest.mark.parametrize(("subject", "brief"), SUBJECTS, ids=["pr", "cause"])
def test_a_worker_is_sent_unless_the_target_is_shown_without_a_clone(
    subject: str, brief: dict[str, str], cloned: list[str] | None
) -> None:
    got, ports = send(subject, brief, cloned)
    assert got.row.outcome == "spawned"
    assert ports.started == [1]
