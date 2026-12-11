# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The omnidash host unit starts its program through the host store reader (OMN-27050, split from OMN-24239).

Operator rulings 2026-12-08T13:10:12Z and 13:15:15Z move every host env file into the settings store. The omnidash
serve unit used to read ``omnidash.declared.env`` through an EnvironmentFile line. It now starts the server entry
through ``runtime_host_store_env.py``, which reads each declared name from a store key and runs the program only when
every name answers. Only names appear here, never a value.
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from omnimarket.models.model_omnidash_host import store_key_of
from omnimarket.nodes.node_omnidash_host_effect.handlers.adapter_omnidash_host_install import (
    render_units,
)
from tests.test_omnidash_host_effect import load_schedule, row

pytestmark = pytest.mark.unit

NAMES = ("OMNIDASH_DATA_SOURCE", "OMNIDASH_SECRET_STORE_PATH")


def _service(tmp_path: Path, **extra: object) -> str:
    host = row(
        tmp_path,
        name="host-a",
        mode="serve",
        serve_ref="a" * 40,
        store_names=list(NAMES),
        registry_root=str(tmp_path / "registry"),
        **extra,
    )
    return render_units(
        load_schedule(), host, overlay_path=tmp_path / "o.yaml", home=tmp_path / "home"
    )[0]


def _exec_words(service: str) -> list[str]:
    line = next(x for x in service.splitlines() if x.startswith("ExecStart="))
    return shlex.split(line.removeprefix("ExecStart="))


def test_the_unit_has_no_environment_file_line(tmp_path: Path) -> None:
    service = _service(tmp_path)
    assert "EnvironmentFile" not in service
    assert ".declared.env" not in service


def test_the_unit_starts_its_program_through_the_host_store_reader(
    tmp_path: Path,
) -> None:
    schedule = load_schedule()
    words = _exec_words(_service(tmp_path))
    assert words[0] == "/usr/bin/python3"
    assert words[1] == f"{tmp_path}/registry/{schedule.store_reader}"
    assert words[1].endswith("/runtime_host_store_env.py")
    assert words[2] == f"{tmp_path}/home/{load_schedule().store_identity_file}"
    assert words[3:7] == ["--folder", "/shared/env", "--timeout-seconds", "10"]
    split = words.index("--")
    host = row(tmp_path, name="host-a")
    assert words[7:split] == [f"{n}={store_key_of(host, n)}" for n in NAMES]
    assert all(w.split("=")[1].startswith("HOST_A_OMNIDASH_") for w in words[7:split])
    assert words[split + 1].endswith(f"/{schedule.serve_runner}")
    assert words[split + 2] == schedule.serve_entry


def test_the_program_sits_after_the_reader_so_an_unanswered_name_starts_nothing(
    tmp_path: Path,
) -> None:
    words = _exec_words(_service(tmp_path))
    # Nothing but the reader's own words stands before "--": the program is the reader's child, never started by systemd.
    assert words.count("--") == 1
    assert words.index("--") < len(words) - 1
    assert words[1].endswith("/runtime_host_store_env.py")


def test_a_row_naming_store_names_and_env_files_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="store_names replace env_files"):
        row(
            tmp_path,
            mode="serve",
            serve_ref="a" * 40,
            store_names=["OMNIDASH_DATA_SOURCE"],
            registry_root="/r",
            env_files=[str(tmp_path / "a.env")],
        )


def test_a_row_naming_store_names_and_declared_env_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="store_names replace env_files"):
        row(
            tmp_path,
            mode="serve",
            serve_ref="a" * 40,
            store_names=["OMNIDASH_DATA_SOURCE"],
            registry_root="/r",
            env={"OMNIDASH_DATA_SOURCE": "http"},
        )
