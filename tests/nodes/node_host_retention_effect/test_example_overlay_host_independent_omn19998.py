"""The example overlay's declarations hold on a host whose runner roots are symlinks (OMN-19998).

A CI shard that ran test_host_retention_seams.py on a host where /data/scratch/runners/<id>/work is a
symlink failed both example-overlay tests with "is a symlink or sits under one", though the overlay and
the code were unchanged. The roots are read from the real disk; the tests now read them as written.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    load_bounds,
    validate_declarations,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionOverlay,
)

NODE_DIR = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_host_retention_effect"
)
SCRATCH = "/data/scratch"


def simulate_symlinked_scratch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make /data/scratch a symlink to /mnt/elsewhere/scratch for every path read."""
    real = os.path.realpath

    def realpath(path: str, **kwargs: object) -> str:
        text = os.fspath(path)
        if text.startswith(SCRATCH):
            return "/mnt/elsewhere/scratch" + text[len(SCRATCH) :]
        return real(path)

    monkeypatch.setattr(os.path, "realpath", realpath)
    monkeypatch.setattr(
        Path, "is_symlink", lambda self: str(self).startswith(f"{SCRATCH}/runners/")
    )


def example_overlay() -> ModelHostRetentionOverlay:
    return ModelHostRetentionOverlay.model_validate(
        yaml.safe_load((NODE_DIR / "overlay.example.yaml").read_text())
    )


def test_control_a_symlinked_scratch_root_is_refused_when_the_disk_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    monkeypatch.setenv("HOST_OWNER_HOME", str(tmp_path.resolve()))
    simulate_symlinked_scratch(monkeypatch)
    refusals = [
        text
        for row in example_overlay().hosts
        for text in validate_declarations(row, load_bounds())
    ]
    assert any("is a symlink or sits under one" in text for text in refusals)


def test_the_example_overlay_holds_on_a_host_whose_runner_roots_are_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    monkeypatch.setenv("HOST_OWNER_HOME", str(tmp_path.resolve()))
    simulate_symlinked_scratch(monkeypatch)
    request.getfixturevalue("declared_paths_as_written")
    bounds = load_bounds()
    for row in example_overlay().hosts:
        assert validate_declarations(row, bounds) == [], row.name
