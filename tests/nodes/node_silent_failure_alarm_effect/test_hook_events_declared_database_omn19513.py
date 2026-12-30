# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The quiet-host reading reads the database the deployment declares, at each tick (OMN-19513).

On 2026-12-24 the lab dev projection database moved and the writers moved with it. The alarm's
installed configuration held its own copy of the old address, so it read a table that had stopped and
raised every host as quiet. The configuration now names the declaration the other hook-event readers
use and fills the database read from it at each tick, so a move changes one record.

The declaration's ``kubectl`` here is a script that answers for two namespaces: the old one, whose rows
stopped, and the new one. Host names are the recorded ones the alarm's other tests use.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.models.silent_failure_alarm import ModelDrainerObservation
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

_FAKE_KUBECTL = """\
here=$(dirname "$0")
namespace=$2
case "$3" in
  get) echo "pod/$namespace-postgres" ;;
  exec) cat "$here/rows-$namespace.txt" ;;
esac
"""


def _rows(tmp_path: Path, namespace: str, silent: tuple[str, ...], old: bool) -> None:
    lines = []
    for host in RECORDED:
        age = timedelta(hours=20) if old or host in silent else timedelta(minutes=1)
        lines.append(f"{host}|{(HOST_NOW - age).strftime('%Y-%m-%dT%H:%M:%SZ')}")
    (tmp_path / f"rows-{namespace}.txt").write_text("\n".join(lines) + "\n")


def _declare(tmp_path: Path, namespace: str) -> Path:
    path = tmp_path / "overlay.yaml"
    path.write_text(
        "hook_events_runtime: kubernetes\n"
        f"hook_events_kubectl: sh {tmp_path / 'kubectl.sh'}\n"
        f"hook_events_namespace: {namespace}\n"
        "hook_events_postgres_selector: app.kubernetes.io/name=postgres\n"
        "hook_events_database: analytics\n"
        "db_user: postgres\n"
    )
    return path


def _tick(
    tmp_path: Path, declaration: Path | None
) -> tuple[tuple[str, ...], list[str]]:
    base = world(tmp_path)
    (tmp_path / "kubectl.sh").write_text(_FAKE_KUBECTL)
    options = ModelSilentFailureAlarmOptions.model_validate(
        {
            **base.model_dump(),
            "hook_events_command": ("sh", "-c", "@hook_events_psql@ -Atc 'SELECT 1'"),
            "hook_events_database_file": declaration,
        }
    )
    result = HandlerSilentFailureAlarm(
        options,
        host_watches={
            host: Watch(
                ModelDrainerObservation(job_state="not-running", status_readable=False)
            )
            for host in RECORDED
        },
    ).handle(ModelSilentFailureAlarmRequest(now=HOST_NOW))
    rows = [row for row in result.rows if "class=quiet-host" in row]
    if not rows:
        return (), list(result.warnings)
    hosts = rows[0].split("hosts=", 1)[1].split(" | ", 1)[0]
    return tuple(hosts.split(",")), list(result.warnings)


def test_declared_database_with_fresh_rows_is_quiet(tmp_path: Path) -> None:
    _rows(tmp_path, "old-ns", (), old=True)
    _rows(tmp_path, "new-ns", (), old=False)
    raised, warnings = _tick(tmp_path, _declare(tmp_path, "new-ns"))
    assert raised == ()
    assert not [w for w in warnings if "hook events" in w]


def test_declaration_naming_the_old_database_raises_every_host_control(
    tmp_path: Path,
) -> None:
    """The failing control: the same command over a declaration that did not move."""
    _rows(tmp_path, "old-ns", (), old=True)
    _rows(tmp_path, "new-ns", (), old=False)
    raised, _ = _tick(tmp_path, _declare(tmp_path, "old-ns"))
    assert set(raised) == set(RECORDED)


def test_a_silent_host_in_the_declared_database_is_raised(tmp_path: Path) -> None:
    silent = next(iter(RECORDED))
    _rows(tmp_path, "new-ns", (silent,), old=False)
    raised, _ = _tick(tmp_path, _declare(tmp_path, "new-ns"))
    assert raised == (silent,)


@pytest.mark.parametrize(
    "text",
    [
        None,
        "hook_events_runtime: kubernetes\n",
        "hook_events_runtime: compose\n",
    ],
)
def test_an_unusable_declaration_is_unread_and_never_quiet_hosts(
    tmp_path: Path, text: str | None
) -> None:
    path = tmp_path / "overlay.yaml"
    if text is not None:
        path.write_text(text)
    raised, warnings = _tick(tmp_path, path)
    assert raised == ()
    assert any("hook events could not be read" in w for w in warnings)


def test_a_command_that_needs_a_declaration_and_has_none_is_unread(
    tmp_path: Path,
) -> None:
    raised, warnings = _tick(tmp_path, None)
    assert raised == ()
    assert any("hook events could not be read" in w for w in warnings)
