# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the lab-rollout factory: port binding, command shape, rollback, and credential validation."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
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
    check_json: str = '{"signin_ok": true, "answer_ok": true}'
    fail_exe: str = ""
    fail_stderr: str = ""
    fail_after: int = 0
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
        if exe == self.fail_exe:
            if self.fail_after > 0:
                self.fail_after -= 1
                return ModelCommandResult(returncode=0, stdout="")
            return ModelCommandResult(returncode=1, stdout="", stderr=self.fail_stderr)
        if exe == EXE_REGISTRY:
            repository = argv[-1].split("/v2/", 1)[1].removesuffix("/tags/list")
            tags = self.tags_by_repository.get(repository, self.tags)
            return ModelCommandResult(
                returncode=0, stdout=json.dumps({"tags": list(tags)})
            )
        if exe == EXE_KUBECTL:
            containers = [
                {"image": f"{image}:{self.running_by_image.get(image, self.running)}"}
                for image in IMAGES.values()
            ] + [{"image": image} for image in self.extra_images]
            item = {"spec": {"template": {"spec": {"containers": containers}}}}
            return ModelCommandResult(
                returncode=0, stdout=json.dumps({"items": [item]})
            )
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
    assert set(values) == set(keys)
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


def test_image_whose_repository_lacks_the_tag_takes_its_newest_tag() -> None:
    """A merge build never pushes the cloud-migrate bundle: it keeps its own newest tag, never a tag it lacks."""
    runner = FakeRunner(
        tags=(SECONDS_TAG, OLDER_TAG),
        tags_by_repository={"cloud-migrate": (CLOUD_ONLY_TAG, "latest")},
    )
    handler, runner = _build(runner=runner)
    event = handler.handle(tick(T0))
    assert event is not None, event
    assert event.outcome == "completed", event
    argv = _find_apply_calls(runner, EXE_APPLY)[0][0]
    assert _flag_value(argv, "--runtime-image").endswith(f":{SECONDS_TAG}")
    assert _flag_value(argv, "--api-image").endswith(f":{SECONDS_TAG}")
    assert _flag_value(argv, "--cloud-migrate-image") == (
        f"{IMAGES['image_cloud_migrate']}:{CLOUD_ONLY_TAG}"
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


# ---------------------------------------------------------------------------
# OMN-27589 AC5: a failed command's STATUS row names the command, the exit code and the stderr tail
# ---------------------------------------------------------------------------


def _status_detail(runner: FakeRunner) -> tuple[str, str]:
    rows = [json.loads(c[2] or "{}") for c in runner.calls if c[0][0] == EXE_STATUS]
    assert rows, "no STATUS row was written"
    return rows[-1]["verdict"], rows[-1]["detail"]


def test_roll_refusal_row_carries_command_exit_code_and_stderr() -> None:
    runner = FakeRunner(fail_exe=EXE_APPLY, fail_stderr="boom: no route to host")
    handler, runner = _build(runner=runner)
    handler.handle(tick(T0))
    verdict, detail = _status_detail(runner)
    assert verdict == "failed"
    assert EXE_APPLY in detail
    assert "exited 1" in detail
    assert "boom: no route to host" in detail


def test_stderr_in_row_is_the_last_300_characters() -> None:
    stderr = "HEAD" + "x" * 596 + "TAIL"
    runner = FakeRunner(fail_exe=EXE_APPLY, fail_stderr=stderr)
    handler, runner = _build(runner=runner)
    handler.handle(tick(T0))
    _, detail = _status_detail(runner)
    assert stderr[-300:] in detail
    assert "HEAD" not in detail
    assert stderr[-301:] not in detail


def test_rollback_failure_row_carries_stderr() -> None:
    runner = FakeRunner(
        check_json=json.dumps({"signin_ok": False, "answer_ok": True}),
        fail_exe=EXE_APPLY,
        fail_stderr="rollback boom",
        fail_after=1,
    )
    handler, runner = _build(runner=runner)
    handler.handle(tick(T0))
    verdict, detail = _status_detail(runner)
    assert verdict == "failed"
    assert "the rollback failed" in detail
    assert "exited 1" in detail
    assert "rollback boom" in detail


def test_stderr_with_newline_or_separator_yields_one_line_detail() -> None:
    runner = FakeRunner(
        fail_exe=EXE_APPLY, fail_stderr="line one\nline two | tail\r\nend"
    )
    handler, runner = _build(runner=runner)
    handler.handle(tick(T0))
    _, detail = _status_detail(runner)
    assert "\n" not in detail
    assert "\r" not in detail
    assert " | " not in detail
    assert "line one" in detail
    assert "tail" in detail


def test_successful_roll_row_is_unchanged_without_stderr() -> None:
    handler, runner = _build()
    handler.handle(tick(T0))
    verdict, detail = _status_detail(runner)
    assert verdict == "rolled"
    assert "exited" not in detail
