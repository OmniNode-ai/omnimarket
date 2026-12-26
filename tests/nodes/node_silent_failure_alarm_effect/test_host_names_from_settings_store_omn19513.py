# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host reached by address answers to the machine name the settings store declares for it (OMN-19513).

A host table row reached by address alone gives no name an event carries, so the quiet-host alarm never attributed
that host's hook events and read it quiet while they arrived. The name is a setting of the ``lab_hosts`` overlay
(``hosts.{name}.hostnames``), not a line of the overlay file. The control in each reading is the same tick with no
name in the store: the host must read quiet, which shows the live reading depends on the declaration.

Host ids are the golden chain's recorded ones and every machine name here is synthetic.
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.setting_paths import get_at
from omnimarket.models.silent_failure_alarm import ModelDrainerObservation
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    load_settable_settings,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
    HandlerSilentFailureAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
    ModelSilentFailureAlarmRequest,
)
from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
    RECORDED,
    Watch,
    world,
)

pytestmark = pytest.mark.unit

_SET_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
)
# The last recorded host is reached by address alone: its row gives no machine name.
*_NAMED_IDS, ADDRESS_ONLY = sorted(RECORDED)
NAMED = dict(zip(_NAMED_IDS, ("alpha-box", "beta-box", "gamma", "delta"), strict=True))
NAMED_ID = _NAMED_IDS[0]
SENDER_NAME = "epsilon"


class _Store:
    def __init__(self, names: list[str] | None, fail: Exception | None = None) -> None:
        self.names = names
        self.fail = fail

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if self.fail is not None:
            raise self.fail
        if overlay_id != "lab_hosts":
            return None
        row: dict[str, Any] = {"name": ADDRESS_ONLY, "target": "192.0.2.6"}
        if self.names is not None:
            row["hostnames"] = self.names
        return {"document": {"hosts": [row], "registry_root_candidates": ["/srv"]}}


def _tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: _Store
) -> tuple[ModelSilentFailureAlarmOptions, tuple[str, ...], str]:
    """Options loaded as deployed, then one tick whose only hook event came from the address-only host."""
    table = tmp_path / "hosts.yaml"
    rows = [f"  - {{name: {h}, target: {n}}}" for h, n in NAMED.items()]
    rows.append(f"  - {{name: {ADDRESS_ONLY}, target: 192.0.2.6}}")
    table.write_text("hosts:\n" + "\n".join(rows) + "\n")
    base = world(tmp_path)
    stamp = (HOST_NOW - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    events = tmp_path / "events.txt"
    events.write_text(f"{SENDER_NAME}|{stamp}\n")
    document = base.model_dump(mode="json", exclude={"host_aliases"})
    config = tmp_path / "alarm-config.json"
    # A declared id and sender, so the tick sends the lab-wide alarm whatever the machine running the test is.
    document.update(host_id=NAMED_ID, lab_wide_sender_host=NAMED_ID)
    config.write_text(json.dumps({**document, "host_table": str(table)}))
    monkeypatch.setenv("ONEX_SILENT_FAILURE_ALARM_CONFIG", str(config))
    monkeypatch.setattr(
        declared_source, "resolve_declared_overlay_store", lambda *_, **__: store
    )
    options = ModelSilentFailureAlarmOptions.from_environment()
    watches = {
        host: Watch(
            ModelDrainerObservation(job_state="not-running", status_readable=False)
        )
        for host in RECORDED
    }
    result = HandlerSilentFailureAlarm(options, host_watches=watches).handle(
        ModelSilentFailureAlarmRequest(now=HOST_NOW)
    )
    rows_out = [row for row in result.rows if "class=quiet-host" in row]
    named = re.search(r"hosts=([a-z0-9,]+)", rows_out[0]) if rows_out else None
    return options, tuple(named.group(1).split(",")) if named else (), result.summary


def test_stored_name_attributes_the_address_only_hosts_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options, quiet, summary = _tick(tmp_path, monkeypatch, _Store([SENDER_NAME]))
    assert options.host_table_error == ""
    assert options.host_aliases[ADDRESS_ONLY] == (SENDER_NAME,)
    assert options.host_aliases[NAMED_ID] == ("alpha-box",)
    assert "quiet_host=UNKNOWN" not in summary
    assert ADDRESS_ONLY not in quiet
    assert NAMED_ID in quiet  # it sent nothing: the reading is still per host


def test_without_a_stored_name_the_address_only_host_reads_quiet_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, quiet, _ = _tick(tmp_path, monkeypatch, _Store(None))
    assert ADDRESS_ONLY in quiet


def test_a_store_that_does_not_answer_reads_hook_events_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _Store(None, fail=ConnectionError("private-host:1"))
    options, quiet, summary = _tick(tmp_path, monkeypatch, store)
    assert "ConnectionError" in options.host_table_error
    assert "private-host" not in options.host_table_error
    assert quiet == ()
    assert "quiet_host=UNKNOWN" in summary


def test_a_stored_name_of_another_host_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options, quiet, _ = _tick(tmp_path, monkeypatch, _Store(["alpha-box"]))
    assert (
        f"alpha-box belongs to {NAMED_ID} and {ADDRESS_ONLY}"
        in options.host_table_error
    )
    assert quiet == ()


def test_a_hosts_names_are_a_declared_setting() -> None:
    """The one command that writes the name accepts its key, and it lands on that host's row only."""
    paths = [
        path
        for spec in load_settable_settings(yaml.safe_load(_SET_CONTRACT.read_text()))
        if spec.overlay_id == "lab_hosts"
        and (path := spec.resolve(f"hosts.{ADDRESS_ONLY}.hostnames")) is not None
    ]
    assert paths == [f"hosts/[name={ADDRESS_ONLY}]/hostnames"]
    document = {"hosts": [{"name": ADDRESS_ONLY, "hostnames": ["a"]}]}
    assert get_at(document, paths[0]) == ["a"]
