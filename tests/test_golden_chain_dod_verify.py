"""Golden chain tests for node_dod_verify.

Verifies the compute node: start command -> evidence checks -> completion event,
various check outcomes, and EventBusInmemory wiring.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.events.github import ModelPrMergedEvent, pr_merged_event_id
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify_on_merge import (
    HandlerDodVerifyOnMerge,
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
from omnimarket.nodes.node_dod_verify.services import covered_verdicts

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


REPO = "OmniNode-ai/omnimarket"
TICKET = "OMN-28177"
SHA = "a" * 40


def _merge(sha: str = SHA) -> ModelPrMergedEvent:
    return ModelPrMergedEvent(
        repo=REPO,
        ticket=TICKET,
        branch="dev",
        pr_number=71,
        event_id=str(pr_merged_event_id(REPO, 71, sha)),
        merged_at="2026-12-21T10:00:00Z",
    )


class _Verifier:
    def __init__(self, **changes: object) -> None:
        self.changes = changes
        self.calls = 0

    def handle(self, payload: ModelDodVerifyStartCommand) -> ModelDodVerifyState:
        reused = covered_verdicts.covering_verdict(payload)
        if reused is not None:
            return reused[0]
        self.calls += 1
        state = ModelDodVerifyState.model_validate(
            {
                "ticket_id": payload.ticket_id,
                "correlation_id": payload.correlation_id,
                "started_at": "2026-12-21T10:01:00Z",
                "completed_at": "2026-12-21T10:02:00Z",
                "status": "verified",
                "contract_source": "product_repository",
                "contract_repository": REPO,
                "contract_commit_sha": SHA,
                "contract_repo_path": f"contracts/{TICKET}.yaml",
                "total_checks": 1,
                "verified_count": 1,
                "behavior_proving_count": 1,
                "checks": [
                    {
                        "evidence_id": "check-1",
                        "description": "covered behavior",
                        "status": "verified",
                        "proof_class": "behavior",
                        "binds_ac": ["AC1"],
                    }
                ],
                **self.changes,
            }
        )
        covered_verdicts.keep(payload, state)
        return state


def _terminal(verifier: _Verifier, sha: str = SHA) -> ModelDodVerifyState:
    result = HandlerDodVerifyOnMerge(verifier=verifier).handle(_merge(sha))
    assert result is not None
    return ModelDodVerifyState.model_validate_json(result.model_dump_json())


@pytest.mark.unit
def test_provenance_bound_to_actual_postmerge_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(covered_verdicts, "_KEPT", {})
    monkeypatch.setattr(covered_verdicts, "covered_window_s", lambda: None)
    assert _terminal(_Verifier()).model_dump()["merged_pr_number"] == 71
    changes: Mapping[str, object]
    for changes in (
        {"contract_repository": "OmniNode-ai/other"},
        {"ticket_id": "OMN-2"},
        {"contract_repo_path": "contracts/OMN-2.yaml"},
        {"correlation_id": uuid4()},
        {"contract_source": None},
        {"dry_run": True},
        {"status": "failed"},
        {"started_at": "2026-12-21T09:00:00Z"},
        {"started_at": "2026-12-21T10:02:00Z"},
    ):
        assert "merged_pr_number" not in _terminal(_Verifier(**changes)).model_dump()
    assert "merged_pr_number" not in _terminal(_Verifier(), "b" * 40).model_dump()


@pytest.mark.unit
def test_merge_does_not_relabel_premerge_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(covered_verdicts, "_KEPT", {})
    monkeypatch.setattr(covered_verdicts, "covered_window_s", lambda: 120)
    verifier = _Verifier()
    ordinary = ModelDodVerifyStartCommand.model_validate(
        {
            "ticket_id": TICKET,
            "execution_audience": "hosted",
        }
    )
    verifier.handle(ordinary)
    first = _terminal(verifier)
    assert verifier.calls == 2
    assert first == _terminal(verifier)
    assert verifier.calls == 2
    verifier.changes = {"contract_commit_sha": "b" * 40}
    assert _terminal(verifier, "b" * 40).contract_commit_sha == "b" * 40
    assert verifier.calls == 3
    assert "merged_pr_number" not in verifier.handle(ordinary).model_dump()
    assert verifier.calls == 3


@pytest.mark.unit
def test_merge_stale_checkout_is_not_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(covered_verdicts, "_KEPT", {})
    monkeypatch.setattr(covered_verdicts, "covered_window_s", lambda: 120)
    verifier = _Verifier(contract_commit_sha="b" * 40)
    assert _terminal(verifier).merged_pr_number is None
    verifier.changes.clear()
    assert _terminal(verifier).merged_pr_number == 71
    assert verifier.calls == 2


@pytest.mark.unit
def test_merge_completion_strict_consumers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(covered_verdicts, "_KEPT", {})
    monkeypatch.setattr(covered_verdicts, "covered_window_s", lambda: None)
    from omnimarket.models.model_dod_verify_completed_event import (
        ModelDodVerifyCompletedEvent,
    )

    marked = _terminal(_Verifier())
    event = ModelDodVerifyCompletedEvent.model_validate_json(marked.model_dump_json())
    assert event.merged_pr_number == 71
    published = HandlerDodVerify().make_completed_event(marked)
    assert published.merged_pr_number == event.merged_pr_number
    assert (
        ModelDodVerifyState.model_validate_json(
            published.model_dump_json()
        ).merged_pr_number
        == 71
    )
    plain = _terminal(_Verifier(contract_commit_sha="f" * 40))
    assert "merged_pr_number" not in plain.model_dump(mode="json")
    assert "merged_pr_number" not in HandlerDodVerify().make_completed_event(
        plain
    ).model_dump(mode="json")

    assert (
        ModelDodVerifyCompletedEvent.model_validate_json(
            plain.model_dump_json()
        ).merged_pr_number
        is None
    )


@pytest.mark.unit
def test_merge_redelivery_rechecks_event_and_clears_unrelated_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(covered_verdicts, "_KEPT", {})
    monkeypatch.setattr(covered_verdicts, "covered_window_s", lambda: 120)
    verifier = _Verifier()
    assert _terminal(verifier).merged_pr_number == 71
    verifier.changes = {"merged_pr_number": 71}
    changed = _merge().model_copy(update={"pr_number": 72})
    result = HandlerDodVerifyOnMerge(verifier=verifier).handle(changed)
    assert verifier.calls == 2
    assert result is not None
    assert "merged_pr_number" not in result.model_dump(mode="json")


@pytest.mark.unit
def test_completion_reader_accepts_both_wire_versions() -> None:
    """Decode a marked result independently of the producer's rollout."""
    from omnimarket.models.model_dod_verify_completed_event import (
        ModelDodVerifyCompletedEvent,
    )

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
