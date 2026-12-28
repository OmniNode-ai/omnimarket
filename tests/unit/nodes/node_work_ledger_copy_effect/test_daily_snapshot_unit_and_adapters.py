# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily snapshot's declared unit, its password-free route and its real seams (OMN-27588)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import ModelRuntimeDispatchTriggers
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_daily import (
    DailyReporter,
    DsnDumper,
    ScratchRestorer,
    StoreHost,
    build_dump_script,
    parse_dump_output,
    source_environment,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import (
    LEDGER_TABLES,
    EnumDailyOutcome,
    ModelDailyOverlay,
    ModelDailyResult,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import CopyStepError
from omnimarket.nodes.node_work_ledger_copy_effect.runtime_work_ledger_daily import main

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
NODE = "node_work_ledger_copy_effect"
NODE_DIR = ROOT / "src/omnimarket/nodes" / NODE
UNIT = "work-ledger-daily-snapshot-systemd"
RUN = "20261214T210000Z"


def _overlay() -> ModelDailyOverlay:
    return ModelDailyOverlay.model_validate(
        yaml.safe_load((NODE_DIR / "overlay.daily.example.yaml").read_text())
    )


def test_ac1_the_node_declares_a_daily_unit_that_runs_its_tick() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    host_unit = ModelRuntimeDispatchTriggers.model_validate(
        contract["runtime_dispatch"]
    ).host_unit
    assert host_unit is not None
    assert host_unit.unit == UNIT
    units = load_units()
    assert host_unit.runs_node(units, NODE)
    declared = dict(units[UNIT])
    assert dict(declared["schedule"])["start_interval"] == 86400
    # the unit's next run is well inside the 26 hour freshness bar
    assert dict(declared["schedule"])["run_timeout_s"] < 26 * 3600 - 86400 + 3600 * 2
    assert (ROOT / str(declared["entry_file"])).is_file()


def test_ac3_the_unit_overlay_script_and_commands_hold_no_password() -> None:
    declared: dict[str, Any] = dict(load_units()[UNIT])
    flagged = [
        key
        for key in declared.get("environment", {})
        if any(w in key.lower() for w in ("pass", "secret", "token", "credential"))
    ]
    assert flagged == []
    # the login is read from a store key at start, by reference, and no value is declared in the unit
    names = dict(declared["store_environment"]["names"])
    assert list(names) == [
        _overlay().source.dsn_env.replace(
            "EXAMPLE_LEDGER_DSN", "ONEX_LEDGER_DAILY_SOURCE_DSN"
        )
    ]
    assert all("://" not in str(key) for key in names.values())
    overlay = _overlay()
    fields = json.dumps(overlay.model_dump()).lower()
    assert "password" not in fields
    assert "pgpassword" not in fields
    assert "://" not in fields
    script = build_dump_script(overlay, RUN)
    assert "PGPASSWORD" not in script
    assert "password" not in script.lower()
    assert "exec" not in script
    assert "pg_dump" in script
    assert "--snapshot" in script
    # the dump goes from this host's own ssh to the store host, never through the database host
    assert "| send " in script
    assert "ssh -o BatchMode=yes" in script
    assert overlay.store.ssh_target in script


DSN = "postgresql://runtime_user:p%40ss%2Fword@db-host.example.invalid:5436/example_database"


def test_the_login_is_split_into_libpq_variables_and_never_into_the_script() -> None:
    overlay = _overlay()
    libpq = source_environment(overlay, DSN)
    assert libpq["PGHOST"] == "db-host.example.invalid"
    assert libpq["PGPORT"] == "5436"
    assert libpq["PGUSER"] == "runtime_user"
    assert libpq["PGPASSWORD"] == "p@ss/word"
    assert libpq["PGDATABASE"] == "example_database"
    script = build_dump_script(overlay, RUN)
    assert "p@ss" not in script
    assert "runtime_user" not in script


@pytest.mark.parametrize(
    "value",
    [
        "",
        "mysql://u:p@db-host.example.invalid:5436/d",
        "postgresql://u@db-host.example.invalid:5436/d",
        "postgresql://u:p@db-host.example.invalid:5436/",
        "postgresql://u:p@other-host.example.invalid:5436/d",
        "not a url",
    ],
)
def test_a_missing_or_foreign_login_is_refused_without_naming_its_value(
    value: str,
) -> None:
    overlay = _overlay()
    with pytest.raises(CopyStepError) as refused:
        source_environment(overlay, value)
    assert overlay.source.dsn_env in str(refused.value)
    assert "p@" not in str(refused.value)
    assert ":p" not in str(refused.value)


def test_the_dumper_runs_the_script_on_this_host_with_the_login_in_its_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    overlay = _overlay()
    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.update(argv=argv, **kwargs)
        lines = [f"MANIFEST|{name}|4|{name}#last" for name, _o, _k in LEDGER_TABLES]
        return _done(argv, "\n".join([*lines, f"DUMP|{'e' * 64}|99"]) + "\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    manifest = DsnDumper(overlay, DSN).dump(RUN)
    assert manifest.dump_bytes == 99
    assert seen["argv"] == ["bash", "-s"]
    assert seen["env"]["PGPASSWORD"] == "p@ss/word"
    assert set(seen["env"]) == {
        "PATH",
        "LC_ALL",
        "PGHOST",
        "PGPORT",
        "PGUSER",
        "PGPASSWORD",
        "PGDATABASE",
        "PGCONNECT_TIMEOUT",
    }
    assert "p@ss" not in " ".join(seen["argv"])
    assert "p@ss" not in seen["input"]


def test_the_dumper_without_its_variable_fails_as_a_dump_step() -> None:
    with pytest.raises(CopyStepError) as refused:
        DsnDumper(_overlay(), "").dump(RUN)
    assert refused.value.step == "dump"


def test_the_container_engine_is_the_overlays_and_not_the_code() -> None:
    overlay = _overlay().model_copy(update={"container_engine": "podman"})
    script = build_dump_script(overlay, RUN)
    assert "docker" not in script
    seen: list[str] = []

    def run(argv: Any, env: Any, timeout: int) -> subprocess.CompletedProcess[str]:
        seen.append(argv[-1])
        if "-c " in argv[-1] and "select" in argv[-1]:
            return _done(
                argv, "\n".join(f"{n}|5|{n}#z" for n, _o, _k in LEDGER_TABLES) + "\n"
            )
        return _done(argv)

    ScratchRestorer(overlay, run=run).restore(RUN)
    assert seen[0].startswith("podman run -d")
    assert seen[-1].startswith("podman rm -f")
    assert all("docker" not in command for command in seen)


def test_the_trigger_functions_travel_with_the_dump_and_are_loaded_before_the_restore() -> (
    None
):
    script = build_dump_script(_overlay(), RUN)
    assert "trigger_functions.sql" in script
    assert "pg_get_functiondef" in script
    assert "tgfoid" in script
    seen: list[str] = []

    def run(argv: Any, env: Any, timeout: int) -> subprocess.CompletedProcess[str]:
        seen.append(argv[-1])
        if "-c " in argv[-1] and "select" in argv[-1]:
            return _done(
                argv, "\n".join(f"{n}|5|{n}#z" for n, _o, _k in LEDGER_TABLES) + "\n"
            )
        return _done(argv)

    ScratchRestorer(_overlay(), run=run).restore(RUN)
    functions = next(i for i, c in enumerate(seen) if "trigger_functions.sql" in c)
    restore = next(i for i, c in enumerate(seen) if "pg_restore" in c)
    assert functions < restore


def test_the_dump_script_cuts_manifest_and_dump_from_one_exported_snapshot() -> None:
    script = build_dump_script(_overlay(), RUN)
    assert "REPEATABLE READ" in script
    assert "pg_export_snapshot" in script
    for name, _order, _key in LEDGER_TABLES:
        assert f"-t example_schema.{name}" in script
        assert f"'{name}|'" in script
    assert script.index("pg_export_snapshot") < script.index("pg_dump")


def test_the_dump_output_parses_to_a_manifest_and_a_short_one_is_refused() -> None:
    lines = [
        f"MANIFEST|{name}|{i + 3}|{name}#last"
        for i, (name, _o, _k) in enumerate(LEDGER_TABLES)
    ]
    manifest = parse_dump_output(RUN, "\n".join([*lines, f"DUMP|{'c' * 64}|2048"]))
    assert [t.table for t in manifest.tables] == [n for n, _o, _k in LEDGER_TABLES]
    assert manifest.tables[0].row_count == 3
    assert manifest.dump_bytes == 2048
    with pytest.raises(CopyStepError):
        parse_dump_output(RUN, "\n".join(lines[:2]))
    with pytest.raises(CopyStepError):
        parse_dump_output(RUN, "\n".join(lines))


def _done(
    argv: list[str], out: str = "", code: int = 0
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, code, out, "boom" if code else "")


def test_the_store_reads_digest_and_prunes_old_runs_over_ssh() -> None:
    seen: list[str] = []

    def run(argv: Any, env: Any, timeout: int) -> subprocess.CompletedProcess[str]:
        command = argv[-1]
        seen.append(command)
        if "sha256sum" in command:
            return _done(argv, f"{'d' * 64} 777\n")
        if command.startswith("ls -1"):
            return _done(
                argv,
                "\n".join(f"2026120{d}T210000Z" for d in range(1, 10)) + "\nnote\n",
            )
        return _done(argv)

    store = StoreHost(_overlay(), run=run)
    assert store.digest(RUN) == ("d" * 64, 777)
    assert store.prune(7) == ("20261201T210000Z", "20261202T210000Z")
    assert all("password" not in c.lower() for c in seen)


def test_the_restorer_reads_every_table_and_always_removes_its_container() -> None:
    seen: list[str] = []

    def run(argv: Any, env: Any, timeout: int) -> subprocess.CompletedProcess[str]:
        command = argv[-1]
        seen.append(command)
        if "-c " in command and "select" in command:
            return _done(
                argv, "\n".join(f"{n}|5|{n}#z" for n, _o, _k in LEDGER_TABLES) + "\n"
            )
        return _done(argv)

    facts = ScratchRestorer(_overlay(), run=run).restore(RUN)
    assert [f.table for f in facts] == [n for n, _o, _k in LEDGER_TABLES]
    assert seen[-1].startswith("docker rm -f")

    def crash(argv: Any, env: Any, timeout: int) -> subprocess.CompletedProcess[str]:
        return _done(argv, code=1 if "pg_restore" in argv[-1] else 0)

    with pytest.raises(CopyStepError):
        ScratchRestorer(_overlay(), run=crash).restore(RUN)


def test_the_status_row_carries_the_alert_for_a_failed_run() -> None:
    rows: list[str] = []

    def run(argv: Any, env: Any, timeout: int) -> subprocess.CompletedProcess[str]:
        rows.append(argv[-1])
        return _done(argv)

    bad = ModelDailyResult(
        run_id=RUN,
        outcome=EnumDailyOutcome.RESTORE_MISMATCH,
        detail="1 differences | work_ledger_rows: 9 rows restored, manifest 10",
        mismatches=("work_ledger_rows: 9 rows restored, manifest 10",),
    )
    DailyReporter(_overlay(), run=run).report(bad)
    assert " | STATUS | " in rows[0]
    assert "alert=raised" in rows[0]
    assert "outcome=restore-mismatch" in rows[0]


def test_the_tick_without_an_overlay_is_indeterminate_and_writes_a_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "empty"))
    monkeypatch.delenv("ONEX_LEDGER_DAILY_OVERLAY", raising=False)
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    state = tmp_path / "state"
    assert main(["--state-dir", str(state)]) == 3
    beat = json.loads((state / "last-run.json").read_text())
    assert beat["exit_code"] == 3


def test_the_probe_loads_the_overlay_and_runs_no_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "roots" / "node_work_ledger_copy_effect_daily"
    root.mkdir(parents=True)
    shutil.copy2(NODE_DIR / "overlay.daily.example.yaml", root / "overlay.yaml")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "roots"))
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    state = tmp_path / "state"
    assert main(["--probe", "--state-dir", str(state)]) == 0
    assert not (state / "last-run.json").exists()


@pytest.mark.parametrize(
    "unit", [UNIT, "work-ledger-daily-freshness-systemd"], ids=["snapshot", "freshness"]
)
def test_both_daily_units_read_the_overlay_from_the_hosts_store_snapshot_root(
    unit: str,
) -> None:
    declared: dict[str, Any] = dict(load_units()[unit])
    roots = dict(declared["environment_append_roots"])["ONEX_SKILL_OVERLAY_ROOTS"]
    assert roots == ["{home}/.local/state/onex/overlay-store"]
