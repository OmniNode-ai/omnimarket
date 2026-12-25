"""Golden chain tests for node_dod_verify.

Verifies the compute node: start command -> evidence checks -> completion event,
various check outcomes, and EventBusInmemory wiring.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    EnumEvidenceCheckStatus,
    ModelDodVerifyState,
    ModelEvidenceCheckResult,
)

CMD_TOPIC = "onex.cmd.omnimarket.dod-verify-start.v1"
COMPLETED_TOPIC = "onex.evt.omnimarket.dod-verify-completed.v1"


def _make_command(
    ticket_id: str = "OMN-9999",
    dry_run: bool = False,
) -> ModelDodVerifyStartCommand:
    return ModelDodVerifyStartCommand(
        correlation_id=uuid4(),
        ticket_id=ticket_id,
        dry_run=dry_run,
        requested_at=datetime.now(tz=UTC),
    )


def _check(
    evidence_id: str,
    description: str,
    status: EnumEvidenceCheckStatus,
    message: str | None = None,
) -> ModelEvidenceCheckResult:
    return ModelEvidenceCheckResult(
        evidence_id=evidence_id,
        description=description,
        status=status,
        message=message,
    )


@pytest.mark.unit
class TestDodVerifyGoldenChain:
    """Golden chain: start command -> evidence checks -> completion."""

    async def test_all_checks_verified(self, event_bus: EventBusInmemory) -> None:
        """All evidence checks pass -> VERIFIED."""
        handler = HandlerDodVerify()
        command = _make_command()
        checks = [
            _check("dod-001", "Tests pass", EnumEvidenceCheckStatus.VERIFIED),
            _check("dod-002", "Config created", EnumEvidenceCheckStatus.VERIFIED),
        ]

        state, completed = handler.run_verification(command, checks)

        assert state.status == EnumDodVerifyStatus.VERIFIED
        assert state.total_checks == 2
        assert state.verified_count == 2
        assert state.failed_count == 0
        assert completed.status == EnumDodVerifyStatus.VERIFIED
        assert completed.ticket_id == "OMN-9999"

    async def test_some_checks_failed(self, event_bus: EventBusInmemory) -> None:
        """One check fails -> FAILED overall."""
        handler = HandlerDodVerify()
        command = _make_command()
        checks = [
            _check("dod-001", "Tests pass", EnumEvidenceCheckStatus.VERIFIED),
            _check(
                "dod-002",
                "Config created",
                EnumEvidenceCheckStatus.FAILED,
                "No files matching pattern",
            ),
        ]

        state, completed = handler.run_verification(command, checks)

        assert state.status == EnumDodVerifyStatus.FAILED
        assert state.verified_count == 1
        assert state.failed_count == 1
        assert completed.status == EnumDodVerifyStatus.FAILED

    async def test_no_evidence_items(self, event_bus: EventBusInmemory) -> None:
        """No evidence items -> SKIPPED."""
        handler = HandlerDodVerify()
        command = _make_command()

        state, completed = handler.run_verification(command, [])

        assert state.status == EnumDodVerifyStatus.SKIPPED
        assert state.total_checks == 0
        assert completed.status == EnumDodVerifyStatus.SKIPPED

    async def test_mixed_statuses(self, event_bus: EventBusInmemory) -> None:
        """Mix of verified, failed, and skipped checks."""
        handler = HandlerDodVerify()
        command = _make_command()
        checks = [
            _check("dod-001", "Tests pass", EnumEvidenceCheckStatus.VERIFIED),
            _check("dod-002", "Config", EnumEvidenceCheckStatus.FAILED, "missing"),
            _check("dod-003", "API health", EnumEvidenceCheckStatus.SKIPPED),
        ]

        state, _completed = handler.run_verification(command, checks)

        assert state.status == EnumDodVerifyStatus.FAILED
        assert state.verified_count == 1
        assert state.failed_count == 1
        assert state.skipped_count == 1
        assert state.total_checks == 3

    async def test_dry_run_propagated(self, event_bus: EventBusInmemory) -> None:
        """dry_run flag propagates through state."""
        handler = HandlerDodVerify()
        command = _make_command(dry_run=True)

        state, _completed = handler.run_verification(command)

        assert state.dry_run is True

    async def test_event_bus_wiring(self, event_bus: EventBusInmemory) -> None:
        """Handler events can be wired through EventBusInmemory."""
        handler = HandlerDodVerify()
        completed_events: list[dict[str, object]] = []

        async def on_command(message: object) -> None:
            value = getattr(message, "value", None)
            assert isinstance(value, (str, bytes, bytearray))
            payload = json.loads(value)
            command = ModelDodVerifyStartCommand(
                correlation_id=payload["correlation_id"],
                ticket_id=payload["ticket_id"],
                dry_run=payload.get("dry_run", False),
                requested_at=datetime.now(tz=UTC),
            )
            checks = [
                ModelEvidenceCheckResult(
                    evidence_id="dod-001",
                    description="Tests pass",
                    status=EnumEvidenceCheckStatus.VERIFIED,
                )
            ]
            _state, completed = handler.run_verification(command, checks)
            completed_payload = completed.model_dump(mode="json")
            completed_events.append(completed_payload)
            await event_bus.publish(
                COMPLETED_TOPIC,
                key=None,
                value=json.dumps(completed_payload).encode(),
            )

        await event_bus.start()
        await event_bus.subscribe(
            CMD_TOPIC, on_message=on_command, group_id="test-dod-verify"
        )

        cmd_payload = json.dumps(
            {"correlation_id": str(uuid4()), "ticket_id": "OMN-1234"}
        ).encode()
        await event_bus.publish(CMD_TOPIC, key=None, value=cmd_payload)

        assert len(completed_events) == 1
        assert completed_events[0]["status"] == "verified"
        assert completed_events[0]["ticket_id"] == "OMN-1234"

        await event_bus.close()

    async def test_serialization(self, event_bus: EventBusInmemory) -> None:
        """Completed events serialize to valid JSON bytes."""
        handler = HandlerDodVerify()
        command = _make_command()
        checks = [
            _check("dod-001", "Tests pass", EnumEvidenceCheckStatus.VERIFIED),
        ]
        _, completed = handler.run_verification(command, checks)

        serialized = handler.serialize_completed(completed)
        deserialized = json.loads(serialized)
        assert deserialized["status"] == "verified"
        assert deserialized["ticket_id"] == "OMN-9999"
        assert len(deserialized["checks"]) == 1

    async def test_all_skipped_is_skipped(self, event_bus: EventBusInmemory) -> None:
        """All checks skipped -> overall SKIPPED (not VERIFIED)."""
        handler = HandlerDodVerify()
        command = _make_command()
        checks = [
            _check("dod-001", "API health", EnumEvidenceCheckStatus.SKIPPED),
            _check("dod-002", "Endpoint check", EnumEvidenceCheckStatus.SKIPPED),
        ]

        state, _completed = handler.run_verification(command, checks)

        # All checks skipped -> overall SKIPPED (not VERIFIED — nothing was verified)
        assert state.status == EnumDodVerifyStatus.SKIPPED
        assert state.skipped_count == 2
        assert state.failed_count == 0


@pytest.mark.unit
def test_completion_reader_accepts_both_wire_versions() -> None:
    """Decode a marked result independently of the producer's rollout."""
    from omnimarket.models.model_dod_verify_completed_event import (
        ModelDodVerifyCompletedEvent,
    )
    from omnimarket.models.model_dod_verify_state import ModelDodVerifyState

    handler = HandlerDodVerify()
    state, event = handler.run_verification(
        _make_command(),
        [_check("dod-001", "Tests pass", EnumEvidenceCheckStatus.VERIFIED)],
    )
    for wire in (state.model_dump_json(), event.model_dump_json()):
        plain = json.loads(wire)
        assert "merged_pr_number" not in plain
        assert ModelDodVerifyState.model_validate_json(wire).merged_pr_number is None
        assert (
            ModelDodVerifyCompletedEvent.model_validate_json(wire).merged_pr_number
            is None
        )
        marked = json.dumps({**plain, "merged_pr_number": 71})
        upgraded = ModelDodVerifyState.model_validate_json(marked)
        assert upgraded.merged_pr_number == 71
        assert (
            ModelDodVerifyCompletedEvent.model_validate_json(marked).merged_pr_number
            == 71
        )
        assert handler.make_completed_event(upgraded).merged_pr_number == 71


_MERGE_SHA = "a" * 40
_MERGE_REPO = "OmniNode-ai/omnimarket"


class _MergeVerifier:
    """Answers the on-merge start command with a state the case controls."""

    def __init__(self, **overrides: object) -> None:
        self._overrides = overrides

    def handle(self, payload: ModelDodVerifyStartCommand) -> ModelDodVerifyState:
        from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource

        now = datetime.now(tz=UTC)
        fields: dict[str, object] = {
            "correlation_id": payload.correlation_id,
            "ticket_id": payload.ticket_id,
            "status": EnumDodVerifyStatus.VERIFIED,
            "contract_source": EnumDodContractSource.PRODUCT_REPOSITORY,
            "contract_repository": _MERGE_REPO,
            "contract_commit_sha": _MERGE_SHA,
            "started_at": now,
            "completed_at": now,
        }
        fields.update(self._overrides)
        return ModelDodVerifyState.model_validate(fields)


def _merged_pr_number(event_id: str | None = None, **overrides: object) -> int | None:
    from omnimarket.events.github import ModelPrMergedEvent, pr_merged_event_id
    from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify_on_merge import (
        HandlerDodVerifyOnMerge,
    )

    merged = ModelPrMergedEvent(
        event_id=event_id or str(pr_merged_event_id(_MERGE_REPO, 71, _MERGE_SHA)),
        repo=_MERGE_REPO,
        branch="dev",
        pr_number=71,
        ticket="OMN-28177",
        merged_at="2021-01-01T00:00:00Z",
    )
    state = HandlerDodVerifyOnMerge(verifier=_MergeVerifier(**overrides)).handle(merged)
    assert state is not None
    return state.merged_pr_number


@pytest.mark.unit
def test_fresh_verification_of_the_merge_commit_carries_the_merge_number() -> None:
    assert _merged_pr_number() == 71


@pytest.mark.unit
@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"contract_commit_sha": "b" * 40}, id="stale-checkout"),
        pytest.param({"contract_commit_sha": None}, id="no-revision"),
        pytest.param({"contract_repository": "OmniNode-ai/other"}, id="other-repo"),
        pytest.param({"contract_source": None}, id="no-product-subject"),
        pytest.param({"status": EnumDodVerifyStatus.FAILED}, id="not-verified"),
        pytest.param({"dry_run": True}, id="dry-run"),
        pytest.param({"correlation_id": uuid4()}, id="another-run"),
        pytest.param(
            {
                "started_at": datetime(2020, 1, 1, tzinfo=UTC),
                "completed_at": datetime(2020, 1, 1, tzinfo=UTC),
            },
            id="cached-earlier-result",
        ),
    ],
)
def test_merge_number_is_withheld_without_exact_fresh_provenance(
    overrides: dict[str, object],
) -> None:
    assert _merged_pr_number(**overrides) is None
    # A number the result already carried is dropped, never passed through.
    assert _merged_pr_number(merged_pr_number=9, **overrides) is None


@pytest.mark.unit
def test_unrelated_merge_event_supplies_no_merge_number() -> None:
    from omnimarket.events.github import pr_merged_event_id

    assert _merged_pr_number(str(uuid4())) is None
    assert (
        _merged_pr_number(str(pr_merged_event_id(_MERGE_REPO, 72, _MERGE_SHA))) is None
    )
