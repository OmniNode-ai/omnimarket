# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every work unit gives uv the host account's Python directory (OMN-28167)."""

from __future__ import annotations

import pwd
import sys
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import pytest
import yaml

from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    HandlerLabWorkUnitEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_settings import (
    ModelLabWorkSettings,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitRequest,
    WorkKind,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import (
    LocalShellLabWorkExecutor,
    local_shell_work_runner,
)
from tests.helpers.lab_test_harness_fakes import REPO, make_origin

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("kind", "custom_dir"),
    [(kind, None) for kind in get_args(WorkKind)] + [("other", "custom/interpreters")],
)
@pytest.mark.asyncio
async def test_unit_uses_host_python_dir(
    kind: WorkKind,
    custom_dir: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url, sha = make_origin(tmp_path)
    account = tmp_path / "account"
    real_uv = tmp_path / "shared-uv"
    (real_uv / "python").mkdir(parents=True)
    share = account / ".local" / "share"
    share.mkdir(parents=True)
    (share / "uv").symlink_to(real_uv, target_is_directory=True)
    monkeypatch.setattr(
        pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=str(account))
    )
    monkeypatch.delenv("UV_PYTHON_INSTALL_DIR", raising=False)
    prefix: list[str] = []
    home = account
    expected = real_uv / "python"
    if custom_dir is not None:
        contract = files("omnimarket.nodes.node_lab_work_unit_effect") / "contract.yaml"
        data = yaml.safe_load(contract.read_text(encoding="utf-8"))
        data["test_run"]["uv_python_install_dir"] = custom_dir
        (tmp_path / "contract.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        monkeypatch.setattr(local_shell_work_runner, "files", lambda _name: tmp_path)
        home = tmp_path / "temporary-service-home"
        home.mkdir()
        expected = account / custom_dir
    monkeypatch.setenv("HOME", str(home))
    if kind == "lint":
        home = tmp_path / "temporary-home"
        home.mkdir()
        prefix = ["env", f"HOME={home}", f"UV_PYTHON_INSTALL_DIR={home}/python"]
    elif kind == "build":
        monkeypatch.setenv("UV_PYTHON_INSTALL_DIR", str(tmp_path / "inherited"))

    handler = HandlerLabWorkUnitEffect(
        "host",
        LocalShellLabWorkExecutor(tmp_path / "work", url_base=url),
        allowed_executables=frozenset({Path(sys.executable).name}),
        settings_reader=lambda _overlay_id: ModelLabWorkSettings(),
    )
    probe = """
import os, sys
if os.environ["HOME"] != sys.argv[1]:
    sys.exit("command HOME changed")
if os.environ["LAB_WORK_UNIT_ID"] != "unit-uv-python":
    sys.exit("work unit id changed")
if os.environ.get("UV_PYTHON_INSTALL_DIR") != sys.argv[2]:
    sys.exit("uv did not receive the host Python directory")
"""
    receipt = await handler.handle(
        ModelLabWorkUnitRequest(
            work_unit_id="unit-uv-python",
            target_host="host",
            repo=REPO,
            commit_sha=sha,
            argv=[
                *prefix,
                sys.executable,
                "-c",
                probe,
                str(home),
                str(expected),
            ],
            kind=kind,
            lane="unit-test",
        )
    )
    assert receipt.exit_code == 0, (receipt.detail, receipt.output_tail)
