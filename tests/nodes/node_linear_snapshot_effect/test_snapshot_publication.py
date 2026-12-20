# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Only a complete, still-current read can publish the Linear snapshot."""

from __future__ import annotations

import json
import os
import shutil
from datetime import timedelta
from pathlib import Path
from threading import Thread
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    contract_prerequisite,
)
from omnimarket.nodes.node_linear_snapshot_effect.handlers import (
    handler_linear_snapshot as writer,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.handlers.deploy_gate_probe_check import (
    check_deploy_gate_probe,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.handlers.handler_integration_proof import (
    check_integration_proof,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.models.model_integration_proof_request import (
    ModelIntegrationProofRequest,
)

from .test_rate_limit_backoff import (
    OTHER,
    T0,
    VIEWER,
    Clock,
    Script,
    issues_in,
    node,
    page,
    run,
    seed,
    state_of,
)

pytestmark = pytest.mark.unit
_LATER = T0 + timedelta(minutes=2)
_PAYLOAD = f"linear-{T0.date()}.json"
_STATE = "linear-snapshot-state.json"
_V1_FIELDS = {
    "schema",
    "last_good_read_at",
    "last_full_read_at",
    "last_attempt_at",
    "last_attempt_status",
    "last_attempt_reason",
    "age_s",
}


@pytest.mark.parametrize("incremental", [False, True])
@pytest.mark.parametrize("missing", [False, True])
def test_missing_page_never_means_empty_or_renews_the_watermark(
    tmp_path: Path, incremental: bool, missing: bool
) -> None:
    seed(tmp_path)
    before = state_of(tmp_path)
    post = Script({"viewer": {"id": VIEWER}} if missing else page([]))
    result = run(
        tmp_path, post, Clock(_LATER), full_read_every_s=600 if incremental else 1
    )
    assert ["since" in args for _, args in post.calls] == [incremental]
    status = state_of(tmp_path)
    assert set(status) == _V1_FIELDS  # Older readers forbid extra keys.
    assert status["last_attempt_status"] == result.status
    if missing:
        assert (result.status, result.age_s) == ("stale", 120)
        assert status["last_good_read_at"] == before["last_good_read_at"]
        assert status["last_full_read_at"] == before["last_full_read_at"]
    else:
        assert result.status == "written"
        assert status["last_good_read_at"] != before["last_good_read_at"]
    expected = {"OMN-1", "OMN-2"} if missing or incremental else set()
    assert set(issues_in(tmp_path)) == expected


@pytest.mark.parametrize(
    "second",
    [
        {"viewer": {"id": VIEWER}, "issues": {"nodes": []}},
        page([node(2)], more=True),
        {**page([]), "viewer": {"id": OTHER}},
    ],
    ids=["missing-pagination", "repeated-cursor", "viewer-changed"],
)
def test_inconsistent_second_page_publishes_nothing(
    tmp_path: Path, second: dict[str, Any]
) -> None:
    post = Script(page([], more=True), second)
    result = run(tmp_path, post, Clock())
    assert [args["after"] for _, args in post.calls] == [None, "c"]
    assert result.status == "failed"
    assert "page 2" in result.reason
    assert not (tmp_path / _PAYLOAD).exists()


def test_missing_assignee_in_a_change_is_not_an_unassignment(tmp_path: Path) -> None:
    seed(tmp_path)
    bad = node(1)
    del bad["assignee"]
    result = run(tmp_path, Script(page([bad])), Clock(_LATER))
    assert result.status == "stale"
    assert set(issues_in(tmp_path)) == {"OMN-1", "OMN-2"}


@pytest.mark.parametrize("damage", ["payload", "state"])
def test_inconsistent_base_requires_a_full_refresh(tmp_path: Path, damage: str) -> None:
    seed(tmp_path)
    if damage == "payload":
        path = tmp_path / _PAYLOAD
        data = json.loads(path.read_bytes())
        data["issues"] = []
    else:
        path = tmp_path / _STATE
        data = state_of(tmp_path)
        data["last_full_read_at"] = "malformed"
    # Restoring the timestamp leaves content identity as the only reliable signal.
    stamp = path.stat()
    path.write_text(json.dumps(data), encoding="utf-8")
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    post = Script(page([node(3)]))
    result = run(tmp_path, post, Clock(_LATER))
    assert (result.status, result.mode) == ("written", "full")
    assert ["since" in args for _, args in post.calls] == [False]
    assert set(issues_in(tmp_path)) == {"OMN-3"}


@pytest.mark.parametrize("status", ["written", "stale"])
def test_refused_status_write_is_a_failure_even_when_a_file_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    seed(tmp_path)
    real_write = writer._write_atomic
    refused = []

    def write(path: Path, text: str) -> None:
        if path.name == _STATE and json.loads(text)["last_attempt_status"] == status:
            refused.append(status)
            raise OSError("status write refused")
        real_write(path, text)

    post = Script(page([]) if status == "written" else OSError("transport unavailable"))
    with monkeypatch.context() as mp:
        mp.setattr(writer, "_write_atomic", write)
        result = run(tmp_path, post, Clock(_LATER), full_read_every_s=1)
    assert refused
    assert result.status == state_of(tmp_path)["last_attempt_status"] == "failed"
    assert state_of(tmp_path)["last_good_read_at"] == T0.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert state_of(tmp_path)["last_full_read_at"] == "1970-01-01T00:00:00Z"
    recovered = run(
        tmp_path, Script(page([node(3)])), Clock(_LATER + timedelta(seconds=1))
    )
    assert (recovered.status, recovered.mode) == ("written", "full")
    assert set(issues_in(tmp_path)) == {"OMN-3"}


def _on_disk(directory: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in directory.glob("*.json")}


def test_older_attempt_cannot_rewind_an_unchanged_generation(tmp_path: Path) -> None:
    seed(tmp_path, at=_LATER)
    before = _on_disk(tmp_path)
    result = run(tmp_path, Script(page([])), Clock(T0))
    assert result.status == "failed"
    assert _on_disk(tmp_path) == before


@pytest.mark.parametrize("outcome", ["empty", "stale", "failure", "same-second"])
def test_delayed_response_cannot_replace_a_newer_publication(
    tmp_path: Path, outcome: str
) -> None:
    """Interleave the requests at the transport boundary. The timeout guards against a lock held across I/O."""
    confirmed: dict[str, bytes] = {}
    completed_during_fetch = False
    identical = outcome == "same-second"
    assert run(tmp_path, Script(page([node(1)])), Clock()).status == "written"
    initial = (tmp_path / _PAYLOAD).read_bytes()

    def publish() -> None:
        newer = Script(page([] if identical else [node(3)]))
        result = run(tmp_path, newer, Clock(T0 if identical else _LATER))
        if result.status == "written":
            confirmed.update(_on_disk(tmp_path))

    worker = Thread(target=publish, daemon=True)

    def delayed(query: str, variables: dict[str, Any]) -> dict[str, Any]:
        nonlocal completed_during_fetch
        worker.start()
        worker.join(timeout=10)
        completed_during_fetch = not worker.is_alive()
        if outcome in {"stale", "failure"}:
            raise OSError("delayed failure")
        return page([node(1, assignee=None)] if identical else [])

    # Failure uses an incremental transport exception. A full read treats it
    # as a failed page and ordinarily records a stale status.
    incremental = identical or outcome == "failure"
    at = T0 if identical else T0 + timedelta(seconds=30)
    result = run(
        tmp_path, delayed, Clock(at), full_read_every_s=600 if incremental else 1
    )
    if worker.ident is not None:
        worker.join(timeout=10)
    assert completed_during_fetch, "publication lock held across transport"
    assert confirmed
    if identical:
        assert confirmed[_PAYLOAD] == initial
    assert result.status == "failed"
    assert _on_disk(tmp_path) == confirmed
    assert set(issues_in(tmp_path)) == ({"OMN-1"} if identical else {"OMN-1", "OMN-3"})


@pytest.mark.parametrize("damage", ["mismatch", "missing-state", "failed", "legacy"])
def test_partial_full_refresh_never_overwrites_an_unverified_base(
    tmp_path: Path, damage: str
) -> None:
    seed(tmp_path)
    state = tmp_path / _STATE
    before = state_of(tmp_path)
    if damage == "mismatch":
        proof = tmp_path / ".linear-generation-v1.json"
        marker = json.loads(proof.read_bytes())
        marker["payload"] = "0" * 64
        proof.write_text(json.dumps(marker), encoding="utf-8")
    elif damage == "missing-state":
        state.unlink()
    elif damage == "failed":
        state.write_text(
            json.dumps({**before, "last_attempt_status": "failed"}), encoding="utf-8"
        )
    else:
        # A v1 writer publishes new payload bytes without renewing the proof.
        path = tmp_path / _PAYLOAD
        path.write_bytes(path.read_bytes() + b"\n")
    original = (tmp_path / _PAYLOAD).read_bytes()
    post = Script(page([node(3)], more=True))
    result = run(tmp_path, post, Clock(_LATER), max_pages=1)
    assert ["since" in args for _, args in post.calls] == [False]
    assert (tmp_path / _PAYLOAD).read_bytes() == original
    assert result.status == state_of(tmp_path)["last_attempt_status"] == "failed"
    if damage != "missing-state":
        assert state_of(tmp_path)["last_good_read_at"] == before["last_good_read_at"]
    refreshed = run(tmp_path, Script(page([])), Clock(_LATER + timedelta(seconds=1)))
    assert (refreshed.mode, refreshed.status) == ("full", "written")
    assert issues_in(tmp_path) == {}


@pytest.mark.parametrize(
    "row",
    [
        {k: v for k, v in node(3).items() if k != "assignee"},
        {k: v for k, v in node(3).items() if k != "state"},
        node(3, assignee=None),
        node(3, assignee={"id": OTHER}),
        node(3, state={"type": "completed", "name": "Done"}),
    ],
)
def test_incomplete_or_contradictory_full_row_keeps_last_good(
    tmp_path: Path, row: dict[str, Any]
) -> None:
    seed(tmp_path)
    before = state_of(tmp_path)
    result = run(tmp_path, Script(page([row])), Clock(_LATER), full_read_every_s=1)
    assert result.status == "stale"
    assert set(issues_in(tmp_path)) == {"OMN-1", "OMN-2"}
    assert state_of(tmp_path)["last_good_read_at"] == before["last_good_read_at"]


@pytest.mark.parametrize(
    "row",
    [
        {k: v for k, v in node(1, assignee=None).items() if k != "archivedAt"},
        node(1, archivedAt=True),
        node(1, archivedAt="invalid"),
        node(1, archivedAt="2026-11-08T07:05:00"),
        node(1, "2026-11-08T06:59:59+01:00", assignee=None),
        {k: v for k, v in node(1, assignee=None).items() if k != "updatedAt"},
    ],
)
def test_unproven_removal_does_not_delete_or_renew(
    tmp_path: Path, row: dict[str, Any]
) -> None:
    seed(tmp_path)
    before = state_of(tmp_path)
    result = run(tmp_path, Script(page([row])), Clock(_LATER))
    assert result.status == "stale"
    assert set(issues_in(tmp_path)) == {"OMN-1", "OMN-2"}
    assert state_of(tmp_path)["last_good_read_at"] == before["last_good_read_at"]


def test_conflicting_owners_across_pages_do_not_depend_on_page_order(
    tmp_path: Path,
) -> None:
    seed(tmp_path)
    post = Script(page([node(1)], more=True), page([node(1, assignee=None)]))
    result = run(tmp_path, post, Clock(_LATER))
    assert result.status == "stale"
    assert set(issues_in(tmp_path)) == {"OMN-1", "OMN-2"}


def test_snapshot_lab_proof_without_user_shim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise the hosted checks on the actual contract without dispatching lab work."""
    for tool in ("uv", "env"):
        executable = shutil.which(tool)
        assert executable is not None
        (tmp_path / tool).symlink_to(executable)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert shutil.which("onex") is None

    ticket = "OMN-27807"
    path = Path(__file__).resolve().parents[3] / "contracts" / f"{ticket}.yaml"
    text = path.read_text(encoding="utf-8")
    assert contract_prerequisite(ticket, text) is None
    request = ModelIntegrationProofRequest(
        ticket_id=ticket,
        contract_text=text,
        changed_paths=(
            "src/omnimarket/nodes/node_linear_snapshot_effect/handlers/handler_linear_snapshot.py",
        ),
    )
    proof = check_integration_proof(request)
    assert proof.proof_item_ids == ("dod-omn27807-integration-proof",)
    assert check_deploy_gate_probe(request).passed

    # ``onex`` is a verifier host tool (OMN-27806): the launcher alone, on a
    # PATH without it, still passes; any other missing head is refused.
    doc = yaml.safe_load(text)
    item = next(i for i in doc["dod_evidence"] if i["id"] in proof.proof_item_ids)
    check = item["checks"][0]
    prefix, command, args = check["check_value"].partition("onex lab-work run")
    assert prefix
    assert command
    check["check_value"] = command + args
    assert contract_prerequisite(ticket, yaml.safe_dump(doc)) is None
    check["check_value"] = "lab-work run" + args
    error = contract_prerequisite(ticket, yaml.safe_dump(doc))
    assert error
    assert "INVALID_CHECK_VALUE_NOT_A_COMMAND" in error
    assert "'lab-work'" in error
