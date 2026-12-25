"""The runtime revision is read from a declared Kubernetes source as well as a Compose one (OMN-22660).

A host whose runtime has no Docker container declares ``kubectl_command``, ``namespace``,
``deployment`` and ``provenance_path``; the read execs ``cat`` on the deployment's pod. The
subprocess boundary is replaced, so no cluster is needed.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_overlay_drift_effect import runtime_overlay_drift
from omnimarket.nodes.node_overlay_drift_effect.adapters import runtime_revision
from omnimarket.nodes.node_overlay_drift_effect.overlay import (
    ModelOverlayDriftOverlay,
    ModelRuntimeSettings,
)
from omnimarket.nodes.node_overlay_drift_effect.protocols import RuntimeRevisionError
from tests.nodes.node_overlay_drift_effect.overlay_drift_support import overlay

pytestmark = pytest.mark.unit

REV = "fd073f933fcf0873c9a5e5496d8ead529ec9abae"
KUBERNETES: dict[str, Any] = {
    "kubectl_command": ["example-kubectl"],
    "namespace": "example-namespace",
    "deployment": "example-runtime",
    "provenance_path": "/app/build-provenance.json",
    "ref_path": ["per_repo_vcs_provenance", "siblings", "omnimarket", "vcs_ref"],
    "clone_env": "EXAMPLE_OMNIMARKET_CLONE",
    "read_timeout_seconds": 30,
    "git_timeout_seconds": 60,
}
PROVENANCE = json.dumps(
    {"per_repo_vcs_provenance": {"siblings": {"omnimarket": {"vcs_ref": REV}}}}
).encode()


def _runtime(source: dict[str, Any]) -> ModelRuntimeSettings:
    return ModelRuntimeSettings.model_validate(
        {
            "name": "example-runtime",
            "python_env": "EXAMPLE_RUNTIME_PYTHON",
            "timeout_seconds": 120,
            "revision_source": source,
        }
    )


class _Run:
    def __init__(
        self,
        stdout: bytes = PROVENANCE,
        returncode: int = 0,
        raises: BaseException | None = None,
    ) -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.raises = raises
        self.calls: list[tuple[list[str], bytes | None, int]] = []

    def __call__(
        self, argv: Sequence[str], stdin: bytes | None, timeout: int
    ) -> subprocess.CompletedProcess[bytes]:
        self.calls.append((list(argv), stdin, timeout))
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(
            list(argv), self.returncode, self.stdout, b""
        )


def _port(run: _Run, source: dict[str, Any] | None = None) -> Any:
    declared = _runtime(source or KUBERNETES).revision_source
    assert declared is not None
    return runtime_revision.build_runtime_revision(declared, {}, run)


def test_kubernetes_source_reads_the_revision_with_no_ssh_or_docker() -> None:
    run = _Run()
    assert _port(run).read() == REV
    assert run.calls == [
        (
            [
                "example-kubectl",
                "-n",
                "example-namespace",
                "exec",
                "deploy/example-runtime",
                "--",
                "cat",
                "/app/build-provenance.json",
            ],
            None,
            30,
        )
    ]


@pytest.mark.parametrize(
    ("run", "reason"),
    [
        (_Run(b"", 1), "provenance-read-exit-1"),
        (_Run(b"not json"), "provenance-not-json"),
        (_Run(b"{}"), "provenance-has-no-ref-at-path"),
        (_Run(raises=subprocess.TimeoutExpired("k", 30)), "provenance-read-timeout"),
        (
            _Run(raises=FileNotFoundError()),
            "provenance-read-unstartable-FileNotFoundError",
        ),
    ],
)
def test_kubernetes_read_names_why_it_could_not_say(run: _Run, reason: str) -> None:
    with pytest.raises(RuntimeRevisionError, match=reason):
        _port(run).read()


def test_a_compose_source_still_loads_and_reads_over_ssh() -> None:
    declared = overlay().runtime.revision_source
    assert declared is not None
    run = _Run()
    port = runtime_revision.build_runtime_revision(
        declared, {declared.ssh_host_env: "host"}, run
    )
    assert port.read() == REV
    assert run.calls[0][0][0] == "ssh"


@pytest.mark.parametrize(
    "source",
    [
        {**KUBERNETES, "compose_project": "example-project"},
        {**KUBERNETES, "deployment": "--all"},
        {**KUBERNETES, "namespace": "a; rm"},
        {**KUBERNETES, "kubectl_command": []},
        {k: v for k, v in KUBERNETES.items() if k != "namespace"},
    ],
)
def test_a_mixed_or_unsafe_or_partial_source_is_refused(
    source: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        _runtime(source)


def test_the_node_entry_point_builds_the_kubernetes_read(tmp_path: Path) -> None:
    """build_handler wires a declared Kubernetes source and asks for no SSH host variable."""
    document = overlay().model_dump(mode="json")
    document["runtime"]["revision_source"] = KUBERNETES
    document["store"] = None  # the store read has its own overlay, not under test
    declared = ModelOverlayDriftOverlay.model_validate(document)
    environ = {
        declared.ledger_append.host_env: "host-a",
        declared.ledger_append.command_env: "example-append",
        declared.home.root_env: str(tmp_path),
        declared.runtime.python_env: sys.executable,
        KUBERNETES["clone_env"]: str(tmp_path),
    }
    if declared.emission:
        environ[declared.emission.journal_env] = str(tmp_path / "journal.jsonl")
    if declared.pin_history:
        environ[declared.pin_history.clone_env] = str(tmp_path)
    handler, _ = runtime_overlay_drift.build_handler(declared, environ, False)
    assert handler is not None
