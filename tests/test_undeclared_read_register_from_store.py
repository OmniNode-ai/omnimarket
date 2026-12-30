# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The undeclared read check reads the declared_settings register through the settings store (OMN-26424, AC7).

The register is an operational setting, so it lives in the settings store and is read through the store read node, never a file
path. The overlay file stays only as the bootstrap pointer. A store that cannot be read is INDETERMINATE: never a pass, and never
a fall back to a file register.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_overlay_store_read_effect.handlers.handler_overlay_store_read import (
    OverlayAbsentError,
    OverlayStaleError,
)
from omnimarket.nodes.node_undeclared_read_check_compute.runtime_undeclared_read_check import (
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_UNREAD,
    main,
)

pytestmark = pytest.mark.unit

STORE_REGISTER = {"schema_version": 1, "declared_env": ["host:* ONEX_STORE_DECLARED=v"]}
FILE_REGISTER = {"schema_version": 1, "declared_env": ["host:* ONEX_FILE_DECLARED=v"]}


def _repo(
    tmp_path: Path, source: str, *, file_register: bool = False
) -> tuple[Path, Path]:
    roots = tmp_path / "roots"
    roots.mkdir()
    if file_register:
        (roots / "declared_settings").mkdir()
        (roots / "declared_settings" / "overlay.yaml").write_text(
            yaml.safe_dump(FILE_REGISTER)
        )
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "pkg" / "x.py").write_text(source)
    return repo, roots


def _ceiling(tmp_path: Path, count: int) -> Path:
    path = tmp_path / "ceiling.yaml"
    path.write_text(
        yaml.safe_dump({"schema_version": 1, "ceiling": {"undeclared_reads": count}})
    )
    return path


class _Reader:
    def __init__(self, document: Mapping[str, Any]) -> None:
        self.seen: list[str] = []
        self._document = document

    def __call__(self, overlay_id: str) -> Mapping[str, Any]:
        self.seen.append(overlay_id)
        return self._document


def _reader(document: Mapping[str, Any]) -> Any:
    return _Reader(document)


def _run(repo: Path, roots: Path, ceiling: Path, reader: Any) -> int:
    return main(
        [
            "--tree-ceiling",
            str(ceiling),
            "--repo-root",
            str(repo),
            "--overlays-root",
            str(roots),
            "--register-from-store",
        ],
        register_reader=reader,
    )


def test_a_read_the_store_register_declares_passes_and_the_store_was_asked_by_id(
    tmp_path: Path,
) -> None:
    repo, roots = _repo(tmp_path, 'a = os.environ["ONEX_STORE_DECLARED"]\n')
    reader = _reader(STORE_REGISTER)
    assert _run(repo, roots, _ceiling(tmp_path, 0), reader) == EXIT_OK
    assert reader.seen == ["declared_settings"]


def test_a_read_the_store_register_does_not_declare_is_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, roots = _repo(tmp_path, 'a = os.environ["ONEX_NOT_DECLARED"]\n')
    assert (
        _run(repo, roots, _ceiling(tmp_path, 0), _reader(STORE_REGISTER))
        == EXIT_REFUSED
    )
    assert "reads env ONEX_NOT_DECLARED" in capsys.readouterr().err
    assert _run(repo, roots, _ceiling(tmp_path, 1), _reader(STORE_REGISTER)) == EXIT_OK


def test_the_file_register_is_not_read_when_the_store_is(tmp_path: Path) -> None:
    repo, roots = _repo(
        tmp_path, 'a = os.environ["ONEX_FILE_DECLARED"]\n', file_register=True
    )
    assert _run(repo, roots, _ceiling(tmp_path, 1), _reader(STORE_REGISTER)) == EXIT_OK


@pytest.mark.parametrize(
    "failure", [OverlayAbsentError("no snapshot"), OverlayStaleError("too old")]
)
def test_an_unreadable_store_is_indeterminate_never_a_pass(
    tmp_path: Path, failure: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, roots = _repo(
        tmp_path, 'a = os.environ["ONEX_FILE_DECLARED"]\n', file_register=True
    )

    def broken(overlay_id: str) -> Mapping[str, Any]:
        raise failure

    assert _run(repo, roots, _ceiling(tmp_path, 0), broken) == EXIT_UNREAD
    assert "INDETERMINATE" in capsys.readouterr().err


def test_a_store_document_that_is_not_a_register_is_indeterminate(
    tmp_path: Path,
) -> None:
    repo, roots = _repo(tmp_path, 'a = os.environ["ONEX_X"]\n')
    assert _run(repo, roots, _ceiling(tmp_path, 0), _reader({})) == EXIT_UNREAD


def test_the_diff_check_reads_the_register_from_the_store_too(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    diff = tmp_path / "c.diff"
    diff.write_text(
        "diff --git a/src/pkg/x.py b/src/pkg/x.py\n--- /dev/null\n+++ b/src/pkg/x.py\n"
        '@@ -0,0 +1,1 @@\n+a = os.environ["ONEX_NOT_DECLARED"]\n'
    )
    args = ["--diff-file", str(diff), "--register-from-store"]
    assert main(args, register_reader=_reader(STORE_REGISTER)) == EXIT_REFUSED

    def broken(overlay_id: str) -> Mapping[str, Any]:
        raise OverlayAbsentError("no snapshot")

    assert main(args, register_reader=broken) == EXIT_UNREAD
    assert "INDETERMINATE" in capsys.readouterr().err
