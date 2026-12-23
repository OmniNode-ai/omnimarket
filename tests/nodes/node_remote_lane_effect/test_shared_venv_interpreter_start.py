# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ready mark is not proof of an interpreter (OMN-27883): the shared plugin venv is started before it is reused.

The recorded fault: a shared environment kept its ready mark while every interpreter link in it, and in the trees linked to
it, no longer resolved, and each lane placed there ended setup-failed.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_remote_lane_effect.handlers import (
    HandlerRemoteLaneSharedVenv,
)
from omnimarket.nodes.node_remote_lane_effect.handlers.plugin_shared_venv import (
    READY,
    SharedVenvError,
    ensure_tree_venv,
)
from omnimarket.nodes.node_remote_lane_effect.models import (
    ModelRemoteLaneSharedVenvRequest,
)
from tests.nodes.node_remote_lane_effect.test_plugin_shared_venv import (
    _imports,
    _log,
    _request,
    _run_script,
    _script,
    _tree,
    store,
    uv,
)

__all__ = ["store", "uv"]

TREE = "omniclaude-aaaaaaaaaaaa"
GONE = "/nonexistent/python/bin/python3"


def _dangle_links(venv: Path) -> None:
    """Point every interpreter link that names an interpreter outside the venv at a path that is not there."""
    for link in (venv / "bin").glob("python*"):
        if link.is_symlink() and os.path.isabs(os.readlink(link)):
            link.unlink()
            link.symlink_to(GONE)


def _fail_to_start(venv: Path) -> None:
    """Replace the venv's python3 with a file that resolves and is executable but exits non-zero."""
    python = venv / "bin" / "python3"
    python.unlink()
    python.write_text("#!/bin/sh\nexit 127\n")
    python.chmod(0o755)


def _place(store: Path, uv: Path, tree: Path) -> Any:
    return HandlerRemoteLaneSharedVenv().handle(_request(tree, store, uv))


@pytest.mark.parametrize("break_it", [_dangle_links, _fail_to_start])
def test_a_ready_shared_venv_whose_interpreter_does_not_start_is_rebuilt(
    uv: Path, store: Path, tmp_path: Path, break_it: Any
) -> None:
    tree = _tree(store, TREE)
    first = _place(store, uv, tree)
    shared = store / "venvs" / first.key
    break_it(shared)
    break_it(tree / ".venv")
    assert (shared / READY).is_file()
    again = _place(store, uv, tree)
    assert (again.ok, again.built, again.linked) == (True, True, True), again.detail
    assert _imports(tree).startswith(f"7 {TREE}")
    assert _log(tmp_path).count("sync --frozen") == 2


def test_a_new_tree_on_a_broken_ready_venv_gets_a_rebuilt_one(
    uv: Path, store: Path
) -> None:
    first = _place(store, uv, _tree(store, TREE))
    _dangle_links(store / "venvs" / first.key)
    second = _tree(store, "omniclaude-bbbbbbbbbbbb")
    result = _place(store, uv, second)
    assert (result.ok, result.built) == (True, True), result.detail
    assert _imports(second).startswith("7 omniclaude-bbbbbbbbbbbb")


def test_a_tree_link_that_does_not_start_is_relinked_without_a_rebuild(
    uv: Path, store: Path, tmp_path: Path
) -> None:
    tree = _tree(store, TREE)
    _place(store, uv, tree)
    _fail_to_start(tree / ".venv")
    again = _place(store, uv, tree)
    assert (again.ok, again.built, again.linked) == (True, False, True), again.detail
    assert _imports(tree).startswith(f"7 {TREE}")
    assert _log(tmp_path).count("sync --frozen") == 1


def test_a_broken_venv_whose_rebuild_fails_is_refused_and_loses_its_ready_mark(
    uv: Path, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _tree(store, TREE)
    first = _place(store, uv, tree)
    _dangle_links(store / "venvs" / first.key)
    _dangle_links(tree / ".venv")
    monkeypatch.setenv("FAKE_UV_FAIL", "sync")
    result = _place(store, uv, tree)
    assert (result.ok, result.refusal) == (False, "uv-failed")
    assert not (store / "venvs" / first.key / READY).exists()


def test_a_build_whose_interpreter_does_not_start_is_never_marked_ready(
    uv: Path, store: Path
) -> None:
    tree = _tree(store, TREE)

    def broken_sync(argv: list[str], **kwargs: Any) -> Any:
        done = subprocess.run(argv, **kwargs)
        if argv[1] == "sync":
            _fail_to_start(Path(kwargs["env"]["UV_PROJECT_ENVIRONMENT"]))
        return done

    with pytest.raises(SharedVenvError) as refused:
        ensure_tree_venv(tree, store, uv=str(uv), run=broken_sync)
    assert refused.value.code == "shared-venv-no-interpreter"
    assert not list((store / "venvs").glob(f"*/{READY}"))


def test_an_interpreter_start_that_times_out_is_refused_and_removes_nothing(
    uv: Path, store: Path
) -> None:
    tree = _tree(store, TREE)
    first = _place(store, uv, tree)
    shared = store / "venvs" / first.key
    python = shared / "bin" / "python3"
    python.unlink()
    python.write_text("#!/bin/sh\nexec sleep 30\n")
    python.chmod(0o755)
    result = HandlerRemoteLaneSharedVenv().handle(
        ModelRemoteLaneSharedVenvRequest(
            tree=str(tree), store_root=str(store), uv=str(uv), build_timeout_s=2
        )
    )
    assert (result.ok, result.refusal) == (False, "interpreter-timeout")
    assert (shared / READY).is_file()


def test_the_script_the_host_runs_rebuilds_a_broken_ready_venv(
    uv: Path, store: Path
) -> None:
    tree = _tree(store, TREE)
    first = _place(store, uv, tree)
    _dangle_links(store / "venvs" / first.key)
    _dangle_links(tree / ".venv")
    done = _run_script(_script(), store, tree, uv)
    assert done.returncode == 0, done.stdout + done.stderr
    assert '"built": true' in done.stdout
    assert _imports(tree).startswith(f"7 {TREE}")
