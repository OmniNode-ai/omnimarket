# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No value of the running image comes from the environment, under any name (OMN-26906, AC4).

The closer is entered the three ways it is entered while every read of ``os.environ`` is recorded. The settings store
and the secret store are reached through their real connection code; only the client at the far end of each is
replaced, so what the connection reads is part of the record. While the settings of the running image are read, only
the connection's names may be asked for; over the rest of the entry, only the names listed here, each by the line that
asks. A new read fails these cases by name until somebody looks at it and lists it.
"""

from __future__ import annotations

import json
import subprocess
import sys
import sysconfig
from pathlib import Path
from typing import Any

import pytest
from omnibase_infra.doctor import delegation_doctor_support

import omnimarket
from omnimarket.handlers import delegation_scenario_settings
from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.backend_postgres import BackendPostgres
from omnimarket.nodes.node_secret_store_effect.adapters import local_database_store
from omnimarket.nodes.node_secret_store_effect.handlers import handler_secret_store
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_running_build_read import (
    HandlerRunningBuildRead,
)
from tests.nodes.node_sprint_closer_effect import closeout_seam
from tests.nodes.node_sprint_closer_effect.env_reads import EnvReads, Read
from tests.nodes.node_sprint_closer_effect.test_running_image_settings_from_store import (
    ADDRESS,
    ADDRESS_NAME,
    CLUSTER_READS,
    PATHS,
    RECORD,
    _decide,
    _Seam,
)

pytestmark = pytest.mark.unit

# Taken before any case replaces them.
_REAL_RESOLVE = declared_source.resolve_declared_overlay_store
_REAL_SECRET_READ = delegation_scenario_settings.SecretStoreSettingsReader.read

ROOT = Path(__file__).resolve().parents[3]
SOURCE = Path(omnimarket.__file__).resolve().parent.parent
INVENTED_ADDRESS = "http://from-the-environment.invented.test:5000"

# (file under src, the line that asks) -> the names it may ask for while the settings are read.
CONNECTION: dict[tuple[str, str], set[str]] = {
    # The process's inputs are copied whole, and the store's kind and inputs are read from the copy.
    (
        "omnimarket/handlers/overlay_store/declared_source.py",
        "inputs = dict(environ)",
    ): {"*"},
    (
        "omnimarket/handlers/overlay_store/store_wiring.py",
        'return lambda names: {name: environ.get(name, "") for name in names}',
    ): {"ONEX_SETTINGS_STORE_PASSWORD"},
}

# The same, for the rest of an entry: the closer's other settings, none of them about the running image.
OTHER: dict[tuple[str, str], set[str]] = {
    (
        "omnimarket/nodes/node_sprint_closer_effect/handlers/sprint_closer_sources.py",
        'return os.environ.get(name, "").strip() or _contract_default(name)',
    ): {
        "DOD_VERIFY_CHECK_TIMEOUT_S",
        "ONEX_SPRINT_CLOSER_BATCH_WIDTH",
        "ONEX_SPRINT_CLOSER_BUS_LANE",
        "ONEX_SPRINT_CLOSER_INTEGRATION_ROWS_TOPIC",
        "ONEX_SPRINT_CLOSER_INTEGRATION_ROWS_WINDOW_S",
        "ONEX_SPRINT_CLOSER_PLUGIN_RECORD",
        "ONEX_SPRINT_CLOSER_RUN_BUDGET_S",
        "ONEX_SPRINT_CLOSER_UNRUN_MAX_TRIES",
        "ONEX_SPRINT_CLOSER_UNRUN_RETRY_WAIT_S",
        "ONEX_SPRINT_CLOSER_UNRUN_WRITE_RESERVE_S",
    },
    (
        "omnimarket/nodes/node_sprint_closer_effect/handlers/sprint_closer_sources.py",
        ").expanduser(),",
    ): {"HOME"},
    (
        "omnimarket/nodes/node_sprint_closer_effect/handlers/sprint_closer_sources.py",
        'bootstrap = os.environ.get("ONEX_SPRINT_CLOSER_KAFKA_BOOTSTRAP", "").strip() or None',
    ): {"ONEX_SPRINT_CLOSER_KAFKA_BOOTSTRAP"},
    (
        "omnimarket/nodes/node_sprint_closer_effect/handlers/sprint_closer_sources.py",
        "os.environ.get(",
    ): {"ONEX_SPRINT_CLOSER_STATE_DIR"},
    (
        "omnimarket/nodes/node_sprint_closer_effect/handlers/sprint_closer_sources.py",
        'python=os.environ.get("ONEX_SPRINT_CLOSER_DOD_PYTHON", sys.executable),',
    ): {"ONEX_SPRINT_CLOSER_DOD_PYTHON"},
    (
        "omnimarket/nodes/node_sprint_closer_effect/handlers/sprint_closer_sources.py",
        'extra_pythonpath=os.environ.get("ONEX_SPRINT_CLOSER_DOD_PYTHONPATH"),',
    ): {"ONEX_SPRINT_CLOSER_DOD_PYTHONPATH"},
    (
        "omnimarket/nodes/node_sprint_closer_effect/runtime_sprint_closer.py",
        '"--omni-home", dest="home_root", default=os.environ.get("OMNI_HOME")',
    ): {"OMNI_HOME"},
    (
        "omnimarket/nodes/node_sprint_closer_effect/runtime_sprint_closer.py",
        'default=os.environ.get("ONEX_TEMPORAL_ADDRESS", str(cfg["target_host"])),',
    ): {"ONEX_TEMPORAL_ADDRESS"},
    (
        "omnimarket/nodes/node_sprint_closer_effect/runtime_sprint_closer.py",
        'for n in os.environ.get(str(cfg["owner_assignees_env"]), "").split(",")',
    ): {"ONEX_SPRINT_OWNER_ASSIGNEES"},
    (
        "omnimarket/handlers/node_overlay_reader.py",
        'for root in env.get(OVERLAY_ROOTS_ENV, "").split(os.pathsep)',
    ): {"ONEX_SKILL_OVERLAY_ROOTS"},
    (
        "omnimarket/handlers/node_overlay_reader.py",
        'root for root in env.get(OVERLAY_ROOTS_ENV, "").split(os.pathsep) if root',
    ): {"ONEX_SKILL_OVERLAY_ROOTS"},
    ("omnimarket/handlers/node_overlay_reader.py", 'home=env.get("HOME") or None,'): {
        "HOME"
    },
    (
        "omnimarket/handlers/node_overlay_reader.py",
        'pinned = env.get(env_var, "").strip()',
    ): {"OMNIMARKET_CLOSEOUT_SCOPE_OVERLAY"},
    (
        "omnimarket/handlers/node_overlay_reader.py",
        'pinned = env.get(file_env, "").strip() if file_env else ""',
    ): {"LAB_PASS_RECEIPTS_OVERLAY_PATH"},
    (
        "omnimarket/handlers/node_overlay_reader.py",
        'value = env.get(name, "").strip()',
    ): {"OMNIBASE_PATH", "OMNI_HOME"},
    (
        "omnimarket/handlers/handler_lane_write_identity.py",
        'actor = environ.get(ENV_AUTOMATION_ACTOR_ID, "").strip()',
    ): {"ONEX_AUTOMATION_ACTOR_ID"},
    (
        "omnimarket/handlers/ticket_write_admission.py",
        'raw = env.get(ENV_ADMITTED_ASSIGNEES, "").strip()',
    ): {"ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES"},
    (
        "omnimarket/nodes/node_dod_closeout_sweep_compute/handlers/closer_pr_sources.py",
        'named = env.get(WATCHER_STATE_ENV, "")',
    ): {"ONEX_PR_WATCHER_STATE"},
    (
        "omnimarket/nodes/node_dod_closeout_sweep_compute/handlers/closer_pr_sources.py",
        "env=scrub_git_location_env(os.environ),",
    ): {"*"},
    (
        "omnimarket/handlers/runtime_proof_close_rules.py",
        "env=scrub_git_location_env(os.environ),",
    ): {"*"},
    (
        "omnimarket/nodes/node_ticket_closer_scheduled_effect/handlers/contract_candidate_source.py",
        "env=scrub_git_location_env(os.environ),",
    ): {"*"},
}


# The standard library's own folder; installed packages lie below it in ``site-packages``. A read one of its own files
# makes (argparse's colour switch, the locale, asyncio's debug flag) is not a read made by omnimarket's code.
_STDLIB = sysconfig.get_paths()["stdlib"] + "/"

# A library reading a switch of its own, which it hands to no caller: pydantic's plugin switch.
_LIBRARY_SWITCHES = ("pydantic/plugin/_loader.py",)


def _asked_by(read: Read) -> tuple[str, str] | None:
    """The line under ``src`` that asked; None for the harness, a module's own import or a library's own read."""
    if read.path.startswith(_STDLIB) and "site-packages" not in read.path:
        return None
    if read.path.endswith(_LIBRARY_SWITCHES):
        return None
    for path, line in read.stack:
        if path.startswith(str(SOURCE)):
            return Path(path).relative_to(SOURCE).as_posix(), line
        if "importlib" in path and not line:
            return None
        if path.startswith(str(ROOT / "tests")) or "/_pytest/" in path:
            return None
    return read.path, read.line


def _unlisted(
    reads: list[Read], *allowed: dict[tuple[str, str], set[str]]
) -> list[str]:
    found = []
    for read in reads:
        site = _asked_by(read)
        if site is None or any(read.name in names.get(site, ()) for names in allowed):
            continue
        found.append(f"{read.name} read at {site[0]}: {site[1]}")
    return sorted(set(found))


class _SecretStore:
    """The far end of the secret store: the registry address under its own name, or nothing."""

    def __init__(self, seam: _Seam) -> None:
        self.seam = seam

    async def get_secret(self, key: str) -> str | None:
        return self.seam.store.address if key.endswith(ADDRESS_NAME) else None


def _real_connections(seam: _Seam, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo the two connection replacements of ``_Seam`` and replace the two clients instead."""
    monkeypatch.setattr(
        declared_source, "resolve_declared_overlay_store", _REAL_RESOLVE
    )
    monkeypatch.setattr(
        delegation_scenario_settings.SecretStoreSettingsReader,
        "read",
        _REAL_SECRET_READ,
    )
    spec = BackendPostgres().spec
    monkeypatch.setenv("ONEX_SETTINGS_STORE_KIND", spec.kind)
    for name in (*spec.inputs, *spec.secrets):
        monkeypatch.setenv(name, "invented")
    monkeypatch.setattr(BackendPostgres, "build", lambda *_a: seam.store)
    onex_home = root / "onex-user"
    onex_home.mkdir()
    (onex_home / "config.yaml").write_text(
        f"secret_store:\n  provider: {local_database_store.PROVIDER}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        delegation_doctor_support, "default_onex_home", lambda: onex_home
    )
    monkeypatch.setattr(
        handler_secret_store, "secret_store_for", lambda *_a, **_k: _SecretStore(seam)
    )


class _Entry:
    """One ticket decided through ``path`` with every read of the environment recorded."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        self.world = closeout_seam.World(tmp_path, monkeypatch)
        self.seam = _Seam(monkeypatch)
        self.seam.commit = self.world.sha
        _real_connections(self.seam, tmp_path, monkeypatch)
        self.monkeypatch, self.capsys = monkeypatch, capsys
        self.during_settings: list[Read] = []
        self.otherwise: list[Read] = []

    def decide(self, path: str) -> tuple[Any, closeout_seam.Linear]:
        real_call = HandlerRunningBuildRead.handle
        with self.monkeypatch.context() as patch:
            reads = EnvReads(patch)
            spans: list[tuple[int, int]] = []

            def call(handler: HandlerRunningBuildRead, request: Any) -> Any:
                start = len(reads.seen)
                try:
                    return real_call(handler, request)
                finally:
                    spans.append((start, len(reads.seen)))

            patch.setattr(HandlerRunningBuildRead, "handle", call)
            decided = _decide(path, self.world, self.monkeypatch, self.capsys)
        assert spans, "the settings of the running image were never read"
        inside = {i for start, end in spans for i in range(start, end)}
        self.during_settings = [r for i, r in enumerate(reads.seen) if i in inside]
        self.otherwise = [r for i, r in enumerate(reads.seen) if i not in inside]
        return decided

    def assert_only_listed(self) -> None:
        assert _unlisted(self.during_settings, CONNECTION) == []
        assert _unlisted(self.otherwise, CONNECTION, OTHER) == []


@pytest.fixture
def entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> _Entry:
    return _Entry(tmp_path, monkeypatch, capsys)


def _drop(field: str) -> Any:
    return lambda seam: seam.store.documents[RECORD].pop(field)


# setting -> (take its stored value away, the word the reason must carry)
ABSENT: dict[str, tuple[Any, str]] = {
    "namespace": (_drop("namespace"), "namespace"),
    "cluster_command": (_drop("cluster_command"), "cluster_command"),
    "expected_workloads": (_drop("expected_workloads"), "expected_workloads"),
    "registry_address": (
        lambda seam: setattr(seam.store, "address", None),
        ADDRESS_NAME,
    ),
}


@pytest.mark.parametrize("path", PATHS)
def test_running_image_settings_from_store_stored_values_ask_only_the_connection(
    entry: _Entry, path: str
) -> None:
    outcome, linear = entry.decide(path)
    closeout_seam.assert_done(outcome, linear)
    assert entry.seam.commands == CLUSTER_READS
    assert set(entry.seam.registries) == {ADDRESS}
    entry.assert_only_listed()


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("setting", sorted(ABSENT))
def test_running_image_settings_from_store_absent_value_asks_only_the_connection(
    entry: _Entry, setting: str, path: str
) -> None:
    take_away, named = ABSENT[setting]
    take_away(entry.seam)
    outcome, linear = entry.decide(path)
    entry.assert_only_listed()
    closeout_seam.assert_held(outcome, linear, named, "not read")
    assert entry.seam.commands == []


@pytest.mark.parametrize("path", PATHS)
def test_running_image_settings_from_store_environment_address_beside_a_stored_one(
    entry: _Entry, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setenv(ADDRESS_NAME, INVENTED_ADDRESS)
    outcome, linear = entry.decide(path)
    closeout_seam.assert_done(outcome, linear)
    assert set(entry.seam.registries) == {ADDRESS}
    entry.assert_only_listed()


@pytest.mark.parametrize("path", PATHS)
def test_running_image_settings_from_store_environment_address_and_no_stored_one(
    entry: _Entry, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setenv(ADDRESS_NAME, INVENTED_ADDRESS)
    entry.seam.store.address = None
    outcome, linear = entry.decide(path)
    closeout_seam.assert_held(outcome, linear, ADDRESS_NAME, "not read")
    assert entry.seam.commands == []
    assert entry.seam.registries == []
    entry.assert_only_listed()


# Imports every module of the closer in a fresh interpreter and prints what omnimarket asked for while doing it.
_IMPORTS = """
import importlib, json, pkgutil
from tests.nodes.node_sprint_closer_effect.env_reads import EnvReads
reads = EnvReads()
name = "omnimarket.nodes.node_sprint_closer_effect"
for found in pkgutil.walk_packages(importlib.import_module(name).__path__, name + "."):
    if not found.name.endswith("__main__"):
        importlib.import_module(found.name)
print(json.dumps([[r.name, r.stack] for r in reads.seen]))
"""

# What importing the closer may ask for: (file under src, the line) -> names.
AT_IMPORT: dict[tuple[str, str], set[str]] = {
    (
        "omnimarket/projection/sqlite_database.py",
        'Path.home() / ".omninode" / "delegation" / "delegation.sqlite"',
    ): {"HOME"},
}


def test_running_image_settings_from_store_import_reads_no_new_name() -> None:
    done = subprocess.run(
        [sys.executable, "-c", _IMPORTS],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )
    reads = [
        Read(name, tuple((path, line) for path, line in stack))
        for name, stack in json.loads(done.stdout.splitlines()[-1])
    ]
    # Only omnimarket's own module code: an imported library reading for itself takes no value for the closer.
    ours = [r for r in reads if (_asked_by(r) or ("", ""))[0].startswith("omnimarket/")]
    assert ours, "nothing was recorded, so the import was not watched"
    assert _unlisted(ours, AT_IMPORT) == []


def test_running_image_settings_from_store_env_reads_count_omnimarkets_own_only() -> (
    None
):
    """A read by the standard library's own file is not counted; one by omnimarket's code still is."""
    line = (str(SOURCE / "omnimarket" / "planted.py"), "parser.print_help()")
    of_the_library = Read(
        "FORCE_COLOR",
        ((sysconfig.get_paths()["stdlib"] + "/_colorize.py", "planted"), line),
    )
    planted = Read("PLANTED_NAME", ((line[0], 'os.environ["PLANTED_NAME"]'),))
    assert _unlisted([of_the_library], CONNECTION, OTHER) == []
    assert _unlisted([of_the_library, planted], CONNECTION, OTHER) == [
        'PLANTED_NAME read at omnimarket/planted.py: os.environ["PLANTED_NAME"]'
    ]
