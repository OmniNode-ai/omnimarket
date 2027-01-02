# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A job that names no settings store still reads the lab's store for its repository entry (OMN-28559)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayStoreUnansweredError,
)
from omnimarket.handlers.overlay_store.store_wiring import KIND_INPUT
from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
    HandlerRsdHandoverCheck,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckRequest,
    ModelRsdHandoverCheckResult,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    build_request,
    load_policy,
    main,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    _contract,
    _repo,
    _Store,
    _Ticket,
)

pytestmark = pytest.mark.unit

PRIVATE = "a-private-repository"
ENTRY = {"repositories": {PRIVATE: {"tests": ["tests/test_from_the_store.py"]}}}


@dataclass
class _LaneStore:
    store: _Store


def _lab(monkeypatch: pytest.MonkeyPatch, store: _Store | None) -> list[bool]:
    """A process that declares no store, on a host whose pointer names ``store``; None is no pointer."""
    asked: list[bool] = []

    def resolve_lane(_environ: object, **_: object) -> _LaneStore | None:
        asked.append(True)
        return None if store is None else _LaneStore(store)

    monkeypatch.delenv(KIND_INPUT, raising=False)
    monkeypatch.setattr(
        declared_source, "resolve_declared_overlay_store", lambda *_, **__: None
    )
    monkeypatch.setattr(declared_source, "resolve_lane_overlay_store", resolve_lane)
    return asked


def _worktree(tmp_path: Path, name: str) -> Path:
    root = tmp_path / "job"
    for args in (
        ["init", "-q", str(root)],
        ["-C", str(root), "remote", "add", "origin", f"{tmp_path}/{name}.git"],
    ):
        subprocess.run(["git", *args], check=True, env=scrub_git_location_env({}))
    return root


def _request(root: Path, store: _Store | None = None) -> ModelRsdHandoverCheckRequest:
    return build_request("OMN-1", str(root), "origin/dev", store=store)


def _run(request: ModelRsdHandoverCheckRequest) -> ModelRsdHandoverCheckResult:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(handler_module, "BusTicketReader", lambda **_: _Ticket())
        return HandlerRsdHandoverCheck().handle(request)


def test_the_lab_store_entry_is_used_by_a_job_that_names_no_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lab(monkeypatch, _Store(ENTRY))

    request = _request(_worktree(tmp_path, PRIVATE))

    assert request.checks is not None
    assert request.checks.tests == ("tests/test_from_the_store.py",)
    assert request.store_unread == ""


def test_a_stored_entry_leaves_the_public_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lab(monkeypatch, _Store(ENTRY))

    request = _request(_worktree(tmp_path, "omnimarket"))

    assert request.checks == load_policy().repositories["omnimarket"]


def test_a_store_given_by_the_caller_wins_over_the_lab_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _lab(monkeypatch, _Store(ENTRY))
    given = _Store({"repositories": {PRIVATE: {"tests": ["tests/test_given.py"]}}})

    request = _request(_worktree(tmp_path, PRIVATE), given)

    assert request.checks is not None
    assert request.checks.tests == ("tests/test_given.py",)
    assert asked == []


@pytest.mark.parametrize("name", ["omnimarket", PRIVATE])
def test_with_no_store_anywhere_the_contract_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _lab(monkeypatch, None)

    request = _request(_worktree(tmp_path, name))

    assert request.checks == load_policy().repositories.get(name)
    assert request.time_limit_s == load_policy().time_limit_s
    assert request.store_unread == ""


def _unnamed_bus(_environ: object, **_: object) -> None:
    raise ValueError("fixture pointer cannot be used")


@pytest.mark.parametrize("pointer", ["silent", "unusable"])
def test_an_unanswered_lab_store_leaves_a_contract_entry_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pointer: str
) -> None:
    _lab(monkeypatch, _Store(broken=True))
    if pointer == "unusable":
        monkeypatch.setattr(declared_source, "resolve_lane_overlay_store", _unnamed_bus)
    # The fixture's origin is omnimarket.git, a repository the contract has an entry for.
    root = _repo(tmp_path, contract=_contract())

    request = _request(root)
    result = _run(request)

    assert request.checks == load_policy().repositories["omnimarket"]
    said = [note for note in result.notes if "settings store was not read" in note]
    assert len(said) == 1, result.notes
    assert "did not answer" in said[0]


def test_an_unanswered_lab_store_is_cannot_check_for_a_repository_without_an_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lab(monkeypatch, _Store(broken=True))
    root = _repo(tmp_path, contract=_contract())
    subprocess.run(
        ["git", "-C", str(root), "remote", "set-url", "origin", f"/x/{PRIVATE}.git"],
        check=True,
        env=scrub_git_location_env({}),
    )

    result = _run(_request(root))

    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result
    assert "the settings store did not answer" in result.why
    assert "has no entry" not in result.why


@pytest.mark.parametrize("name", ["omnimarket", PRIVATE])
def test_a_refused_record_is_cannot_check_for_every_repository(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
) -> None:
    _lab(monkeypatch, _Store({"repositories": {PRIVATE: {"unknown_field": True}}}))
    root = _worktree(tmp_path, name)

    with pytest.raises(NodeOverlayError, match="is invalid"):
        _request(root)
    code = main(["--ticket", "OMN-1", "--worktree", str(root), "--base", "origin/dev"])

    assert code == 2
    assert "RSD-HANDOVER CANNOT-CHECK why=NodeOverlayError" in capsys.readouterr().out


def test_a_declared_store_that_cannot_be_built_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KIND_INPUT, "no-such-kind")

    with pytest.raises(NodeOverlayStoreUnansweredError):
        _request(_worktree(tmp_path, "omnimarket"))


def test_a_store_given_by_the_caller_that_does_not_answer_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lab(monkeypatch, None)

    with pytest.raises(NodeOverlayStoreUnansweredError):
        _request(_worktree(tmp_path, "omnimarket"), _Store(broken=True))


def test_a_declared_store_that_does_not_answer_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lab(monkeypatch, None)
    # The process declares a store that is built and then does not answer.
    monkeypatch.setattr(
        declared_source.customer_path_settings,
        "declared_store_from_inputs",
        lambda *_args, **_kwargs: _Store(broken=True),
    )

    with pytest.raises(NodeOverlayStoreUnansweredError):
        _request(_worktree(tmp_path, "omnimarket"))
