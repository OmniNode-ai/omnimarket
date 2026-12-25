# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing state mirror pulls the lab controller's state to the readers' path and refuses two owners (OMN-27594).

The lab is a local directory: the fake runner runs the one ssh read's script and the real rsync against it.
"""

from __future__ import annotations

import inspect
import json
import shutil
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_host_installer_landing_state_mirror_effect import (
    NodeLandingStateMirrorEffect,
)
from omnimarket.nodes.node_host_installer_landing_state_mirror_effect.handlers.handler_landing_state_mirror import (
    RUNNER_PROTOCOL,
    HandlerLandingStateMirror,
)
from omnimarket.nodes.node_host_installer_landing_state_mirror_effect.models.model_landing_state_mirror import (
    ModelLandingStateMirrorRequest,
)
from omnimarket.nodes.node_host_installer_landing_state_mirror_effect.runtime_landing_state_mirror import (
    SOURCE_ENV,
    run_once,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(
        shutil.which("rsync") is None or shutil.which("sha1sum") is None,
        reason="the lab read needs rsync and GNU sha1sum",
    ),
]

TICK_LINE = '{"tick": %d, "status": "OK"}\n'


class _FakeContainer:
    """The part of the container the handler uses: it answers the one runner it was given."""

    def __init__(self, runner: object) -> None:
        self.runner = runner

    def get_service(
        self, protocol_type: object, service_name: str | None = None
    ) -> object:
        if protocol_type is not RUNNER_PROTOCOL:
            raise LookupError(f"no service for {protocol_type}")
        return self.runner


def _container(runner: object) -> ModelONEXContainer:
    return cast("ModelONEXContainer", _FakeContainer(runner))


class LabRunner:
    """Runs the ssh read's script and the rsync against a local directory standing for the lab host."""

    def __init__(self, lab: Path, loaded: bool = False) -> None:
        self.lab = lab
        self.loaded = loaded
        self.calls: list[str] = []

    def __call__(
        self, argv: Sequence[str], timeout: int
    ) -> subprocess.CompletedProcess[str]:
        verb = argv[0]
        self.calls.append(verb)
        if verb == "launchctl":
            return subprocess.CompletedProcess(argv, 0 if self.loaded else 113, "", "")
        if verb == "ssh":
            at = list(argv).index("sh")
            script = _unquote(argv[at + 2])
            command = ["sh", "-c", script, "sh", str(self.lab), *argv[at + 5 :]]
            return subprocess.run(command, capture_output=True, text=True, check=False)
        host_path = argv[-2]
        local = host_path.split(":", 1)[1].replace(".lab/", f"{self.lab}/")
        command = [a for a in argv if a != "-e" and not a.startswith("ssh ")]
        command[-2] = local
        return subprocess.run(command, capture_output=True, text=True, check=False)


def _unquote(quoted: str) -> str:
    import shlex

    return shlex.split(quoted)[0]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _request(
    tmp_path: Path, loaded: bool = False, source: str = "lab:.lab"
) -> ModelLandingStateMirrorRequest:
    return ModelLandingStateMirrorRequest(
        source=source, destination=str(tmp_path / "mac"), controller_loaded=loaded
    )


def _lab(tmp_path: Path, ticks: int) -> Path:
    lab = tmp_path / "lab"
    _write(lab / "ticks.jsonl", "".join(TICK_LINE % n for n in range(1, ticks + 1)))
    _write(lab / "decisions.jsonl", "d\n" * ticks)
    _write(lab / "cost.jsonl", "c\n" * ticks)
    _write(lab / "state.json", json.dumps({"tick": ticks}))
    _write(lab / "last-facts.json", json.dumps({"tick": ticks}))
    _write(lab / "sidecar.json", json.dumps({"external_judged": {"tick": ticks}}))
    return lab


def test_only_the_new_bytes_of_the_append_files_are_pulled(tmp_path: Path) -> None:
    lab = _lab(tmp_path, 900)
    mac = tmp_path / "mac"
    _write(mac / "ticks.jsonl", "".join(TICK_LINE % n for n in range(1, 701)))
    _write(mac / "decisions.jsonl", "d\n" * 700)
    _write(mac / "state.json", json.dumps({"tick": 1}))
    _write(mac / "last-facts.json", json.dumps({"tick": 700}))
    result = HandlerLandingStateMirror(_container(LabRunner(lab))).handle(
        _request(tmp_path)
    )
    assert result.exit_code == 0, result.reason
    assert (mac / "ticks.jsonl").read_bytes() == (lab / "ticks.jsonl").read_bytes()
    assert json.loads((mac / "last-facts.json").read_text()) == {"tick": 900}
    assert (mac / "sidecar.json").read_bytes() == (lab / "sidecar.json").read_bytes()
    assert result.files["last-facts.json"] == result.files["sidecar.json"] == "replaced"
    assert (mac / "decisions.jsonl").read_bytes() == (
        lab / "decisions.jsonl"
    ).read_bytes()
    assert (mac / "cost.jsonl").read_bytes() == (lab / "cost.jsonl").read_bytes()
    assert json.loads((mac / "state.json").read_text()) == {"tick": 900}
    assert result.lab_tick == 900
    assert result.files["ticks.jsonl"] == "appended"


def test_a_lab_file_that_differs_at_the_local_end_is_refused_and_left_alone(
    tmp_path: Path,
) -> None:
    lab = _lab(tmp_path, 900)
    mac = tmp_path / "mac"
    other = "".join(f'{{"tick": {n}, "status": "XX"}}\n' for n in range(1, 701))
    _write(mac / "ticks.jsonl", other)
    result = HandlerLandingStateMirror(_container(LabRunner(lab))).handle(
        _request(tmp_path)
    )
    assert result.exit_code == 4
    assert "ticks.jsonl" in result.reason
    assert (mac / "ticks.jsonl").read_text() == other


def test_a_lab_file_shorter_than_the_local_one_is_refused(tmp_path: Path) -> None:
    lab = _lab(tmp_path, 10)
    mac = tmp_path / "mac"
    _write(mac / "ticks.jsonl", "".join(TICK_LINE % n for n in range(1, 701)))
    result = HandlerLandingStateMirror(_container(LabRunner(lab))).handle(
        _request(tmp_path)
    )
    assert result.exit_code == 4


def test_a_loaded_mac_controller_refuses_the_pull_before_any_read(
    tmp_path: Path,
) -> None:
    runner = LabRunner(_lab(tmp_path, 5))
    result = HandlerLandingStateMirror(_container(runner)).handle(
        _request(tmp_path, loaded=True)
    )
    assert result.exit_code == 3
    assert runner.calls == []
    assert not (tmp_path / "mac" / "ticks.jsonl").exists()


@pytest.mark.parametrize("source", ["somehost", ":dir", "somehost:", "a b:dir"])
def test_a_malformed_source_is_refused(tmp_path: Path, source: str) -> None:
    result = HandlerLandingStateMirror(_container(LabRunner(tmp_path))).handle(
        _request(tmp_path, source=source)
    )
    assert result.exit_code == 2


def test_an_installed_revision_the_lab_lacks_is_moved_aside_once(
    tmp_path: Path,
) -> None:
    lab = _lab(tmp_path, 3)
    mac = tmp_path / "mac"
    _write(mac / "installed-revision.json", '{"source_commit": "old"}')
    result = HandlerLandingStateMirror(_container(LabRunner(lab))).handle(
        _request(tmp_path)
    )
    assert result.exit_code == 0, result.reason
    assert not (mac / "installed-revision.json").exists()
    assert (mac / "installed-revision.json.pre-lab-mirror").is_file()
    assert "moved to" in result.files["installed-revision.json"]


def test_a_lab_installed_revision_is_replaced_whole(tmp_path: Path) -> None:
    lab = _lab(tmp_path, 3)
    _write(lab / "installed-revision.json", '{"source_commit": "new"}')
    mac = tmp_path / "mac"
    _write(mac / "installed-revision.json", '{"source_commit": "old"}')
    result = HandlerLandingStateMirror(_container(LabRunner(lab))).handle(
        _request(tmp_path)
    )
    assert result.exit_code == 0, result.reason
    assert (
        json.loads((mac / "installed-revision.json").read_text())["source_commit"]
        == "new"
    )


def test_the_run_writes_its_evidence_with_the_lab_tick(tmp_path: Path) -> None:
    lab = _lab(tmp_path, 42)
    home = tmp_path / "home"
    state = tmp_path / "evidence"
    environ = {"HOME": str(home), SOURCE_ENV: "lab:.lab"}
    runner = LabRunner(lab)
    # The destination is the readers' path under HOME; the fake rsync maps '.lab/' to the lab directory.
    code = run_once(
        environ,
        state,
        run=runner,
        now=lambda: datetime(2026, 12, 15, 23, tzinfo=UTC),
        uid=501,
    )
    assert code == 0
    record = json.loads((state / "last-run.json").read_text())
    assert record["ok"] is True
    assert record["lab_tick"] == 42
    assert record["ts"] == "2026-12-15T23:00:00Z"
    assert (home / ".local/state/omni/landing/ticks.jsonl").is_file()


def test_the_run_refuses_without_the_declared_setting(tmp_path: Path) -> None:
    assert (
        run_once(
            {"HOME": str(tmp_path)}, tmp_path / "evidence", run=LabRunner(tmp_path)
        )
        == 2
    )
    assert (
        run_once(
            {SOURCE_ENV: "lab:.lab"}, tmp_path / "evidence", run=LabRunner(tmp_path)
        )
        == 2
    )


def test_a_refused_run_records_why(tmp_path: Path) -> None:
    state = tmp_path / "evidence"
    code = run_once(
        {"HOME": str(tmp_path / "home"), SOURCE_ENV: "lab:.lab"},
        state,
        run=LabRunner(_lab(tmp_path, 3), loaded=True),
        uid=501,
    )
    assert code == 3
    record = json.loads((state / "last-run.json").read_text())
    assert record["ok"] is False
    assert record["code"] == 3
    assert "two writers" in record["reason"]


def test_the_node_entry_point_runs_the_pull_through_its_contract(
    tmp_path: Path,
) -> None:
    assert (
        Path(inspect.getfile(NodeLandingStateMirrorEffect)).with_name("contract.yaml")
    ).is_file()
    lab = _lab(tmp_path, 4)
    result = NodeLandingStateMirrorEffect(_container(LabRunner(lab))).handle(
        _request(tmp_path)
    )
    assert result.exit_code == 0, result.reason
    assert result.lab_tick == 4
