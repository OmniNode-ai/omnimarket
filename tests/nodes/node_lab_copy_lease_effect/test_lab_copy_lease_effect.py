# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab test copy is switched off only when its lease expired, it is unheld and it is unused."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.nodes.node_lab_copy_lease_effect.handlers.handler_lab_copy_lease import (
    HandlerLabCopyLease,
)
from omnimarket.nodes.node_lab_copy_lease_effect.handlers.kube_api import (
    KubeUnreadableError,
)
from omnimarket.nodes.node_lab_copy_lease_effect.models import (
    EnumLabCopyAction,
    ModelLabCopyLeaseRequest,
    ModelLabCopyLeaseSettings,
)
from omnimarket.nodes.node_lab_copy_lease_effect.overlay import (
    contract_defaults,
    load_settings,
)

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
NS = "copy-example"
LEASE_HOLDER = "onex.ai/lease-holder"
LEASE_RENEWED = "onex.ai/lease-renewed-at"
LEASE_RESTORE = "onex.ai/lease-restore"
LEASE_SCALED = "onex.ai/lease-scaled-at"


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _workload(
    name: str,
    replicas: int = 1,
    *,
    volumes: list[dict[str, Any]] | None = None,
    pod: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spec: dict[str, Any] = {"containers": [{"name": name}], "volumes": volumes or []}
    spec.update(pod or {})
    return {
        "metadata": {"name": name},
        "spec": {"replicas": replicas, "template": {"spec": spec}},
    }


class FakeKube:
    """A cluster of one copy, recording every write."""

    def __init__(self, annotations: dict[str, str] | None = None) -> None:
        old = _iso(NOW - timedelta(days=3))
        self.annotations = (
            {LEASE_HOLDER: "lane-a", LEASE_RENEWED: _iso(NOW - timedelta(days=2))}
            if annotations is None
            else annotations
        )
        self.old = old
        self.deployments = [
            _workload("omninode-runtime", volumes=[{"name": "tmp", "emptyDir": {}}]),
            _workload("onex-api"),
            _workload(
                "copy-postgres",
                volumes=[
                    {"name": "data", "persistentVolumeClaim": {"claimName": "pg"}}
                ],
            ),
            _workload("copy-redpanda", volumes=[{"name": "data", "emptyDir": {}}]),
        ]
        self.statefulsets = [_workload("tier-temporal")]
        self.cronjobs: list[dict[str, Any]] = [
            {"metadata": {"name": "nightly"}, "spec": {"suspend": False}},
            {"metadata": {"name": "already-off"}, "spec": {"suspend": True}},
        ]
        self.volume: dict[str, Any] = {
            "spec": {
                "hostPath": {"path": "/x"},
                "nodeAffinity": {"required": {"nodeSelectorTerms": [{}]}},
            }
        }
        self.logs: dict[str, str] = {}
        self.jobs: list[dict[str, Any]] = []
        self.replicasets: list[dict[str, Any]] = [
            {"metadata": {"name": "r", "creationTimestamp": old}}
        ]
        self.writes: list[tuple[str, ...]] = []
        self.broken: set[str] = set()

    def namespaces(self) -> list[dict[str, Any]]:
        return [
            {
                "metadata": {
                    "name": name,
                    "creationTimestamp": self.old,
                    "annotations": dict(self.annotations) if name == NS else {},
                }
            }
            for name in (NS, "fixed-area", "other-area")
        ]

    def items(self, namespace: str, plural: str) -> list[dict[str, Any]]:
        if plural in self.broken:
            raise KubeUnreadableError(plural)
        return {
            "deployments": self.deployments,
            "statefulsets": self.statefulsets,
            "cronjobs": self.cronjobs,
            "jobs": self.jobs,
            "replicasets": self.replicasets,
            "persistentvolumeclaims": [
                {"metadata": {"name": "pg"}, "spec": {"volumeName": "pv-pg"}}
            ],
        }[plural]

    def persistent_volume(self, name: str) -> dict[str, Any]:
        return self.volume

    def deployment_log(
        self, namespace: str, deployment: str, since_seconds: int
    ) -> str:
        if "logs" in self.broken:
            raise KubeUnreadableError("logs")
        return self.logs.get(deployment, "")

    def scale(self, namespace: str, plural: str, name: str, replicas: int) -> None:
        self.writes.append(("scale", namespace, plural, name, str(replicas)))

    def suspend(self, namespace: str, name: str, suspended: bool) -> None:
        self.writes.append(("suspend", namespace, name, str(suspended)))

    def annotate(self, namespace: str, values: dict[str, str | None]) -> None:
        self.writes.append(("annotate", namespace, json.dumps(values, sort_keys=True)))


def _rows(*extra: str) -> Any:
    def source(since: datetime, kinds: Sequence[str]) -> Sequence[str]:
        claim = f"{_iso(NOW - timedelta(days=5))} | CLAIM | lane=other | scope=x"
        return [
            r
            for r in (claim, *extra)
            if r.split(" | ")[0] >= _iso(since)
            and (not kinds or r.split(" | ")[1] in kinds)
        ]

    return source


def _unread(since: datetime, kinds: Sequence[str]) -> Sequence[str]:
    raise LedgerRowsUnreadableError("not-moved")


def _empty(since: datetime, kinds: Sequence[str]) -> Sequence[str]:
    return []


def _run(
    kube: FakeKube,
    rows: Any = None,
    *,
    execute: bool = True,
    settings: ModelLabCopyLeaseSettings | None = None,
    **request: Any,
) -> Any:
    handler = HandlerLabCopyLease(
        kube=kube,
        rows=rows or _rows(),
        settings=settings or load_settings({}, explicit={}),
        clock=lambda: NOW,
    )
    return handler.handle(ModelLabCopyLeaseRequest(execute=execute, **request))


def _only(result: Any) -> Any:
    assert [c.namespace for c in result.copies] == [NS]
    return result.copies[0]


@pytest.mark.unit
def test_expired_unheld_unused_copy_is_scaled_to_zero_and_nothing_is_deleted() -> None:
    kube = FakeKube()
    copy = _only(_run(kube))
    assert copy.action is EnumLabCopyAction.SCALE_TO_ZERO
    assert copy.applied is True
    scaled = {w[3] for w in kube.writes if w[0] == "scale"}
    # The broker's records sit in an emptyDir: scaling it to zero would drop them.
    assert scaled == {
        "omninode-runtime",
        "onex-api",
        "copy-postgres",
        "tier-temporal",
    }
    assert {w[4] for w in kube.writes if w[0] == "scale"} == {"0"}
    assert [w[2:] for w in kube.writes if w[0] == "suspend"] == [("nightly", "True")]
    # The undo record is written before anything is switched off.
    assert kube.writes[0][0] == "annotate"
    record = json.loads(json.loads(kube.writes[0][2])[LEASE_RESTORE])
    assert record == {
        "cronjobs/nightly": 0,
        "deployments/omninode-runtime": 1,
        "deployments/onex-api": 1,
        "deployments/copy-postgres": 1,
        "statefulsets/tier-temporal": 1,
    }


@pytest.mark.unit
def test_dry_run_reports_and_writes_nothing() -> None:
    kube = FakeKube()
    copy = _only(_run(kube, execute=False))
    assert copy.action is EnumLabCopyAction.SCALE_TO_ZERO
    assert copy.applied is False
    assert kube.writes == []


@pytest.mark.unit
def test_a_namespace_with_no_lease_is_not_touched() -> None:
    kube = FakeKube(annotations={})
    assert _run(kube).copies == ()
    assert kube.writes == []


@pytest.mark.unit
def test_a_lease_with_no_readable_time_is_left_alone() -> None:
    kube = FakeKube({LEASE_HOLDER: "a", LEASE_RENEWED: "soon"})
    assert _only(_run(kube)).action is EnumLabCopyAction.UNLEASED
    assert kube.writes == []


@pytest.mark.unit
def test_live_lease_is_left_alone_and_the_ttl_is_a_setting() -> None:
    kube = FakeKube({LEASE_HOLDER: "a", LEASE_RENEWED: _iso(NOW - timedelta(hours=2))})
    assert _only(_run(kube)).action is EnumLabCopyAction.LEASE_LIVE
    assert kube.writes == []
    short = load_settings({}, explicit={"lease_ttl_seconds": 60})
    assert _only(_run(kube, settings=short)).action is EnumLabCopyAction.SCALE_TO_ZERO


@pytest.mark.unit
@pytest.mark.parametrize(
    "hold",
    [
        f"| HOLD | lane=a | id=x | surface={NS} | until=2026-01-11T00:00:00Z",
        f"| HOLD | lane=a | surface={NS}",
        f"| HOLD | lane=a | surface={NS} | until=soon",
        "| HOLD | lane=a | surface=lab-cluster-k3s | until=2026-01-10T13:00:00Z",
        f"| HOLD | lane=a | surface=other | {NS} is mine",
    ],
)
def test_held_copy_is_left_alone(hold: str) -> None:
    kube = FakeKube()
    row = f"{_iso(NOW - timedelta(hours=5))} {hold}"
    assert _only(_run(kube, _rows(row))).action is EnumLabCopyAction.HELD
    assert kube.writes == []


@pytest.mark.unit
def test_released_or_lapsed_hold_does_not_hold() -> None:
    at = NOW - timedelta(hours=5)
    hold_id = f"{_iso(at)}-a"
    released = _rows(
        f"{_iso(at)} | HOLD | lane=a | id={hold_id} | surface={NS}",
        f"{_iso(at + timedelta(hours=1))} | RELEASE | lane=a | re={hold_id}",
        f"{_iso(at)} | HOLD | lane=b | surface={NS} | until=2026-01-10T11:00:00Z",
        f"{_iso(at)} | HOLD | lane=c | surface={NS}-2 | until=2026-01-11T00:00:00Z",
    )
    assert _only(_run(FakeKube(), released)).action is EnumLabCopyAction.SCALE_TO_ZERO


@pytest.mark.unit
def test_unreadable_hold_leaves_the_copy_alone() -> None:
    for rows in (_unread, _empty):
        kube = FakeKube()
        assert _only(_run(kube, rows)).action is EnumLabCopyAction.HOLD_UNREADABLE
        assert kube.writes == []


@pytest.mark.unit
def test_recent_request_job_rollout_or_ledger_row_is_use() -> None:
    recent = _iso(NOW - timedelta(minutes=5))
    requested = FakeKube()
    requested.logs["onex-api"] = (
        f'{recent} INFO: peer:1 - "POST /v1/workflows HTTP/1.1" 200 OK'
    )
    jobbed = FakeKube()
    jobbed.jobs = [{"metadata": {"name": "probe", "creationTimestamp": recent}}]
    rolled = FakeKube()
    rolled.replicasets = [{"metadata": {"name": "r2", "creationTimestamp": recent}}]
    for kube in (requested, jobbed, rolled):
        assert _only(_run(kube)).action is EnumLabCopyAction.IN_USE
        assert kube.writes == []
    named = _rows(f"{recent} | STATUS | lane=b | testing in {NS} now")
    assert _only(_run(FakeKube(), named)).action is EnumLabCopyAction.IN_USE


@pytest.mark.unit
def test_probes_scheduled_jobs_and_its_own_rows_are_not_use() -> None:
    recent = _iso(NOW - timedelta(minutes=5))
    kube = FakeKube()
    kube.logs["onex-api"] = f'{recent} "GET /health HTTP/1.1" 200 OK'
    kube.jobs = [
        {
            "metadata": {
                "name": "nightly-1",
                "creationTimestamp": recent,
                "ownerReferences": [{"kind": "CronJob"}],
            }
        }
    ]
    own = _rows(f"{recent} | STATUS | lane=lab-copy-lease | switched off {NS}")
    assert _only(_run(kube, own)).action is EnumLabCopyAction.SCALE_TO_ZERO


@pytest.mark.unit
@pytest.mark.parametrize("broken", ["logs", "jobs", "replicasets", "deployments"])
def test_unreadable_use_leaves_the_copy_alone(broken: str) -> None:
    kube = FakeKube()
    kube.broken.add(broken)
    assert _only(_run(kube)).action is EnumLabCopyAction.USE_UNREADABLE
    assert kube.writes == []


@pytest.mark.unit
def test_copy_whose_database_has_no_node_pin_is_left_alone() -> None:
    kube = FakeKube()
    kube.volume = {"spec": {"hostPath": {"path": "/x"}}}
    assert _only(_run(kube)).action is EnumLabCopyAction.VOLUME_UNPINNED
    assert kube.writes == []
    kube.deployments[2] = _workload(
        "copy-postgres",
        volumes=[{"name": "data", "persistentVolumeClaim": {"claimName": "pg"}}],
        pod={"nodeSelector": {"kubernetes.io/hostname": "n"}},
    )
    assert _only(_run(kube)).action is EnumLabCopyAction.SCALE_TO_ZERO


def _switched_off(renewed: datetime) -> FakeKube:
    record = {"deployments/omninode-runtime": 1, "cronjobs/nightly": 0}
    kube = FakeKube(
        {
            LEASE_HOLDER: "a",
            LEASE_RENEWED: _iso(renewed),
            LEASE_SCALED: _iso(NOW - timedelta(hours=3)),
            LEASE_RESTORE: json.dumps(record),
        }
    )
    kube.deployments = [_workload("omninode-runtime", 0)]
    kube.statefulsets = []
    kube.cronjobs = [{"metadata": {"name": "nightly"}, "spec": {"suspend": True}}]
    return kube


@pytest.mark.unit
def test_switched_off_copy_stays_off() -> None:
    kube = _switched_off(NOW - timedelta(days=2))
    assert _only(_run(kube)).action is EnumLabCopyAction.ALREADY_OFF
    assert kube.writes == []


@pytest.mark.unit
def test_renewal_switches_a_copy_back_on() -> None:
    kube = _switched_off(NOW - timedelta(hours=1))
    assert _only(_run(kube)).action is EnumLabCopyAction.RESTORE
    assert ("scale", NS, "deployments", "omninode-runtime", "1") in kube.writes
    assert ("suspend", NS, "nightly", "False") in kube.writes
    cleared = json.loads(kube.writes[-1][2])
    assert cleared == {LEASE_RESTORE: None, LEASE_SCALED: None}


@pytest.mark.unit
def test_renew_stamps_holder_and_time_on_the_named_copy_only() -> None:
    kube = FakeKube()
    _run(kube, operation="renew", namespace=NS, holder="lane-b")
    stamped = {LEASE_HOLDER: "lane-b", LEASE_RENEWED: _iso(NOW)}
    assert kube.writes == [("annotate", NS, json.dumps(stamped, sort_keys=True))]
    with pytest.raises(ValueError, match="carries no lease"):
        _run(kube, operation="renew", namespace="other-area", holder="lane-b")
    with pytest.raises(ValueError, match="holder"):
        ModelLabCopyLeaseRequest(operation="renew", namespace=NS)


@pytest.mark.unit
def test_contract_declares_the_defaults_and_the_store_overrides_one_key() -> None:
    defaults = contract_defaults()
    assert defaults["lease_ttl_seconds"] == 86400
    assert defaults["idle_window_seconds"] == 3600
    settings = load_settings({}, explicit={"lease_ttl_seconds": 7200})
    assert settings.lease_ttl_seconds == 7200
    assert settings.idle_window_seconds == 3600
