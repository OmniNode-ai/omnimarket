# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Kept-by-name paths: a child-stat failure and the stored word list through handle.

Every file below is made up and empty of meaning. The pass judges names only: it opens none of them.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_temp_retention_effect.handlers import (
    handler_temp_retention as handler,
)
from omnimarket.nodes.node_temp_retention_effect.models.model_temp_retention import (
    ModelRetentionPass,
    ModelRetentionWindows,
    ModelTempRetentionHost,
    ModelTempRoot,
)
from omnimarket.nodes.node_temp_retention_effect.models.model_temp_retention_request import (
    ModelTempRetentionRequest,
)

pytestmark = pytest.mark.unit

# The pass runs a day after the fixtures are written, so every fixture is past the window.
LATER = 24 * 3600.0


@pytest.fixture
def root(tmp_path: Path) -> Iterator[Path]:
    made = tmp_path / "tmp"
    made.mkdir()
    yield made
    for folder, _folders, _files in os.walk(made):
        os.chmod(folder, 0o700)


def make(root: Path, relative: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("made up\n")
    return path


def run(
    root: Path,
    *,
    words: tuple[str, ...] | None = None,
    dry_run: bool = False,
    references: Callable[[], handler.ProcessReferences | None] | None = None,
) -> ModelRetentionPass:
    row = ModelTempRetentionHost(
        name="pool-a",
        scheduler="systemd-user",
        windows=ModelRetentionWindows(
            retain_hours=12, pressure_percent=80, pressure_retain_hours=2
        ),
        temp_roots=(ModelTempRoot(path=str(root)),),
    )
    return handler.run_pass(
        row,
        handler.load_bounds(),
        now=time.time() + LATER,
        uid=os.getuid(),
        dry_run=dry_run,
        references=references or handler.ProcessReferences,
        used_percent=lambda _path: 10.0,
        sensitive_words=words,
    )


def reasons(result: ModelRetentionPass) -> dict[str, str]:
    return {Path(e.path).name: e.reason for e in result.kept_named}


class _FailingStatEntry:
    def __init__(self, real: Any) -> None:
        self._real = real
        self.name = real.name
        self.path = real.path

    def stat(self, follow_symlinks: bool = True) -> Any:
        raise OSError(5, "made-up input/output error")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


class _FailingStatScandir:
    def __init__(self, real: Any) -> None:
        self._real = real

    def __enter__(self) -> Iterator[_FailingStatEntry]:
        return (_FailingStatEntry(entry) for entry in self._real)

    def __exit__(self, *exc: Any) -> None:
        self._real.close()


def test_a_child_stat_failure_keeps_the_entry_as_unreadable(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make(root, "job/inner/notes")
    make(root, "plain/notes")
    real = os.scandir

    def wrapped(path: Any = ".") -> Any:
        if str(path).endswith("job/inner"):
            return _FailingStatScandir(real(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", wrapped)

    result = run(root)
    # The fixture teardown walks the tree with the real scandir.
    monkeypatch.undo()

    assert result.removed == (str(root / "plain"),)
    assert (root / "job/inner/notes").is_file()
    assert reasons(result)["job"] == "unreadable folder (in job/inner)"


def test_handle_passes_the_stored_word_list_to_the_pass(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(handler, "load_sensitive_words", lambda: ("made-up-word",))
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "hosts": [
                    {
                        "name": "pool-a",
                        "scheduler": "systemd-user",
                        "windows": {
                            "retain_hours": 12,
                            "pressure_percent": 80,
                            "pressure_retain_hours": 2,
                        },
                        "temp_roots": [{"path": str(root)}],
                    }
                ]
            }
        )
    )
    make(root, "holds-made-up-word/notes")
    make(root, "plain/notes")

    handler_instance = handler.HandlerTempRetention(
        now=lambda: time.time() + LATER,
        references=handler.ProcessReferences,
    )
    result = handler_instance.handle(
        ModelTempRetentionRequest(host_name="pool-a", overlay_file=str(overlay))
    )

    assert result.removed == (str(root / "plain"),)
    assert (root / "holds-made-up-word/notes").is_file()
    assert (
        reasons(result)["holds-made-up-word"]
        == "sensitive name: made-up-word (own name)"
    )
