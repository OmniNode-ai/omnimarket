# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seams of the depends-on overlay gate (OMN-24537): contract to overlay, and ticket to prerequisite.

Contract to overlay. A node contract declares an overlay row under ``metadata.declared_dependencies``; the omnibase_core
validator judges it; this tree's node supplies the overlay facts; the CI step names the layout. Each hand-off is read from
BOTH sides here, so a change to the kind name, the declaration key, the overlay file layout or the CI step's flags fails
this file, not the gate in the dark.

Ticket to prerequisite. A ticket contract declares a sibling ticket under ``context.declared_dependencies``; the lab fill
generator (not built here) would supply the facts. The seam this tree holds is that the validator reads a ticket contract
of the shape core's ``ModelTicketContract`` writes, and that this consumer supplies no facts for a ticket kind, so a
ticket dependency declared on a node contract is refused rather than passed.

Both seams cross the in-memory bus and, when ``ONEX_DEPENDS_ON_OVERLAY_TEST_PROFILE=redpanda``, a real broker.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
import yaml
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.models.depends_on.model_depends_on_check_input import (
    ModelDependsOnCheckInput,
)
from omnibase_core.models.depends_on.model_depends_on_facts import ModelDependsOnFacts
from omnibase_core.models.depends_on.model_depends_on_rules import ModelDependsOnRules
from omnibase_core.models.event_bus.model_event_message import ModelEventMessage
from omnibase_core.models.ticket.model_ticket_contract import ModelTicketContract
from omnibase_core.validation.checker_depends_on import check_depends_on
from omnibase_core.validation.validator_depends_on import ValidatorDependsOn
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig

from omnimarket.handlers.node_overlay_reader import (
    OVERLAY_FILE_NAME,
    OVERLAY_ROOTS_ENV,
    find_node_overlay,
)
from omnimarket.nodes.node_depends_on_overlay_check_effect.handlers.handler_depends_on_overlay_check import (
    HandlerDependsOnOverlayCheck,
)
from omnimarket.nodes.node_depends_on_overlay_check_effect.models import (
    EnumDependsOnFindingCode,
    ModelDependsOnOverlayCheckCommand,
)
from tests.integration.customer_path.redpanda_sasl_harness import (
    resolve_broker,
    stop_redpanda,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[1]
NODES_ROOT = REPO_ROOT / "src" / "omnimarket" / "nodes"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
NODE_NAME = "node_depends_on_overlay_check_effect"
CONTRACT_PATH = NODES_ROOT / NODE_NAME / "contract.yaml"
PROFILE_ENV = "ONEX_DEPENDS_ON_OVERLAY_TEST_PROFILE"
_PROFILE = os.environ.get(PROFILE_ENV, "inmemory")
if _PROFILE not in {"inmemory", "redpanda"}:
    raise ValueError(f"{PROFILE_ENV} must be inmemory or redpanda")
PROFILES: list[object] = ["inmemory"]
if _PROFILE == "redpanda":
    PROFILES.append(pytest.param("redpanda", marks=pytest.mark.kafka))


@pytest_asyncio.fixture(params=PROFILES)
async def profile_bus(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[EventBusInmemory | EventBusKafka]:
    bus: EventBusInmemory | EventBusKafka
    broker = None
    if request.param == "redpanda":
        broker = resolve_broker()
    try:
        if broker is None:
            bus = EventBusInmemory()
        else:
            for key, value in broker.env().items():
                monkeypatch.setenv(key, value)
            bus = EventBusKafka(
                config=ModelKafkaEventBusConfig(
                    environment="test",
                    auto_offset_reset="earliest",
                    dead_letter_topic=None,
                ).apply_environment_overrides()
            )
        await bus.start()
        try:
            yield bus
        finally:
            await bus.close()
    finally:
        if broker is not None:
            stop_redpanda(broker)


async def _bus_round_trip(
    bus: EventBusInmemory | EventBusKafka,
    payloads: list[bytes],
    handle: Callable[[bytes], bytes],
) -> list[bytes]:
    contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    suffix = uuid4().hex
    request_topic = (
        f"{contract['topics']['depends_on_overlay_check_requested']}.it-{suffix}"
    )
    reply_topic = (
        f"{contract['topics']['depends_on_overlay_check_completed']}.it-{suffix}"
    )
    replies: list[bytes] = []
    done = asyncio.Event()

    async def on_request(message: ModelEventMessage) -> None:
        await bus.publish(reply_topic, key=None, value=handle(message.value))

    async def on_reply(message: ModelEventMessage) -> None:
        replies.append(message.value)
        if len(replies) == len(payloads):
            done.set()

    await bus.subscribe(
        reply_topic, on_message=on_reply, group_id=f"depends-on-overlay-out-{suffix}"
    )
    await bus.subscribe(
        request_topic, on_message=on_request, group_id=f"depends-on-overlay-in-{suffix}"
    )
    for payload in payloads:
        await bus.publish(request_topic, key=None, value=payload)
    await asyncio.wait_for(done.wait(), timeout=45)
    return replies


def _rules() -> ModelDependsOnRules:
    return ModelDependsOnRules.from_contract(ValidatorDependsOn().contract)


def _ci_flags() -> dict[str, str]:
    """The flags of this node's command in the CI workflow, read as the workflow writes them."""
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    start = text.index(f"python -m omnimarket.nodes.{NODE_NAME}")
    block = text[start : start + 600]
    return dict(re.findall(r"--([a-z-]+) ([^\s\\]+)", block))


def test_seam_ci_overlay_kind_is_a_kind_the_core_validator_declares() -> None:
    """The kind the CI step supplies facts under is one the validator's contract lists; a rename on either side fails."""
    kinds = _rules().row("dependency_kind_unknown").lists["kinds"]
    assert _ci_flags()["overlay-kind"] in kinds


def test_seam_ci_overlay_file_is_the_file_the_runtime_reader_loads() -> None:
    """The overlay file name in CI is the reader's ``OVERLAY_FILE_NAME``: the gate and the runtime read one layout."""
    assert _ci_flags()["overlay-file"] == OVERLAY_FILE_NAME


def test_seam_ci_contract_file_is_the_file_every_node_ships() -> None:
    name = _ci_flags()["contract-file"]
    assert (NODES_ROOT / "node_eval_tracking_schedule_compute" / name).is_file()


def test_seam_facts_agree_with_the_runtime_reader_layout(tmp_path: Path) -> None:
    """For the same overlay root the gate's facts and ``find_node_overlay`` (the runtime's lookup) agree on each id."""
    root = tmp_path / "overlay"
    for present in ("node_a", "node_b"):
        (root / present).mkdir(parents=True)
        (root / present / OVERLAY_FILE_NAME).write_text("limits: {}\n", "utf-8")
    (root / "node_c").mkdir()  # a directory with no document is no row
    nodes = tmp_path / "nodes"
    for node in ("node_a", "node_b", "node_c"):
        (nodes / node).mkdir(parents=True)
        (nodes / node / "contract.yaml").write_text(
            yaml.safe_dump(
                {
                    "metadata": {
                        "declared_dependencies": [{"kind": "overlay_key", "name": node}]
                    }
                }
            ),
            "utf-8",
        )
    result = HandlerDependsOnOverlayCheck().handle(
        ModelDependsOnOverlayCheckCommand(
            nodes_root=str(nodes),
            overlays_root=str(root),
            contract_file_name="contract.yaml",
            overlay_file_name=OVERLAY_FILE_NAME,
            overlay_kind="overlay_key",
        )
    )
    refused = {finding.node for finding in result.findings}
    reader = {
        node
        for node in ("node_a", "node_b", "node_c")
        if find_node_overlay(node, {OVERLAY_ROOTS_ENV: str(root)}) is None
    }
    assert refused == reader == {"node_c"}


def test_seam_every_declaration_in_the_tree_is_well_formed_and_of_a_declared_kind(
    tmp_path: Path,
) -> None:
    """No contract in the tree declares a malformed entry or an unknown kind; an overlay row for each makes the tree pass."""
    rules = ModelDependsOnRules.from_contract(ValidatorDependsOn().contract)
    keys = rules.row("dependency_absent").lists["declaration_keys"]
    wanted: dict[str, list[str]] = {}
    for contract in sorted(NODES_ROOT.glob("*/contract.yaml")):
        document = yaml.safe_load(contract.read_text(encoding="utf-8")) or {}
        for key in keys:
            node: object = document
            for part in key.split("."):
                node = node.get(part) if isinstance(node, dict) else None
            for entry in node if isinstance(node, list) else []:
                wanted.setdefault(contract.parent.name, []).append(entry["name"])
    assert len(wanted) >= 2, "the tree declares no overlay dependency to judge"
    root = tmp_path / "overlay"
    for names in wanted.values():
        for name in names:
            (root / name).mkdir(parents=True, exist_ok=True)
            (root / name / OVERLAY_FILE_NAME).write_text("a: 1\n", "utf-8")
    result = HandlerDependsOnOverlayCheck().handle(
        ModelDependsOnOverlayCheckCommand(
            nodes_root=str(NODES_ROOT),
            overlays_root=str(root),
            contract_file_name="contract.yaml",
            overlay_file_name=OVERLAY_FILE_NAME,
            overlay_kind="overlay_key",
        )
    )
    assert result.findings == ()
    assert result.nodes_checked == len(wanted)


def test_seam_no_node_contract_reads_the_old_depends_on_key_as_a_declaration() -> None:
    """The measured collision: a node contract keeps its own ``metadata.depends_on`` (node names) and is not judged."""
    contract = NODES_ROOT / "node_pipeline_fill" / "contract.yaml"
    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    assert isinstance(document["metadata"].get("depends_on"), list)
    result = check_depends_on(
        ModelDependsOnCheckInput(
            source_name="node_pipeline_fill/contract.yaml",
            text=contract.read_text(encoding="utf-8"),
            facts=ModelDependsOnFacts(present={"overlay_key": ()}),
            contract=ValidatorDependsOn().contract,
        )
    )
    assert result.issues == ()
    assert result.dependencies_checked == 0


def test_seam_ticket_dependency_on_a_node_contract_is_refused_not_passed() -> None:
    """This consumer supplies overlay facts only; a sibling-ticket declaration reads FACTS_UNSUPPLIED, never present."""
    result = check_depends_on(
        ModelDependsOnCheckInput(
            source_name="contracts/OMN-1.yaml",
            text=yaml.safe_dump(
                {
                    "context": {
                        "declared_dependencies": [
                            {"kind": "sibling_ticket", "name": "OMN-2"}
                        ]
                    }
                }
            ),
            facts=ModelDependsOnFacts(present={"overlay_key": ()}),
            contract=ValidatorDependsOn().contract,
        )
    )
    assert [issue.code for issue in result.issues] == [
        EnumDependsOnFindingCode.FACTS_UNSUPPLIED.value
    ]


def test_seam_failing_control_a_renamed_kind_is_seen_as_unsupplied(
    tmp_path: Path,
) -> None:
    """If the CI step supplied the facts under another kind name, every declaration would read FACTS_UNSUPPLIED."""
    nodes = tmp_path / "nodes" / "node_a"
    nodes.mkdir(parents=True)
    (nodes / "contract.yaml").write_text(
        yaml.safe_dump(
            {
                "metadata": {
                    "declared_dependencies": [{"kind": "overlay_key", "name": "node_a"}]
                }
            }
        ),
        "utf-8",
    )
    root = tmp_path / "overlay" / "node_a"
    root.mkdir(parents=True)
    (root / OVERLAY_FILE_NAME).write_text("a: 1\n", "utf-8")
    result = HandlerDependsOnOverlayCheck().handle(
        ModelDependsOnOverlayCheckCommand(
            nodes_root=str(tmp_path / "nodes"),
            overlays_root=str(tmp_path / "overlay"),
            contract_file_name="contract.yaml",
            overlay_file_name=OVERLAY_FILE_NAME,
            overlay_kind="overlay_keys",
        )
    )
    assert [f.code for f in result.findings] == [
        EnumDependsOnFindingCode.FACTS_UNSUPPLIED
    ]


def _declared_names() -> list[str]:
    document = yaml.safe_load(
        (NODES_ROOT / "node_lab_sli_schedule_compute" / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    return [entry["name"] for entry in document["metadata"]["declared_dependencies"]]


async def test_bus_contract_to_overlay(
    profile_bus: EventBusInmemory | EventBusKafka, tmp_path: Path
) -> None:
    flags = _ci_flags()
    declared = _declared_names()
    assert declared
    absent_root = tmp_path / "absent"
    (absent_root / "unrelated").mkdir(parents=True)
    (absent_root / "unrelated" / OVERLAY_FILE_NAME).write_text("a: 1\n", "utf-8")
    present_root = tmp_path / "present"
    for name in declared:
        (present_root / name).mkdir(parents=True)
        (present_root / name / OVERLAY_FILE_NAME).write_text("a: 1\n", "utf-8")

    def make_command(root: Path) -> bytes:
        return (
            ModelDependsOnOverlayCheckCommand(
                nodes_root=str(NODES_ROOT),
                node_names=("node_lab_sli_schedule_compute",),
                overlays_root=str(root),
                contract_file_name=flags["contract-file"],
                overlay_file_name=flags["overlay-file"],
                overlay_kind=flags["overlay-kind"],
            )
            .model_dump_json()
            .encode()
        )

    def handle(payload: bytes) -> bytes:
        command = ModelDependsOnOverlayCheckCommand.model_validate_json(payload)
        return HandlerDependsOnOverlayCheck().handle(command).model_dump_json().encode()

    absent, present = [
        json.loads(raw)
        for raw in await _bus_round_trip(
            profile_bus, [make_command(absent_root), make_command(present_root)], handle
        )
    ]
    assert [finding["code"] for finding in absent["findings"]] == [
        EnumDependsOnFindingCode.DEPENDENCY_ABSENT.value
    ]
    assert any(
        name in finding["detail"] for finding in absent["findings"] for name in declared
    )
    assert present["ok"] is True
    assert present["dependencies_checked"] == len(declared)
    for name in declared:
        assert (
            find_node_overlay(name, {OVERLAY_ROOTS_ENV: str(present_root)}) is not None
        )


async def test_bus_ticket_to_prerequisite(
    profile_bus: EventBusInmemory | EventBusKafka,
) -> None:
    contract = ModelTicketContract(
        ticket_id="OMN-1",
        title="Ticket seam",
        context={
            "declared_dependencies": [{"kind": "sibling_ticket", "name": "OMN-2"}]
        },
    )
    payload = yaml.safe_dump(contract.model_dump(mode="json")).encode()

    def make_handle(present: tuple[str, ...]) -> Callable[[bytes], bytes]:
        def handle(raw: bytes) -> bytes:
            result = check_depends_on(
                ModelDependsOnCheckInput(
                    source_name="contracts/OMN-1.yaml",
                    text=raw.decode(),
                    facts=ModelDependsOnFacts(present={"sibling_ticket": present}),
                    contract=ValidatorDependsOn().contract,
                )
            )
            return json.dumps(
                {
                    "issues": [
                        {"code": issue.code, "message": issue.message}
                        for issue in result.issues
                    ],
                    "dependencies_checked": result.dependencies_checked,
                }
            ).encode()

        return handle

    absent = json.loads(
        (await _bus_round_trip(profile_bus, [payload], make_handle(())))[0]
    )
    assert [issue["code"] for issue in absent["issues"]] == [
        EnumDependsOnFindingCode.DEPENDENCY_ABSENT.value
    ]
    assert any("OMN-2" in issue["message"] for issue in absent["issues"])
    present = json.loads(
        (await _bus_round_trip(profile_bus, [payload], make_handle(("OMN-2",))))[0]
    )
    assert present["issues"] == []
    assert present["dependencies_checked"] == 1


def test_seam_ci_has_exactly_one_redpanda_step_for_this_file() -> None:
    document = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    steps = [
        step
        for job in document["jobs"].values()
        for step in job.get("steps", [])
        if isinstance(step, dict)
    ]
    matching = [
        step
        for step in steps
        if (step.get("env") or {}).get("ONEX_DEPENDS_ON_OVERLAY_TEST_PROFILE")
        == "redpanda"
    ]
    assert len(matching) == 1
    assert "tests/test_seam_depends_on_overlay.py" in matching[0]["run"]
    assert "--refuse-skips" in matching[0]["run"]
