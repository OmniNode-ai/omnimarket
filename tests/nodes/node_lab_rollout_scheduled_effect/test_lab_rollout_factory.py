# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the lab-rollout factory: port binding, command shape, rollback, and credential validation."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    LabRolloutCommandError,
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
    load_lab_rollout_keys,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 15, 6, 0, tzinfo=UTC)

NEWER_TAG = "20261216T1418Z-bbbbbbbb"
OLDER_TAG = "20261215T0524Z-aaaaaaaa"

EXE_REGISTRY = "curl"
EXE_KUBECTL = "kubectl"
EXE_CHECK = "lab-check"
EXE_APPLY = "apply-lab-lane"
EXE_STATUS = "lab-status"
OPTIONAL_KEYS = {
    "retired_deployments",
    "image_factory",
    "pin_namespaces",
    "max_age_hours",
    "merged_max_age_hours",
    "runtime_merged_max_age_hours",
    "alarm_repeat_minutes",
    # Unset ends a paused roll on the next UTC day (test_busy_host_pause_omn28116).
    "max_paused_minutes",
    # Read only by the scheduled roll's gate, which the factory builds with a day record.
    "roll_window",
    "drain_log_since_seconds",
}

_KUBECONFIG_B64 = base64.b64encode(b"kubeconfig-placeholder").decode()


def tick(at: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=at,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=at,
        correlation_id=uuid4(),
        scheduler_id="runtime-fixture",
        tick_interval_ms=1000,
    )


# ---------------------------------------------------------------------------
# Fake reader
# ---------------------------------------------------------------------------


class FakeReader:
    """Dict-backed settings reader. Returns None for keys not in the dict."""

    def __init__(self, store: dict[str, str]) -> None:
        self._store = store

    def read(self, key_name: str) -> str | None:
        return self._store.get(key_name)


# ---------------------------------------------------------------------------
# Fake runner
# ---------------------------------------------------------------------------


IMAGES = {
    "image_runtime": "registry.example.invalid/runtime",
    "image_api": "registry.example.invalid/api",
    "image_infra_migrate": "registry.example.invalid/infra-migrate",
    "image_cloud_migrate": "registry.example.invalid/cloud-migrate",
}


@dataclass
class FakeRunner:
    """Records every call and answers by the executable (argv[0]) the store names.

    ``running`` is the tag of every declared image the namespace runs unless ``running_by_image`` names one;
    ``tags_by_repository`` overrides ``tags`` for one registry repository.
    """

    tags: tuple[str, ...] = (NEWER_TAG, OLDER_TAG)
    running: str = OLDER_TAG
    running_by_image: dict[str, str] = field(default_factory=dict)
    tags_by_repository: dict[str, tuple[str, ...]] = field(default_factory=dict)
    extra_images: tuple[str, ...] = ("postgres:16.4-alpine",)
    extra_items: tuple[dict[str, Any], ...] = ()
    exceptions: dict[str, str] | None = None
    check_json: str = '{"signin_ok": true, "answer_ok": true}'
    calls: list[tuple[tuple[str, ...], dict[str, str], str | None]] = field(
        default_factory=list
    )

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        self.calls.append((argv, dict(env), stdin))
        exe = argv[0]
        if exe == EXE_REGISTRY and "/manifests/" in argv[-1]:
            # The same layers under every tag: a build that brings no new schema steps (OMN-27589).
            body = {
                "config": {"digest": "sha256:c"},
                "layers": [{"digest": "sha256:l"}],
            }
            return ModelCommandResult(returncode=0, stdout=json.dumps(body))
        if exe == EXE_REGISTRY and "/blobs/" in argv[-1]:
            return ModelCommandResult(returncode=0, stdout='{"config": {}}')
        if exe == EXE_REGISTRY:
            repository = argv[-1].split("/v2/", 1)[1].removesuffix("/tags/list")
            tags = self.tags_by_repository.get(repository, self.tags)
            return ModelCommandResult(
                returncode=0, stdout=json.dumps({"tags": list(tags)})
            )
        if exe == EXE_KUBECTL and "configmap" in argv:
            # ``--ignore-not-found``: a namespace with no declaration answers nothing at all.
            body = (
                "" if self.exceptions is None else json.dumps({"data": self.exceptions})
            )
            return ModelCommandResult(returncode=0, stdout=body)
        if exe == EXE_KUBECTL:
            containers = [
                {"image": f"{image}:{self.running_by_image.get(image, self.running)}"}
                for image in IMAGES.values()
            ] + [{"image": image} for image in self.extra_images]
            item = {"spec": {"template": {"spec": {"containers": containers}}}}
            items = [
                {
                    **i,
                    "status": i.get(
                        "status",
                        {"readyReplicas": i.get("spec", {}).get("replicas", 1)},
                    ),
                }
                for i in (item, *self.extra_items)
            ]
            return ModelCommandResult(returncode=0, stdout=json.dumps({"items": items}))
        if exe == EXE_APPLY:
            for image, tag in (
                value.rsplit(":", 1) for value in argv[1:] if ":" in value
            ):
                self.running_by_image[image] = tag
            return ModelCommandResult(returncode=0, stdout="")
        if exe == EXE_CHECK:
            return ModelCommandResult(returncode=0, stdout=self.check_json)
        return ModelCommandResult(returncode=0, stdout="")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _full_store() -> dict[str, str]:
    """A store row for every declared key, under the key names the contract declares."""
    keys = load_lab_rollout_keys()
    values = {
        "registry_url": "https://registry.example.invalid",
        "registry_repository": "lab/images",
        "read_kubeconfig": _KUBECONFIG_B64,
        "deploy_kubeconfig": _KUBECONFIG_B64,
        "apply_command": EXE_APPLY,
        "check_command": EXE_CHECK,
        "status_command": EXE_STATUS,
        "namespace": "lab-dev",
        **IMAGES,
    }
    # Optional: a store row for it is set by the test that needs it, so every other test reads an unset key.
    assert set(values) | OPTIONAL_KEYS == set(keys)
    return {keys[name]: value for name, value in values.items()}


def _find_apply_calls(
    runner: FakeRunner, apply_cmd: str
) -> list[tuple[tuple[str, ...], dict[str, str], str | None]]:
    return [c for c in runner.calls if c[0] and c[0][0] == apply_cmd]


def _build(
    *,
    store: dict[str, str] | None = None,
    runner: FakeRunner | None = None,
) -> tuple[Any, FakeRunner]:
    """Build handler with a full store and a configurable runner."""
    if store is None:
        store = _full_store()
    if runner is None:
        runner = FakeRunner()
    reader = FakeReader(store)
    handler = create_handler(reader=reader, runner=runner)
    return handler, runner


# ---------------------------------------------------------------------------
# Test 1: Factory binds all five ports
# ---------------------------------------------------------------------------


def test_factory_binds_all_five_ports() -> None:
    handler, _ = _build()
    assert handler._ports is not None
    assert handler._ports.registry is not None
    assert handler._ports.workloads is not None
    assert handler._ports.applier is not None
    assert handler._ports.check is not None
    assert handler._ports.status is not None
    assert handler._settings is not None
    assert handler._settings.namespace == "lab-dev"


# ---------------------------------------------------------------------------
# Test 2: Apply command has four image arguments and no inplace verbs
# ---------------------------------------------------------------------------


def test_apply_command_has_four_image_arguments_and_no_inplace_verbs() -> None:
    store = _full_store()
    apply_cmd = EXE_APPLY
    runner = FakeRunner()
    handler, runner = _build(store=store, runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None

    apply_calls = _find_apply_calls(runner, apply_cmd)
    assert len(apply_calls) >= 1
    argv = apply_calls[0][0]

    # Each of the four image flags must appear, followed by a value ending with the newer tag
    for flag in (
        "--runtime-image",
        "--api-image",
        "--infra-migrate-image",
        "--cloud-migrate-image",
    ):
        assert flag in argv, f"{flag} not found in argv"
        idx = argv.index(flag)
        assert idx + 1 < len(argv), f"{flag} has no value"
        assert argv[idx + 1].endswith(f":{NEWER_TAG}"), (
            f"{flag} value does not end with :{NEWER_TAG}"
        )

    # No inplace verbs
    forbidden = {"set", "patch", "image", "edit", "replace"}
    for element in argv:
        assert element not in forbidden, f"Forbidden verb {element!r} found in argv"


# ---------------------------------------------------------------------------
# Test 3: Rollback reruns same command with previous tag set
# ---------------------------------------------------------------------------


def test_rollback_reruns_same_command_with_previous_tag_set() -> None:
    store = _full_store()
    apply_cmd = EXE_APPLY
    runner = FakeRunner(check_json=json.dumps({"signin_ok": False, "answer_ok": True}))
    handler, runner = _build(store=store, runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"

    apply_calls = _find_apply_calls(runner, apply_cmd)
    assert len(apply_calls) >= 2, "Expected at least two apply calls (roll + rollback)"

    # First call: newer tag
    first_argv = apply_calls[0][0]
    for flag in (
        "--runtime-image",
        "--api-image",
        "--infra-migrate-image",
        "--cloud-migrate-image",
    ):
        assert flag in first_argv
        idx = first_argv.index(flag)
        assert first_argv[idx + 1].endswith(f":{NEWER_TAG}")

    # Second call (rollback): older tag
    second_argv = apply_calls[1][0]
    for flag in (
        "--runtime-image",
        "--api-image",
        "--infra-migrate-image",
        "--cloud-migrate-image",
    ):
        assert flag in second_argv
        idx = second_argv.index(flag)
        assert second_argv[idx + 1].endswith(f":{OLDER_TAG}")


# ---------------------------------------------------------------------------
# Test 4: Unset deploy credential key fails and names the key
# ---------------------------------------------------------------------------


def test_unset_deploy_credential_key_fails_and_names_key() -> None:
    store = _full_store()
    keys = load_lab_rollout_keys()
    deploy_key = keys["deploy_kubeconfig"]
    read_key = keys["read_kubeconfig"]
    assert deploy_key != read_key
    apply_cmd = EXE_APPLY

    # Remove the deploy key from the store
    del store[deploy_key]

    runner = FakeRunner()
    handler, runner = _build(store=store, runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert deploy_key in event.detail
    assert read_key not in event.detail

    # No apply-command call was made
    apply_calls = _find_apply_calls(runner, apply_cmd)
    assert len(apply_calls) == 0


# ---------------------------------------------------------------------------
# OMN-27589 binding: the merge build's tag shape, per-image tags and per-image rollback
# ---------------------------------------------------------------------------

SECONDS_TAG = "20261217T150159Z-46578dc8"
CLOUD_ONLY_TAG = "20261214T1345Z-06b13144"


def _flag_value(argv: tuple[str, ...], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def test_seconds_stamped_merge_build_tag_is_rolled_to() -> None:
    """The merge build stamps HHMMSS; the decision must rank it, not roll to an older HHMM tag."""
    runner = FakeRunner(tags=(SECONDS_TAG, NEWER_TAG, OLDER_TAG))
    handler, runner = _build(runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None, event
    assert event.outcome == "completed", event
    argv = _find_apply_calls(runner, EXE_APPLY)[0][0]
    assert _flag_value(argv, "--runtime-image").endswith(f":{SECONDS_TAG}")


def test_roll_whose_migrate_bundle_is_missing_is_refused_before_it_applies() -> None:
    """OMN-27930: a tag with no cloud-migrate bundle is refused by name; the roll never takes an older bundle."""
    runner = FakeRunner(
        tags=(SECONDS_TAG, OLDER_TAG),
        tags_by_repository={"cloud-migrate": (CLOUD_ONLY_TAG, "latest")},
    )
    handler, runner = _build(runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None, event
    assert event.outcome == "failed", event
    assert "cloud-migrate" in event.detail, event
    assert SECONDS_TAG in event.detail, event
    assert "nothing was changed" in event.detail, event
    assert _find_apply_calls(runner, EXE_APPLY) == []


def test_roll_whose_every_bundle_carries_the_tag_applies_it_to_all_four() -> None:
    runner = FakeRunner(
        tags=(SECONDS_TAG, OLDER_TAG),
        tags_by_repository={"cloud-migrate": (SECONDS_TAG, CLOUD_ONLY_TAG)},
    )
    handler, runner = _build(runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None, event
    assert event.outcome == "completed", event
    argv = _find_apply_calls(runner, EXE_APPLY)[0][0]
    assert _flag_value(argv, "--cloud-migrate-image") == (
        f"{IMAGES['image_cloud_migrate']}:{SECONDS_TAG}"
    )


def test_rollback_restores_each_image_it_ran_before() -> None:
    """Mixed running tags come back per image after a failed check, not one previous tag for all four."""
    api_tag = "20261216T200334Z-fab0c85a"
    runner = FakeRunner(
        tags=(SECONDS_TAG, OLDER_TAG, api_tag),
        running_by_image={IMAGES["image_api"]: api_tag},
        check_json=json.dumps({"signin_ok": True, "answer_ok": False}),
    )
    handler, runner = _build(runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    rollback = _find_apply_calls(runner, EXE_APPLY)[1][0]
    assert _flag_value(rollback, "--runtime-image").endswith(f":{OLDER_TAG}")
    assert _flag_value(rollback, "--api-image").endswith(f":{api_tag}")


def test_third_party_images_take_no_part_in_the_decision() -> None:
    """The database, broker and sign-in server images are not the roll's: no tag-absent alarm, no from-tag."""
    runner = FakeRunner(
        tags=(NEWER_TAG,),
        running=NEWER_TAG,
        extra_images=("postgres:16.4-alpine", "quay.io/keycloak/keycloak:26.3.3"),
    )
    handler, runner = _build(runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert "no roll" in event.detail
    assert _find_apply_calls(runner, EXE_APPLY) == []


def test_namespace_running_no_declared_image_is_a_failed_read() -> None:
    runner = FakeRunner(running_by_image={}, extra_images=("postgres:16.4-alpine",))
    store = _full_store()
    keys = load_lab_rollout_keys()
    for logical in IMAGES:
        store[keys[logical]] = f"registry.example.invalid/other-{logical}"
    handler, runner = _build(store=store, runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert "workloads could not be read" in event.detail


def test_check_runs_with_the_deploy_kubeconfig() -> None:
    handler, runner = _build()
    handler.handle(tick(T0))
    checks = [c for c in runner.calls if c[0][0] == EXE_CHECK]
    assert checks
    assert "KUBECONFIG" in checks[0][1]
    assert checks[0][0][-1] == "lab-dev"


def test_a_deployment_scaled_to_zero_takes_no_part_in_the_decision() -> None:
    """A member parked at zero replicas on an old tag runs nothing: it must not make the namespace read as behind."""
    parked = {
        "kind": "Deployment",
        "spec": {
            "replicas": 0,
            "template": {
                "spec": {
                    "containers": [{"image": f"{IMAGES['image_runtime']}:{OLDER_TAG}"}]
                }
            },
        },
    }
    runner = FakeRunner(tags=(NEWER_TAG, OLDER_TAG), running=NEWER_TAG)
    runner.extra_items = (parked,)
    handler, runner = _build(runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert "no roll" in event.detail
    assert _find_apply_calls(runner, EXE_APPLY) == []


def test_a_running_deployment_on_an_old_tag_still_takes_part() -> None:
    running = {
        "kind": "Deployment",
        "spec": {
            "replicas": 1,
            "template": {
                "spec": {
                    "containers": [{"image": f"{IMAGES['image_runtime']}:{OLDER_TAG}"}]
                }
            },
        },
    }
    runner = FakeRunner(tags=(NEWER_TAG, OLDER_TAG), running=NEWER_TAG)
    runner.extra_items = (running,)
    handler, runner = _build(runner=runner)
    handler.handle(tick(T0))
    assert len(_find_apply_calls(runner, EXE_APPLY)) == 1


# ---------------------------------------------------------------------------
# OMN-26097: the rollback target and the held failed roll
# ---------------------------------------------------------------------------

MIDDLE_TAG = "20261216T0900Z-cccccccc"


def _stray_runtime_on(tag: str) -> dict[str, Any]:
    """A Deployment the overlay does not carry: it runs the runtime image and keeps its tag through every apply."""
    return {
        "kind": "Deployment",
        "spec": {
            "replicas": 1,
            "template": {
                "spec": {"containers": [{"image": f"{IMAGES['image_runtime']}:{tag}"}]}
            },
        },
    }


def _failing_roll_with_stray_runtime() -> tuple[Any, FakeRunner]:
    runner = FakeRunner(
        tags=(SECONDS_TAG, MIDDLE_TAG, OLDER_TAG),
        running=MIDDLE_TAG,
        check_json=json.dumps({"signin_ok": False, "answer_ok": False}),
    )
    runner.extra_items = (_stray_runtime_on(OLDER_TAG),)
    return _build(runner=runner)


def test_rollback_does_not_take_the_tag_a_workload_outside_the_overlay_kept() -> None:
    """The overlay's own workloads ran MIDDLE; the stray one's OLDER tag must not become the runtime's rollback."""
    handler, runner = _failing_roll_with_stray_runtime()
    event = handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    rollback = _find_apply_calls(runner, EXE_APPLY)[1][0]
    assert _flag_value(rollback, "--runtime-image").endswith(f":{MIDDLE_TAG}")
    assert _flag_value(rollback, "--api-image").endswith(f":{MIDDLE_TAG}")


def test_a_roll_whose_check_failed_is_not_applied_again_on_the_next_tick() -> None:
    """A failed roll restarted every workload each tick; it waits for a newer build instead."""
    handler, runner = _failing_roll_with_stray_runtime()
    handler.handle(tick(T0))
    assert len(_find_apply_calls(runner, EXE_APPLY)) == 2
    again = handler.handle(tick(T0 + timedelta(hours=1)))
    assert again is not None
    assert again.outcome == "failed"
    assert "held" in again.detail
    assert len(_find_apply_calls(runner, EXE_APPLY)) == 2


def test_a_held_failed_roll_is_applied_again_when_a_newer_build_lands() -> None:
    handler, runner = _failing_roll_with_stray_runtime()
    handler.handle(tick(T0))
    newest = "20261218T0900Z-dddddddd"
    runner.tags = (newest, SECONDS_TAG, MIDDLE_TAG, OLDER_TAG)
    handler.handle(tick(T0 + timedelta(hours=1)))
    applies = _find_apply_calls(runner, EXE_APPLY)
    assert len(applies) == 4
    assert _flag_value(applies[2][0], "--runtime-image").endswith(f":{newest}")


def test_the_failed_check_detail_and_a_failed_rollbacks_command_reach_the_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = FakeRunner(
        tags=(SECONDS_TAG, OLDER_TAG),
        check_json=json.dumps(
            {
                "signin_ok": False,
                "answer_ok": False,
                "detail": "smoke exited 1: FATAL: no correlation id",
            }
        ),
    )
    handler, runner = _build(runner=runner)
    rows: list[str] = []
    ports = handler._ports
    monkeypatch.setattr(ports.status, "write", lambda row: rows.append(row.detail))
    original = ports.applier.roll_back

    def failing_roll_back(roll: Any) -> None:
        original(roll)
        raise LabRolloutCommandError("python exited 1")

    monkeypatch.setattr(ports.applier, "roll_back", failing_roll_back)
    handler.handle(tick(T0))
    assert len(rows) == 1
    assert "smoke exited 1: FATAL: no correlation id" in rows[0]
    assert "the rollback failed: LabRolloutCommandError (python exited 1)" in rows[0]


def _deployment(name: str, *, tag: str, replicas: int = 1) -> dict[str, Any]:
    return {
        "kind": "Deployment",
        "metadata": {"name": name},
        "spec": {
            "replicas": replicas,
            "template": {
                "spec": {"containers": [{"image": f"{IMAGES['image_runtime']}:{tag}"}]}
            },
        },
    }


BRANCH_TAG = "20261215T0524Z-aaaaaaaa-mkt-0123456789"
LEDGER_QUERY = "omninode-runtime-dev-bus-ledger-query"


def test_a_declared_exception_takes_no_part_in_the_decision() -> None:
    """A Deployment the overlay declares as staying on its own build, with a reason, is intended and not left behind (OMN-27589)."""
    runner = FakeRunner(tags=(NEWER_TAG, OLDER_TAG), running=NEWER_TAG)
    runner.extra_items = (_deployment(LEDGER_QUERY, tag=BRANCH_TAG),)
    runner.exceptions = {LEDGER_QUERY: "runs the ledger cut branch until it merges"}
    handler, runner = _build(runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert "no roll" in event.detail
    assert _find_apply_calls(runner, EXE_APPLY) == []


def test_an_exception_declared_with_no_reason_still_takes_part() -> None:
    runner = FakeRunner(tags=(NEWER_TAG, OLDER_TAG), running=NEWER_TAG)
    runner.extra_items = (_deployment(LEDGER_QUERY, tag=OLDER_TAG),)
    runner.exceptions = {LEDGER_QUERY: "   "}
    handler, runner = _build(runner=runner)
    handler.handle(tick(T0))
    assert len(_find_apply_calls(runner, EXE_APPLY)) == 1


def test_an_exception_names_only_its_own_deployment() -> None:
    runner = FakeRunner(tags=(NEWER_TAG, OLDER_TAG), running=NEWER_TAG)
    runner.extra_items = (
        _deployment("omninode-runtime-dev-bus-delegation", tag=OLDER_TAG),
    )
    runner.exceptions = {LEDGER_QUERY: "runs the ledger cut branch until it merges"}
    handler, runner = _build(runner=runner)
    handler.handle(tick(T0))
    assert len(_find_apply_calls(runner, EXE_APPLY)) == 1


def test_a_namespace_with_no_declaration_reads_every_deployment() -> None:
    runner = FakeRunner(tags=(NEWER_TAG, OLDER_TAG), running=NEWER_TAG)
    runner.extra_items = (_deployment(LEDGER_QUERY, tag=OLDER_TAG),)
    handler, runner = _build(runner=runner)
    handler.handle(tick(T0))
    assert len(_find_apply_calls(runner, EXE_APPLY)) == 1
    declaration_reads = [c for c in runner.calls if "configmap" in c[0]]
    assert declaration_reads
    assert all("--ignore-not-found" in c[0] for c in declaration_reads)


def test_an_unready_deployment_is_read_from_its_status_and_blocks_the_apply() -> None:
    """The real reader reads ready and desired replicas and the Available condition; the apply is never run (OMN-27589)."""
    crashing = {
        **_deployment("qdrant", tag=OLDER_TAG),
        "status": {
            "readyReplicas": 0,
            "conditions": [
                {
                    "type": "Available",
                    "status": "False",
                    "reason": "MinimumReplicasUnavailable",
                },
                {
                    "type": "Progressing",
                    "status": "True",
                    "reason": "ReplicaSetUpdated",
                },
            ],
        },
    }
    runner = FakeRunner(tags=(NEWER_TAG, OLDER_TAG), running=OLDER_TAG)
    runner.extra_items = (crashing,)
    handler, runner = _build(runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert "Deployment qdrant is not Ready (0/1 replicas ready" in event.detail
    assert "Available=False MinimumReplicasUnavailable" in event.detail
    assert event.detail.endswith("nothing was changed")
    assert _find_apply_calls(runner, EXE_APPLY) == []


def test_an_unready_deployment_the_overlay_declares_as_an_exception_does_not_block() -> (
    None
):
    crashing = {
        **_deployment("qdrant", tag=OLDER_TAG),
        "status": {"readyReplicas": 0},
    }
    runner = FakeRunner(tags=(NEWER_TAG, OLDER_TAG), running=OLDER_TAG)
    runner.extra_items = (crashing,)
    runner.exceptions = {"qdrant": "runs its own build"}
    handler, runner = _build(runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None
    assert _find_apply_calls(runner, EXE_APPLY) != []


def _unready_vector_store_rig(store: dict[str, str]) -> tuple[Any, FakeRunner]:
    crashing = {
        **_deployment("vector-store", tag=OLDER_TAG),
        "status": {"readyReplicas": 0},
    }
    runner = FakeRunner(tags=(NEWER_TAG, OLDER_TAG), running=OLDER_TAG)
    runner.extra_items = (crashing,)
    return _build(store=store, runner=runner)


def test_an_unready_deployment_the_store_lists_as_retired_does_not_block_the_apply() -> (
    None
):
    """A Deployment the lab no longer runs (RULING 2026-12-20T21:08:23Z) holds no roll while it lingers; the list is a store row."""
    store = _full_store()
    store[load_lab_rollout_keys()["retired_deployments"]] = (
        " other-gone , vector-store "
    )
    handler, runner = _unready_vector_store_rig(store)
    event = handler.handle(tick(T0))
    assert event is not None
    assert "is not Ready" not in event.detail
    assert _find_apply_calls(runner, EXE_APPLY) != []


def test_with_no_retired_deployments_row_an_unready_deployment_still_blocks_the_apply() -> (
    None
):
    handler, runner = _unready_vector_store_rig(_full_store())
    event = handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert "Deployment vector-store is not Ready" in event.detail
    assert _find_apply_calls(runner, EXE_APPLY) == []
