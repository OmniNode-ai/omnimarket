# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract-index candidate source and its git merge reader (OMN-24138)."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.ticket.ticket_cli import load_ticket_topics
from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketResult,
)
from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal
from omnimarket.models.ticket_closer.model_ticket_closer import (
    EnumCloserAction,
    ModelCloserTicketOutcome,
)
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_contract_index import (
    InMemoryContractIndex,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_overlay import (
    load_scope_overlay,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import criteria_revision
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.contract_candidate_source import (
    ContractCandidateSource,
    GitCloneMergeReader,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_reader import (
    BusTicketReader,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
BODY = "- [ ] AC1: it works -- falsifier: a test\n- [ ] AC2: it is shown -- falsifier: a read\n"


class Merges:
    def __init__(self, found: dict[str, tuple[str, str]]) -> None:
        self.found = found
        self.asked: list[str] = []
        self.batches: list[list[str]] = []

    def merge_many(self, ticket_ids: Collection[str]) -> dict[str, tuple[str, str]]:
        self.batches.append(sorted(ticket_ids))
        return {t: self.found[t] for t in ticket_ids if t in self.found}

    def merge(self, ticket_id: str) -> tuple[str, str] | None:
        self.asked.append(ticket_id)
        return self.found.get(ticket_id)


class Tickets:
    def __init__(self, found: dict[str, tuple[str, str]]) -> None:
        self.found = found

    def read(self, ticket_id: str) -> tuple[str, str] | None:
        return self.found.get(ticket_id)


class OpenPrs:
    def __init__(self, open_ids: frozenset[str] | None) -> None:
        self.open_ids = open_ids

    def open_for(self, ticket_ids: frozenset[str]) -> frozenset[str] | None:
        return None if self.open_ids is None else ticket_ids & self.open_ids


class RaisingTickets:
    """Reads through the real BusTicketReader over a call that raises."""

    def __init__(self, raises: Exception, ok: frozenset[str] = frozenset()) -> None:
        self.reader = BusTicketReader(self._call, lane="fixture")
        self.raises = raises
        self.ok = ok

    def _call(self, request: ModelTicketWriteRequest) -> ModelScmTerminal:
        if request.ticket_id in self.ok:
            return terminal(request)
        raise self.raises

    @property
    def last_failure(self) -> str | None:
        return self.reader.last_failure

    def read(self, ticket_id: str) -> tuple[str, str] | None:
        return self.reader.read(ticket_id)


def terminal(request: ModelTicketWriteRequest) -> ModelScmTerminal:
    assert request.operation is EnumTicketOperation.READ
    assert request.ticket_id
    completed = ModelTicketWriteCompleted(
        correlation_id=request.correlation_id,
        operation=request.operation,
        idempotency_key=request.idempotency_key,
        requested_by_lane=request.requested_by_lane,
        requested_by_run=request.requested_by_run,
        result=ModelCreateTicketResult(
            status="read",
            operation=request.operation,
            ticket_id=request.ticket_id,
            team=request.team,
            ticket_status="In Review",
            description_body=BODY,
        ),
    )
    topics = load_ticket_topics()
    return ModelScmTerminal(
        receipt=ModelScmBusReceipt(
            correlation_id=request.correlation_id,
            command_topic=topics.command,
            command_envelope_id=uuid4(),
            terminal_topic=topics.success,
            terminal_envelope_id=uuid4(),
        ),
        failed=False,
        payload=completed.model_dump(mode="json"),
    )


FIVE = frozenset({f"OMN-{n}" for n in range(1, 6)})


def five_source(tickets: RaisingTickets) -> ContractCandidateSource:
    return ContractCandidateSource(
        contracts=InMemoryContractIndex(FIVE),
        merges=Merges({t: ("/clone", f"sha-{t}") for t in FIVE}),
        tickets=tickets,
        open_prs=OpenPrs(frozenset()),
        eligible_states=frozenset({"in progress", "in review"}),
        scan_limit=10,
    )


def test_error_all_reads_failing_is_unread_with_the_cause_never_zero_examined() -> None:
    tickets = RaisingTickets(LabRunBusError("no broker"))
    candidates_source = five_source(tickets)
    assert candidates_source.candidates(NOW, 10) is None
    assert candidates_source.ticket_read_failed == 5
    assert candidates_source.unread_cause == "ticket_read:LabRunBusError: no broker"


def test_one_failing_read_of_five_still_examines_four() -> None:
    tickets = RaisingTickets(LabRunBusError("no broker"), ok=FIVE - {"OMN-3"})
    candidates_source = five_source(tickets)
    found = candidates_source.candidates(NOW, 10)
    assert found is not None
    assert len(found) == 4
    assert candidates_source.ticket_read_failed == 1
    assert candidates_source.unread_cause == ""


def test_three_of_five_failing_is_unread() -> None:
    tickets = RaisingTickets(
        LabRunBusError("no broker"), ok=frozenset({"OMN-1", "OMN-2"})
    )
    candidates_source = five_source(tickets)
    assert candidates_source.candidates(NOW, 10) is None
    assert candidates_source.ticket_read_failed == 3


def source(
    *,
    ids: frozenset[str] = frozenset({"OMN-1", "OMN-2", "OMN-3"}),
    merged: tuple[str, ...] = ("OMN-1", "OMN-2", "OMN-3"),
    tickets: dict[str, tuple[str, str]] | None = None,
    open_ids: frozenset[str] | None = frozenset(),
    scan_limit: int = 10,
) -> ContractCandidateSource:
    return ContractCandidateSource(
        contracts=InMemoryContractIndex(ids),
        merges=Merges({t: ("/clone", f"sha-{t}") for t in merged}),
        tickets=Tickets(
            tickets
            if tickets is not None
            else dict.fromkeys(("OMN-1", "OMN-2", "OMN-3"), ("In Review", BODY))
        ),
        open_prs=OpenPrs(open_ids),
        eligible_states=frozenset({"in progress", "in review"}),
        scan_limit=scan_limit,
    )


def test_golden_a_merged_eligible_ticket_is_a_candidate_with_its_merge_as_the_change() -> (
    None
):
    found = source().candidates(NOW, 10)
    assert found is not None
    assert [c.ticket_id for c in found] == ["OMN-3", "OMN-2", "OMN-1"]
    first = found[2]
    assert first.criteria == ("AC1", "AC2")
    assert first.criteria_revision == criteria_revision(BODY)
    assert first.all_prs_merged is True
    assert first.runtime_proof is not None
    assert first.runtime_proof.change_sha == "sha-OMN-1"
    assert first.runtime_proof.repo_path == "/clone"
    assert first.runtime_proof.receipts == ()


def test_control_each_exclusion_drops_the_ticket() -> None:
    cases = {
        "no merge": source(merged=("OMN-2", "OMN-3")),
        "open pull request": source(open_ids=frozenset({"OMN-1"})),
        "ineligible state": source(
            tickets={
                "OMN-1": ("Done", BODY),
                "OMN-2": ("In Review", BODY),
                "OMN-3": ("In Review", BODY),
            }
        ),
        "no criteria": source(
            tickets={
                "OMN-1": ("In Review", "no boxes here"),
                "OMN-2": ("In Review", BODY),
                "OMN-3": ("In Review", BODY),
            }
        ),
        "ticket unreadable": source(
            tickets={"OMN-2": ("In Review", BODY), "OMN-3": ("In Review", BODY)}
        ),
    }
    for name, candidates_source in cases.items():
        found = candidates_source.candidates(NOW, 10)
        assert found is not None, name
        assert [c.ticket_id for c in found] == ["OMN-3", "OMN-2"], name


def test_error_no_contracts_is_unread_never_an_empty_success() -> None:
    assert source(ids=frozenset()).candidates(NOW, 10) is None


def test_error_unreadable_open_pull_requests_is_unread() -> None:
    assert source(open_ids=None).candidates(NOW, 10) is None


def test_the_limit_bounds_the_candidates() -> None:
    found = source().candidates(NOW, 2)
    assert found is not None
    assert [c.ticket_id for c in found] == ["OMN-3", "OMN-2"]


def test_the_scan_rotates_so_the_same_tickets_are_not_re_read_every_run() -> None:
    rotating = source(scan_limit=2)
    first = rotating.candidates(NOW, 10)
    second = rotating.candidates(NOW, 10)
    third = rotating.candidates(NOW, 10)
    assert first is not None
    assert second is not None
    assert third is not None
    assert [c.ticket_id for c in first] == ["OMN-3", "OMN-2"]
    assert [c.ticket_id for c in second] == ["OMN-1"]
    assert [c.ticket_id for c in third] == ["OMN-3", "OMN-2"]


def test_a_fresh_source_scans_the_newest_contracts_first_as_recorded_on_dev() -> None:
    # Recorded on dev 2026-12-02: 3994 contract ids, OMN-26656 at index 3917 and
    # OMN-26704 at index 3944 of the ascending list, scan_limit 100, a runtime that
    # restarted at 09:15Z so its cursor was back at the start; three runs examined
    # 0 because the first windows held only long-Done tickets.
    old = [f"OMN-{n}" for n in range(1, 3918)]
    tail = ["OMN-26656", *[f"OMN-{26660 + n}" for n in range(26)], "OMN-26704"]
    tail += [f"OMN-{26705 + n}" for n in range(49)]
    ids = frozenset(old + tail)
    assert len(ids) == 3994
    wanted = ("OMN-26656", "OMN-26704")
    fresh = source(
        ids=ids,
        merged=wanted,
        tickets=dict.fromkeys(wanted, ("In Review", BODY)),
        scan_limit=100,
    )
    found = fresh.candidates(NOW, 20)
    assert found is not None
    assert {c.ticket_id for c in found} == set(wanted)


def test_a_non_positive_scan_limit_is_refused() -> None:
    with pytest.raises(ValueError, match="scan_limit"):
        source(scan_limit=0)


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        [
            "git",
            "-c",
            "user.email=closer@example.invalid",
            "-c",
            "user.name=closer",
            "-C",
            str(repo),
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


def test_the_git_merge_reader_finds_the_newest_squash_merge_naming_the_ticket(
    tmp_path: Path,
) -> None:
    home = tmp_path / "registry"
    clone = home / "omnimarket"
    clone.mkdir(parents=True)
    _git(clone, "init", "-q", "-b", "dev")
    shas = {}
    for subject in (
        "OMN-7: first change (#1)",
        "OMN-70: other (#2)",
        "OMN-7: second (#3)",
    ):
        (clone / "f.txt").write_text(subject, encoding="utf-8")
        _git(clone, "add", ".")
        _git(clone, "commit", "-q", "-m", subject)
        shas[subject] = _git(clone, "rev-parse", "HEAD")
    _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
    overlay = load_scope_overlay().model_copy(
        update={
            "pr_repositories": tuple(
                r
                for r in load_scope_overlay().pr_repositories
                if r.name == "omnimarket"
            )
        }
    )
    reader = GitCloneMergeReader(home, overlay)
    found = reader.merge("OMN-7")
    assert found == (str(clone), shas["OMN-7: second (#3)"])
    assert reader.merge("OMN-700") is None
    assert reader.merge("OMN-70") == (str(clone), shas["OMN-70: other (#2)"])


def _legacy_merge(
    reader_home: Path, overlay: ModelCloseoutScopeOverlay, ticket_id: str
) -> tuple[str, str] | None:
    """The per-ticket reading the closer ran before OMN-26152: a ``git log -1 --grep``
    per ticket per clone. Kept here as the reference the batched reader must equal."""
    import re

    from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
        clone_path,
    )

    grep = f"(^|[^0-9]){re.escape(ticket_id)}([^0-9]|$)"
    newest: tuple[int, str, Path] | None = None
    for repository in overlay.pr_repositories:
        clone = clone_path(reader_home, repository)
        ref = f"origin/{repository.default_branch}"
        out = _git(
            clone,
            "log",
            ref,
            "-1",
            "--extended-regexp",
            "--grep",
            grep,
            "--format=%H%x09%ct",
        )
        for line in out.splitlines():
            sha, _, stamp = line.partition("\t")
            when = int(stamp)
            if newest is None or when > newest[0]:
                newest = (when, sha.strip(), clone)
    return None if newest is None else (str(newest[2]), newest[1])


def _fixture_registry(tmp_path: Path) -> tuple[Path, ModelCloseoutScopeOverlay]:
    home = tmp_path / "registry"
    overlay_all = load_scope_overlay()
    repos = tuple(
        r
        for r in overlay_all.pr_repositories
        if r.name in {"omnimarket", "omnibase_core"}
    )
    assert len(repos) == 2
    subjects = {
        "omnimarket": [
            "OMN-7: first change (#1)",
            "OMN-70: other (#2)",
            "OMN-7: second (#3)",
            "feat: no ticket here (#4)",
        ],
        "omnibase_core": [
            "OMN-9: core change (#5)",
            "fix (#6)\n\nbody names OMN-70 and OMN-12 in the body",
            "XOMN-5: letter prefix (#7)",
            "OMN-500: not five (#8)",
        ],
    }
    for repo in repos:
        clone = home / repo.name
        clone.mkdir(parents=True)
        _git(clone, "init", "-q", "-b", repo.default_branch)
        for subject in subjects[repo.name]:
            (clone / "f.txt").write_text(subject, encoding="utf-8")
            _git(clone, "add", ".")
            _git(clone, "commit", "-q", "-m", subject)
        _git(clone, "update-ref", f"refs/remotes/origin/{repo.default_branch}", "HEAD")
    return home, overlay_all.model_copy(update={"pr_repositories": repos})


IDS = ("OMN-7", "OMN-70", "OMN-9", "OMN-12", "OMN-5", "OMN-50", "OMN-500", "OMN-404")


def test_the_batched_reader_gives_the_answers_of_the_per_ticket_reading(
    tmp_path: Path,
) -> None:
    home, overlay = _fixture_registry(tmp_path)
    batched = GitCloneMergeReader(home, overlay).merge_many(IDS)
    for ticket_id in IDS:
        assert batched.get(ticket_id) == _legacy_merge(home, overlay, ticket_id), (
            ticket_id
        )
    assert batched["OMN-12"] is not None  # named only in a commit body


def test_a_run_reads_each_clone_once_whatever_the_number_of_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, overlay = _fixture_registry(tmp_path)
    calls: list[tuple[str, ...]] = []
    real = GitCloneMergeReader._git

    def counting(clone: Path, *args: str) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return real(clone, *args)

    monkeypatch.setattr(GitCloneMergeReader, "_git", staticmethod(counting))
    many = tuple(f"OMN-{n}" for n in range(1, 101))
    GitCloneMergeReader(home, overlay).merge_many(many)
    assert len(calls) == 2  # one git log per clone, not two per id per clone


def test_the_git_processes_of_a_run_are_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, overlay = _fixture_registry(tmp_path)
    calls: list[tuple[str, ...]] = []
    real = GitCloneMergeReader._git

    def counting(clone: Path, *args: str) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return real(clone, *args)

    monkeypatch.setattr(GitCloneMergeReader, "_git", staticmethod(counting))
    reader = GitCloneMergeReader(home, overlay, max_git_processes=1)
    found = reader.merge_many(IDS)
    assert len(calls) == 1
    # one clone was read and the other skipped, never guessed
    assert len({clone for clone, _ in found.values()}) == 1
    assert len(found) < len(IDS)


def test_the_candidate_source_asks_the_merge_reader_once_per_run() -> None:
    merges = Merges({"OMN-1": ("/clone", "sha-OMN-1")})
    src = source()
    src._merges = merges  # the fake counts its calls
    src.candidates(NOW, 10)
    assert merges.batches == [["OMN-1", "OMN-2", "OMN-3"]]
    assert merges.asked == []


def _times_out_for(slow_repository: str) -> object:
    real = GitCloneMergeReader._git

    def reading(clone: Path, *args: str) -> subprocess.CompletedProcess[str]:
        if clone.name == slow_repository:
            raise subprocess.TimeoutExpired(cmd=["git", *args], timeout=60)
        return real(clone, *args)

    return staticmethod(reading)


def test_a_timeout_on_one_repository_marks_it_unread_and_the_rest_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, overlay = _fixture_registry(tmp_path)
    monkeypatch.setattr(GitCloneMergeReader, "_git", _times_out_for("omnibase_core"))
    reader = GitCloneMergeReader(home, overlay)
    found = reader.merge_many(IDS)
    assert reader.unread_repositories == ("omnibase_core",)
    assert found["OMN-7"][0] == str(home / "omnimarket")
    assert "OMN-9" not in found  # named only on the unread repository


def test_the_unread_repositories_are_in_the_run_output_and_the_run_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, overlay = _fixture_registry(tmp_path)
    monkeypatch.setattr(GitCloneMergeReader, "_git", _times_out_for("omnibase_core"))
    src = ContractCandidateSource(
        contracts=InMemoryContractIndex(frozenset({"OMN-7", "OMN-9"})),
        merges=GitCloneMergeReader(home, overlay),
        tickets=Tickets(dict.fromkeys(("OMN-7", "OMN-9"), ("In Review", BODY))),
        open_prs=OpenPrs(frozenset()),
        eligible_states=frozenset({"in review"}),
        scan_limit=10,
    )
    found = src.candidates(NOW, 10)
    assert found is not None
    assert [c.ticket_id for c in found] == ["OMN-7"]
    assert src.unread_repositories == ("omnibase_core",)


def test_every_repository_unread_is_an_unread_run_not_no_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, overlay = _fixture_registry(tmp_path)

    def always_slow(clone: Path, *args: str) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=["git", *args], timeout=60)

    monkeypatch.setattr(GitCloneMergeReader, "_git", staticmethod(always_slow))
    src = ContractCandidateSource(
        contracts=InMemoryContractIndex(frozenset({"OMN-7"})),
        merges=GitCloneMergeReader(home, overlay),
        tickets=Tickets({"OMN-7": ("In Review", BODY)}),
        open_prs=OpenPrs(frozenset()),
        eligible_states=frozenset({"in review"}),
        scan_limit=10,
    )
    assert src.candidates(NOW, 10) is None
    assert src.unread_cause.startswith("merge_read:")
    assert "omnibase_core" in src.unread_cause
    assert "omnimarket" in src.unread_cause


def test_the_status_line_names_the_unread_repositories() -> None:
    from omnimarket.models.ticket_closer.model_ticket_closer import closer_status_line

    line = closer_status_line(
        candidates_read=True,
        outcomes=(),
        unread_reason="",
        unread_repositories=("omnibase_core",),
    )
    assert line.endswith("unread=none unread_repositories=omnibase_core")


def _held(ticket_id: str, reason: str) -> ModelCloserTicketOutcome:
    return ModelCloserTicketOutcome(
        ticket_id=ticket_id, action=EnumCloserAction.HELD, reason=reason, unmet=()
    )


def test_the_status_line_groups_held_tickets_by_reason_class() -> None:
    from omnimarket.models.ticket_closer.model_ticket_closer import closer_status_line

    outcomes = (
        _held("OMN-1", "no_runtime_receipt"),
        _held("OMN-2", "no_runtime_receipt"),
        _held("OMN-3", "unmet_criteria"),
    )
    line = closer_status_line(
        candidates_read=True,
        outcomes=outcomes,
        unread_reason="",
    )
    assert "held=3" in line
    assert "held_by=no_runtime_receipt:2[OMN-1,OMN-2],unmet_criteria:1[OMN-3]" in line


def test_the_status_line_lists_at_most_ten_held_ids_per_class() -> None:
    from omnimarket.models.ticket_closer.model_ticket_closer import closer_status_line

    outcomes = tuple(_held(f"OMN-{n}", "r") for n in range(1, 13))
    line = closer_status_line(
        candidates_read=True,
        outcomes=outcomes,
        unread_reason="",
    )
    ids = ",".join(f"OMN-{n}" for n in range(1, 11))
    assert f"held_by=r:12[{ids}]" in line
    assert "OMN-11" not in line
