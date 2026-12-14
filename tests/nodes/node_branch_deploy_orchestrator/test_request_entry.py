# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane-side entry that produces the branch deploy request (OMN-24027).

* golden: the request carries host, unit, lane, rollback head and rollback image read from the runtime row; a deploy
  that ends deployed on the requested head is verified and exits 0;
* error: a rolled back or failed deploy, a served build naming another head, no terminal event, an unreadable row and a
  missing principal never exit 0, and an unreadable row publishes nothing;
* seam: the example overlay validates, the topics the entry uses are the contract's, and the rollback pair is the row's.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Literal, NoReturn, cast
from uuid import UUID

import pytest
import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.models.host_install_state import EnumHostInstallState
from omnimarket.nodes.node_branch_deploy_orchestrator import __main__ as entry
from omnimarket.nodes.node_branch_deploy_orchestrator.entry_overlay import (
    ModelBranchDeployRequestEntryOverlay,
    load_entry_overlay,
)
from omnimarket.nodes.node_branch_deploy_orchestrator.handlers.handler_branch_deploy_request_entry import (
    HandlerBranchDeployRequestEntry,
    ModelBranchDeployEntryVerdict,
    ModelDevRuntimeRow,
    RuntimeRowUnreadableError,
    parse_runtime_row,
)
from omnimarket.nodes.node_branch_deploy_orchestrator.models import (
    ModelBranchDeployCompleted,
    ModelBranchDeployRequest,
)

pytestmark = pytest.mark.unit

_Outcome = Literal["deployed", "rolled_back", "failed"]

NODE_DIR = Path(entry.__file__).parent
HEAD = "a" * 40
SERVED = "b" * 40
CID = UUID("00000000-0000-4000-8000-000000000001")
ROW = ModelDevRuntimeRow(
    host="dev-host",
    unit="dev-unit",
    runtime_lane="dev",
    head_sha=SERVED,
    image_ref="registry.example.invalid/runtime@sha256:" + "c" * 64,
)
PATHS = {
    "host_path": ("runtime", "host"),
    "unit_path": ("runtime", "unit"),
    "runtime_lane_path": ("runtime", "lane"),
    "sha_path": ("build", "sha"),
    "image_path": ("build", "image"),
}
DOCUMENT = {
    "runtime": {"host": ROW.host, "unit": ROW.unit, "lane": ROW.runtime_lane},
    "build": {"sha": SERVED, "image": ROW.image_ref},
}


class Reader:
    def __init__(self, row: ModelDevRuntimeRow | None = ROW) -> None:
        self._row = row

    def read(self) -> ModelDevRuntimeRow:
        if self._row is None:
            raise RuntimeRowUnreadableError("the runtime row is not reachable: OSError")
        return self._row


class Bus:
    def __init__(self, outcome: str | None, observed: str = HEAD) -> None:
        self.outcome = outcome
        self.observed = observed
        self.published: list[ModelBranchDeployRequest] = []

    async def publish_and_await(
        self, request: ModelBranchDeployRequest, wait_seconds: int
    ) -> ModelBranchDeployCompleted | None:
        self.published.append(request)
        if self.outcome is None:
            return None
        return ModelBranchDeployCompleted(
            correlation_id=request.correlation_id,
            host=request.host,
            unit=request.unit,
            final_state=EnumHostInstallState.RUN_OK
            if self.outcome == "deployed"
            else EnumHostInstallState.FAILED,
            outcome=cast(_Outcome, self.outcome),
            head_sha=request.head_sha,
            observed_sha=self.observed,
        )


async def _run(reader: Reader, bus: Bus) -> ModelBranchDeployEntryVerdict:
    handler = HandlerBranchDeployRequestEntry(reader=reader, bus=bus, wait_seconds=5)
    return await handler.handle(
        actor="lane-principal",
        repo="omnimarket",
        pr_number=7,
        head_sha=HEAD,
        correlation_id=CID,
    )


@pytest.mark.asyncio
async def test_golden_request_is_filled_from_the_row_and_verified() -> None:
    bus = Bus("deployed")
    verdict = await _run(Reader(), bus)
    (request,) = bus.published
    assert (request.host, request.unit, request.runtime_lane) == (
        "dev-host",
        "dev-unit",
        "dev",
    )
    assert request.actor == "lane-principal"
    assert request.rollback_head_sha == SERVED
    assert request.rollback_image == ROW.image_ref
    assert request.head_sha == HEAD
    assert verdict.verified is True
    assert (verdict.status, verdict.probe) == ("verified", "head-matches")


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["rolled_back", "failed"])
async def test_a_deploy_that_did_not_end_deployed_is_not_verified(outcome: str) -> None:
    verdict = await _run(Reader(), Bus(outcome, observed=SERVED))
    assert verdict.verified is False
    assert verdict.status == outcome


@pytest.mark.asyncio
async def test_a_served_build_naming_another_head_is_not_verified() -> None:
    verdict = await _run(Reader(), Bus("deployed", observed=SERVED))
    assert verdict.verified is False
    assert verdict.probe == "head-differs"


@pytest.mark.asyncio
async def test_no_terminal_event_is_not_verified() -> None:
    verdict = await _run(Reader(), Bus(None))
    assert (verdict.verified, verdict.status) == (False, "no-terminal-event")


@pytest.mark.asyncio
async def test_an_unreadable_row_publishes_nothing() -> None:
    bus = Bus("deployed")
    verdict = await _run(Reader(None), bus)
    assert bus.published == []
    assert (verdict.verified, verdict.status) == (False, "refused")


def test_row_parse_reads_every_field_and_refuses_a_missing_key() -> None:
    assert parse_runtime_row(json.dumps(DOCUMENT).encode(), **PATHS) == ROW
    broken = {"runtime": DOCUMENT["runtime"], "build": {"sha": SERVED}}
    with pytest.raises(RuntimeRowUnreadableError):
        parse_runtime_row(json.dumps(broken).encode(), **PATHS)
    with pytest.raises(RuntimeRowUnreadableError):
        parse_runtime_row(b"not json", **PATHS)


def test_example_overlay_validates_and_every_key_is_required() -> None:
    document = yaml.safe_load((NODE_DIR / "entry_overlay.example.yaml").read_text())
    ModelBranchDeployRequestEntryOverlay.model_validate(document)
    for key in document:
        with pytest.raises(ValidationError):
            ModelBranchDeployRequestEntryOverlay.model_validate(
                {k: v for k, v in document.items() if k != key}
            )


class _Store:
    def __init__(self, document: object | None) -> None:
        self._document = document

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        assert overlay_id == "node_branch_deploy_request_entry"
        return None if self._document is None else {"document": self._document}


def test_overlay_is_read_from_the_settings_store_and_a_store_without_it_refuses() -> (
    None
):
    document = yaml.safe_load((NODE_DIR / "entry_overlay.example.yaml").read_text())
    loaded = load_entry_overlay({}, store=cast(ProtocolOverlayStore, _Store(document)))
    assert loaded.actor_env == "EXAMPLE_LANE_PRINCIPAL"
    with pytest.raises(NodeOverlayNotFoundError):
        load_entry_overlay({}, store=cast(ProtocolOverlayStore, _Store(None)))


def test_entry_topics_are_the_contracts() -> None:
    request_topic, terminal_topic = entry._topics()
    assert request_topic == "onex.cmd.omnimarket.branch-deploy-requested.v1"
    assert terminal_topic == "onex.evt.omnimarket.branch-deploy-completed.v1"


def test_terminal_event_of_another_correlation_id_is_skipped() -> None:
    done = ModelBranchDeployCompleted(
        correlation_id=CID,
        host="h",
        unit="u",
        final_state=EnumHostInstallState.RUN_OK,
        outcome="deployed",
        head_sha=HEAD,
        observed_sha=HEAD,
    )
    raw = done.model_dump_json().encode()
    assert entry._terminal_for(raw, CID) == done
    assert entry._terminal_for(raw, UUID(int=2)) is None
    wrapped = json.dumps({"payload": json.loads(raw)}).encode()
    assert entry._terminal_for(wrapped, CID) == done


def test_main_exit_codes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def build(
        outcome: str | None, observed: str = HEAD
    ) -> Callable[..., tuple[HandlerBranchDeployRequestEntry, str]]:
        def make(*, environ: object) -> tuple[HandlerBranchDeployRequestEntry, str]:
            assert environ is not None
            return (
                HandlerBranchDeployRequestEntry(
                    reader=Reader(), bus=Bus(outcome, observed), wait_seconds=5
                ),
                "lane-principal",
            )

        return make

    argv = ["--repo", "omnimarket", "--pr", "7", "--head-sha", HEAD]
    monkeypatch.setattr(entry, "build_handler", build("deployed"))
    assert entry.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["verified"] is True
    monkeypatch.setattr(entry, "build_handler", build("rolled_back", SERVED))
    assert entry.main(argv) == 1
    monkeypatch.setattr(entry, "build_handler", build(None))
    assert entry.main(argv) == 1

    def refuse(*, environ: object) -> NoReturn:
        raise ValueError("the variable X names no lane principal")

    monkeypatch.setattr(entry, "build_handler", refuse)
    assert entry.main(argv) == 3
    assert entry.main(["--repo", "omnimarket"]) == 3


def test_lane_principal_grant_is_declared_on_the_request_and_terminal_topics() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    (block,) = [
        b
        for b in contract["broker_acl_grants"]
        if b["principal"] == "${ONEX_ACL_BRANCH_DEPLOY_CALLER_PRINCIPAL}"
    ]
    request_topic, terminal_topic = entry._topics()
    declared = {(g["name"], g["operation"]) for g in block["grants"]}
    assert declared == {
        (request_topic, "WRITE"),
        (request_topic, "DESCRIBE"),
        (terminal_topic, "READ"),
        (terminal_topic, "DESCRIBE"),
    }
