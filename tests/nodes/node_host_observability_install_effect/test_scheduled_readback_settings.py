# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled readback reads the stall limit with the declaration it was installed with (OMN-28174, AC8).

The unit text comes from the node's own ``schedule dry-run`` command, and the run gets exactly the variables that
unit sets. Only the store behind the bus is replaced; the declaration under the overlay roots is resolved for real.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.nodes.node_host_observability_install_effect.handlers.io_stall import (
    load_stall_settings,
)
from omnimarket.nodes.node_host_observability_install_effect.runtime_observability_install import (
    main,
)
from tests.nodes.node_host_observability_install_effect.test_io_stall_alarm import (
    HIGH,
    SETTINGS,
    _Lab,
    _Store,
)

pytestmark = pytest.mark.unit

LOADER_NODE = "node_overlay_store_load_effect"


def _declare(root: Path) -> None:
    """The overlay that names the bus the settings snapshot is read from."""
    node = root / LOADER_NODE
    node.mkdir(parents=True)
    document = {"bus": "inmemory", "loaded_by": "test"}
    (node / "overlay.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")


def _dry_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], *extra: str
) -> tuple[int, str]:
    code = main(
        [
            "schedule",
            "dry-run",
            "--host",
            "host-a",
            "--python",
            str(tmp_path / "python"),
            "--omni-root",
            str(tmp_path / "root"),
            "--overlay",
            str(tmp_path / "overlay.yaml"),
            "--path-env",
            "/usr/bin",
            *extra,
        ]
    )
    return code, capsys.readouterr().out


def _unit_environment(unit: str) -> dict[str, str]:
    """What systemd would give the run: the Environment lines, then the environment file's lines."""
    pairs: list[str] = []
    for line in unit.splitlines():
        if line.startswith("Environment="):
            pairs.append(line.removeprefix("Environment="))
        elif line.startswith("EnvironmentFile=-"):
            declared = Path(line.removeprefix("EnvironmentFile=-"))
            pairs.extend(declared.read_text(encoding="utf-8").splitlines())
    return dict(pair.split("=", 1) for pair in pairs)


def _host_file(tmp_path: Path) -> tuple[Path, Path]:
    """A host's declaration file, naming the roots under which the store's bus is declared."""
    roots = tmp_path / "declared-roots"
    _declare(roots)
    declared = tmp_path / "readback.env"
    declared.write_text(f"ONEX_SKILL_OVERLAY_ROOTS={roots}\n", encoding="utf-8")
    return declared, roots


def _run_as_the_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, environ: Mapping[str, str]
) -> tuple[_Lab, Any]:
    monkeypatch.setattr(
        declared_source,
        "_store_at",
        lambda *_bus: declared_source.LaneStore(store=_Store(SETTINGS), name="fake"),
    )
    lab = _Lab(tmp_path, _Store(None))
    lab.handler.environ = environ
    lab.handler.stall_settings = load_stall_settings
    lab.stall = {"host-a": HIGH, "host-b": HIGH}
    return lab, lab.tick()


def test_installed_readback_reads_the_limit_with_its_declaration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    declared, roots = _host_file(tmp_path)
    code, unit = _dry_run(tmp_path, capsys, "--settings-env-file", str(declared))
    assert code == 0
    assert f"EnvironmentFile=-{declared}\n" in unit
    assert str(roots) not in unit  # the unit names the file and never copies it
    lab, result = _run_as_the_unit(tmp_path, monkeypatch, _unit_environment(unit))
    assert "IO STALL not judged" not in result.stdout
    assert len(lab.posts) == 2
    assert all("above 30% for 120s" in post for post in lab.posts)


def test_readback_without_a_declaration_raises_the_missing_setting_alarm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab, result = _run_as_the_unit(tmp_path, monkeypatch, {})
    assert "IO STALL not judged" in result.stdout
    assert len(lab.posts) == 1
    assert "setting" in lab.posts[0]


def test_schedule_install_without_a_declaration_file_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, unit = _dry_run(tmp_path, capsys)
    assert code == 3
    assert "ExecStart=" not in unit
