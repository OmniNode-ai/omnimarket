# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The serve unit installer turns the lab write fence on from the settings store (OMN-28167 AC122).

A host's units are fenced when its serve's environment holds ``ONEX_LANE_WRITE_FENCE``. The installer writes that line
only when the host's row of the settings record ``lane_write_fence`` says ``install_in_serve``, and removes it when the row
stops saying so. The last test runs a command behind the words the installer rendered, under a real kernel fence.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

import omnimarket
from omnimarket.handlers.node_overlay_reader import NodeOverlayStoreUnansweredError
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.overlay_documents.model_lane_write_fence_overlay import (
    ModelLaneWriteFenceOverlay,
)
from omnimarket.models.overlay_store import ModelOverlayStoreRecord
from omnimarket.models.overlay_store.model_overlay_store import document_digest
from tests.nodes.node_host_installer_serve_units.test_host_serve_units import (
    REFRESH_ENV,
    SERVE_ENV,
    Host,
    _lines,
)

VAR = "ONEX_LANE_WRITE_FENCE"
MODULE = "omnimarket.nodes.node_lane_guard_unit_effect.runtime_lane_write_fence"
# a file system no test folder lies on: a test machine may have one drive for everything
NO_DRIVE = "/proc"


def _document(
    tmp_path: Path, *, switch: bool | None, name: str = "pool-a"
) -> dict[str, object]:
    row: dict[str, object] = {
        "writable": [str(tmp_path / "shared")],
        "temp_root": str(tmp_path / "temp"),
        "system_drive": NO_DRIVE,
        "closed_sockets": ["/run/onex-test-absent.sock"],
    }
    if switch is not None:
        row["install_in_serve"] = switch
    return {"hosts": {name: row}}


def _record(
    document: dict[str, object] | None,
) -> Callable[[], ModelLaneWriteFenceOverlay | None]:
    return lambda: (
        None
        if document is None
        else ModelLaneWriteFenceOverlay.model_validate(document)
    )


def _host_copy(host: Host, document: dict[str, object]) -> Path:
    """The copy of the record the host keeps, which is what the fence itself reads."""
    root = host.home / ".local/state/onex/overlay-store"
    now = datetime.now(UTC)
    FileOverlaySnapshot(root).write(
        ModelOverlayStoreRecord(
            overlay_id="lane_write_fence",
            digest=document_digest(document),
            document=document,
            source_ref="lane_write_fence@test",
            loaded_by="test",
            loaded_at=now,
        ),
        written_at=now,
    )
    return root


def _words(value: str) -> list[str]:
    """The environment file's value as systemd reads it."""
    words = json.loads(shlex.split(value)[0])
    assert isinstance(words, list)
    return words


def test_write_fence_row_on_writes_the_words_into_the_serve_environment_alone(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    document = _document(tmp_path, switch=True)
    _host_copy(host, document)
    result = host.handler(fence=_record(document)).handle(host.request())
    assert result.status == "success", result.stderr
    serve = _lines(result.environments[SERVE_ENV])
    assert _words(serve[VAR]) == [str(host.python), "-I", "-m", MODULE, "--"]
    assert VAR not in _lines(result.environments[REFRESH_ENV])


@pytest.mark.parametrize("case", ["no record", "no cell", "off", "another host"])
def test_write_fence_is_off_unless_the_host_row_says_on(
    tmp_path: Path, case: str
) -> None:
    host = Host(tmp_path)
    document = {
        "no record": None,
        "no cell": _document(tmp_path, switch=None),
        "off": _document(tmp_path, switch=False),
        "another host": _document(tmp_path, switch=True, name="pool-b"),
    }[case]
    result = host.handler(fence=_record(document)).handle(host.request())
    assert result.status == "success", result.stderr
    assert VAR not in result.environments[SERVE_ENV]


def test_write_fence_a_store_that_does_not_answer_refuses(tmp_path: Path) -> None:
    host = Host(tmp_path)

    def unanswered() -> ModelLaneWriteFenceOverlay | None:
        raise NodeOverlayStoreUnansweredError("lane_write_fence: no answer")

    result = host.handler(fence=unanswered).handle(host.request(mode="install"))
    assert (result.status, result.reason) == ("refused", "write-fence-record-unread")
    assert not (host.home / ".config").exists()


@pytest.mark.parametrize("held", ["nothing", "another host", "a broken file"])
def test_write_fence_on_is_refused_while_the_host_copy_holds_no_row(
    tmp_path: Path, held: str
) -> None:
    host = Host(tmp_path)
    if held != "nothing":
        root = _host_copy(
            host,
            _document(tmp_path, switch=True, name="pool-b"),
        )
        if held == "a broken file":
            FileOverlaySnapshot(root).path_of("lane_write_fence").write_text("{")
    result = host.handler(fence=_record(_document(tmp_path, switch=True))).handle(
        host.request(mode="install")
    )
    assert (result.status, result.reason) == ("refused", "write-fence-not-on-host")
    assert not (host.home / ".config").exists()


def test_write_fence_is_refused_for_a_launchd_host(tmp_path: Path) -> None:
    host = Host(tmp_path)
    document = _document(tmp_path, switch=True)
    _host_copy(host, document)
    result = host.handler(fence=_record(document)).handle(
        host.request(platform="launchd")
    )
    assert (result.status, result.reason) == ("refused", "write-fence-linux-only")


def test_write_fence_way_back_the_next_install_removes_the_line_and_restarts(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    on = _document(tmp_path, switch=True)
    _host_copy(host, on)
    first = host.handler(fence=_record(on)).handle(host.request(mode="install"))
    assert first.status == "success", first.stderr
    installed = [p for p in host.home.rglob("*") if p.is_file()]
    fenced = [p for p in installed if VAR.encode() + b"=" in p.read_bytes()]
    assert len(fenced) == 1
    host.active, host.commands[:] = "active\n", []
    off = _record(_document(tmp_path, switch=False))
    second = host.handler(fence=off).handle(host.request(mode="install"))
    assert second.status == "success", second.stderr
    assert VAR not in fenced[0].read_text()
    assert ["systemctl", "--user", "restart"] in [c[:3] for c in host.commands]


def test_write_fence_rendered_words_refuse_a_write_outside_the_declared_paths(
    tmp_path: Path,
) -> None:
    """AC122 through the installer: the words it writes start a command behind the real kernel fence."""
    host = Host(tmp_path)
    # the stand-in serve python runs the omnimarket under test, however this interpreter came by it, so it drops -I
    source = Path(omnimarket.__file__).resolve().parents[1]
    host.python.write_text(
        f'#!/bin/sh\nshift\nPYTHONPATH={shlex.quote(str(source))} exec {shlex.quote(sys.executable)} "$@"\n'
    )
    document = _document(tmp_path, switch=True)
    store_root = _host_copy(host, document)
    result = host.handler(fence=_record(document)).handle(host.request())
    assert result.status == "success", result.stderr
    words = _words(_lines(result.environments[SERVE_ENV])[VAR])
    assert words.pop() == "--"
    for folder in ("shared", "outside", "run", "temp/one"):
        (tmp_path / folder).mkdir(parents=True)
    # the options the lab work unit runner adds to the serve's words
    words += ["--host", "pool-a", "--store-root", str(store_root)]
    words += ["--temp-dir", str(tmp_path / "temp/one"), "--"]
    script = f"echo in > {tmp_path}/shared/good; echo out > {tmp_path}/outside/bad"
    done = subprocess.run(
        [*words, "sh", "-c", script],
        cwd=tmp_path / "run",
        env={"PATH": os.environ["PATH"], "HOME": str(host.home)},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert '"fenced": true' in done.stderr, done.stderr
    assert done.returncode != 0, done.stderr
    assert (tmp_path / "shared/good").read_text() == "in\n"
    assert not (tmp_path / "outside/bad").exists()
    assert f"{tmp_path}/outside/bad" in done.stderr
