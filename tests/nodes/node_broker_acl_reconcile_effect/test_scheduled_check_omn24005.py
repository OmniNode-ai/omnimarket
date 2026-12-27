# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled broker permission tick (OMN-24005 AC6 and AC7).

A declared timer runs the development broker grant tick, which creates each missing declared row, reads it back, names
each row still missing and ends failed when one is or the broker is unread. It never removes a row. A second declared timer
runs a check that is read-only over the network (AC6): it creates nothing and needs a login that may only describe the
cluster. Exemplar followed: test_readiness_check.py (overlay on tmp roots, FakeRemote broker).
"""

from __future__ import annotations

import importlib
import json
import weakref
from concurrent.futures import Future
from pathlib import Path
from typing import Any

import pytest
import yaml
from confluent_kafka import KafkaError, KafkaException
from confluent_kafka.admin import (
    AclBinding,
    AclOperation,
    AclPermissionType,
    ResourcePatternType,
    ResourceType,
)

from omnimarket.models.model_node_trigger import ModelRuntimeDispatchTriggers
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers import (
    driver_broker_acl as driver,
)
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers.handler_broker_acl_reconcile import (
    contract,
    fill_source,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from tests.nodes.node_broker_acl_reconcile_effect.test_aggregates_declared_grants import (
    ENV,
    ENV_FILLS,
    FakeRemote,
)

pytestmark = pytest.mark.unit

NODE = "node_broker_acl_reconcile_effect"
RENDER = "node_broker_acl_overlay_render_compute"
UNIT = "broker-acl-check-systemd"
TICK = f"omnimarket.nodes.{NODE}.runtime_broker_acl_check_tick"
READ_TICK = f"omnimarket.nodes.{NODE}.runtime_broker_acl_read_check_tick"
LOGIN = "User:check-login"


def _env(tmp_path: Path) -> dict[str, str]:
    scope = contract()["broker_acl_reconcile"]["derive_principals_scope"]
    target = tmp_path / "roots" / scope
    target.mkdir(parents=True, exist_ok=True)
    document = {
        "scope": scope,
        "ticket": "OMN-19998",
        "why": "a test scope",
        "placeholder_values": dict(ENV_FILLS),
        "principals": [{"principal": LOGIN, "role": "a login", "nodes": [RENDER]}],
    }
    (target / "overlay.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    return {**ENV, "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots")}


def _tick(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    env: dict[str, str],
    remote: Any,
) -> tuple[int, dict[str, Any]]:
    module = importlib.import_module(TICK)
    code = module.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(tmp_path / "state")],
        environ=env,
        remote_runner=remote,
    )
    printed = capsys.readouterr().out
    assert len(printed.splitlines()) == 1
    assert (tmp_path / "state" / "last-run.json").read_text(encoding="utf-8") == printed
    return code, json.loads(printed)


class Recording:
    """A broker that remembers every script it was sent."""

    def __init__(self, remote: FakeRemote) -> None:
        self.remote = remote
        self.scripts: list[str] = []

    def __call__(self, target: str, script: str) -> str:
        self.scripts.append(script)
        return self.remote(target, script)


def test_a_declared_timer_runs_the_check() -> None:
    unit = load_units()[UNIT]
    assert unit["module"] == TICK
    assert unit["platform"] == "systemd"
    # The onex- prefix is what the host's unit failure drop-in covers.
    assert unit["label"].startswith("onex-")
    assert unit["schedule"]["start_interval"] > 0
    declared = yaml.safe_load(
        Path(driver.__file__)
        .parents[1]
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    triggers = ModelRuntimeDispatchTriggers.model_validate(declared["runtime_dispatch"])
    assert triggers.host_unit is not None
    assert triggers.host_unit.unit == UNIT
    assert triggers.host_unit.runs_node(load_units(), NODE)
    assert set(unit["environment"]) == {"ONEX_SKILL_OVERLAY_ROOTS"}
    assert "environment_file" not in unit


class Refusing(FakeRemote):
    """A broker that fails every create script naming a refused login or topic."""

    def __init__(self, refused: str) -> None:
        super().__init__()
        self.refused = refused

    def __call__(self, target: str, script: str) -> str:
        if any(
            "security acl create" in line and self.refused in line
            for line in script.splitlines()
        ):
            raise RuntimeError("remote ACL command failed (exit 1)")
        return super().__call__(target, script)


def test_each_missing_row_is_named_and_the_run_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = Recording(Refusing(""))
    code, line = _tick(tmp_path, capsys, _env(tmp_path), remote)
    assert (code, line["status"]) == (1, "missing")
    assert line["missing"] == len(line["missing_rows"]) > 0
    assert any(row.startswith(f"{LOGIN} ") for row in line["missing_rows"])
    assert remote.remote.live == set()


def test_scheduled_apply_creates_missing_rows_and_reads_them_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = Recording(FakeRemote())
    env = _env(tmp_path)
    code, line = _tick(tmp_path, capsys, env, remote)
    assert (code, line["status"], line["missing_rows"]) == (0, "ok", [])
    assert line["created_rows"]
    live = {driver._grant_line("", row).strip() for row in remote.remote.live}
    assert set(line["created_rows"]) <= live
    # The last script sent is the readback, after the creates.
    assert "security acl list" in remote.scripts[-1]
    assert any("security acl create" in script for script in remote.scripts)


def test_scheduled_apply_creates_missing_rows_and_names_the_row_it_cannot_create(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    probe = FakeRemote()
    _tick(tmp_path, capsys, _env(tmp_path), probe)
    refused = sorted(row.name for row in probe.live if row.principal == LOGIN)[0]
    broker = Refusing(refused)
    code, line = _tick(tmp_path, capsys, _env(tmp_path), broker)
    assert (code, line["status"]) == (1, "missing")
    assert line["missing_rows"]
    assert all(refused in row for row in line["missing_rows"])
    # One refused row blocks no other row.
    assert line["created_rows"]
    assert broker.live
    assert not any(row.name == refused for row in broker.live)


def test_the_tick_never_removes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broker = FakeRemote()
    stray = driver.AclGrant(LOGIN, "TOPIC", "LITERAL", "onex.evt.stray.v1", "WRITE")
    broker.live.add(stray)
    remote = Recording(broker)
    env = {**_env(tmp_path), "ONEX_ACL_RECONCILE_COMMAND": "false"}
    _tick(tmp_path, capsys, env, remote)
    assert remote.scripts
    for script in remote.scripts:
        assert "acl delete" not in script
    assert stray in broker.live


def test_no_missing_row_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broker = FakeRemote()
    env = _env(tmp_path)
    code, line = _tick(tmp_path, capsys, env, broker)
    # A declared moved write owes rows only once its holders are live, so grant what each run names until none is named.
    for _ in range(3):
        if not line["missing_rows"]:
            break
        broker.live |= {
            driver.AclGrant(*row.split(" ")) for row in line["missing_rows"]
        }
        code, line = _tick(tmp_path, capsys, env, broker)
    assert (code, line["status"], line["missing_rows"]) == (0, "ok", [])


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("remote ACL command failed (exit 1)"),
        driver.BrokerCredentialMissingError("no readable declared secret source"),
        OSError("sh is not there"),
    ],
)
def test_an_unread_broker_fails_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    def broken(target: str, script: str) -> str:
        raise error

    code, line = _tick(tmp_path, capsys, _env(tmp_path), broken)
    assert (code, line["status"]) == (2, "unread")
    assert str(error) in line["error"]


def test_unread_logins_are_never_read_as_nothing_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With no principals overlay nothing is derived, so an empty missing list would answer nothing."""
    empty = tmp_path / "no-overlays"
    empty.mkdir()
    env = {**ENV, **ENV_FILLS, "ONEX_SKILL_OVERLAY_ROOTS": str(empty)}
    code, line = _tick(tmp_path, capsys, env, FakeRemote())
    assert (code, line["status"]) == (2, "unread")


OVERLAY_FILLS = (
    "ONEX_ACL_BRANCH_DEPLOY_PRINCIPAL",
    "ONEX_ACL_BUS_MODEL_SEAM_PRINCIPAL",
    "ONEX_ACL_CI_CHECKOUT_CALLER_PRINCIPAL",
    "ONEX_ACL_CI_CHECKOUT_SERVE_PRINCIPAL",
    "ONEX_ACL_CODE_EDIT_PRINCIPAL",
    "ONEX_ACL_CONSUMER_GROUP_REAP_PRINCIPAL",
    "ONEX_ACL_CONSUMER_GROUP_STATE_PRINCIPAL",
    "ONEX_ACL_DEPLOY_AGENT_KEY_CHECK_PRINCIPAL",
    "ONEX_ACL_DESIRED_PUBLISHER_PRINCIPAL",
    "ONEX_ACL_DEV_ROLL_CAPTURE_PRINCIPAL",
    "ONEX_ACL_DEV_RUNTIME_EFFECTS_PRINCIPAL",
    "ONEX_ACL_DEV_RUNTIME_PRINCIPAL",
    "ONEX_ACL_FLEET_PACKAGE",
    "ONEX_ACL_GUARD_PRINCIPAL",
    "ONEX_ACL_HOST_RECONCILER_PRINCIPAL",
    "ONEX_ACL_LANE_PUSH_PRINCIPAL",
    "ONEX_ACL_LANE_READ_GUARD_PRINCIPAL",
    "ONEX_ACL_LAYER_REQUEST_PRINCIPAL",
    "ONEX_ACL_RELEASE_SIBLING_PREMISE_PRINCIPAL",
    "ONEX_ACL_RUNTIME_PRINCIPAL",
    "ONEX_ACL_STABILITY_REFRESH_SERVE_PRINCIPAL",
    "ONEX_ACL_TENANT_OPERATOR_PRINCIPAL",
)
"""The names the principals overlay fills. The check unit's environment holds only the overlay roots, so a grant
placeholder is filled by that overlay or by the node contract's unassigned_placeholder_logins, or the run is refused.
A contract that adds a placeholder is refused here until one of the two holds it. This list is the record kept in this
repository; it does not read the overlay."""


def _unit_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], names: tuple[str, ...]
) -> dict[str, Any]:
    """One tick with what the unit declares: the overlay roots, and an overlay filling ``names``."""
    env = _env(tmp_path)
    scope = contract()["broker_acl_reconcile"]["derive_principals_scope"]
    path = tmp_path / "roots" / scope / "overlay.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["placeholder_values"] = dict.fromkeys(names, "User:filled")
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    unit_env = {"ONEX_SKILL_OVERLAY_ROOTS": env["ONEX_SKILL_OVERLAY_ROOTS"]}
    assert set(unit_env) == set(load_units()[UNIT]["environment"])
    return _tick(tmp_path, capsys, unit_env, FakeRemote())[1]


def test_the_check_unit_can_fill_every_grant_placeholder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    line = _unit_run(tmp_path, capsys, OVERLAY_FILLS)
    assert (line["status"], line["error"]) == ("ok", "")


def test_a_placeholder_the_check_unit_cannot_fill_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Failing control: one declared name that neither the overlay nor the contract fills."""
    dropped = "ONEX_ACL_BRANCH_DEPLOY_PRINCIPAL"
    names = tuple(name for name in OVERLAY_FILLS if name != dropped)
    line = _unit_run(tmp_path, capsys, names)
    assert (line["status"], line["error"]) == ("unread", f"unset: {dropped}")


def test_an_overlay_fill_replaces_the_unassigned_login(tmp_path: Path) -> None:
    settings = contract()["broker_acl_reconcile"]
    name, unassigned = next(iter(settings["unassigned_placeholder_logins"].items()))
    env = _env(tmp_path)
    assert fill_source(settings, env)[name] == ENV_FILLS[name] != unassigned


def test_the_local_runner_runs_the_script_on_this_host_without_ssh() -> None:
    assert driver.run_local("-unused", "printf '%s' \"$0\"\n", timeout=30) == "sh"
    with pytest.raises(RuntimeError, match="exit 7"):
        driver.run_local("-unused", "exit 7\n", timeout=30)


def test_the_start_check_reads_no_broker() -> None:
    def never(target: str, script: str) -> str:
        raise AssertionError("the probe read the broker")

    assert importlib.import_module(TICK).main(["--probe"], remote_runner=never) == 0


# --- The read-only check over the network (AC6) -------------------------------------------------------------------

READ_UNIT = "broker-acl-read-check-systemd"
_SECRET = "not-a-real-password"


class FakeAdmin:
    """The admin client's ACL listing and nothing else: any write call is an AttributeError."""

    def __init__(self, rows: set[driver.AclGrant], error: Exception | None = None):
        self.rows = rows
        self.error = error
        self.configs: list[dict[str, str]] = []

    def __call__(self, config: Any) -> FakeAdmin:
        self.configs.append(dict(config))
        return self

    def describe_acls(self, acl_filter: Any, request_timeout: float) -> Future[Any]:
        future: Future[Any] = Future()
        if self.error is not None:
            future.set_exception(self.error)
            return future
        types = {"CLUSTER": "BROKER"}
        future.set_result(
            [
                AclBinding(
                    ResourceType[types.get(row.resource_type, row.resource_type)],
                    row.name,
                    ResourcePatternType[row.pattern],
                    row.principal,
                    "*",
                    AclOperation[row.operation],
                    AclPermissionType.ALLOW,
                )
                for row in sorted(self.rows)
            ]
        )
        return future


def _read_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, login: str | None = None
) -> dict[str, str]:
    """What the read unit declares (the overlay roots) and the host's env file holding the login."""
    home = tmp_path / "home"
    (home / ".omnibase").mkdir(parents=True, exist_ok=True)
    declared = contract()["broker_acl_reconcile"]["network_read"]
    text = login or (
        f"{declared['bootstrap_name']}=broker.invalid:9092\n"
        f"export {declared['username_name']}='lister'\n"
        f'{declared["password_name"]}="{_SECRET}"\n'
    )
    (home / ".omnibase" / ".env").write_text(text, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    return _env(tmp_path)


def _read_tick(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    env: dict[str, str],
    admin: FakeAdmin,
) -> tuple[int, dict[str, Any]]:
    code = importlib.import_module(READ_TICK).main(
        ["--omni-home", str(tmp_path), "--state-dir", str(tmp_path / "state")],
        environ=env,
        admin_factory=admin,
    )
    printed = capsys.readouterr().out
    assert _SECRET not in printed
    assert (tmp_path / "state" / "last-run.json").read_text(encoding="utf-8") == printed
    return code, json.loads(printed)


def test_a_declared_timer_runs_the_check_read_only() -> None:
    unit = load_units()[READ_UNIT]
    assert unit["module"] == READ_TICK
    assert unit["platform"] == "systemd"
    assert unit["label"].startswith("onex-")
    assert unit["schedule"]["start_interval"] > 0
    assert set(unit["environment"]) == {"ONEX_SKILL_OVERLAY_ROOTS"}
    assert "environment_file" not in unit


def test_the_read_only_check_names_each_missing_row_and_creates_nothing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = FakeAdmin(set())
    code, line = _read_tick(tmp_path, capsys, _read_env(tmp_path, monkeypatch), admin)
    assert (code, line["status"]) == (1, "missing")
    assert line["missing"] == len(line["missing_rows"]) == line["declared"] > 0
    assert any(row.startswith(f"{LOGIN} ") for row in line["missing_rows"])
    assert line["created_rows"] == []
    assert admin.rows == set()
    assert admin.configs == [
        {
            "bootstrap.servers": "broker.invalid:9092",
            "security.protocol": "SASL_PLAINTEXT",
            "sasl.mechanism": "SCRAM-SHA-256",
            "sasl.username": "lister",
            "sasl.password": _SECRET,
        }
    ]


def test_the_read_only_check_passes_when_no_row_is_missing_and_names_one_taken_away(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _read_env(tmp_path, monkeypatch)
    admin = FakeAdmin(set())
    code, line = _read_tick(tmp_path, capsys, env, admin)
    # A declared moved write owes rows only once its holders are live, so grant what each run names until none is named.
    for _ in range(3):
        if not line["missing_rows"]:
            break
        admin.rows |= {driver.AclGrant(*row.split(" ")) for row in line["missing_rows"]}
        code, line = _read_tick(tmp_path, capsys, env, admin)
    assert (code, line["status"], line["missing_rows"]) == (0, "ok", [])
    # CLUSTER rows come back under the library's BROKER name and still match.
    assert any(row.resource_type == "CLUSTER" for row in admin.rows)
    taken = sorted(row for row in admin.rows if row.principal == LOGIN)[0]
    admin.rows.remove(taken)
    code, line = _read_tick(tmp_path, capsys, env, admin)
    assert (code, line["missing_rows"]) == (
        1,
        [driver._grant_line("", taken).strip()],
    )


def test_the_read_only_check_fails_on_an_unread_broker(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused = KafkaException(KafkaError(KafkaError.CLUSTER_AUTHORIZATION_FAILED))
    admin = FakeAdmin(set(), error=refused)
    code, line = _read_tick(tmp_path, capsys, _read_env(tmp_path, monkeypatch), admin)
    assert (code, line["status"]) == (2, "unread")
    assert "CLUSTER_AUTHORIZATION_FAILED" in line["error"]


@pytest.mark.parametrize(
    "value", ["", "$(cat /etc/passwd)", "two words", '"unterminated']
)
def test_the_read_only_check_is_unread_without_a_readable_login(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    declared = contract()["broker_acl_reconcile"]["network_read"]
    login = (
        f"{declared['bootstrap_name']}=broker.invalid:9092\n"
        f"{declared['username_name']}=lister\n"
        f"{declared['password_name']}={value}\n"
    )
    admin = FakeAdmin(set())
    code, line = _read_tick(
        tmp_path, capsys, _read_env(tmp_path, monkeypatch, login), admin
    )
    assert (code, line["status"]) == (2, "unread")
    assert declared["password_name"] in line["error"]
    assert not value or value not in line["error"]
    assert admin.configs == []


def test_the_read_only_check_never_runs_a_script(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("the read-only check ran a script")

    monkeypatch.setattr(driver, "run_remote", never)
    monkeypatch.setattr(driver, "run_local", never)
    env = {**_read_env(tmp_path, monkeypatch), "ONEX_ACL_RECONCILE_COMMAND": "false"}
    code, line = _read_tick(tmp_path, capsys, env, FakeAdmin(set()))
    assert (code, line["status"]) == (1, "missing")


def test_the_read_only_start_check_reads_no_broker() -> None:
    admin = FakeAdmin(set())
    main = importlib.import_module(READ_TICK).main
    assert main(["--probe"], admin_factory=admin) == 0
    assert admin.configs == []


def test_the_network_read_keeps_the_client_until_the_answer_arrives() -> None:
    """The real client ends the request when it is freed; this one does the same."""

    class Client:
        def describe_acls(self, acl_filter: Any, request_timeout: float) -> Any:
            alive = weakref.ref(self)

            class Answer:
                def result(self, timeout: float) -> list[Any]:
                    if alive() is None:
                        raise RuntimeError("_DESTROY")
                    return []

            return Answer()

    assert driver.list_live_network({}, 1.0, lambda _: Client()) == frozenset()
