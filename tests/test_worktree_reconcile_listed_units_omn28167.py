# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A system unit on the stored list is passed over, by name, and nothing else is (OMN-28167).

The reconcile pass keeps every tree when one environment file of one unit cannot be read.
The settings store holds a list of system units of other programs whose environment file
the run user may not read. Only a unit on that list is passed over; every other unreadable
file keeps refusing. Host and unit names here are synthetic.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest
from pydantic import JsonValue, ValidationError

from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_worktree_reconcile_effect import (
    runtime_worktree_reconcile as runtime,
)
from omnimarket.nodes.node_worktree_reconcile_effect.handlers import (
    handler_systemd_unit_roots,
)
from omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_units import (
    UnitSnapshotError,
)
from omnimarket.nodes.node_worktree_reconcile_effect.handlers.handler_systemd_unit_roots import (
    SystemdUnitRootReader,
    load_stored_unit_list,
)
from omnimarket.nodes.node_worktree_reconcile_effect.models.model_unreadable_unit_list import (
    ModelUnreadableUnitList,
)
from tests.test_worktree_reconcile_effect import (
    FakeMergedPrReader,
    probe_for,
    run_with,
    squash_merged_then_moved_on,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

LISTED = "other-program.service"
UNLISTED = "another-program.service"
RUNS_FROM = "/srv/registry/omni_worktrees/OMN-1/omnimarket"
ENV_FILE = "/etc/other-program/other-program.conf"
CONTENT_SENTINEL = "content-sentinel-never-in-a-probe-error"
OVERLAY_ID = "worktree_reconcile_units"
KEY = "units_with_unreadable_environment"
REASON = "environment_file_unreadable_listed_unit"


class _Systemctl:
    """A scripted systemctl over installed units, each with its definition text, per scope."""

    def __init__(self, **scopes: Mapping[str, str]) -> None:
        self.scopes = {f"--{scope}": units for scope, units in scopes.items()}

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        units = self.scopes.get(command[1], {})
        out = ""
        if command[2] == "list-unit-files":
            out = "".join(f"{name} enabled -\n" for name in units)
        elif command[2] == "cat":
            out = "".join(
                f"# /etc/systemd/system/{name}\n{text}" for name, text in units.items()
            )
        return subprocess.CompletedProcess(list(command), 0, out, "")


def _unit(env_file: str = ENV_FILE, runs_from: str = "/usr/lib/other-program") -> str:
    return f"[Service]\nEnvironmentFile=-{env_file}\nExecStart={runs_from}/bin/serve\n"


def _denied(_path: str) -> str:
    raise PermissionError(13, "Permission denied")


class _Listed:
    """The stored list, counting how often it is read."""

    def __init__(self, *units: str, error: Exception | None = None) -> None:
        self.units = frozenset(units)
        self.error = error
        self.reads = 0

    def __call__(self) -> frozenset[str]:
        self.reads += 1
        if self.error is not None:
            raise self.error
        return self.units


def _reader(
    unit_list: Callable[[], frozenset[str]] | None,
    *,
    read_file: Callable[[str], str] = _denied,
    **scopes: Mapping[str, str],
) -> SystemdUnitRootReader:
    return SystemdUnitRootReader(
        run=_Systemctl(**scopes), read_file=read_file, unit_list=unit_list
    )


def test_a_listed_system_unit_is_passed_over_by_name() -> None:
    roots = _reader(_Listed(LISTED), system={LISTED: _unit(runs_from=RUNS_FROM)}).read()
    assert [(s.unit, s.reason, s.path) for s in roots.skipped] == [
        (LISTED, REASON, ENV_FILE)
    ]
    # The paths the unit definition itself names still hold their trees.
    assert roots.naming(RUNS_FROM) == LISTED


def test_a_file_named_twice_by_one_listed_unit_is_named_once() -> None:
    text = _unit() + f"EnvironmentFile=-{ENV_FILE}\n"
    roots = _reader(_Listed(LISTED), system={LISTED: text}).read()
    assert [s.unit for s in roots.skipped] == [LISTED]


def test_a_unit_not_on_the_list_keeps_refusing_with_the_same_words() -> None:
    reader = _reader(_Listed(LISTED), system={UNLISTED: _unit()})
    with pytest.raises(UnitSnapshotError) as raised:
        reader.read()
    assert str(raised.value) == f"environment file {ENV_FILE}: PermissionError"


def test_the_list_names_units_not_files() -> None:
    """A second unit that names the same file is not passed over with the first."""
    reader = _reader(_Listed(LISTED), system={LISTED: _unit(), UNLISTED: _unit()})
    with pytest.raises(UnitSnapshotError):
        reader.read()


def test_a_user_unit_of_a_listed_name_keeps_refusing() -> None:
    reader = _reader(_Listed(LISTED), user={LISTED: _unit()})
    with pytest.raises(UnitSnapshotError):
        reader.read()


@pytest.mark.parametrize("unit_list", [None, _Listed()])
def test_with_no_stored_unit_nothing_is_passed_over(
    unit_list: Callable[[], frozenset[str]] | None,
) -> None:
    with pytest.raises(UnitSnapshotError) as raised:
        _reader(unit_list, system={LISTED: _unit()}).read()
    assert str(raised.value) == f"environment file {ENV_FILE}: PermissionError"


@pytest.mark.parametrize(
    ("failure", "words"),
    [
        (OSError(5, "Input/output error"), f"environment file {ENV_FILE}: OSError"),
        (
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
            f"environment file {ENV_FILE}: UnicodeDecodeError",
        ),
        (
            FileNotFoundError(2, "No such file or directory"),
            f"environment file {ENV_FILE} is missing",
        ),
    ],
)
def test_a_listed_unit_is_passed_over_only_for_a_permission_refusal(
    failure: Exception, words: str
) -> None:
    def fail(_path: str) -> str:
        raise failure

    # No leading "-": the file is required, so a missing one refuses too.
    text = f"[Service]\nEnvironmentFile={ENV_FILE}\n"
    reader = _reader(_Listed(LISTED), read_file=fail, system={LISTED: text})
    with pytest.raises(UnitSnapshotError) as raised:
        reader.read()
    assert str(raised.value) == words


def test_a_list_that_cannot_be_read_passes_over_nothing_and_says_so() -> None:
    unit_list = _Listed(error=RuntimeError(CONTENT_SENTINEL))
    with pytest.raises(UnitSnapshotError) as raised:
        _reader(unit_list, system={LISTED: _unit()}).read()
    assert str(raised.value) == (
        f"environment file {ENV_FILE}: PermissionError; unit list unread: RuntimeError"
    )


def test_the_list_is_read_once_and_only_when_a_system_file_refuses() -> None:
    unused = _Listed(LISTED)
    _reader(unused, read_file=lambda _path: "", system={LISTED: _unit()}).read()
    assert unused.reads == 0
    used = _Listed(LISTED)
    reader = _reader(used, system={LISTED: _unit()})
    reader.read()
    reader.read()
    assert used.reads == 1


def test_a_listed_unit_keeps_no_tree_and_is_named_in_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, head = squash_merged_then_moved_on(tmp_path)
    reader = FakeMergedPrReader(frozenset({head}))
    units = _reader(_Listed(LISTED), system={LISTED: _unit()})
    result = run_with(probe_for(reader, monkeypatch, units=units), root, monkeypatch)
    row = result.decided_events[0]
    assert row.facts.probe_errors == ()
    assert row.outcome == "removed"
    assert not path.exists()
    assert result.completed_event.failures == 0
    assert [(s.unit, s.reason) for s in result.skipped_units] == [(LISTED, REASON)]


class _Store:
    def __init__(self, document: object = None, *, down: bool = False) -> None:
        self.document = document
        self.down = down
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        self.asked.append(overlay_id)
        if self.down:
            raise ConnectionError("no answer")
        return None if self.document is None else {"document": self.document}


def test_the_loader_reads_its_record() -> None:
    store = _Store({KEY: [LISTED]})
    assert load_stored_unit_list({}, store=store) == frozenset({LISTED})
    assert store.asked == [OVERLAY_ID]
    assert load_stored_unit_list({}, store=_Store()) == frozenset()


def test_the_loader_refuses_a_store_that_does_not_answer() -> None:
    with pytest.raises(Exception, match="did not answer"):
        load_stored_unit_list({}, store=_Store(down=True))


@pytest.mark.parametrize(
    "name", ["*.service", "nut", "/etc/nut/nut.conf", "a b.service", ""]
)
def test_the_record_takes_only_service_unit_names(name: str) -> None:
    with pytest.raises(ValidationError):
        ModelUnreadableUnitList.model_validate({KEY: [name]})


def test_the_record_takes_a_template_unit_name() -> None:
    record = ModelUnreadableUnitList.model_validate({KEY: ["nut-driver@.service"]})
    assert record.units_with_unreadable_environment == ("nut-driver@.service",)


def _request(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": KEY, "value": value, "actor": ACTOR}
    )


def test_the_settings_command_declares_the_key() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert [row["key"] for row in rows] == [KEY]
    assert rows[0]["first_document"] == {}


async def test_a_set_creates_the_record_the_loader_reads() -> None:
    handler, bus, _ = build({})
    await handler.handle(_request([LISTED]))
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    assert load_stored_unit_list({}, store=_Store(record["document"])) == frozenset(
        {LISTED}
    )


async def test_a_set_of_a_name_that_is_no_service_unit_writes_nothing() -> None:
    handler, bus, _ = build({})
    with pytest.raises(ValueError, match="units_with_unreadable_environment"):
        await handler.handle(_request(["*.service"]))
    assert bus.published == []


def test_the_reader_a_host_run_builds_asks_the_stored_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listed = _Listed(LISTED)
    monkeypatch.setattr(handler_systemd_unit_roots, "load_stored_unit_list", listed)
    reader = SystemdUnitRootReader.for_host({})
    monkeypatch.setattr(reader, "_run", _Systemctl(system={LISTED: _unit()}))
    monkeypatch.setattr(reader, "_read_file", _denied)
    assert [s.unit for s in reader.read().skipped] == [LISTED]
    assert listed.reads == 1


def test_the_host_run_builds_that_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[object] = []

    class _BuiltError(Exception):
        pass

    def capture(declared: object) -> None:
        built.append(declared)
        raise _BuiltError

    monkeypatch.setattr(runtime.sys, "platform", "linux")
    monkeypatch.setattr(runtime.SystemdUnitRootReader, "for_host", capture)
    command = runtime.ModelWorktreeReconcileCommand.model_validate(
        {
            "host": "lab-host",
            "roots": ["/srv/onex/worktrees"],
            "correlation_id": "00000000-0000-4000-8000-000000000000",
        }
    )
    with pytest.raises(_BuiltError):
        runtime.run_command(command)
    assert built == [{}]
