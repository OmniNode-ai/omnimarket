# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One sender per episode, state before dispatch, no umbrella ticket (OMN-24562, OMN-22868).

Each host decides the same lab-wide alarm but only the first sorted host id sends when
``lab_wide_sender_host`` is unset. The throughput-results alarm writes exactly one FRICTION row
per episode and one resolved row after consecutive healthy ticks. Job-exit state is persisted
before dispatch so a failed dispatch does not reopen the same episode. No produced row or
handler constant carries the umbrella tickets OMN-17427, OMN-19998, or OMN-20655.
"""

from __future__ import annotations

import json
import re
import socket
import sys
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
from tests.helpers.fake_alarm_ledger import LEDGER_FIXTURE_NAME
from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
    Watch,
    world,
)

pytestmark = pytest.mark.unit

BOUND = 5
OPEN_PRS = 12
UMBRELLA_TICKETS = {"OMN-17427", "OMN-19998", "OMN-20655", "OMN-27751"}


def _host(
    tmp_path: Path, name: str, channel: Path, **declared: str
) -> ModelSilentFailureAlarmOptions:
    root = tmp_path / name
    root.mkdir()
    options = world(root)
    lib = root / "alert.sh"
    lib.write_text(
        'alert_channel_alarm() { printf "%s\\n" "$2" >> "$CHANNEL"; echo 1234567890.123; }\n'.replace(
            "$CHANNEL", str(channel)
        )
    )
    return options.model_copy(
        update={
            "alert_lib": lib,
            "host_id": name,
            "dispatch_command": ("true",),
            **declared,
        }
    )


def _fire(options: ModelSilentFailureAlarmOptions, at):
    watches = {
        host: Watch(
            ModelDrainerObservation(job_state="not-running", status_readable=False)
        )
        for host in options.host_aliases
    }
    result = HandlerSilentFailureAlarm(options, host_watches=watches).handle(
        ModelSilentFailureAlarmRequest(now=at)
    )
    assert result.exit_code == 0, result.warnings
    return result


def _posts(channel: Path) -> list[str]:
    return channel.read_text().splitlines() if channel.exists() else []


def _stamp(at) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _ledger(options: ModelSilentFailureAlarmOptions) -> Path:
    return options.registry_root / LEDGER_FIXTURE_NAME


def _watcher(options: ModelSilentFailureAlarmOptions, at, merges: int) -> None:
    assert options.watcher_state is not None
    options.watcher_state.write_text(
        json.dumps(
            {
                "last_tick": _stamp(at),
                "prs": {
                    f"omnimarket#{n}": {"facts": {"state": "OPEN", "draft": False}}
                    for n in range(OPEN_PRS)
                },
                "merges": {
                    f"omnimarket#{900 + n}": {
                        "merged_at": _stamp(at - timedelta(minutes=10 + n))
                    }
                    for n in range(merges)
                },
            }
        )
    )


def _tick(options: ModelSilentFailureAlarmOptions, at, merges: int) -> None:
    _watcher(options, at, merges)
    watches = {
        host: Watch(
            ModelDrainerObservation(job_state="not-running", status_readable=False)
        )
        for host in options.host_aliases
    }
    result = HandlerSilentFailureAlarm(options, host_watches=watches).handle(
        ModelSilentFailureAlarmRequest(now=at)
    )
    assert result.exit_code == 0, result.warnings


def _rows(options: ModelSilentFailureAlarmOptions, marker: str) -> list[str]:
    return [
        line
        for line in _ledger(options).read_text().splitlines()
        if marker in line and "lane=silent-failure-alarm" in line
    ]


def test_one_sender_when_lab_wide_sender_host_is_unset(tmp_path: Path) -> None:
    """Without a declared sender the first sorted host id sends; the other reports not-sender."""
    channel = tmp_path / "channel.txt"
    (tmp_path / "table").mkdir()
    one, other = sorted(world(tmp_path / "table").host_aliases)[:2]
    first = _fire(_host(tmp_path, one, channel), HOST_NOW)
    second = _fire(_host(tmp_path, other, channel), HOST_NOW + timedelta(minutes=1))
    quiet = [p for p in _posts(channel) if "QUIET HOST" in p.upper()]
    assert len(quiet) == 1, quiet
    assert "quiet_host=not-sender" not in first.summary, first.summary
    assert "quiet_host=not-sender" in second.summary, second.summary


def test_three_healthy_ticks_resolve_one_episode(tmp_path: Path) -> None:
    """Unhealthy, healthy, unhealthy appends one FRICTION row and no resolved row; three healthy resolve."""
    options = world(tmp_path).model_copy(update={"min_merges_per_hour": BOUND})
    step = timedelta(minutes=10)
    _tick(options, HOST_NOW, merges=1)
    _tick(options, HOST_NOW + step, merges=9)
    _tick(options, HOST_NOW + 2 * step, merges=1)
    assert len(_rows(options, "class=throughput-results")) == 1
    assert _rows(options, "resolved=throughput-results") == []
    for n in (3, 4):
        _tick(options, HOST_NOW + n * step, merges=9)
    assert _rows(options, "resolved=throughput-results") == []
    _tick(options, HOST_NOW + 5 * step, merges=9)
    assert len(_rows(options, "resolved=throughput-results")) == 1


def _launchctl(tmp_path: Path, label: str) -> Path:
    script = tmp_path / "launchctl"
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "if sys.argv[1] == 'list':\n"
        f"    print('-\\t2\\t{label}')\n"
        "else:\n"
        "    print('\\truns = 40')\n"
        "    print('\\tlast exit code = 2')\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def test_state_before_dispatch_keeps_the_opened_episode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dispatch that raises after an episode opened leaves it in the state file; the next tick opens no second."""
    label = "ai.omninode.lab-alarm-broker-lag"
    options = world(tmp_path).model_copy(
        update={
            "launchctl": str(_launchctl(tmp_path, label)),
            "brief_dir": tmp_path / "briefs",
            "dispatch_command": ("true",),
        }
    )

    def _raise(self, _episode):
        raise RuntimeError("dispatch failed")

    monkeypatch.setattr(HandlerSilentFailureAlarm, "_dispatch_job", _raise)
    with pytest.raises(RuntimeError, match="dispatch failed"):
        HandlerSilentFailureAlarm(options).handle(
            ModelSilentFailureAlarmRequest(now=HOST_NOW, apply=True)
        )
    state = json.loads(options.job_state_file.read_text())
    episodes = {s["label"]: s["episode"] for s in state["streaks"] if s["episode"]}
    assert label in episodes, state

    monkeypatch.setattr(
        HandlerSilentFailureAlarm, "_dispatch_job", lambda _self, _episode: (True, "")
    )
    result = HandlerSilentFailureAlarm(options).handle(
        ModelSilentFailureAlarmRequest(now=HOST_NOW + timedelta(minutes=5), apply=True)
    )
    assert "episodes_opened=0" in result.summary, result.summary
    after = json.loads(options.job_state_file.read_text())
    assert {s["label"]: s["episode"] for s in after["streaks"]}[label] == episodes[
        label
    ]


def test_no_umbrella_ticket_in_rows_or_handler_constants(tmp_path: Path) -> None:
    """No produced row or handler TICKET constant carries OMN-17427, OMN-19998, or OMN-20655."""
    options = world(tmp_path)
    rows = _fire(options, HOST_NOW).rows
    ticket_pattern = re.compile(r"ticket=(OMN-\d+)")
    row_tickets: set[str] = set()
    for row in rows:
        row_tickets.update(ticket_pattern.findall(row))
    ledger_rows = _rows(options, "ticket=")
    for row in ledger_rows:
        row_tickets.update(ticket_pattern.findall(row))
    assert not (row_tickets & UMBRELLA_TICKETS), (
        f"umbrella tickets found in rows: {row_tickets & UMBRELLA_TICKETS}"
    )
    handlers_dir = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "omnimarket"
        / "nodes"
        / "node_silent_failure_alarm_compute"
        / "handlers"
    )
    constant_pattern = re.compile(r'TICKET\s*=\s*"(OMN-\d+)"')
    handler_tickets: set[str] = set()
    if handlers_dir.is_dir():
        for py_file in handlers_dir.rglob("*.py"):
            handler_tickets.update(constant_pattern.findall(py_file.read_text()))
    assert not (handler_tickets & UMBRELLA_TICKETS), (
        f"umbrella tickets found in handler constants: {handler_tickets & UMBRELLA_TICKETS}"
    )


def test_no_umbrella_ticket_drainer_class_names_its_owner() -> None:
    """The drainer-dead class stamps the ticket that owns the drainer, not the branch claim check."""
    from omnimarket.nodes.node_silent_failure_alarm_compute.handlers import (
        handler_drainer_alarm,
    )

    assert handler_drainer_alarm.TICKET == "OMN-23976"


def _job_rows(tmp_path: Path, label: str) -> list[str]:
    tmp_path.mkdir(parents=True)
    options = world(tmp_path).model_copy(
        update={
            "launchctl": str(_launchctl(tmp_path, label)),
            "brief_dir": tmp_path / "briefs",
            "dispatch_command": ("true",),
        }
    )
    result = HandlerSilentFailureAlarm(options).handle(
        ModelSilentFailureAlarmRequest(now=HOST_NOW, apply=False)
    )
    return [row for row in result.rows if "class=job-exit" in row]


def test_no_umbrella_ticket_job_map_stamps_the_owner_of_each_job(
    tmp_path: Path,
) -> None:
    """A mapped job stamps its owner; a job with no map entry names no ticket and says so."""
    mapped = _job_rows(tmp_path / "mapped", "ai.omninode.landing-tick-orchestrator")
    assert mapped, "the mapped job opened no episode"
    assert all("ticket=OMN-26609" in row for row in mapped), mapped
    unmapped = _job_rows(tmp_path / "unmapped", "ai.omninode.lab-alarm-broker-lag")
    assert unmapped, "the unmapped job opened no episode"
    for row in unmapped:
        assert "owner=none" in row, row
        assert "ticket=" not in row, row


def test_no_umbrella_ticket_declared_maps_hold_no_umbrella() -> None:
    """The alarm config's declared maps stamp the owners of the classes and jobs and no umbrella."""
    from omnimarket.nodes.node_silent_failure_alarm_effect.models.model_silent_failure_alarm_options import (
        ALARM_CLASS_TICKETS,
        JOB_TICKETS,
    )

    assert ALARM_CLASS_TICKETS == {
        "controller-merges": "OMN-26950",
        "drainer-dead": "OMN-23976",
        "failed-delivery": "OMN-26619",
        "settings-store-wait": "OMN-24052",
        "failed-units": "OMN-28152",
        "daily-backup": "OMN-26619",
        "decision-pin": "OMN-28075",
    }
    assert JOB_TICKETS == {"ai.omninode.landing-tick-orchestrator": "OMN-26609"}
    stamped = set(ALARM_CLASS_TICKETS.values()) | set(JOB_TICKETS.values())
    assert not (stamped & UMBRELLA_TICKETS)


def test_one_sender_host_outside_the_table_reports_not_sender(tmp_path: Path) -> None:
    """A host that names itself but is not in the host table (the Mac) never sends beside the lab hosts."""
    channel = tmp_path / "channel.txt"
    (tmp_path / "table").mkdir()
    assert len(world(tmp_path / "table").host_aliases) >= 2
    result = _fire(_host(tmp_path, "outsider", channel), HOST_NOW)
    assert not [p for p in _posts(channel) if "QUIET HOST" in p.upper()]
    assert "quiet_host=not-sender" in result.summary, result.summary


def test_one_sender_host_id_defaults_to_this_hosts_name_when_the_config_has_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A configuration with no host_id (the Mac's) loads with the machine's own short name, never None."""
    config = tmp_path / "alarm.json"
    config.write_text(json.dumps({"registry_root": str(tmp_path)}))
    monkeypatch.setenv("ONEX_SILENT_FAILURE_ALARM_CONFIG", str(config))
    monkeypatch.setattr(socket, "gethostname", lambda: "Studio-Mac.local")
    assert ModelSilentFailureAlarmOptions.from_environment().host_id == "studio-mac"
    config.write_text(json.dumps({"registry_root": str(tmp_path), "host_id": "x051"}))
    assert ModelSilentFailureAlarmOptions.from_environment().host_id == "x051"


def test_one_sender_machine_names_resolve_through_table_aliases(tmp_path: Path) -> None:
    """Units with no host_id carry a short machine name the table holds only as an alias; one still sends."""
    channel = tmp_path / "channel.txt"
    (tmp_path / "table").mkdir()
    rows = sorted(world(tmp_path / "table").host_aliases)[:3]
    assert len(rows) == 3
    aliases = {row: f"machine-{index}" for index, row in enumerate(rows)}
    summaries = []
    for index, machine in enumerate(aliases.values()):
        options = _host(
            tmp_path, f"unit{index}", channel, host_id=machine, host_aliases=aliases
        )
        summaries.append(_fire(options, HOST_NOW + timedelta(minutes=index)).summary)
    quiet = [p for p in _posts(channel) if "QUIET HOST" in p.upper()]
    assert len(quiet) == 1, quiet
    assert sum("quiet_host=not-sender" in s for s in summaries) == 2, summaries
