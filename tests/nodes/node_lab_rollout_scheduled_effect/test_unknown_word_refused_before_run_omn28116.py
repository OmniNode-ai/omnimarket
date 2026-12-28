# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Unknown words are refused before the lab apply runs anything (OMN-28116)."""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    DeclaredApplier,
    ImageTagReader,
    LabRolloutContext,
    ModelCommandResult,
    WorkloadReader,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_apply import (
    main,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick import (
    StoreSettingsReader,
)

pytestmark = pytest.mark.unit

MODULE = "omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_apply"
_KUBECONFIG = base64.b64encode(b"kubeconfig-placeholder").decode()
IMAGES = {
    "image_runtime": "registry.example.invalid/team/omninode-runtime",
    "image_api": "registry.example.invalid/team/onex-api",
    "image_infra_migrate": "registry.example.invalid/team/infra-migrate",
    "image_cloud_migrate": "registry.example.invalid/team/cloud-migrate",
}


def _words(scratch: Path) -> list[str]:
    return [
        "--overlay-clone",
        "/clone",
        "--ref",
        "abc123",
        "--script",
        "apply.sh",
        "--namespace",
        "lab-dev",
        "--tier",
        "shared",
        "--scratch-root",
        str(scratch),
    ]


def _image_words() -> list[str]:
    return [
        "--runtime-image",
        "registry.example.invalid/team/omninode-runtime:NEW",
        "--api-image",
        "registry.example.invalid/team/onex-api:NEW",
        "--infra-migrate-image",
        "registry.example.invalid/team/infra-migrate:NEW",
        "--cloud-migrate-image",
        "registry.example.invalid/team/cloud-migrate:NEW",
        "--factory-image",
        "registry.example.invalid/team/factory:NEW",
    ]


@dataclass
class _FakeRun:
    calls: list[tuple[Sequence[str], Path | None, Mapping[str, str]]] = field(
        default_factory=list
    )

    def __call__(
        self, argv: Sequence[str], cwd: Path | None, env: Mapping[str, str]
    ) -> int:
        self.calls.append((argv, cwd, env))
        return 0


def test_unknown_word_refused_before_run_dry_abbreviation(tmp_path: Path) -> None:
    fake = _FakeRun()
    assert main([*_words(tmp_path), *_image_words(), "--dry"], run=fake) == 2
    assert fake.calls == []
    assert list(tmp_path.iterdir()) == []


def test_unknown_word_refused_before_run_positional(tmp_path: Path) -> None:
    fake = _FakeRun()
    assert main([*_words(tmp_path), *_image_words(), "extra"], run=fake) == 2
    assert fake.calls == []
    assert list(tmp_path.iterdir()) == []


def test_unknown_word_refused_before_run_unknown_equals(tmp_path: Path) -> None:
    fake = _FakeRun()
    assert main([*_words(tmp_path), *_image_words(), "--bogus=1"], run=fake) == 2
    assert fake.calls == []
    assert list(tmp_path.iterdir()) == []


def test_unknown_word_refused_before_run_dry_run_first_word(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _FakeRun()
    assert main(["--dry-run", *_words(tmp_path), *_image_words()], run=fake) == 0
    assert fake.calls == []
    out = capsys.readouterr().out
    for needle in (
        "/clone",
        "abc123",
        "apply.sh",
        "lab-dev",
        "shared",
        "--runtime-image=registry.example.invalid/team/omninode-runtime:NEW",
        "--factory-image=registry.example.invalid/team/factory:NEW",
    ):
        assert needle in out


def test_unknown_word_refused_before_run_dry_run_last_word(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _FakeRun()
    assert main([*_words(tmp_path), *_image_words(), "--dry-run"], run=fake) == 0
    assert fake.calls == []
    out = capsys.readouterr().out
    for needle in ("/clone", "abc123", "apply.sh", "lab-dev"):
        assert needle in out


def test_unknown_word_refused_before_run_dry_run_with_unknown(tmp_path: Path) -> None:
    fake = _FakeRun()
    assert (
        main(["--dry-run", *_words(tmp_path), *_image_words(), "--bogus"], run=fake)
        == 2
    )
    assert fake.calls == []


def test_unknown_word_refused_before_run_stored_shape_passes_words_unchanged(
    tmp_path: Path,
) -> None:
    fake = _FakeRun()
    passed = [
        "--lab-generated-secrets-store-env",
        "p",
        "--lab-generated-secrets-environment",
        "dev",
        "--lab-secret-store-env",
        "p",
        "--lab-secret-store-environment",
        "dev",
        "--lab-chain-tenant-id",
        str(uuid4()),
        "--follow-dev-clone",
        "c",
        "--follow-dev-branch",
        "b",
        *_image_words(),
    ]
    assert main([*_words(tmp_path), *passed], run=fake) == 0
    bash_calls = [c for c in fake.calls if c[0][0] == "bash"]
    assert len(bash_calls) == 1
    argv = list(bash_calls[0][0])
    assert argv[argv.index("--namespaced-only") + 1 :] == passed


@dataclass
class _FakeRunner:
    calls: list[tuple[str, ...]] = field(default_factory=list)

    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], stdin: str | None = None
    ) -> ModelCommandResult:
        self.calls.append(argv)
        return ModelCommandResult(returncode=0)


def _store(apply_command: str) -> dict[str, str]:
    keys = load_lab_rollout_keys()
    values: dict[str, Any] = {
        "registry_url": "http://push.example.invalid",
        "registry_repository": "team/omninode-runtime",
        "read_kubeconfig": _KUBECONFIG,
        "deploy_kubeconfig": _KUBECONFIG,
        "apply_command": apply_command,
        "check_command": "lab-check",
        "status_command": "lab-status",
        "namespace": "lab-dev",
        **IMAGES,
    }
    return {keys[name]: value for name, value in values.items()}


def _applier(runner: _FakeRunner, apply_command: str) -> DeclaredApplier:
    ctx = LabRolloutContext(
        StoreSettingsReader(_store(apply_command)), load_lab_rollout_keys(), runner
    )
    return DeclaredApplier(ctx, ImageTagReader(ctx), WorkloadReader(ctx))


_TAGS = dict.fromkeys(IMAGES, "NEW")


def test_unknown_word_refused_before_run_declared_applier_refuses_dry() -> None:
    runner = _FakeRunner()
    command = f"python -m {MODULE} --overlay-clone /clone --ref abc123 --script apply.sh --namespace lab-dev --dry"
    with pytest.raises(ValueError, match="nothing was run"):
        _applier(runner, command).apply_tags(_TAGS)
    assert runner.calls == []


def test_unknown_word_refused_before_run_declared_applier_runs_good_command() -> None:
    runner = _FakeRunner()
    command = f"python -m {MODULE} --overlay-clone /clone --ref abc123 --script apply.sh --namespace lab-dev"
    _applier(runner, command).apply_tags(_TAGS)
    assert len(runner.calls) == 1
    assert runner.calls[0][2] == MODULE


@pytest.mark.parametrize(
    "tail",
    ["--dry-run", "--namespaced-only --dry-run", "--dry-run --namespaced-only"],
)
def test_unknown_word_refused_before_run_declared_applier_refuses_dry_run(
    tail: str,
) -> None:
    runner = _FakeRunner()
    command = f"python -m {MODULE} --overlay-clone /clone --ref abc123 --script apply.sh --namespace lab-dev {tail}"
    with pytest.raises(ValueError, match="is a dry run; nothing was run"):
        _applier(runner, command).apply_tags(_TAGS)
    assert runner.calls == []


@pytest.mark.parametrize(
    ("flag", "tail"),
    [
        ("--scratch-root", ["--scratch-root", "--namespaced-only"]),
        ("--tier", ["--tier", "--namespaced-only"]),
        ("--tier", ["--tier"]),
        ("--holder", ["--holder", "--namespaced-only"]),
        ("--holder", ["--holder"]),
    ],
)
def test_unknown_word_refused_before_run_flag_without_value(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    flag: str,
    tail: list[str],
) -> None:
    fake = _FakeRun()
    words = _words(tmp_path)[:8]
    assert main([*words, *_image_words(), *tail], run=fake) == 2
    assert fake.calls == []
    assert f"word(s): {flag};" in capsys.readouterr().err


@pytest.mark.parametrize(
    "flag", ["--overlay-clone", "--ref", "--script", "--namespace"]
)
def test_unknown_word_refused_before_run_required_flag_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], flag: str
) -> None:
    fake = _FakeRun()
    words = _words(tmp_path)
    at = words.index(flag)
    del words[at : at + 2]
    assert main([*words, *_image_words()], run=fake) == 2
    assert fake.calls == []
    assert f"word(s): {flag};" in capsys.readouterr().err
