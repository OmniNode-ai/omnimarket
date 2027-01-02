# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily dumps of the settings store and both key stores, restored and compared (OMN-27588 AC4), and of
the workflow server's SQLite file (OMN-18944).

The real adapter and handler run their real shell pipelines against a stand-in ``kubectl`` and ``ssh`` on PATH:
the stand-in ssh runs the command on this machine, so dump bytes really travel to a directory and back.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_daily import (
    DailyReporter,
)
from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_store_snapshot import (
    KubeStoreDumps,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_work_ledger_store_snapshot import (
    HandlerWorkLedgerStoreSnapshot,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import ModelDailyRequest
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_store_snapshot import (
    LAB_STORES,
    EnumStoreOutcome,
    ModelDailyStoreDumps,
    ModelStoreSnapshotResult,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import CopyStepError

pytestmark = pytest.mark.unit

RUN = "20261222T050000Z"
SECRET = "s3cr3t-row-value"

_KUBECTL = r"""
import json, os, subprocess, sys
state = json.load(open(os.environ["FAKE_STATE"]))
argv = sys.argv[1:]
log = open(os.environ["FAKE_LOG"], "a")
log.write(json.dumps(argv) + "\n")
log.close()
if argv[:2] == ["-n", "workflows"]:
    # the workflow server's pod: its program really runs, here, on the test's own database file
    if argv[2] == "get":
        print(state["node"], end="")
        sys.exit(0)
    command = argv[argv.index("--") + 1 :]
    assert command[0] == "python3"
    done = subprocess.run([sys.executable, *command[1:]], capture_output=True)
    sys.stderr.buffer.write(done.stderr)
    sys.stdout.buffer.write(done.stdout[: state.get("cut_at") or len(done.stdout)])
    sys.exit(done.returncode)
assert argv[:2] == ["-n", "lab"]
args = argv[2:]

def rows(pod, which):
    for name, value in state[which].get(pod, state["tables"]).items():
        print(f"T|{name}|{value}", flush=True)

if args[0] == "get":
    print(state["node"], end="")
elif args[0] in ("run", "delete"):
    pass
elif args[0] == "exec":
    rest = args[1:]
    if rest[0] == "-i":
        rest = rest[1:]
    pod, command = rest[0], rest[2:]
    script = command[-1] if command[0] == "sh" else ""
    if pod in state["down"]:
        print("error: " + state["secret"], file=sys.stderr)
        sys.exit(1)
    if command[0] == "psql":
        rows(pod, "restored")
    elif "exec psql" in script:
        for line in iter(sys.stdin.readline, ""):
            if "pg_export_snapshot" in line:
                print("00000003-1", flush=True)
            elif "query_to_xml" in line:
                rows(pod, "source")
            elif "'END'" in line:
                print("END", flush=True)
            elif line.startswith("\\q"):
                break
    elif "exec pg_dump" in script:
        assert sys.stdin.readline().strip() == "00000003-1"
        sys.stdout.write(f"dump of {pod}: {state['secret']}")
    elif "pg_restore" in script:
        data = sys.stdin.read()
        if not data.startswith("dump of "):
            sys.exit(1)
        if pod in state["restore_fails"]:
            print("COPY failed: " + state["secret"], file=sys.stderr)
            sys.exit(1)
"""


class _Lab:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        kubectl = bin_dir / "fake-kubectl"
        kubectl.write_text(f"#!{sys.executable}\n{_KUBECTL}")
        # ssh: drop the options and the destination, run the command here
        ssh = bin_dir / "ssh"
        ssh.write_text(
            '#!/bin/sh\nwhile [ "$1" = -o ]; do shift 2; done\nshift\n'
            'if [ "$1" = hostname ]; then echo "$FAKE_TARGET"; exit 0; fi\n'
            'if [ "$1" = "hostname -I" ]; then echo "$FAKE_ADDRESSES"; exit "$FAKE_ADDRESS_EXIT"; fi\n'
            'exec sh -c "$1"\n'
        )
        for path in (kubectl, ssh):
            path.chmod(0o755)
        self.state_file = tmp / "state.json"
        self.log = tmp / "calls.log"
        self.directory = tmp / "copies"
        self.rows: list[str] = []
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("FAKE_STATE", str(self.state_file))
        monkeypatch.setenv("FAKE_LOG", str(self.log))
        monkeypatch.setenv("FAKE_TARGET", "second-host")
        monkeypatch.setenv("FAKE_ADDRESSES", "192.0.2.20 2001:db8::20 ")
        monkeypatch.setenv("FAKE_ADDRESS_EXIT", "0")
        self.state: dict[str, object] = {
            "node": "holder-node",
            "tables": {"public.a": 3, "public.b": 0},
            "source": {},
            "restored": {},
            "down": [],
            "restore_fails": [],
            "secret": SECRET,
        }

    def settings(self, **more: object) -> ModelDailyStoreDumps:
        return ModelDailyStoreDumps.model_validate(
            {
                "kubectl_argv": ["fake-kubectl"],
                "kubectl_ssh_target": "control-host",
                "namespace": "lab",
                "ssh_target": "second-host",
                "directory": str(self.directory),
                "keep": 2,
                "min_free_bytes": 1,
                "drill_image": "postgres:16-alpine",
                "drill_memory_limit": "1Gi",
                "timeout_seconds": 30,
                "settings_store": {"pod": "settings-pg-0"},
                "key_store_dev": {"pod": "keys-dev-pg-0"},
                "key_store_stability": {"pod": "keys-stab-pg-0"},
                "cluster_copy_hosts": ["cluster-copy-host"],
                **more,
            }
        )

    def run(self, run_id: str = RUN, **more: object) -> ModelStoreSnapshotResult:
        self.state_file.write_text(json.dumps(self.state))
        lab = self

        class Reporter:
            def report_stores(self, result: ModelStoreSnapshotResult) -> None:
                reporter = DailyReporter.__new__(DailyReporter)
                reporter._r = type("R", (), {"lane": "l", "actor": "a"})()
                lab.rows.append(reporter.stores_row(result, datetime.now(UTC)))

        handler = HandlerWorkLedgerStoreSnapshot(
            dumps=KubeStoreDumps(self.settings(**more)),
            reporter=Reporter(),
            min_free_bytes=1,
        )
        return handler.handle(
            ModelDailyRequest(run_id=run_id, started_at=datetime.now(UTC))
        )

    def outcomes(self, result: ModelStoreSnapshotResult) -> dict[str, str]:
        return {s.store: s.outcome.value for s in result.stores}

    def said(self, result: ModelStoreSnapshotResult) -> str:
        return result.model_dump_json() + "".join(self.rows)


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Lab:
    return _Lab(tmp_path, monkeypatch)


def test_all_three_stores_are_dumped_restored_and_compared(lab: _Lab) -> None:
    result = lab.run()
    assert lab.outcomes(result) == dict.fromkeys(LAB_STORES, "store-verified")
    assert not result.alert
    for store in LAB_STORES:
        run_dir = lab.directory / store / RUN
        assert (run_dir / "store.dump").read_text().startswith("dump of ")
        assert (run_dir / "VERIFIED").exists()
        manifest = json.loads((run_dir / "manifest.json").read_text())
        assert manifest["tables"][0] == {"table": "public.a", "row_count": 3}
        assert (run_dir / "store.dump").stat().st_mode & 0o077 == 0
    assert "alert=none" in lab.rows[0]
    assert SECRET not in lab.said(result)


@pytest.mark.parametrize("pod", ["settings-pg-0", "keys-dev-pg-0", "keys-stab-pg-0"])
def test_one_store_restored_with_a_row_missing_raises_the_alert(
    lab: _Lab, pod: str
) -> None:
    store = {
        "settings-pg-0": "settings_store",
        "keys-dev-pg-0": "key_store_dev",
        "keys-stab-pg-0": "key_store_stability",
    }[pod]
    scratch = f"store-drill-{store.replace('_', '-')}-{RUN.lower()}"
    lab.state["restored"] = {scratch: {"public.a": 2, "public.b": 0}}
    result = lab.run()
    assert lab.outcomes(result)[store] == "store-restore-mismatch"
    assert sum(v == "store-verified" for v in lab.outcomes(result).values()) == 2
    assert result.alert
    assert "alert=raised" in lab.rows[0]
    assert not (lab.directory / store / RUN / "VERIFIED").exists()


def test_an_unread_store_raises_the_alert_and_quotes_nothing(lab: _Lab) -> None:
    lab.state["down"] = ["keys-dev-pg-0"]
    result = lab.run()
    assert lab.outcomes(result)["key_store_dev"] == "store-dump-failed"
    assert lab.outcomes(result)["key_store_stability"] == "store-verified"
    assert result.alert
    assert SECRET not in lab.said(result)


def test_a_store_that_yields_no_table_is_not_verified(lab: _Lab) -> None:
    lab.state["source"] = {"settings-pg-0": {}}
    result = lab.run()
    assert lab.outcomes(result)["settings_store"] == "store-dump-failed"
    assert result.alert


def test_a_failed_restore_quotes_no_value_and_removes_the_scratch_pod(
    lab: _Lab,
) -> None:
    scratch = f"store-drill-settings-store-{RUN.lower()}"
    lab.state["restore_fails"] = [scratch]
    result = lab.run()
    assert lab.outcomes(result)["settings_store"] == "store-restore-failed"
    assert SECRET not in lab.said(result)
    assert any(
        json.loads(line)[2:5] == ["delete", "pod", scratch]
        for line in lab.log.read_text().splitlines()
    )


def test_the_scratch_pod_gets_its_login_setting_inside_the_overrides(
    lab: _Lab,
) -> None:
    """``--overrides`` replaces the container list, so a setting beside it never reaches the pod."""
    lab.run()
    runs = [
        argv
        for argv in map(json.loads, lab.log.read_text().splitlines())
        if argv[2] == "run"
    ]
    assert len(runs) == 3
    for argv in runs:
        override = next(a for a in argv if a.startswith("--overrides="))
        (container,) = json.loads(override.split("=", 1)[1])["spec"]["containers"]
        assert container["env"] == [
            {"name": "POSTGRES_HOST_AUTH_METHOD", "value": "trust"}
        ]
        assert container["args"] == ["-c", "listen_addresses=127.0.0.1"]
        assert not [a for a in argv if a.startswith("--env")]


def test_a_store_with_named_tables_dumps_and_counts_only_those(lab: _Lab) -> None:
    named = {"pod": "settings-pg-0", "tables": ["app.records", "app.audit"]}
    dumps = KubeStoreDumps(lab.settings(settings_store=named))
    lab.state["tables"] = {"app.records": 3, "app.audit": 1}
    lab.state_file.write_text(json.dumps(lab.state))
    manifest = dumps.dump("settings_store", RUN)
    dumps.restore("settings_store", RUN)
    calls = lab.log.read_text()
    assert "--strict-names -t app.records -t app.audit" in calls
    assert "c.relname in ('app.records', 'app.audit')" in calls
    assert "create schema app" in calls
    assert {t.table for t in manifest.tables} == {"app.records", "app.audit"}


@pytest.mark.parametrize("name", ["records", "app.records; drop table x", "app.'r'"])
def test_a_table_name_that_is_not_a_plain_pair_is_refused(lab: _Lab, name: str) -> None:
    with pytest.raises(ValueError, match="tables"):
        lab.settings(settings_store={"pod": "settings-pg-0", "tables": [name]})


def test_the_second_host_must_not_run_the_store(
    lab: _Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab.state["node"] = "second-host"
    result = lab.run()
    assert set(lab.outcomes(result).values()) == {"store-refused-shared-node"}
    assert result.alert
    assert not list(lab.directory.glob("*/*/store.dump"))


def test_no_command_holds_a_password(lab: _Lab) -> None:
    lab.run()
    calls = lab.log.read_text().lower()
    assert "pgpassword" not in calls
    assert "postgres_password" not in calls


def test_only_the_newest_runs_are_kept(lab: _Lab) -> None:
    for hour in ("01", "02", "03"):
        lab.run(f"20261222T{hour}0000Z")
    held = sorted(p.name for p in (lab.directory / "settings_store").iterdir())
    assert held == ["20261222T020000Z", "20261222T030000Z"]


def test_an_overlay_without_stores_raises_the_alert() -> None:
    class Reporter:
        def report_stores(self, result: ModelStoreSnapshotResult) -> None:
            return None

    result = HandlerWorkLedgerStoreSnapshot(dumps=None, reporter=Reporter()).handle(
        ModelDailyRequest(run_id=RUN, started_at=datetime.now(UTC))
    )
    assert {s.outcome for s in result.stores} == {EnumStoreOutcome.NOT_DECLARED}
    assert result.alert


def test_a_store_cannot_be_left_out_of_the_overlay(lab: _Lab) -> None:
    body = lab.settings().model_dump()
    body.pop("key_store_stability")
    with pytest.raises(ValueError, match="key_store_stability"):
        ModelDailyStoreDumps.model_validate(body)


# --- no store copy on a machine that holds a copy of the cluster database (OMN-27588) ------------------------------


def _assert_refused_without_a_copy(lab: _Lab, result: ModelStoreSnapshotResult) -> None:
    assert lab.outcomes(result) == dict.fromkeys(
        LAB_STORES, "store-refused-cluster-copy"
    )
    assert result.alert
    # refused before anything is made on the target, the space read's mkdir included
    assert not lab.directory.exists()
    assert "pg_dump" not in lab.log.read_text()


@pytest.mark.parametrize(
    "declared", ["second-host", "Second-Host.example.invalid", "second-host."]
)
def test_store_copy_colocation_refuses_a_target_named_as_a_cluster_copy_host(
    lab: _Lab, declared: str
) -> None:
    result = lab.run(cluster_copy_hosts=["another-host", declared])
    _assert_refused_without_a_copy(lab, result)


def test_store_copy_colocation_refuses_a_target_declared_by_its_address(
    lab: _Lab,
) -> None:
    result = lab.run(ssh_target="copier@192.0.2.9", cluster_copy_hosts=["192.0.2.9"])
    _assert_refused_without_a_copy(lab, result)


def test_store_copy_colocation_refuses_when_the_setting_names_no_machine(
    lab: _Lab,
) -> None:
    result = lab.run(cluster_copy_hosts=[])
    _assert_refused_without_a_copy(lab, result)


def test_store_copy_colocation_allows_a_target_that_holds_no_cluster_copy(
    lab: _Lab,
) -> None:
    result = lab.run(cluster_copy_hosts=["another-host", "192.0.2.9"])
    assert lab.outcomes(result) == dict.fromkeys(LAB_STORES, "store-verified")


@pytest.mark.parametrize(
    "declared",
    ["192.0.2.20", "2001:db8::20", "2001:0DB8:0000:0000:0000:0000:0000:0020"],
)
def test_store_copy_colocation_refuses_a_target_listed_by_address_and_reached_by_name(
    lab: _Lab, declared: str
) -> None:
    result = lab.run(cluster_copy_hosts=[declared])
    _assert_refused_without_a_copy(lab, result)


def test_store_copy_colocation_refuses_a_target_listed_by_the_name_it_reports(
    lab: _Lab,
) -> None:
    result = lab.run(ssh_target="copier@192.0.2.30", cluster_copy_hosts=["second-host"])
    _assert_refused_without_a_copy(lab, result)


def test_store_copy_colocation_reads_a_long_destination_name_as_the_listed_short_one(
    lab: _Lab,
) -> None:
    result = lab.run(
        ssh_target="copier@Store-Alias.example.invalid",
        cluster_copy_hosts=["store-alias"],
    )
    _assert_refused_without_a_copy(lab, result)


@pytest.mark.parametrize(("addresses", "code"), [("", "0"), ("192.0.2.20", "1")])
def test_store_copy_colocation_makes_no_copy_when_the_addresses_are_unread(
    lab: _Lab, monkeypatch: pytest.MonkeyPatch, addresses: str, code: str
) -> None:
    monkeypatch.setenv("FAKE_ADDRESSES", addresses)
    monkeypatch.setenv("FAKE_ADDRESS_EXIT", code)
    result = lab.run()
    assert lab.outcomes(result) == dict.fromkeys(LAB_STORES, "store-unread")
    assert result.alert
    assert not lab.directory.exists()


@pytest.mark.parametrize(
    "declared",
    [
        "",
        " ",
        " second-host",
        "copier@second-host",
        "192.0.2.20/24",
        "[2001:db8::20]",
        "second-host:22",
        "192.0.2.20:5432",
    ],
)
def test_store_copy_colocation_refuses_a_setting_entry_that_names_no_machine(
    lab: _Lab, declared: str
) -> None:
    with pytest.raises(ValidationError):
        lab.settings(cluster_copy_hosts=[declared])


def test_store_copy_colocation_setting_is_dumped_only_when_it_names_a_machine(
    lab: _Lab,
) -> None:
    assert "cluster_copy_hosts" not in lab.settings(cluster_copy_hosts=[]).model_dump()
    assert lab.settings().model_dump()["cluster_copy_hosts"] == ("cluster-copy-host",)


# --- the workflow server's SQLite file (OMN-18944) -----------------------------------------------------------------


def _workflow_database(tmp_path: Path) -> Path:
    path = tmp_path / "server.db"
    con = sqlite3.connect(path)
    con.execute("create table executions (id integer primary key, body text)")
    con.execute("create table namespaces (name text)")
    con.executemany("insert into executions (body) values (?)", [(SECRET,)] * 5)
    con.commit()
    con.close()
    return path


def _with_workflow_store(lab: _Lab, database: Path) -> ModelDailyStoreDumps:
    return lab.settings(
        temporal_store={
            "namespace": "workflows",
            "pod": "server-0",
            "container": "server",
            "path": str(database),
        }
    )


def _run_workflow_store(
    lab: _Lab, settings: ModelDailyStoreDumps
) -> ModelStoreSnapshotResult:
    lab.state_file.write_text(json.dumps(lab.state))

    class Reporter:
        def report_stores(self, result: ModelStoreSnapshotResult) -> None:
            return None

    return HandlerWorkLedgerStoreSnapshot(
        dumps=KubeStoreDumps(settings), reporter=Reporter(), min_free_bytes=1
    ).handle(ModelDailyRequest(run_id=RUN, started_at=datetime.now(UTC)))


def test_the_workflow_database_is_copied_off_its_node_restored_and_counted(
    lab: _Lab, tmp_path: Path
) -> None:
    database = _workflow_database(tmp_path)
    result = _run_workflow_store(lab, _with_workflow_store(lab, database))
    assert lab.outcomes(result) == dict.fromkeys(
        (*LAB_STORES, "temporal_store"), "store-verified"
    )
    assert not result.alert
    run_dir = lab.directory / "temporal_store" / RUN
    held = sqlite3.connect(run_dir / "store.dump")
    assert held.execute("select count(*) from executions").fetchone() == (5,)
    held.close()
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["tables"] == [
        {"table": "executions", "row_count": 5},
        {"table": "namespaces", "row_count": 0},
    ]
    assert (run_dir / "VERIFIED").exists()
    assert (run_dir / "store.dump").stat().st_mode & 0o077 == 0
    assert [p.name for p in run_dir.parent.iterdir()] == [RUN]
    assert SECRET not in lab.said(result)


def test_a_workflow_database_cut_short_in_transfer_is_not_verified(
    lab: _Lab, tmp_path: Path
) -> None:
    lab.state["cut_at"] = 4096
    database = _workflow_database(tmp_path)
    result = _run_workflow_store(lab, _with_workflow_store(lab, database))
    assert lab.outcomes(result)["temporal_store"] == "store-transfer-mismatch"
    assert result.alert
    assert not (lab.directory / "temporal_store" / RUN / "VERIFIED").exists()


def test_a_missing_workflow_database_is_a_failed_dump_and_the_others_still_run(
    lab: _Lab, tmp_path: Path
) -> None:
    result = _run_workflow_store(lab, _with_workflow_store(lab, tmp_path / "absent.db"))
    assert lab.outcomes(result)["temporal_store"] == "store-dump-failed"
    assert lab.outcomes(result)["settings_store"] == "store-verified"
    assert result.alert
    assert not (tmp_path / "absent.db").exists()


def test_a_damaged_workflow_database_copy_does_not_restore(
    lab: _Lab, tmp_path: Path
) -> None:
    database = _workflow_database(tmp_path)
    settings = _with_workflow_store(lab, database)
    lab.state_file.write_text(json.dumps(lab.state))
    dumps = KubeStoreDumps(settings)
    dumps.dump("temporal_store", RUN)
    (lab.directory / "temporal_store" / RUN / "store.dump").write_bytes(b"x" * 8192)
    with pytest.raises(CopyStepError, match="restore"):
        dumps.restore("temporal_store", RUN)


@pytest.mark.parametrize("path", ["server.db", "/data/../etc/shadow"])
def test_a_workflow_database_path_that_is_not_plain_and_absolute_is_refused(
    lab: _Lab, path: str
) -> None:
    with pytest.raises(ValueError, match="path"):
        _with_workflow_store(lab, Path(path))


def test_the_three_store_setting_keeps_its_shape_without_a_workflow_store(
    lab: _Lab,
) -> None:
    assert "temporal_store" not in lab.settings().model_dump()
    assert lab.settings().declared_stores() == LAB_STORES
