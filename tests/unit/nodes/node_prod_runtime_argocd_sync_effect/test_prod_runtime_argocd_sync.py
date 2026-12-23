# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gated Argo CD sync of production's runtime application (OMN-20068).

Production's runtime is an Argo CD application with no automatic sync, built
from the infrastructure repository's deploy branch. Until this node nothing
synced it through the production gate, so the only way to move it was a
hand-run sync that ran none of the gate's checks. These tests pin the gated path:

  1. the grant gate runs FIRST, waived only on a confirmed-UNHEALTHY probe;
  2. then the stability-proven digest (the staging-green bar bound to it);
  3. then the change-control receipt (the deploy branch pins exactly the granted
     digest and got there through an independently approved hotfix pull request);
  4. then the rollback target (live digest and candidate both pinned-* tagged);
  5. then the Application (tracks the deploy branch at the runtime path, idle);
  6. and only then the sync, followed by a readback.

Checks 2 to 5 stay enforced on confirmed-UNHEALTHY prod (CLAUDE.md rule 2a).
Every refusal syncs NOTHING: the fake Application records each call, and a
refused run must leave it empty.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.adapters import (
    StagingGreenFile,
    TreeCheckout,
    read_sync_state,
)
from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.handlers import (
    EXIT_BLOCKED,
    EXIT_SYNC_FAILED,
    EXIT_SYNCED,
    EXIT_USAGE,
    HandlerProdRuntimeArgocdSync,
)
from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.models import (
    EnumGateCheck,
    EnumProdHealth,
    EnumSyncOutcome,
    ModelCheckoutFacts,
    ModelMainMergeReceipt,
    ModelProdRuntimeSyncRequest,
    ModelProdRuntimeSyncResult,
    ModelStagingGreenReport,
    ModelSyncTarget,
    ModelSyncWait,
)
from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.protocols import (
    FactUnavailableError,
)
from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.runtime_prod_runtime_argocd_sync import (
    build_parser,
)

pytestmark = pytest.mark.unit

_NODE_DIR = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_prod_runtime_argocd_sync_effect"
)
_REGISTRY = "registry.example.test"
_RUNTIME_REPO = f"{_REGISTRY}/runtime"
_CANDIDATE = "sha256:" + "b6a4e169" * 8
_LIVE = "sha256:" + "8e596e95" * 8
_OTHER = "sha256:" + "0" * 64
_REVISION = "a" * 40
_DISPATCHER = "release-requester"
_APPROVER = "security-approver"
_NOW = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)
_TARGET = ModelSyncTarget(
    application="runtime-app",
    application_namespace="argocd",
    source_repository="example-org/infra",
    source_repo_url="https://git.example.test/example-org/infra.git",
    source_path="deploy/prod/apps/runtime",
    source_revision="main",
    destination_namespace="prod",
    runtime_deployment="runtime",
    runtime_repository_suffix="/runtime",
    grant_repository="example-org/infra",
    grant_path="grants/prod_promotion_grants.yaml",
    grant_ref="main",
    common_kustomization="deploy/prod/apps/common/kustomization.yaml",
    runtime_kustomization="deploy/prod/apps/runtime/kustomization.yaml",
    seed_job="seed-clients",
    bar_engine="scripts/evaluate_staging_green_bar.py",
    github_api_url="https://api.example.test",
    command_timeout_seconds=5,
    sync_timeout_seconds=30,
    poll_seconds=1,
)


# --------------------------------------------------------------------------
# Fakes: one per effect, each recording its calls.
# --------------------------------------------------------------------------


def _grant(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "grant_id": "grant-11111111-1111-1111-1111-111111111111",
        "runtime_lane": "prod",
        "image_digest": _CANDIDATE,
        "promotion_batch_id": "batch-22222222-2222-2222-2222-222222222222",
        "approved_by": _APPROVER,
        "expires_at": "2026-12-18T23:59:00Z",
        "created_at": "2026-12-18T06:00:00Z",
        "reason": "OMN-26044 OpenRouter delegation launch",
    }
    entry.update(overrides)
    return entry


class _Clock:
    def now(self) -> datetime:
        return _NOW


class _Probe:
    def __init__(self, status: EnumProdHealth = EnumProdHealth.HEALTHY) -> None:
        self.status = status

    def probe(self) -> EnumProdHealth:
        return self.status


class _Grants:
    def __init__(self, *entries: dict[str, object], fail: bool = False) -> None:
        self._raw = yaml.safe_dump({"entries": list(entries)}).encode("utf-8")
        self._fail = fail
        self.calls = 0

    def fetch(self) -> bytes:
        self.calls += 1
        if self._fail:
            raise FactUnavailableError("anchor read timed out")
        return self._raw


class _StagingGreen:
    def __init__(self, report: ModelStagingGreenReport | None) -> None:
        self._report = report

    def report(self) -> ModelStagingGreenReport | None:
        return self._report


def _green(**overrides: Any) -> ModelStagingGreenReport:
    fields: dict[str, Any] = {
        "bar_revision": "r10",
        "verdict": "GREEN",
        "subject_digests": {"runtime": _CANDIDATE},
        "collected_at": (_NOW - timedelta(hours=1)).isoformat(),
    }
    fields.update(overrides)
    return ModelStagingGreenReport(**fields)


class _Checkout:
    def __init__(self, **overrides: Any) -> None:
        fields: dict[str, Any] = {
            "revision": _REVISION,
            "common_runtime_digest": _CANDIDATE,
            "seed_job_runtime_digest": _CANDIDATE,
            "bar_revision": "r10",
        }
        fields.update(overrides)
        self._facts = ModelCheckoutFacts(**fields)
        self.calls = 0

    def facts(self) -> ModelCheckoutFacts:
        self.calls += 1
        return self._facts


def _receipt(**overrides: Any) -> ModelMainMergeReceipt:
    fields: dict[str, Any] = {
        "number": 2460,
        "base": "main",
        "merged": True,
        "author": "pin-author",
        "body": "Evidence-Ticket: OMN-26044\nbackmerge: #2459\n",
        "approvers": (_APPROVER,),
    }
    fields.update(overrides)
    return ModelMainMergeReceipt(**fields)


class _Receipts:
    def __init__(
        self, receipt: ModelMainMergeReceipt | None = None, *, fail: bool = False
    ) -> None:
        self._receipt = receipt if receipt is not None else _receipt()
        self._fail = fail
        self.calls: list[str] = []

    def read(self, revision: str) -> ModelMainMergeReceipt:
        self.calls.append(revision)
        if self._fail:
            raise FactUnavailableError("GitHub API returned 502")
        return self._receipt


class _Live:
    def __init__(
        self,
        image: str | None = f"{_RUNTIME_REPO}@{_LIVE}",
        pods_after: Sequence[str] | None = (
            f"{_RUNTIME_REPO}@{_CANDIDATE}",
            f"{_RUNTIME_REPO}@{_CANDIDATE}",
        ),
    ) -> None:
        self.image = image
        self.pods_after = pods_after
        self.calls = 0

    def live_runtime_image(self) -> str | None:
        self.calls += 1
        return self.image

    def runtime_pod_images(self) -> Sequence[str] | None:
        return self.pods_after


_PINNED: dict[str, Sequence[str] | None] = {
    _LIVE: ["pinned-rollback"],
    _CANDIDATE: ["candidate-b6a4e169", "pinned-candidate"],
}


class _Tags:
    def __init__(self, tags: Mapping[str, Sequence[str] | None] = _PINNED) -> None:
        self._tags = dict(tags)
        self.calls: list[str] = []

    def tags(self, repository: str, digest: str) -> Sequence[str] | None:
        self.calls.append(digest)
        return self._tags.get(digest, ())


def _application(phase: str = "Succeeded", **source_overrides: str) -> dict[str, Any]:
    source = {
        "repoURL": "https://git.example.test/example-org/infra.git",
        "targetRevision": "main",
        "path": "deploy/prod/apps/runtime",
    }
    source.update(source_overrides)
    return {
        "metadata": {"name": "runtime-app", "namespace": "argocd"},
        "spec": {
            "project": "production",
            "source": source,
            "destination": {
                "server": "https://kubernetes.default.svc",
                "namespace": "prod",
            },
        },
        "status": {"sync": {"status": "OutOfSync"}, "operationState": {"phase": phase}},
    }


class _Argo:
    def __init__(
        self,
        application: Mapping[str, Any] | None,
        *,
        sync_ok: bool = True,
        wait_ok: bool | ModelSyncWait = True,
    ) -> None:
        self.application = application
        self.sync_ok = sync_ok
        self.wait_ok: bool | ModelSyncWait = wait_ok
        self.reads = 0
        self.syncs: list[tuple[str, str]] = []
        self.waits: list[str] = []

    def read_application(self) -> Mapping[str, Any] | None:
        self.reads += 1
        return self.application

    def start_sync(self, revision: str, initiated_by: str) -> bool:
        self.syncs.append((revision, initiated_by))
        return self.sync_ok

    def wait_synced(self, revision: str, timeout_seconds: int) -> ModelSyncWait:
        self.waits.append(revision)
        if isinstance(self.wait_ok, ModelSyncWait):
            return self.wait_ok
        return ModelSyncWait(
            settled=bool(self.wait_ok),
            phase="Succeeded" if self.wait_ok else "Running",
            sync_status="Synced" if self.wait_ok else "OutOfSync",
            health_status="Healthy",
            synced_revision=revision if self.wait_ok else None,
        )


class _World:
    """One dispatch: every effect it would touch, all fake, all recorded."""

    def __init__(self) -> None:
        self.probe = _Probe()
        self.grants = _Grants(_grant())
        self.staging_green = _StagingGreen(_green())
        self.checkout = _Checkout()
        self.receipts = _Receipts()
        self.live = _Live()
        self.tags = _Tags()
        self.argo = _Argo(_application())
        self.digest = _CANDIDATE
        self.requested_by = _DISPATCHER
        self.target = _TARGET

    def run(self) -> ModelProdRuntimeSyncResult:
        handler = HandlerProdRuntimeArgocdSync(
            clock=_Clock(),
            health=self.probe,
            grants=self.grants,
            staging_green=self.staging_green,
            checkout=self.checkout,
            receipts=self.receipts,
            live=self.live,
            image_tags=self.tags,
            argo=self.argo,
        )
        return handler.handle(
            ModelProdRuntimeSyncRequest(
                target_digest=self.digest,
                requested_by=self.requested_by,
                initiated_by=f"deploy-prod:{self.requested_by}:run-1",
                target=self.target,
            )
        )

    def refused(self) -> ModelProdRuntimeSyncResult:
        """Run, and assert the refusal synced nothing."""
        result = self.run()
        assert result.exit_code == EXIT_BLOCKED, result
        assert result.outcome is EnumSyncOutcome.BLOCKED
        assert not result.mutation_started
        assert self.argo.syncs == [], (
            f"a refused gate started a sync: {self.argo.syncs}"
        )
        assert self.argo.waits == []
        return result


@pytest.fixture
def world() -> _World:
    return _World()


def _failed(result: ModelProdRuntimeSyncResult) -> EnumGateCheck:
    return next(check.check for check in result.checks if not check.passed)


# --------------------------------------------------------------------------
# The one path that syncs
# --------------------------------------------------------------------------


def test_every_check_satisfied_syncs_the_checked_out_main_commit(world: _World) -> None:
    result = world.run()
    assert result.exit_code == EXIT_SYNCED
    assert result.outcome is EnumSyncOutcome.SYNCED
    assert world.argo.syncs == [(_REVISION, f"deploy-prod:{_DISPATCHER}:run-1")]
    assert world.argo.waits == [_REVISION]
    assert result.synced_revision == _REVISION
    assert result.rollback_digest == _LIVE
    assert [c.check for c in result.checks] == [
        EnumGateCheck.GRANT,
        EnumGateCheck.STABILITY,
        EnumGateCheck.RECEIPT,
        EnumGateCheck.ROLLBACK,
        EnumGateCheck.APPLICATION,
        EnumGateCheck.SYNC,
        EnumGateCheck.READBACK,
    ]


# --------------------------------------------------------------------------
# 1. The grant gate, first. Each refusal syncs nothing.
# --------------------------------------------------------------------------


def test_no_grant_refuses_and_syncs_nothing(world: _World) -> None:
    world.grants = _Grants()
    result = world.refused()
    assert _failed(result) is EnumGateCheck.GRANT
    assert "absent" in result.checks[0].detail


def test_an_expired_grant_refuses_and_syncs_nothing(world: _World) -> None:
    world.grants = _Grants(_grant(expires_at="2026-12-18T11:59:59Z"))
    assert "expired" in world.refused().checks[0].detail


def test_a_self_approved_grant_refuses_and_syncs_nothing(world: _World) -> None:
    world.grants = _Grants(_grant(approved_by=_DISPATCHER))
    assert "self_granted" in world.refused().checks[0].detail


def test_self_approval_is_matched_without_regard_to_case(world: _World) -> None:
    world.grants = _Grants(_grant(approved_by=_DISPATCHER.upper()))
    assert "self_granted" in world.refused().checks[0].detail


def test_a_grant_for_a_different_digest_refuses_and_syncs_nothing(
    world: _World,
) -> None:
    world.grants = _Grants(_grant(image_digest=_OTHER))
    assert "absent" in world.refused().checks[0].detail


def test_a_consumed_grant_refuses_and_syncs_nothing(world: _World) -> None:
    world.grants = _Grants(_grant(consumed=True))
    assert "consumed" in world.refused().checks[0].detail


def test_a_non_prod_lane_grant_refuses_and_syncs_nothing(world: _World) -> None:
    world.grants = _Grants(_grant(runtime_lane="staging"))
    assert "absent" in world.refused().checks[0].detail


def test_a_manifest_grant_does_not_authorise_an_image(world: _World) -> None:
    world.grants = _Grants(_grant(target_kind="manifest"))
    assert "absent" in world.refused().checks[0].detail


def test_a_naive_expiry_is_not_an_absolute_one(world: _World) -> None:
    world.grants = _Grants(_grant(expires_at="2026-12-18T23:59:00"))
    assert "malformed" in world.refused().checks[0].detail


def test_an_unreadable_anchor_refuses_and_syncs_nothing(world: _World) -> None:
    world.grants = _Grants(fail=True)
    assert "fetch_failed" in world.refused().checks[0].detail


def test_unknown_health_does_not_waive_a_missing_grant(world: _World) -> None:
    world.probe = _Probe(EnumProdHealth.UNKNOWN)
    world.grants = _Grants()
    world.refused()


def test_a_later_valid_grant_is_not_shadowed_by_an_expired_one(world: _World) -> None:
    world.grants = _Grants(
        _grant(grant_id="grant-old", expires_at="2026-12-17T00:00:00Z"),
        _grant(grant_id="grant-new"),
    )
    assert world.run().exit_code == EXIT_SYNCED


def test_the_grant_gate_runs_before_every_other_check(world: _World) -> None:
    """A refused grant never reaches the tree, the receipt, the registry or Argo CD."""
    world.grants = _Grants()
    world.refused()
    assert world.grants.calls == 1
    assert world.checkout.calls == 0
    assert world.receipts.calls == []
    assert world.live.calls == 0
    assert world.tags.calls == []
    assert world.argo.reads == 0


def test_confirmed_unhealthy_prod_waives_only_the_grant(world: _World) -> None:
    world.probe = _Probe(EnumProdHealth.UNHEALTHY)
    world.grants = _Grants()
    result = world.run()
    assert result.exit_code == EXIT_SYNCED
    assert "WAIVED" in result.checks[0].detail


# --------------------------------------------------------------------------
# 2. The stability-proven digest. Not waived on unhealthy prod.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "report",
    [
        None,
        _green(subject_digests={"runtime": _LIVE}),
        _green(verdict="UNPROVEN"),
        _green(bar_revision="r9"),
        _green(collected_at=(_NOW - timedelta(hours=25)).isoformat()),
        _green(collected_at=None),
    ],
    ids=["absent", "other-digest", "not-green", "old-bar", "stale", "unageable"],
)
def test_a_staging_green_report_that_does_not_prove_this_digest_refuses(
    world: _World, report: ModelStagingGreenReport | None
) -> None:
    world.staging_green = _StagingGreen(report)
    assert _failed(world.refused()) is EnumGateCheck.STABILITY


def test_unhealthy_prod_does_not_waive_the_stability_premise(world: _World) -> None:
    world.probe = _Probe(EnumProdHealth.UNHEALTHY)
    world.grants = _Grants()
    world.staging_green = _StagingGreen(None)
    assert _failed(world.refused()) is EnumGateCheck.STABILITY


# --------------------------------------------------------------------------
# 3. The change-control receipt. Not waived on unhealthy prod.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "facts",
    [
        {"common_runtime_digest": _LIVE, "seed_job_runtime_digest": _LIVE},
        {"seed_job_runtime_digest": _LIVE},
        {"common_runtime_digest": None},
        {"revision": None},
        {"revision": "main"},
    ],
    ids=[
        "pins-another-digest",
        "seed-job-disagrees",
        "no-runtime-pin",
        "unknown-commit",
        "not-a-sha",
    ],
)
def test_a_checkout_that_does_not_pin_the_granted_digest_refuses(
    world: _World, facts: dict[str, Any]
) -> None:
    world.checkout = _Checkout(**facts)
    assert _failed(world.refused()) is EnumGateCheck.RECEIPT


def test_an_unreadable_receipt_refuses_and_syncs_nothing(world: _World) -> None:
    world.receipts = _Receipts(fail=True)
    assert _failed(world.refused()) is EnumGateCheck.RECEIPT


@pytest.mark.parametrize(
    "overrides",
    [
        {"approvers": ()},
        {"approvers": ("pin-author",)},
        {"approvers": (_DISPATCHER,)},
        {"merged": False},
        {"base": "dev"},
        {"body": "backmerge: #2459\n"},
        {"body": "Evidence-Ticket: OMN-26044\n"},
    ],
    ids=[
        "unapproved",
        "approved-by-its-author-only",
        "approved-by-the-dispatcher-only",
        "not-merged",
        "not-on-main",
        "no-evidence-ticket",
        "no-backmerge",
    ],
)
def test_a_commit_without_a_reviewed_main_receipt_refuses(
    world: _World, overrides: dict[str, Any]
) -> None:
    world.receipts = _Receipts(_receipt(**overrides))
    assert _failed(world.refused()) is EnumGateCheck.RECEIPT


def test_unhealthy_prod_does_not_waive_the_receipt(world: _World) -> None:
    world.probe = _Probe(EnumProdHealth.UNHEALTHY)
    world.grants = _Grants()
    world.receipts = _Receipts(_receipt(approvers=()))
    assert _failed(world.refused()) is EnumGateCheck.RECEIPT


# --------------------------------------------------------------------------
# 4. The rollback target. Not waived on unhealthy prod.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("image", "tags"),
    [
        (None, _PINNED),
        (f"{_RUNTIME_REPO}:latest", _PINNED),
        (f"{_REGISTRY}/web@{_LIVE}", _PINNED),
        (
            f"{_RUNTIME_REPO}@{_LIVE}",
            {_LIVE: ["candidate-x"], _CANDIDATE: ["pinned-p"]},
        ),
        (
            f"{_RUNTIME_REPO}@{_LIVE}",
            {_LIVE: ["pinned-l"], _CANDIDATE: ["candidate-b6a4e169"]},
        ),
        (f"{_RUNTIME_REPO}@{_LIVE}", {_LIVE: None, _CANDIDATE: None}),
    ],
    ids=[
        "unknown-live-runtime",
        "live-runs-a-tag",
        "live-image-is-not-the-runtime",
        "rollback-unprotected",
        "candidate-unprotected",
        "registry-unreadable",
    ],
)
def test_an_unknown_or_unprotected_rollback_target_refuses(
    world: _World, image: str | None, tags: Mapping[str, Sequence[str] | None]
) -> None:
    world.live = _Live(image=image)
    world.tags = _Tags(tags)
    assert _failed(world.refused()) is EnumGateCheck.ROLLBACK


def test_unhealthy_prod_does_not_waive_the_rollback_target(world: _World) -> None:
    world.probe = _Probe(EnumProdHealth.UNHEALTHY)
    world.grants = _Grants()
    world.live = _Live(image=None)
    assert _failed(world.refused()) is EnumGateCheck.ROLLBACK


# --------------------------------------------------------------------------
# 5. The Application being synced is the one the grant is about
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "application",
    [
        None,
        _application(targetRevision="dev"),
        _application(path="deploy/prod/apps/web"),
        _application(repoURL="https://git.example.test/someone-else/infra.git"),
        _application(phase="Running"),
    ],
    ids=["unreadable", "tracks-dev", "other-path", "other-repo", "operation-running"],
)
def test_an_application_that_drifted_or_is_busy_refuses(
    world: _World, application: Mapping[str, Any] | None
) -> None:
    world.argo = _Argo(application)
    assert _failed(world.refused()) is EnumGateCheck.APPLICATION


# --------------------------------------------------------------------------
# After the mutation: a failure is reported as one, never as a pass
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argo_kwargs", "pods", "check"),
    [
        ({"sync_ok": False}, None, EnumGateCheck.SYNC),
        ({"wait_ok": False}, None, EnumGateCheck.SYNC),
        (
            {},
            [f"{_RUNTIME_REPO}@{_CANDIDATE}", f"{_RUNTIME_REPO}@{_LIVE}"],
            EnumGateCheck.READBACK,
        ),
        ({}, [], EnumGateCheck.READBACK),
    ],
    ids=["did-not-start", "never-settled", "pods-on-old-digest", "no-runtime-pods"],
)
def test_a_sync_that_does_not_land_cleanly_is_a_sync_failure(
    world: _World,
    argo_kwargs: dict[str, bool],
    pods: list[str] | None,
    check: EnumGateCheck,
) -> None:
    world.argo = _Argo(_application(), **argo_kwargs)
    if pods is not None:
        world.live = _Live(pods_after=pods)
    result = world.run()
    assert result.exit_code == EXIT_SYNC_FAILED
    assert result.mutation_started
    assert result.rollback_digest == _LIVE, "the rollback target is reported on failure"
    assert _failed(result) is check


def test_a_malformed_digest_is_a_usage_error_and_reads_nothing(world: _World) -> None:
    world.digest = "b6a4e169"
    result = world.run()
    assert result.exit_code == EXIT_USAGE
    assert world.grants.calls == 0
    assert world.argo.syncs == []


def test_a_grant_read_off_the_deploy_branch_is_a_usage_error(world: _World) -> None:
    """A grant counts only on the branch production deploys from, never a dev or feature branch."""
    world.target = _TARGET.model_copy(update={"grant_ref": "dev"})
    result = world.run()
    assert result.exit_code == EXIT_USAGE
    assert world.grants.calls == 0
    assert world.argo.syncs == []


def test_a_target_whose_repo_url_names_another_repository_is_a_usage_error(
    world: _World,
) -> None:
    world.target = _TARGET.model_copy(
        update={"source_repo_url": "https://git.example.test/someone-else/infra.git"}
    )
    result = world.run()
    assert result.exit_code == EXIT_USAGE
    assert world.grants.calls == 0
    assert world.argo.syncs == []


def test_a_workload_the_tree_pins_to_its_own_digest_does_not_fail_the_readback(
    world: _World,
) -> None:
    """A writer pinned on purpose to another digest keeps it; only the replaced digest must be gone."""
    world.live = _Live(
        pods_after=[f"{_RUNTIME_REPO}@{_CANDIDATE}", f"{_RUNTIME_REPO}@{_OTHER}"]
    )
    result = world.run()
    assert result.exit_code == EXIT_SYNCED
    assert result.checks[-1].check is EnumGateCheck.READBACK
    assert result.checks[-1].passed


# --------------------------------------------------------------------------
# No argv surface asserts a fact the node resolves itself; no bus request
# --------------------------------------------------------------------------


def test_no_option_lets_a_caller_assert_health_revision_grant_or_a_bypass() -> None:
    options = {
        option for action in build_parser()._actions for option in action.option_strings
    }
    for forbidden in (
        "--health-status",
        "--health",
        "--revision",
        "--target-revision",
        "--rollback-digest",
        "--grants-file",
        "--force",
        "--skip-grant",
    ):
        assert forbidden not in options, f"{forbidden} must not exist on the sync node"


def test_the_contract_declares_no_command_topic() -> None:
    contract = yaml.safe_load((_NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    for key in ("event_bus", "handler_routing", "terminal_event"):
        assert key not in contract, (
            f"a bus message must not be able to request a prod sync ({key})"
        )
    assert set(contract.get("runtime_dispatch", {})) <= {"on_demand"}, (
        "the node is started on demand by the deploy workflow, never by a topic"
    )


def test_the_command_line_entry_is_the_nodes_runtime_module() -> None:
    """The canonical file shape ratchet (OMN-20304) refuses a command line entry that is not
    runtime_*.py beside a contract.yaml, so the entry is that module and the contract names it."""
    runtime = _NODE_DIR / "runtime_prod_runtime_argocd_sync.py"
    assert runtime.is_file()
    assert (_NODE_DIR / "contract.yaml").is_file()
    assert not (_NODE_DIR / "__main__.py").exists()
    contract = yaml.safe_load((_NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    command = contract["runtime_dispatch"]["on_demand"]["command"]
    assert (
        "python -m omnimarket.nodes.node_prod_runtime_argocd_sync_effect"
        ".runtime_prod_runtime_argocd_sync " in command
    )


# --------------------------------------------------------------------------
# The tree and report readers
# --------------------------------------------------------------------------


def _tree(root: Path, *, common: str, seed: str) -> Path:
    common_dir = root / "deploy/prod/apps/common"
    runtime_dir = root / "deploy/prod/apps/runtime"
    common_dir.mkdir(parents=True)
    runtime_dir.mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "scripts/evaluate_staging_green_bar.py").write_text(
        'BAR_REVISION = "r10"\n', encoding="utf-8"
    )
    (common_dir / "kustomization.yaml").write_text(
        yaml.safe_dump(
            {
                "images": [
                    {"name": f"{_REGISTRY}/web", "digest": _OTHER},
                    {"name": _RUNTIME_REPO, "digest": common},
                ]
            }
        ),
        encoding="utf-8",
    )
    (runtime_dir / "kustomization.yaml").write_text(
        yaml.safe_dump(
            {
                "patches": [
                    {
                        "target": {"kind": "Job", "name": "seed-clients"},
                        "patch": "- op: replace\n  path: /spec/template/spec/containers/0/image\n"
                        f"  value: {_RUNTIME_REPO}@{seed}\n",
                    },
                    {
                        "target": {"kind": "Job", "name": "seed-clients"},
                        "patch": "apiVersion: batch/v1\nkind: Job\nmetadata:\n  name: seed-clients\n",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    return root


def test_the_tree_reader_finds_both_runtime_pins_and_the_bar_revision(
    tmp_path: Path,
) -> None:
    facts = TreeCheckout(
        _tree(tmp_path, common=_CANDIDATE, seed=_LIVE), _TARGET
    ).facts()
    assert facts.common_runtime_digest == _CANDIDATE
    assert facts.seed_job_runtime_digest == _LIVE
    assert facts.bar_revision == "r10"
    assert facts.revision is None, (
        "a directory that is not a git checkout has no commit"
    )


def test_the_report_reader_treats_a_missing_or_broken_file_as_absent(
    tmp_path: Path,
) -> None:
    assert StagingGreenFile(None).report() is None
    assert StagingGreenFile(tmp_path / "missing.json").report() is None
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    assert StagingGreenFile(broken).report() is None
    good = tmp_path / "staging-green-report.json"
    good.write_text(
        json.dumps(
            {
                "bar_revision": "r10",
                "verdict": "GREEN",
                "subject_digests": {"runtime": _CANDIDATE},
            }
        ),
        encoding="utf-8",
    )
    report = StagingGreenFile(good).report()
    assert report is not None
    assert report.verdict == "GREEN"


def _status(
    *,
    phase: str = "Succeeded",
    sync_status: str = "OutOfSync",
    health: str = "Healthy",
    revision: str = "1be1ac6b",
    resources: Sequence[Mapping[str, Any]] = (),
) -> Mapping[str, Any]:
    """An application status in the shape Argo CD reports it."""
    return {
        "operationState": {"phase": phase, "syncResult": {"revision": revision}},
        "sync": {"status": sync_status, "revision": revision},
        "health": {"status": health},
        "resources": list(resources),
    }


def test_a_prune_pending_resource_does_not_hold_a_healthy_rollout_unsettled() -> None:
    """OMN-28219: production reported sync_failed on a rollout that had landed.

    Run 51344172466 synced prod-runtime in about 100 seconds and then waited the
    full 900 for an application-level ``Synced`` that two superseded
    seed-keycloak-desired-clients ConfigMaps made unreachable.
    """
    reading = read_sync_state(
        _status(
            resources=[
                {"kind": "Deployment", "name": "omninode-runtime", "status": "Synced"},
                {
                    "kind": "ConfigMap",
                    "name": "seed-keycloak-desired-clients-c9mbkd76hf",
                    "status": "OutOfSync",
                    "requiresPruning": True,
                },
                {
                    "kind": "ConfigMap",
                    "name": "seed-keycloak-desired-clients-kbhd6g4dck",
                    "status": "OutOfSync",
                    "requiresPruning": True,
                },
            ]
        ),
        "1be1ac6b",
    )
    assert reading.settled is True
    assert reading.blocking == ()
    assert reading.prunable == (
        "ConfigMap/seed-keycloak-desired-clients-c9mbkd76hf",
        "ConfigMap/seed-keycloak-desired-clients-kbhd6g4dck",
    )


@pytest.mark.parametrize(
    ("status", "expected_in_reason"),
    [
        (
            _status(
                resources=[
                    {
                        "kind": "Deployment",
                        "name": "omninode-runtime",
                        "status": "OutOfSync",
                    }
                ]
            ),
            "Deployment/omninode-runtime",
        ),
        (_status(phase="Running"), "operation phase Running"),
        (_status(health="Degraded"), "health Degraded"),
    ],
)
def test_a_real_fault_still_leaves_the_rollout_unsettled(
    status: Mapping[str, Any], expected_in_reason: str
) -> None:
    """Widening the Synced test must not admit a rollout that did not land."""
    reading = read_sync_state(status, "1be1ac6b")
    assert reading.settled is False
    assert expected_in_reason in reading.why_unsettled()


def test_a_revision_mismatch_leaves_the_rollout_unsettled() -> None:
    """A succeeded operation at another revision is not this rollout."""
    reading = read_sync_state(_status(revision="deadbeef"), "1be1ac6b")
    assert reading.settled is False


def test_the_refusal_names_the_resources_and_whether_they_prune() -> None:
    """A reader without cluster access must be able to tell the two cases apart."""
    reading = read_sync_state(
        _status(
            phase="Running",
            resources=[
                {
                    "kind": "Deployment",
                    "name": "omninode-runtime",
                    "status": "OutOfSync",
                },
                {
                    "kind": "ConfigMap",
                    "name": "seed-keycloak-desired-clients-c9mbkd76hf",
                    "status": "OutOfSync",
                    "requiresPruning": True,
                },
            ],
        ),
        "1be1ac6b",
    )
    reason = reading.why_unsettled()
    assert "out of sync: Deployment/omninode-runtime" in reason
    assert (
        "awaiting pruning (not blocking): "
        "ConfigMap/seed-keycloak-desired-clients-c9mbkd76hf" in reason
    )
