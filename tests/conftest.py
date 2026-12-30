# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
# onex-allow-file OMN-10580 reason="test fixture — lab endpoints used as fixture defaults for golden chain tests; not runtime defaults"
"""Shared test fixtures for omnimarket golden chain and integration tests."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import importlib.util
import os
import sys
import time
from collections.abc import AsyncGenerator, Callable, Generator, Iterator, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import asyncpg
import omnibase_core
import omnibase_infra
import pytest
import pytest_asyncio
import yaml

from omnimarket.config.env_flags import env_flag
from omnimarket.handlers.routing.task_class_contract_path import (
    TASK_CLASS_CONTRACT_PACKAGED_DEFAULT_PATH,
)
from omnimarket.handlers.runtime_delivery_host import RuntimeDeliveryHost
from tests.bus_lane_guard import (
    assert_broker_in_declared_lane,
    resolve_test_bus_broker,
)

# OMN-19987: the --refuse-skips option, for evidence checks that must not pass
# when their proof skipped. Importing the hooks here loads them for every run.
from tests.helpers.admit_limits import ADMIT_LIMITS
from tests.helpers.operating_limits import LimitsStore
from tests.refuse_skips import (
    pytest_addoption as pytest_addoption,
)
from tests.refuse_skips import (
    pytest_sessionfinish as pytest_sessionfinish,
)
from tests.refuse_skips import (
    pytest_terminal_summary as pytest_terminal_summary,
)
from tests.worker_postgres import use_worker_postgres

# pytest finds the three hooks above by their names on this module, and
# tests/test_refuse_skips_omn19987.py reads them here; nothing in this file
# calls them. Naming them as this module's exports says so to a static reader.
__all__ = ["pytest_addoption", "pytest_sessionfinish", "pytest_terminal_summary"]

# =============================================================================
# Hermetic import guard (OMN-14420 / OMN-15019) — omnimarket-side
# =============================================================================
# omnibase_core / omnibase_infra are THIRD-PARTY pinned dependencies here
# (resolved from this repo's own .venv/site-packages per uv.lock), NOT
# editable worktree sources. Unlike a repo importing its OWN package (where
# this repo's `[tool.pytest.ini_options] pythonpath = ["src", "."]` setting
# inserts this repo's own src/ ahead of everything else on sys.path), that
# ini setting does nothing to protect a THIRD-PARTY dependency's resolution.
#
# An ambient PYTHONPATH exported by the parent shell/session (OMN-14420:
# "Ambient PYTHONPATH makes worktree test runs silently execute
# canonical-clone source") is inserted into sys.path by the interpreter
# itself, ahead of site-packages. If it happens to contain a sibling
# canonical clone's `omnibase_core/src` or `omnibase_infra/src`,
# `import omnibase_core` / `import omnibase_infra` silently resolves to a
# different — possibly stale, possibly incompatible — copy than the one
# uv.lock actually pinned and installed, instead of failing or warning.
#
# OMN-15019 reproduced exactly this shape: a `ModuleNotFoundError` diagnosed
# as an omnibase_infra packaging gap disappeared under `env -u PYTHONPATH`
# and reproduced identically after a from-scratch `.venv` rebuild — the
# failure was never about packaging, it was ambient PYTHONPATH redirecting
# the import to a stale sibling clone. omnibase_infra#2423 shipped the
# same-shaped guard for that repo's OWN package; this is the omnimarket-side
# mirror for its two cross-repo runtime dependencies.
#
# NOT every out-of-venv resolution is an accidental shadow: a small number of
# CI jobs (e.g. .github/workflows/validator-fsm-handler-drift.yml)
# DELIBERATELY point PYTHONPATH at a freshly-checked-out sibling clone to
# exercise a specific cross-repo validator against it. There is no reliable
# metadata signal that distinguishes that intentional case from an
# accidental ambient shadow (uv's `pip install -e --no-deps` for a foreign
# package does not reliably record a PEP 660 editable direct_url.json here),
# so the escape hatch is an explicit, visible, opt-in env var that the
# intentional-override job sets alongside its own PYTHONPATH -- never a
# silent narrowing of this guard's default. Mirrors the codebase's existing
# declared-escape-hatch pattern (e.g. OMNIMARKET_LEGACY_MERGE_ARM_ENABLED
# above): the override must be visible in the workflow YAML, not inferred.
#
# Fail LOUD at collection time — never a silent fallback or narrowing — with
# the exact remediation inline, instead of a confusing downstream
# ModuleNotFoundError/AttributeError many tests later that looks like an
# unrelated packaging or code bug. Runs BEFORE any `from omnibase_X.sub import
# ...` submodule import below, so a shadowed-but-incomplete sibling clone is
# correctly diagnosed here instead of surfacing as an unrelated-looking
# ModuleNotFoundError on a submodule.
_HERMETIC_GUARD_OVERRIDE_ENV = "OMNIMARKET_ALLOW_PYTHONPATH_OVERRIDE"
if env_flag(_HERMETIC_GUARD_OVERRIDE_ENV, safe_default=False):
    print(
        f"[hermetic-import-guard] {_HERMETIC_GUARD_OVERRIDE_ENV} is set -- "
        "skipping the OMN-14420 ambient-PYTHONPATH guard for this run "
        "(declared intentional cross-repo dependency override).",
        file=sys.stderr,
    )
else:
    _VENV_ROOT = Path(sys.prefix).resolve()
    for _dep_module in (omnibase_core, omnibase_infra):
        _dep_file = _dep_module.__file__
        if _dep_file is None:
            raise RuntimeError(
                f"Hermetic import guard failed: `{_dep_module.__name__}` has "
                "no __file__ (unexpected namespace-package resolution) -- "
                "cannot verify it resolved from this repo's venv. See "
                "OMN-14420."
            )
        _resolved_dep_path = Path(_dep_file).resolve()
        if _VENV_ROOT not in _resolved_dep_path.parents:
            raise RuntimeError(
                f"Hermetic import guard failed: `{_dep_module.__name__}` "
                f"resolved OUTSIDE this repo's venv ({_VENV_ROOT}); got "
                f"{_resolved_dep_path} instead. This almost always means an "
                "ambient PYTHONPATH in your shell is shadowing the pinned, "
                "installed dependency with a different (possibly stale) "
                "sibling clone — see OMN-14420. Re-run with "
                "'env -u PYTHONPATH' prefixed on your command. If this "
                f"PYTHONPATH override is intentional, set "
                f"{_HERMETIC_GUARD_OVERRIDE_ENV}=1 to declare it explicitly."
            )

from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory  # noqa: E402
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka  # noqa: E402
from omnibase_infra.event_bus.models.config import (  # noqa: E402
    ModelKafkaEventBusConfig,
)


@pytest.fixture
def promoted_context_profile_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Profile-data tests run with explicitly promoted fixture task classes."""
    path = tmp_path / "routing.yaml"
    entry = {
        "gateway_exposure": "internal",
        "selection": {"priority": 0, "phrases": []},
        # OMN-21213: a class without its four transition lists refuses to load.
        "transitions": yaml.safe_load(
            TASK_CLASS_CONTRACT_PACKAGED_DEFAULT_PATH.read_text(encoding="utf-8")
        )["transitions_default"],
    }
    path.write_text(
        yaml.safe_dump(
            {
                "task_classes": {
                    "extraction_proposer": entry,
                    "context_compaction": entry,
                    "context_selection": entry,
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("TASK_CLASS_CONTRACT_PATH", str(path))


@pytest.fixture
def catalogue_picks_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every BYOK catalogue row picks its own model, as rows did before OMN-21059.

    OMN-21059 has the customer choose the model on every shipped row. The
    catalogue-pick path (registration picks from ``model_preference``, a call
    re-aims once) stays reachable from a row that sets ``customer_chooses_model``
    false, and the tests that exercise that path opt in here.
    """
    from omnimarket.handlers.routing import byok_provider_backends as catalogue

    plans = {
        key: row.model_copy(update={"customer_chooses_model": False})
        for key, row in catalogue.load_byok_plan_catalog().items()
    }
    providers = {
        key: row.model_copy(update={"customer_chooses_model": False})
        for key, row in catalogue.load_byok_provider_catalog().items()
    }
    monkeypatch.setattr(catalogue, "load_byok_plan_catalog", lambda: plans)
    monkeypatch.setattr(catalogue, "load_byok_provider_catalog", lambda: providers)


@pytest.fixture
def event_bus() -> EventBusInmemory:
    """Create a fresh in-memory event bus for testing."""
    return EventBusInmemory(environment="test", group="omnimarket-test")


# ---------------------------------------------------------------------------
# Canonical portable fixtures — use these instead of hardcoded literals
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_postgres_dsn() -> str:
    """Safe unit-test DSN — never reaches a real database."""
    return "postgresql://test:test@localhost:5432/test_db"


@pytest.fixture
def fake_kafka_bootstrap() -> str:
    """Safe unit-test Kafka bootstrap address."""
    return "localhost:9092"


@pytest.fixture
def fake_omni_home(tmp_path: Path) -> Path:
    """Isolated tmp directory standing in for OMNI_HOME / user home paths."""
    home = tmp_path / "omni_home"
    home.mkdir(parents=True, exist_ok=True)
    return home


@pytest.fixture(autouse=True)
def _no_github_usage_rows_from_tests(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Keep the suite out of the real GitHub usage log (OMN-26906).

    Every GitHub call the runtime's transports make appends a row to
    ``$XDG_CACHE_HOME/omni/gh-usage``, the file the lane budget reads. A test that
    drives a transport with a fake ``urlopen`` must not add fixture calls to it, so the
    cache home is a temporary directory; the tests of the log itself read that directory.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))


@pytest.fixture(autouse=True)
def _no_live_admit_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads the real settings store's admission limits (OMN-28225).

    A test that places work or computes host capacity names its own values with ``lab_admit_limits``.
    """

    def _refuse() -> object:
        raise ConnectionError("tests read no live settings store")

    monkeypatch.setattr(
        "omnimarket.handlers.admit_bars_overlay._snapshot_document", _refuse
    )


@pytest.fixture(autouse=True)
def operating_limits_store(monkeypatch: pytest.MonkeyPatch) -> LimitsStore:
    """No test reads the real settings store's operating limits (OMN-28340); a test edits ``records`` to change them."""
    store = LimitsStore()
    monkeypatch.setattr(
        "omnimarket.handlers.operating_limits._process_store", lambda **_: store
    )
    return store


@pytest.fixture
def lab_admit_limits(
    _no_live_admit_limits: None, monkeypatch: pytest.MonkeyPatch
) -> dict[str, float]:
    """The store's admission limits for one test, at the test's own values."""
    monkeypatch.setattr(
        "omnimarket.handlers.admit_bars_overlay._snapshot_document",
        lambda: {"admit": dict(ADMIT_LIMITS)},
    )
    return dict(ADMIT_LIMITS)


@pytest.fixture(autouse=True)
def _no_live_lab_leases(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads the real work ledger for landing leases (OMN-28167).

    A test of the lease gives its own rows to the placement handler.
    """
    # The evidence gate runs this file over an older merged fix, whose tree has no
    # node to stand in for.
    name = "omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_pool_place"
    if importlib.util.find_spec(name) is None:
        return
    handler = importlib.import_module(name).HandlerLabPoolPlace
    monkeypatch.setattr(handler, "_ledger_lease_rows", lambda _self: (), raising=False)


@pytest.fixture(autouse=True)
def _no_live_model_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test asks a real model server for its window or token count (OMN-23885).

    The process's reader answers like a server that states nothing, so only the
    settings declaration bounds a member. A test of the reading builds its own reader.
    """
    # The evidence gate runs this file over an older merged fix, whose tree has no
    # reader to block (OMN-28298).
    name = "omnimarket.handlers.routing.served_window_reader"
    if importlib.util.find_spec(name) is None:
        return
    from omnimarket.handlers.routing import served_window_reader

    def _states_nothing(*_args: object) -> object:
        raise ValueError("tests read no live model server")

    monkeypatch.setattr(
        served_window_reader,
        "_DEFAULT_READER",
        served_window_reader.ServedWindowReader(
            get_json=_states_nothing, post_json=_states_nothing
        ),
    )


@pytest.fixture(autouse=True)
def _no_live_exception_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test starts a real repair lane through the host's configured exception runner (OMN-27505)."""
    monkeypatch.delenv("ONEX_EXCEPTION_RUNNER", raising=False)


@pytest.fixture(autouse=True)
def _lane_overlay_files_switch_ends_with_the_test() -> Iterator[None]:
    """A test that starts the lane command in-process leaves its process-wide switch as it found it (OMN-19684).

    ``allow_lane_overlay_files`` only ever turns the switch on. Left on, a later
    customer-path test in the same process searched the overlay roots and failed,
    depending on which file ran first.
    """
    name = "omnimarket.models.delegation.wire"
    before = getattr(sys.modules.get(name), "_lane_overlay_files", False)
    yield
    wire = sys.modules.get(name)
    if wire is not None:
        vars(wire)["_lane_overlay_files"] = before


@pytest.fixture(autouse=True)
def _ensure_omni_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Set OMNI_HOME to a tmp dir for any test that runs without it in the env.

    Guards against os.environ["OMNI_HOME"] KeyErrors in handlers that read
    OMNI_HOME directly (fail-fast pattern introduced in OMN-10646).
    """
    if not os.environ.get("OMNI_HOME"):
        monkeypatch.setenv("OMNI_HOME", str(tmp_path / "omni_home"))


@pytest.fixture(autouse=True)
def _declared_dod_verify_start_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Declare the overlay's dod-verify start budget for every test (OMN-25856).

    A hosted dod-verify-start command refuses to start without the budget the
    overlay declares, so a test of the verifier declares the overlay's 540 s the
    way the runtime does. A test of the refusal removes it in its own body.
    """
    monkeypatch.setenv("DOD_VERIFY_START_BUDGET_S", "540")


@pytest.fixture(autouse=True)
def _lane_overlay_files_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test inherits the lane's overlay-file read from an earlier one (OMN-19215, OMN-27465).

    ``select_delegation_dispatch_port`` sets a process-wide flag for the ``onex delegate`` command, whose process then
    ends. A test process does not, and a later customer-path test then searched the overlay roots.
    """
    from omnimarket.models.delegation import wire

    monkeypatch.setattr(wire, "_lane_overlay_files", False)


@pytest.fixture(autouse=True)
def _no_real_models_dev_price_reads(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """No unit test reads models.dev, to price a call or to refresh the price list.

    A delegation call on a customer key falls back to the kept models.dev copy or
    the shipped price list, and the projection read prices a stored run from
    models.dev read live; every test sees an empty index unless it serves its own,
    and the setup and refresh reads of models.dev return the empty index. A test that asks for
    the ``models_dev_home`` fixture reads its own copy under that home.
    """
    from omnimarket.handlers import model_catalog, models_dev_historical_read

    monkeypatch.setattr(
        model_catalog, "pricing_models_dev_index", lambda: model_catalog.EMPTY_INDEX
    )
    monkeypatch.setattr(
        model_catalog,
        "refresh_models_dev",
        lambda _onex_home=None: model_catalog.EMPTY_INDEX,
    )
    if "models_dev_home" not in request.fixturenames:
        monkeypatch.setattr(
            models_dev_historical_read,
            "historical_models_dev_index",
            lambda: model_catalog.EMPTY_INDEX,
        )


@pytest.fixture(autouse=True)
def _no_real_onex_home_model_copies(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No unit test reads the developer's own kept model copies (OMN-23413 AC35).

    Route resolution reads the models.dev copy and the provider lists kept under
    the ONEX home. Point that home at an empty per-test folder; a test that
    serves its own copies sets ``_onex_home`` in its body.
    """
    from omnimarket.handlers import model_catalog

    monkeypatch.setattr(model_catalog, "_onex_home", lambda: tmp_path / "onex-home")


@pytest.fixture(autouse=True)
def _no_real_byok_model_list_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """No unit test reads a real provider's model list (OMN-20157).

    BYOK registration and the delegation effect ask the provider which models a
    key can use. A test that does not pass its own ``get=`` would otherwise send
    a fake key to a real provider over the network. The guard makes such a read
    fail as a connection error (a loopback stub is still read), which discovery reports as ``inconclusive``
    (the model is then resolved at call time), exactly as an unreachable
    provider would. Tests that exercise discovery pass a fake ``get``.
    """
    from urllib.parse import urlsplit

    import httpx

    from omnimarket.handlers.routing import byok_model_discovery

    real_get = byok_model_discovery.get_models_json

    def _loopback_only(*, url: str, **kwargs: Any) -> Any:
        # A stub server on loopback (the local chain rigs) is still read.
        if urlsplit(url).hostname in {"127.0.0.1", "localhost", "::1"}:
            return real_get(url=url, **kwargs)
        raise httpx.ConnectError(
            "unit tests do not read real provider model lists",
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(byok_model_discovery, "get_models_json", _loopback_only)


@pytest.fixture(autouse=True)
def _no_real_model_servers_of_this_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """No unit test looks for the model servers of the machine it runs on (OMN-26620).

    The Providers page and ``onex models add local`` ask the usual ports of Ollama, LM
    Studio, llama.cpp and vLLM on 127.0.0.1, and one may answer on a developer's machine.
    A test about them names its own ports (``test_find_local_servers_omn26620_a30.py``).
    """
    from omnimarket.nodes.node_model_setup_effect.handlers import local_server_search

    monkeypatch.setattr(local_server_search, "known_servers", lambda: ())


@pytest.fixture(autouse=True)
def _ensure_delegation_routing_tiers_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bind DELEGATION_ROUTING_TIERS_PATH to the canonical packaged file,
    UNCONDITIONALLY (OMN-16435, tightening OMN-15628).

    ``node_delegation_routing_reducer``'s config loader now fails fast (no
    packaged-default fallback, CLAUDE.md rule 8) when this key is unbound.
    Mirrors the ``_ensure_omni_home`` pattern above (OMN-10646): most tests
    exercise the ROUTING behavior, not the binding itself, so this fixture
    supplies the explicit binding the suite otherwise relied on implicitly.

    OMN-16435: this used to be conditional (``if not os.environ.get(...)``),
    which meant a developer machine's REAL delegation-dispatch binding (e.g.
    ``~/.omnibase/.env`` exporting ``DELEGATION_ROUTING_TIERS_PATH`` at a
    canonical-clone path for live ``onex delegate`` runs) silently WON over
    this fixture whenever already present in the ambient shell — defeating
    the "tests run against the committed file" guarantee every real-dispatch
    delegation test relies on (see ``TestSameTierBackendFallbackRealDispatchChain``
    / ``TestRefusalRealDispatchPath``). If that canonical clone's local branch
    is even one commit stale, the routing reducer silently resolves against
    DIFFERENT model ids than the worktree's own committed
    ``routing_tiers.yaml`` — observed live: OMN-16419 renamed a shared model
    id in this worktree's file while an ambiently-pinned, unpulled canonical
    clone still held the pre-rename id, breaking the OMN-14396 id-collision
    disambiguation's id-match entirely and silently falling through to the
    wrong backend (a dead one, in that incident) with no test-visible cause.
    Same failure shape and same fix philosophy as ``_scrub_inherited_git_env``
    (OMN-14746) below: an ambient value from OUTSIDE the test process must
    never silently override what a hermetic suite is meant to exercise.
    Unconditional ``monkeypatch.setenv`` still loses to a MORE SPECIFIC
    fixture or an in-body ``monkeypatch.setenv``/``delenv`` call (pytest
    fixture teardown/setup ordering — narrower scope wins), so the documented
    RED-refusal-path tests that ``delenv`` this key inside the test body are
    unaffected.
    """
    from omnimarket.handlers.routing.routing_tiers_path import (
        ROUTING_TIERS_PACKAGED_DEFAULT_PATH,
    )

    monkeypatch.setenv(
        "DELEGATION_ROUTING_TIERS_PATH", str(ROUTING_TIERS_PACKAGED_DEFAULT_PATH)
    )


@pytest.fixture(autouse=True)
def _paid_rung_size_band_rule_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Declare no paid-rung size band for the local dispatch port (OMN-23180).

    The contract's default ``paid_from_size_band: L`` skips a paid rung for any
    smaller request. Tests that walk a paid ladder with a short prompt are about
    the ladder, not about which band may reach it, so the port reads no band
    here. ``tests/unit/delegation/test_size_band_paid_rule.py`` binds the real
    resolver back and tests the rule.
    """
    from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
        port_local_delegation_dispatch as port_mod,
    )

    monkeypatch.setattr(port_mod, "resolve_paid_from_size_band", lambda _t: None)


@pytest.fixture(autouse=True)
def _bus_binding_backoff_does_not_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bus binding's health-read backoff costs no wall time in tests (OMN-27122).

    A fake bus that stays down is read ``health_read_attempts`` times with doubling sleeps between; the retry
    window tests inject their own fake clock through ``open_bound_bus(sleep=...)``.
    """
    from omnimarket.handlers.bus_binding import select as bus_select

    async def _no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(bus_select, "backoff_sleep", _no_sleep)


@pytest.fixture(autouse=True)
def _ensure_bifrost_contract_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bind BIFROST_CONTRACT_PATH to the canonical packaged file and clear
    BIFROST_OVERLAY_PATH, UNCONDITIONALLY (OMN-16435, tightening OMN-15628).

    ``_load_bifrost_endpoints()`` now refuses to boot (no packaged-default
    fallback, CLAUDE.md rule 8) when NEITHER BIFROST_CONTRACT_PATH nor
    BIFROST_OVERLAY_PATH is bound. Mirrors ``_ensure_delegation_routing_tiers_path``
    above, including the OMN-16435 fix: this was previously conditional (only
    binding when NEITHER var was ambiently set), so a developer machine's real
    delegation-dispatch bindings (``~/.omnibase/.env`` -> BIFROST_CONTRACT_PATH
    at a canonical-clone path, BIFROST_OVERLAY_PATH at a personal
    ``~/.omninode/delegation/bifrost_overrides.yaml``) silently won over this
    fixture's packaged default, the same ambient-leak shape
    ``_ensure_delegation_routing_tiers_path`` documents above. Tests that
    specifically prove the RED refusal path (or that need a specific overlay
    shape) unset/override this via ``monkeypatch`` inside the test body or a
    more specific fixture (e.g. ``frontier_unconfigured_bifrost``), which runs
    after this autouse fixture's setup and therefore wins.
    """
    from omnimarket.adapters.llm.bifrost.config_loader_bifrost_delegation import (
        _DEFAULT_CONFIG_PATH as _BIFROST_DEFAULT_CONFIG_PATH,
    )

    monkeypatch.setenv("BIFROST_CONTRACT_PATH", str(_BIFROST_DEFAULT_CONFIG_PATH))
    monkeypatch.delenv("BIFROST_OVERLAY_PATH", raising=False)


def _strip_inherited_git_environment() -> None:
    """Remove caller-owned git process state before tests are collected (OMN-18434).

    The autouse fixture below does this per test, which is too late for a test
    module that shells out to git at IMPORT time: collection happens first.
    ``pytest_configure`` is the earliest hook pytest offers, and calling this
    from there is the shape ``omnibase_infra``'s conftest already uses.
    """
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            os.environ.pop(key)


def pytest_configure(config: pytest.Config) -> None:
    """Scrub the git environment before collection (OMN-18434)."""
    del config  # the hook's signature, not a parameter this needs
    _strip_inherited_git_environment()


@pytest.fixture(autouse=True)
def _scrub_inherited_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """OMN-14746: unset git plumbing env vars inherited from the pre-push hook.

    When ``git push`` invokes a hook, git exports ``GIT_DIR`` / ``GIT_INDEX_FILE``
    / ``GIT_WORK_TREE`` (absolute paths into the REAL invoking worktree's ``.git``).
    Those override BOTH ``subprocess.run(..., cwd=<tmp>)`` AND an explicit
    ``git -C <tmp>`` (memory ``reference_git_env_vars_override_c_and_cwd``), so any
    test that runs ``git init/add/commit`` in a ``tmp_path`` repo would instead
    mutate — and wipe — the invoking worktree's index (the observed ~5846 staged
    deletions). Popping them from ``os.environ`` makes every git subprocess (the
    test helper AND the production handler under test) operate on its own ``cwd``.

    Under a plain ``uv run pytest`` (no hook) these vars are unset, so this is a
    no-op there — safe and correct. This is a function-scoped autouse fixture, so
    it runs before the function-scoped ``git_repo`` / ``clone`` fixtures that build
    tmp repos, scrubbing the env before any git subprocess fires.

    OMN-16584: also blinds every git subprocess a test shells out to against the
    developer's REAL user-level git config, not just leaked location overrides.
    With no override, git falls back to its default global-config resolution and
    reads the caller's actual ``~/.gitconfig``. A contractor's legitimate personal
    config (``[tag] gpgsign = true``) forces any bare ``git tag <name>`` (no
    ``-a``/``-m``) in these tests to upgrade to an annotated tag -- GPG can only
    sign annotated tag objects -- which then has no message and opens
    ``$GIT_EDITOR``/``$VISUAL``/``$EDITOR``/``core.editor`` (default ``vi``) for
    ``TAG_EDITMSG``, hanging or failing under a non-interactive test runner.
    ``GIT_CONFIG_GLOBAL=/dev/null`` + ``GIT_CONFIG_NOSYSTEM=1`` make git ignore
    the real global/system config files entirely (not merely override one key);
    ``GIT_EDITOR=true`` is a second line of defense against any OTHER config path
    that still tries to launch an interactive editor.
    """
    # OMN-18434: the whole prefix, not the six names this list used to carry.
    # An enumeration goes stale the first time git adds a variable, and it
    # already missed GIT_CEILING_DIRECTORIES, GIT_ALTERNATE_OBJECT_DIRECTORIES,
    # the GIT_CONFIG_COUNT/KEY_n/VALUE_n override family and GIT_AUTHOR_*.
    # omnibase_infra's conftest strips by prefix; this now matches it.
    for var in tuple(os.environ):
        if var.startswith("GIT_"):
            monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_EDITOR", "true")


# OMN-26911: prefixes under which a host binds its own deployment (overlay paths,
# workspace roots, routing pins). Unit tests run against the committed contracts.
_AMBIENT_BINDING_PREFIXES: tuple[str, ...] = (
    "ONEX_",
    "OMNIBASE_",
    "DELEGATION_",
    "BIFROST_",
)
# The names under those prefixes the suite itself sets for every test (above and in
# the fixtures that run beside ``_isolate_unit_env``), so the strip must leave them.
_SUITE_BOUND_ENV_NAMES: frozenset[str] = frozenset(
    {
        "BIFROST_CONTRACT_PATH",
        "DELEGATION_ROUTING_TIERS_PATH",
        "ONEX_SKILL_OVERLAY_ROOTS",
        "ONEX_STATE_DIR",
    }
)
# Amended 2026-12-07 (OMN-26620): the run's own switches are not host bindings.
# The installer workflow and the local Done gate set ONEX_E2E_REQUIRE_COMPLETE=1
# and ONEX_TEST_ONEX_WHEEL so a skip fails the release proof; stripped, those
# runs skipped and passed.
_RUN_SWITCH_PREFIXES: tuple[str, ...] = ("ONEX_E2E_", "ONEX_TEST_")
_RUN_SWITCH_NAMES: frozenset[str] = frozenset({"ONEX_COMBINED_HOOK_SOURCE"})


def _ambient_binding_names(environ: Mapping[str, str]) -> list[str]:
    """Names in ``environ`` a host bound that a unit test must not inherit."""
    return [
        name
        for name in environ
        if name.startswith(_AMBIENT_BINDING_PREFIXES)
        and name not in _SUITE_BOUND_ENV_NAMES
        and not name.startswith(_RUN_SWITCH_PREFIXES)
        and name not in _RUN_SWITCH_NAMES
    ]


@pytest.fixture(autouse=True)
def _isolate_unit_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Isolate unit tests from live-infra env vars.

    Guards three classes of pre-existing failures:

    1. Kafka hang (OMN-13068 Cluster A/C): unit tests that construct
       BaseProjectionRunner subclasses call _emit_terminal_event after a
       successful DB write.  When KAFKA_BOOTSTRAP_SERVERS points at a live
       broker, AIOKafkaProducer.start() blocks indefinitely.  Unit tests must
       not reach real brokers — clear the broker env vars so the suppress path
       in BaseProjectionRunner.__init__ takes the no-binding branch.

    2. Replay-state pollution (OMN-13068 Cluster B/E): HandlerGeneratedExecutor
       persists replay markers under ONEX_STATE_DIR.  Tests that use hardcoded
       correlation IDs (e.g. "corr-3", "omn-12831-golden-chain-001") hit a
       stale replay file written by a previous run and skip the emit, causing
       assertion failures.  Redirect ONEX_STATE_DIR (and its alias
       ONEX_STATE_ROOT) to the per-test tmp_path so no cross-run state leaks.

    3. Ambient tenant leak (OMN-17427): the delegation orchestrator and savings
       runner read ONEX_TENANT_ID as a single-tenant fallback (OMN-14058).
       A lane runner's shell exports one, adding a tenant-attributed terminal
       and a tenant-registry lookup the test never asked for.  Clear the value;
       tests that need a tenant use monkeypatch.setenv in their body.

    Only tests that live under ``tests/integration/`` (the true integration
    suite that requires live Kafka/DB) are exempted.  Tests outside that
    directory that carry ``@pytest.mark.integration`` are golden-chain or
    in-memory tests that must still be isolated from live-infra env vars.
    """
    test_path = str(request.node.fspath)
    if "/tests/integration/" in test_path:
        # OMN-17427: these tests reach a real broker, so the ambient value
        # must not decide which one. Pin the declared test lane's broker.
        monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", _KAFKA_BOOTSTRAP)
        return

    # Clear Kafka broker env vars so unit tests never reach a live broker.
    monkeypatch.delenv("KAFKA_BOOTSTRAP_SERVERS", raising=False)
    monkeypatch.delenv("KAFKA_BROKER", raising=False)
    monkeypatch.delenv("KAFKA_BROKERS", raising=False)

    # Clear a lane shell's single-tenant fallback (OMN-17427, item 3 above).
    monkeypatch.delenv("ONEX_TENANT_ID", raising=False)

    # No test reads a live Linear ticket (OMN-20858). The dod_verify criteria
    # check reads the ticket through an injected reader; a collector built
    # without one falls back to the Linear effect, which without a credential
    # answers "unavailable" at once instead of sending a lane's key over the
    # network. Tests of the effect set a fake key in their body.
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)

    # Redirect node-generation-consumer replay state to an isolated tmp dir.
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "onex_state"))
    monkeypatch.delenv("ONEX_STATE_ROOT", raising=False)
    # The hook adapter journals its session barrier under this override when it
    # is set (OMN-21099); a lane shell exports the host's live journal, which
    # the resident drainer publishes, so a test falls back to ONEX_STATE_DIR.
    monkeypatch.delenv("ONEX_HOOK_EMIT_JOURNAL_DIR", raising=False)

    # OMN-26911: a lab host's shell binds DELEGATION_ROUTING_OVERLAY_PATH and
    # ONEX_WORKSPACE_CONFIG_ROOT at its own deployment; an enumeration of those
    # names goes stale at the next binding, so strip the whole prefix families.
    for name in _ambient_binding_names(os.environ):
        monkeypatch.delenv(name, raising=False)
    # Both directories exist (handlers launch children with ``cwd=Path.home()``) and sit
    # beside ``tmp_path``, so a test that lists its own directory finds only its own files.
    env_root = tmp_path.parent / f"{tmp_path.name}_env"
    for variable, directory in (("HOME", "home"), ("OMNI_HOME", "registry_root")):
        (env_root / directory).mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(variable, str(env_root / directory))


@pytest.fixture(autouse=True)
def _close_runtime_delivery_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None, None, None]:
    """OMN-24114: close every RuntimeDeliveryHost a test constructs.

    A projection writer starts a daemon loop thread on its first delivery and
    nothing ends it; the leftover threads (two with a retry task that never
    ends) reach tests that patch time or asyncio process-wide, so every test
    closes the hosts it made.
    """
    hosts: list[RuntimeDeliveryHost] = []
    original_init = RuntimeDeliveryHost.__init__

    def _record_init(self: RuntimeDeliveryHost, *args: Any, **kwargs: Any) -> None:
        original_init(self, *args, **kwargs)
        hosts.append(self)

    monkeypatch.setattr(RuntimeDeliveryHost, "__init__", _record_init)
    yield
    for host in hosts:
        host.close()


@pytest.fixture(autouse=True)
def _strip_projection_database_bindings(monkeypatch: pytest.MonkeyPatch) -> None:
    """OMN-19513: no test inherits a real projection DSN from the caller's shell.

    The work-ledger projection writer refuses a real DSN under a test runner
    (``handler_work_ledger_write_guard``); this fixture also keeps the ambient
    database URL and runtime-binding overlay out of every test, so a writer built
    without an explicit DSN has none to dial. A test that needs a database sets its own
    loopback DSN after this fixture's setup.
    """
    monkeypatch.delenv("OMNIDASH_ANALYTICS_DB_URL", raising=False)
    monkeypatch.delenv("OMNIMARKET_PROJECTION_RUNTIME_BINDING_OVERLAY", raising=False)
    monkeypatch.delenv("OMNIMARKET_PROJECTION_READ_BINDING_OVERLAY", raising=False)


@pytest.fixture(autouse=True)
def _default_paid_escalation_for_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """OMN-14225: run the suite at the production DEFAULT — paid escalation ON.

    Paid (metered) escalation is ON by default (metered + logged, never silent); an
    operator opts OUT via a falsy ``ONEX_DELEGATION_ALLOW_PAID``. Clear any ambient
    opt-out so the many escalation-mechanism tests reliably exercise the FULL ladder
    (they assert escalation into the paid ``cheap_cloud``/``claude`` tiers). The
    opt-OUT behavior is covered by dedicated regressions
    (``test_paid_escalation_gate_omn14225``) that ``setenv`` a falsy value.
    """
    monkeypatch.delenv("ONEX_DELEGATION_ALLOW_PAID", raising=False)


@pytest.fixture(autouse=True)
def _isolate_provider_quota_state(
    monkeypatch: pytest.MonkeyPatch,
) -> list[object]:
    """OMN-20154: quota observations are recorded, never delivered, in tests.

    Production delivers observations through ``node_event_emit_effect`` (a spool
    on disk, then the bus); a real sink would write spool files and dial a
    broker, so every test gets a sink that only records. This is the network
    guard and stays global. The quota READER is deliberately not stubbed here:
    the default runs the real resolution, so a binding bug on a fresh install
    fails a test. A test that needs a stubbed reader requests
    ``stub_provider_quota_reader``.
    """
    from omnimarket.events import emit_effect_topic_publisher

    delivered: list[object] = []

    def _record(_publisher: object, **event: object) -> bool:
        delivered.append(event)
        return True

    # The one choke point every non-orchestrator delivery goes through: quota
    # observations and the in-process delegation terminal alike.
    monkeypatch.setattr(
        emit_effect_topic_publisher.EmitEffectTopicPublisher, "publish", _record
    )
    return delivered


@pytest.fixture
def stub_provider_quota_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    """Opt in: bind the quota reader to a READABLE, EMPTY state (OMN-20154)."""
    from omnimarket.inference import provider_quota_state

    monkeypatch.setattr(
        provider_quota_state,
        "resolve_provider_quota_reader",
        lambda **_: provider_quota_state.StaticProviderQuotaReader(()),
    )


@pytest.fixture
def provider_quota_deliveries(
    _isolate_provider_quota_state: list[object],
) -> list[object]:
    """What this test delivered through the emit-effect publisher (OMN-20154)."""
    return _isolate_provider_quota_state


_LEGACY_ARM_BEHAVIOR_TESTS = frozenset(
    {
        "tests/integration/test_merge_sweep_triage_orchestrator_route_coverage.py",
        "tests/nodes/node_auto_merge_effect/test_handler_auto_merge_effect.py",
        "tests/test_auto_merge_arm_effect.py",
        "tests/test_golden_chain_auto_merge_effect.py",
        "tests/test_golden_chain_merge_sweep_executor.py",
        "tests/test_triage_orchestrator.py",
        "tests/test_triage_phase2_emit_rules.py",
    }
)


@pytest.fixture(autouse=True)
def _enable_legacy_arm_for_direct_behavior_tests(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Opt legacy direct-behavior suites into the OMN-14151 legacy arm surface.

    The shipped default remains fail-closed. These suites exercise the old
    handlers/routes directly, so they must opt in explicitly instead of
    weakening the production default.
    """
    try:
        relative_path = Path(request.node.fspath).relative_to(Path.cwd()).as_posix()
    except ValueError:
        relative_path = Path(request.node.fspath).as_posix()
    if relative_path in _LEGACY_ARM_BEHAVIOR_TESTS:
        monkeypatch.setenv("OMNIMARKET_LEGACY_MERGE_ARM_ENABLED", "true")


@pytest.fixture
def fake_lan_ip() -> str:
    """Loopback address used in unit tests instead of a LAN IP."""
    return "127.0.0.1"


@pytest.fixture
def fake_llm_url() -> str:
    """Localhost LLM base URL for unit tests."""
    return "http://localhost:8000"


@pytest.fixture
def mock_settings(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Settings instance wired with test values, env monkeypatched to match."""
    from omnimarket.config.settings import Settings

    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
    monkeypatch.setenv("POSTGRES_HOST", "localhost")
    monkeypatch.setenv("POSTGRES_PORT", "5432")
    monkeypatch.setenv("POSTGRES_DATABASE", "test_db")
    monkeypatch.setenv("POSTGRES_USER", "test")
    monkeypatch.setenv("POSTGRES_PASSWORD", "test")
    monkeypatch.setenv("LLM_CODER_URL", "http://localhost:8000")
    monkeypatch.setenv("LLM_CODER_FAST_URL", "http://localhost:8001")
    monkeypatch.setenv("LLM_REASONER_URL", "http://localhost:8001")
    monkeypatch.setenv("LLM_EMBEDDING_URL", "http://localhost:8100")

    return Settings(_env_file=None)  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# Integration fixtures (only active under @pytest.mark.integration)
# ---------------------------------------------------------------------------

use_worker_postgres(os.environ)
_POSTGRES_HOST = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
_POSTGRES_PORT = int(os.environ.get("INTEGRATION_POSTGRES_PORT", "5432"))
_POSTGRES_USER = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
_POSTGRES_PASSWORD = os.environ.get(
    "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
)
_POSTGRES_DB = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")

# OMN-17427: the integration broker is the declared test lane's, never the
# ambient KAFKA_BOOTSTRAP_SERVERS an operator machine exports for other lanes.
_KAFKA_BOOTSTRAP = resolve_test_bus_broker()


def _integration_dsn() -> str:
    return (
        f"postgresql://{quote_plus(_POSTGRES_USER)}:{quote_plus(_POSTGRES_PASSWORD)}"
        f"@{_POSTGRES_HOST}:{_POSTGRES_PORT}/{_POSTGRES_DB}"
    )


@pytest.fixture
def integration_postgres_dsn(request: pytest.FixtureRequest) -> str:
    """DSN for the integration Postgres, for tests that need to build their own
    pool (e.g. a real ``AsyncpgAdapter``) rather than use ``postgres_fixture``'s
    single connection.

    Skips under the same conditions as ``postgres_fixture`` and with the same
    reason strings, so ``scripts/ci/integration_skip_guard.yaml`` classifies
    both identically (OMN-14172).
    """
    if not request.node.get_closest_marker("integration"):
        pytest.skip("integration_postgres_dsn requires @pytest.mark.integration")
    if not _POSTGRES_PASSWORD:
        pytest.skip("POSTGRES_PASSWORD not set — skipping integration postgres fixture")
    return _integration_dsn()


@pytest_asyncio.fixture
async def integration_kafka_bootstrap(request: pytest.FixtureRequest) -> str:
    """Bootstrap servers for the integration broker, skipping when unreachable.

    Probes with a real ``AIOKafkaProducer`` handshake (the same convention as
    tests/integration/test_cost_event_publisher_kafka.py) rather than a bare TCP
    connect, so a listening-but-not-Kafka port does not pass.

    The skip reason starts with ``Kafka not reachable`` so it matches
    ``allowed_optional_skip_patterns`` in scripts/ci/integration_skip_guard.yaml
    -- the merge-gating job deliberately does not provision a broker (it runs
    ``-m "not kafka"``), so this skip is expected, never a false-green.
    """
    if not request.node.get_closest_marker("integration"):
        pytest.skip("integration_kafka_bootstrap requires @pytest.mark.integration")
    from aiokafka import AIOKafkaProducer

    assert_broker_in_declared_lane(_KAFKA_BOOTSTRAP)
    probe = AIOKafkaProducer(bootstrap_servers=_KAFKA_BOOTSTRAP)
    try:
        await asyncio.wait_for(probe.start(), timeout=5)
    except Exception as exc:  # any startup failure means no reachable broker
        pytest.skip(f"Kafka not reachable at {_KAFKA_BOOTSTRAP}: {exc}")
    finally:
        with contextlib.suppress(Exception):
            await probe.stop()
    return _KAFKA_BOOTSTRAP


@pytest_asyncio.fixture
async def postgres_fixture(
    request: pytest.FixtureRequest,
) -> AsyncGenerator[asyncpg.Connection, None]:
    """Real asyncpg connection — reads INTEGRATION_POSTGRES_HOST from env.

    Skips automatically when not under @pytest.mark.integration, when
    POSTGRES_PASSWORD is unset (CI without .env), or when the configured
    Postgres host is genuinely unreachable (OMN-15719) — e.g. a local run
    with no service container. The unreachable-DB skip reason matches the
    `required_services.postgres.missing_skip_patterns` in
    scripts/ci/integration_skip_guard.yaml, so if this skip ever fires on the
    CI job that DOES provision Postgres, the OMN-14172 silent-skip gate still
    turns it RED as a false-green — this fixture never masks a real outage.
    """
    if not request.node.get_closest_marker("integration"):
        pytest.skip("postgres_fixture requires @pytest.mark.integration")
    if not _POSTGRES_PASSWORD:
        pytest.skip("POSTGRES_PASSWORD not set — skipping integration postgres fixture")
    # Amended 2026-12-07 (OMN-26620, CodeQL py/uninitialized-local-variable on
    # #7450): the connection is used only on the branch where it was made.
    try:
        conn: asyncpg.Connection = await asyncpg.connect(_integration_dsn())
    except (TimeoutError, OSError) as exc:
        pytest.skip(
            f"no reachable Postgres at {_POSTGRES_HOST}:{_POSTGRES_PORT}: {exc}"
        )
    else:
        try:
            yield conn
        finally:
            await conn.close()


@pytest.fixture
def integration_event_bus() -> Generator[EventBusInmemory, None, None]:
    """Fresh EventBusInmemory scoped to an integration test.

    Provides the same interface as event_bus but named distinctly so tests
    can assert bus.published after handler invocation.
    """
    bus = EventBusInmemory(
        environment="integration-test", group="omnimarket-integration"
    )
    return bus


@pytest_asyncio.fixture
async def kafka_integration_bus(
    request: pytest.FixtureRequest,
) -> AsyncGenerator[EventBusKafka, None]:
    """Real Kafka-backed event bus wired to KAFKA_BOOTSTRAP_SERVERS.

    Defaults to localhost:9092. Skips automatically when not under
    @pytest.mark.integration.

    Topic auto-creation is handled by the e2e compose redpanda-topic-manager
    service. For ad-hoc topics used in tests, callers should publish with
    auto.create.topics.enable (Redpanda default: on).
    """
    if not request.node.get_closest_marker("integration"):
        pytest.skip("kafka_integration_bus requires @pytest.mark.integration")
    assert_broker_in_declared_lane(_KAFKA_BOOTSTRAP)

    config = ModelKafkaEventBusConfig(
        bootstrap_servers=_KAFKA_BOOTSTRAP,
        environment="integration-test",
        timeout_seconds=10,
        max_retry_attempts=1,
        retry_backoff_base=0.1,
        circuit_breaker_threshold=5,
        circuit_breaker_reset_timeout=30.0,
        consumer_sleep_interval=0.05,
        enable_idempotence=False,
        auto_offset_reset="earliest",
        enable_auto_commit=True,
        dead_letter_topic=None,
        instance_id=None,
        reconnect_backoff_ms=500,
        reconnect_backoff_max_ms=2000,
    )
    bus = EventBusKafka(config=config)
    await bus.start()
    try:
        yield bus
    finally:
        await bus.close()


_ALLOWED_TABLES: frozenset[str] = frozenset(
    {
        # omnibase_infra migration tables
        "agent_actions",
        "agent_detection_failures",
        "agent_execution_logs",
        "agent_identities",
        "agent_learnings",
        "agent_routing_decisions",
        "agent_session_snapshots",
        "agent_status_events",
        "agent_transformation_events",
        "baselines",
        "baselines_breakdown",
        "baselines_comparisons",
        "baselines_trend",
        "build_loop_cycles",
        "capability_scores",
        "change_frames",
        "ci_failure_events",
        "consumer_health_events",
        "consumer_health_triage",
        "consumer_restart_state",
        "delegation_events",
        "context_audit_events",
        "context_enrichment_events",
        "contracts",
        "db_error_tickets",
        "db_metadata",
        "debug_fix_records",
        "debug_trigger_records",
        "decision_conflicts",
        "decision_store",
        "delta_bundles",
        "delta_metrics_by_model",
        "domain_taxonomy",
        "event_ledger",
        "failure_signatures",
        "failure_streaks",
        "finding_fix_pairs",
        "fix_transitions",
        "frame_pr_association",
        "fsm_state",
        "fsm_state_history",
        "gmail_intent_evaluations",
        "injection_effectiveness",
        "injection_recorded_events",
        "latency_breakdowns",
        "learned_patterns",
        "llm_call_metrics",
        "llm_cost_aggregates",
        "llm_routing_decisions",
        "manifest_injection_lifecycle",
        "merge_gate_decisions",
        "objective_evaluations",
        "pattern_candidates",
        "pattern_disable_events",
        "pattern_hit_rates",
        "pattern_injections",
        "pattern_learning_artifacts",
        "pattern_lifecycle",
        "pattern_lifecycle_transitions",
        "pattern_measured_attributions",
        "plan_reviewer_model_accuracy",
        "plan_reviewer_strategy_runs",
        "pr_envelopes",
        "registration_projections",
        "review_findings",
        "review_fixes",
        "router_performance_metrics",
        "routing_feedback_scores",
        "routing_outcomes",
        "runtime_error_triage",
        "schema_migrations",
        "session_outcomes",
        "sessions",
        "skill_executions",
        "topics",
        "user_persona_snapshots",
        "validation_event_ledger",
        "workflow_executions",
        "workflow_steps",
        # omnimarket node migration tables
        "nightly_loop_decisions",
        "nightly_loop_iterations",
        "review_bot_bypass_log",
        # node_projection_live_events
        "live_events",
        # node_projection_skill_executions
        "skill_execution_snapshots",
    }
)


async def wait_for_db_row(
    conn: asyncpg.Connection,
    table: str,
    predicate: Callable[[dict[str, Any]], bool],
    *,
    timeout: float = 30.0,
    poll_interval: float = 0.25,
) -> dict[str, Any]:
    """Poll a Postgres table until a row matching predicate appears.

    Args:
        conn: asyncpg connection (from postgres_fixture)
        table: Unqualified table name to query
        predicate: Callable that receives a row dict and returns True when found
        timeout: Maximum seconds to wait before raising TimeoutError
        poll_interval: Seconds between polls

    Returns:
        First matching row as a dict

    Raises:
        ValueError: If table is not in the known allowlist
        TimeoutError: If no matching row appears within timeout seconds
    """
    if table not in _ALLOWED_TABLES:
        raise ValueError(
            f"Unknown table: {table!r} — add it to _ALLOWED_TABLES in conftest.py"
        )
    deadline = time.monotonic() + timeout
    while True:
        rows = await conn.fetch(f"SELECT * FROM {table}")
        for row in rows:
            row_dict = dict(row)
            if predicate(row_dict):
                return row_dict
        if time.monotonic() >= deadline:
            raise TimeoutError(f"No matching row found in {table!r} within {timeout}s")
        await asyncio.sleep(poll_interval)


# ---------------------------------------------------------------------------
# Lint guard: reject EventBusInmemory imports in tests/integration/*
# ---------------------------------------------------------------------------


def pytest_collect_file(parent: pytest.Collector, file_path: Any) -> None:
    """Block any integration test that imports EventBusInmemory."""
    import ast

    path_str = str(file_path)
    if "/tests/integration/" not in path_str or not path_str.endswith(".py"):
        return

    try:
        source = file_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=path_str)
    except (OSError, SyntaxError):
        return

    for node in ast.walk(tree):
        is_forbidden_from_import = (
            isinstance(node, ast.ImportFrom)
            and node.names
            and (
                any(alias.name == "EventBusInmemory" for alias in node.names)
                or (node.module and "event_bus_inmemory" in node.module)
            )
        )
        is_forbidden_module_import = isinstance(node, ast.Import) and any(
            "event_bus_inmemory" in alias.name for alias in node.names
        )
        if is_forbidden_from_import or is_forbidden_module_import:
            pytest.fail(
                f"[OMN-8726] {path_str} imports EventBusInmemory — "
                "integration tests must use kafka_integration_bus fixture, "
                "not the in-memory bus."
            )


# ---------------------------------------------------------------------------
# OMN-18159: roles a real lane provisions before the node migrations run.
# ---------------------------------------------------------------------------

# Two xdist workers can both see a role missing on a fresh cluster, so each role
# has its own block, whose handler takes the other worker's role (OMN-27629).
_CROSS_NODE_MIGRATION_ROLES = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_dashboard') THEN
        CREATE ROLE app_dashboard;
    END IF;
EXCEPTION WHEN duplicate_object OR unique_violation THEN
    NULL;
END$$;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = 'tenant_projection_writer'
    ) THEN
        CREATE ROLE tenant_projection_writer WITH NOLOGIN NOSUPERUSER
            NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
    END IF;
EXCEPTION WHEN duplicate_object OR unique_violation THEN
    NULL;
END$$;
"""

# OMN-20276: the shared schema a real lane provisions before the node
# migrations run (omnibase_infra forward 098). node_projection_delegation 0051
# asserts it rather than creating it, as node_delegate_skill_orchestrator 0001
# does, so a bare integration database needs it the way it needs the roles
# above. Per database, unlike the roles; the exception handler absorbs two
# xdist workers creating it at once.
_SHARED_APPLICATION_SCHEMAS = """
DO $$
BEGIN
    CREATE SCHEMA IF NOT EXISTS omninode_internal;
EXCEPTION WHEN duplicate_schema OR unique_violation THEN
    NULL;
END$$;
"""


@pytest.fixture(scope="session", autouse=True)
def _provision_cross_node_migration_roles() -> None:
    """Create the roles the delegation migrations grant to.

    Several suites apply ONE node's migration directory against the
    integration Postgres. ``node_projection_delegation`` grants to two roles
    that node does not create: ``app_dashboard``, and since migration 0039
    ``tenant_projection_writer`` -- the latter created by
    ``node_projection_delegation_inference_response/0004``. A real lane applies
    the whole corpus in order so both exist by the time a grant runs; a
    node-scoped fixture has neither, and the grant aborts the migration with
    ``role "<name>" does not exist``.

    Provisioning them here keeps the fixture faithful to the lane. Guarding
    the grants inside the migration was rejected: 0039 is applied on the .201
    dev lane with a recorded ``content_sha256`` and is declared in the
    migration manifest, so the append-only gate freezes its bytes, and the
    grants are correct on every lane where they actually run.

    Roles are cluster-wide, so one session-scoped provisioning covers the run
    whichever database a suite connects to. Guarded ``CREATE ROLE``, the same
    shape the owning migrations use, so an already-provisioned cluster is
    untouched. With no password configured there is no integration Postgres
    and the suites that need one skip themselves, so this does nothing rather
    than turning an absent database into a collection error.
    """
    if not _POSTGRES_PASSWORD:
        return
    try:
        import psycopg2
    except ImportError:  # pragma: no cover - environment dependent
        return
    try:
        connection = psycopg2.connect(_integration_dsn())
    except Exception:  # pragma: no cover - environment dependent
        return
    try:
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute(_CROSS_NODE_MIGRATION_ROLES)
            cursor.execute(_SHARED_APPLICATION_SCHEMAS)
    finally:
        connection.close()


# =============================================================================
# Node-id length ceiling (OMN-18410) — collection-time, fail-closed
# =============================================================================
# A `@pytest.mark.parametrize` case carrying a large payload with no explicit
# `id=` makes pytest derive the id FROM THE PAYLOAD. Under `-v` (which CI runs)
# the whole id is then written to the terminal as one line, and a multi-megabyte
# line is pathological for the GitHub Actions log pipeline rather than for
# pytest: on hosted run 35009451871 the `Tests (Split 18/20)` job spent 8,403 of
# its 8,768 tracked seconds — 2h20m of a 2h29m job — in the two inter-test gaps
# straddling a single 2,097,272-character node id, while both tests' bodies are
# provably O(1) (a length check that returns immediately, and a 12-byte parse).
#
# The failure is invisible while it happens: `pytest -v` flushes the STARTING
# test's node id WITHOUT a trailing newline, and GitHub Actions renders a line
# only once a newline arrives. So the last complete line in a stalled job names
# the last test that FINISHED, never the one that is stalling.
#
# This ceiling is enforced at collection so a new oversized parametrize case
# fails immediately, naming itself, instead of costing hours on a shard.
# Raising the ceiling is not the remedy — add `id=` to the parametrize case.
_MAX_NODEID_CHARS = 1024


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Refuse a collection carrying a node id long enough to stall a log sink."""
    offenders = [item for item in items if len(item.nodeid) > _MAX_NODEID_CHARS]
    if not offenders:
        return
    lines = [
        f"{len(item.nodeid)} chars: {item.nodeid[:160]}..." for item in offenders[:10]
    ]
    raise pytest.UsageError(
        f"OMN-18410: {len(offenders)} test(s) carry a node id longer than "
        f"{_MAX_NODEID_CHARS} characters. pytest derived the id from a large "
        "parametrize payload; give that case an explicit `pytest.param(..., "
        "id=...)` instead of raising this ceiling.\n" + "\n".join(lines)
    )


# ---------------------------------------------------------------------------
# OMN-18699: the test session is a local install, so it has an identity.
#
# `LocalDelegationDispatchPort.dispatch` now REFUSES a local run whose install
# has minted no tenant identity, instead of recording the row under the shared
# house-tenant constant. That refusal is the ticket's whole point, and it makes
# every pre-existing local-dispatch test a run with no identity.
#
# The remedy is declared once, here, rather than by editing 28 test files to
# each mint their own: the identity belongs to the INSTALL, and for the
# duration of a test session the install is this tmp store. Redirecting it also
# keeps the suite off the developer's real ~/.omninode store, which it was
# reading before only because nothing there mattered.
#
# A test that wants the REFUSAL asks for it explicitly by pointing the identity
# functions at its own empty store (see
# tests/unit/nodes/node_delegate_skill_orchestrator/
# test_local_tenant_identity_refusal_omn18699.py) -- this fixture makes the
# initialised case the default, never the un-initialisable one.
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session", autouse=True)
def _session_local_deployment_identity(
    tmp_path_factory: pytest.TempPathFactory,
) -> Generator[Path, None, None]:
    from omnimarket.local_deployment import tenant_identity as _tenant_identity

    store = tmp_path_factory.mktemp("local-install") / "delegation.sqlite"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_tenant_identity, "default_evidence_db_path", lambda: store)
        _tenant_identity.reset_local_tenant_identity_cache()
        _tenant_identity.mint_local_tenant_identity(db_path=store)
        _tenant_identity.reset_local_tenant_identity_cache()
        yield store
    _tenant_identity.reset_local_tenant_identity_cache()


# =============================================================================
# No dashboard in the developer's real home (OMN-26620)
# =============================================================================
# A test whose stand-in stops holding would otherwise start a real dashboard
# server over the real store, or write its record and log under ~/.onex.
_REAL_ONEX_HOME = Path.home() / ".onex"


@pytest.fixture(autouse=True)
def _no_dashboard_in_the_real_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Fail a start or a record against the real home; keep its log elsewhere."""
    from omnimarket.nodes.node_local_dashboard_serve_effect.handlers import (
        handler_local_dashboard_serve as serving,
    )
    from omnimarket.nodes.node_onex_setup_effect.handlers import (
        handler_setup_dashboard as lifecycle,
    )

    def guarded(name: str) -> None:
        real = getattr(lifecycle.HandlerSetupDashboard, name)

        def check(self: Any, *args: Any) -> Any:
            if self._home == _REAL_ONEX_HOME:
                raise AssertionError(f"a test reached dashboard {name} in ~/.onex")
            return real(self, *args)

        monkeypatch.setattr(lifecycle.HandlerSetupDashboard, name, check)

    for name in ("start", "stop", "record_foreground"):
        guarded(name)
    log_home = serving._log_home
    monkeypatch.setattr(
        serving,
        "_log_home",
        lambda onex_home: (
            tmp_path_factory.getbasetemp() / "dashboard-log-home"
            if log_home(onex_home) == _REAL_ONEX_HOME
            else log_home(onex_home)
        ),
    )


# =============================================================================
# Local secret store isolation (OMN-18695)
# =============================================================================
# A provider ``secret_ref`` now resolves from this machine's own SQLite store
# and never from the environment. Without this fixture every test that touches
# resolution would read the DEVELOPER'S real store at
# ``~/.omninode/delegation/delegation.sqlite`` -- so a suite would pass on a
# machine that happens to hold a key and fail in CI, and a careless test could
# write into a real credential file. Point it at a per-test path instead.
@pytest.fixture(scope="session")
def _local_secret_store_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One directory for the whole session, so this costs one mkdir, not 40,000.

    The isolation below is autouse over every test in the repo. Taking
    ``tmp_path`` there would create a directory per test purely to hold a file
    almost no test writes.
    """
    return tmp_path_factory.mktemp("omn18695-local-secrets")


@pytest.fixture(autouse=True)
def _isolate_local_secret_store(
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    _local_secret_store_root: Path,
) -> None:
    """Point the local secret store at a per-test database file."""
    digest = hashlib.sha256(request.node.nodeid.encode("utf-8")).hexdigest()[:16]
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: _local_secret_store_root / f"{digest}.sqlite",
    )
    # OMN-21921: a delegation key is read through the secret store node, whose
    # overlay is read from the ONEX home. Point it at an empty one so a developer's
    # own config.yaml never decides which store a unit test reads.
    monkeypatch.setattr(
        "omnibase_infra.doctor.delegation_doctor_support.default_onex_home",
        lambda: _local_secret_store_root / "onex-home",
    )


# OMN-23631: the input ceilings are an overlay value of node_delegation_code_budget_compute and routing refuses
# when no root holds that overlay (no packaged value, no fallback). Every test therefore starts with a root that holds
# the node's test fixture overlay, put in front of the roots the environment already names; a test that sets its own
# ONEX_SKILL_OVERLAY_ROOTS after this fixture replaces it and brings its own overlay.
_CODE_BUDGET_FIXTURE_OVERLAY = (
    Path(__file__).resolve().parent
    / "nodes"
    / "node_delegation_code_budget_compute"
    / "fixtures"
    / "overlays"
    / "node_delegation_code_budget_compute"
    / "overlay.yaml"
)


@pytest.fixture(scope="session")
def code_budget_overlay_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("omn23631-code-budget-overlay")
    target = root / "node_delegation_code_budget_compute" / "overlay.yaml"
    target.parent.mkdir(parents=True)
    target.write_text(
        _CODE_BUDGET_FIXTURE_OVERLAY.read_text(encoding="utf-8"), encoding="utf-8"
    )
    return root


class _RootsBackedStore:
    """A settings store whose records are the overlay documents of the roots the test environment names (OMN-27465).

    The customer-path readers open no overlay root; a test that brings its own overlay file therefore reaches them as the
    store's record of it, which is what a deployment's loaded store holds.
    """

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        import yaml

        for root in os.environ.get("ONEX_SKILL_OVERLAY_ROOTS", "").split(os.pathsep):
            path = Path(root) / overlay_id / "overlay.yaml" if root else None
            if path is not None and path.is_file():
                return {
                    "overlay_id": overlay_id,
                    "document": yaml.safe_load(path.read_text(encoding="utf-8")),
                }
        return None


@pytest.fixture(autouse=True)
def _customer_path_store_from_test_roots(monkeypatch: pytest.MonkeyPatch) -> None:
    """OMN-27465: a customer-path read in a process that declares no store gets the roots-backed store.

    A test that declares its own store kind keeps the real declared source.
    """
    from omnimarket.handlers.overlay_store import declared_source
    from omnimarket.handlers.overlay_store.store_wiring import KIND_INPUT

    real = declared_source.resolve_declared_overlay_store

    @functools.wraps(real)
    def _resolve(environ: Any, **kwargs: Any) -> Any:
        if str(environ.get(KIND_INPUT, "")).strip():
            return real(environ, **kwargs)
        # Only the customer-path read (no bootstrap overlay) is given the store; the file readers keep their roots.
        return _RootsBackedStore() if kwargs.get("bootstrap_overlay") is False else None

    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", _resolve)


@pytest.fixture(autouse=True)
def _code_budget_overlay_in_roots(
    monkeypatch: pytest.MonkeyPatch, code_budget_overlay_root: Path
) -> None:
    # OMN-23826: load_delegation_routing_overlay reads the delegation_routing document under these roots before the
    # DELEGATION_ROUTING_OVERLAY_PATH pin, so a host whose roots hold the house document would route every test through
    # it; no ambient root is kept (a bootstrap root names the host store). A test that wants one names its own root.
    roots = [str(code_budget_overlay_root)]
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", os.pathsep.join(roots))


@pytest.fixture
def register_local_secret() -> Callable[[str, str], None]:
    """Register a provider credential in the isolated local store.

    The replacement for ``monkeypatch.setenv("llm.<provider>.api_key", ...)``,
    which stopped making a backend routable when OMN-18695 took the
    environment out of provider-credential resolution. Tests that need a tier
    to be ROUTABLE now put the value where the resolver actually looks.
    """
    import asyncio

    from omnimarket.inference.local_byok_credential_adapter import (
        LocalByokCredentialStore,
    )

    def _register(secret_ref: str, value: str = "test-key") -> None:
        asyncio.run(LocalByokCredentialStore().set_secret(secret_ref, value))

    return _register


# ---------------------------------------------------------------------------
# OMN-18887: the delegate-skill command claim is DURABLE by design, so without
# isolation it couples tests to each other and to previous runs of the suite.
#
# That is not a hypothetical. The claim suppresses a second dispatch for a
# correlation that already reached a terminal, which is the whole point, and
# two tests in tests/test_omn15469_delegate_skill_quota_terminal_seam.py share
# one fixed correlation id from tests/fixtures/seams/quota_terminal/ -- one
# driving a forced 429 failure and one a success. Against a shared store the
# second is correctly handed the first one's terminal, and the suite's outcome
# then depends on file state and test order.
#
# Isolated per session rather than per test on purpose: a per-test store could
# not catch a claim that leaks across tests, which is exactly the property
# worth being able to observe. Mirrors the targeted-patch pattern the
# local-deployment identity fixture above already uses.
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session", autouse=True)
def _session_delegation_claim_store(
    tmp_path_factory: pytest.TempPathFactory,
) -> Generator[Path, None, None]:
    from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
        port_delegation_claim as _port_delegation_claim,
    )

    store = tmp_path_factory.mktemp("delegation-claims") / "claims.sqlite"
    with pytest.MonkeyPatch.context() as patch:
        # Patched on the CLAIM module only. Patching the shared evidence
        # resolver instead would break the tests that assert what the
        # no-overlay default resolves to, which is a different contract.
        patch.setattr(_port_delegation_claim, "default_claim_db_path", lambda: store)
        yield store


@pytest.fixture
def bind_bifrost_glm_endpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Callable[[str | None], None]:
    """Bind a bifrost contract whose ``cloud-glm`` backend declares a given URL.

    OMN-17103: the inference bridge's ``glm`` key comes from the routing
    contract, not from ``LLM_GLM_URL``. The fixture edits a copy of the packaged
    contract (the packaged one parks GLM with ``endpoint_url: null``) and binds
    it through ``BIFROST_CONTRACT_PATH``, with no overlay.
    """
    import yaml

    packaged = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "omnimarket"
        / "configs"
        / "bifrost_delegation.yaml"
    )

    def _bind(url: str | None) -> None:
        data = yaml.safe_load(packaged.read_text())
        for backend in data["backends"]:
            if backend["backend_id"] == "cloud-glm":
                backend["endpoint_url"] = url
        contract = tmp_path / "bifrost_delegation.yaml"
        contract.write_text(yaml.safe_dump(data))
        monkeypatch.setenv("BIFROST_CONTRACT_PATH", str(contract))
        monkeypatch.delenv("BIFROST_OVERLAY_PATH", raising=False)

    return _bind


# ---------------------------------------------------------------------------
# Lane intake (OMN-17942). Every Linear item a node opens is lane-created: it is
# labelled and stamped with its lane. The
# vocabulary comes from the installed omniclaude plugin in production; these
# fixtures stand in for it, and tests/nodes/lane_intake covers the real wiring.
# ---------------------------------------------------------------------------

LANE_TEST_LABEL = "test-lane-label"
LANE_TEST_STAMP_PREFIX = "stamped-by:"
LANE_TEST_LANE = "lane-under-test"


@pytest.fixture
def lane_create_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """node_create_ticket sees a declared lane and the stand-in vocabulary."""
    from omnimarket.handlers.handler_lane_intake import ModelLaneIntakePolicy
    from omnimarket.nodes.node_create_ticket.handlers import handler_create_ticket

    policy = ModelLaneIntakePolicy(
        label=LANE_TEST_LABEL, stamp_prefix=LANE_TEST_STAMP_PREFIX
    )
    monkeypatch.setenv("ONEX_LANE", LANE_TEST_LANE)

    def _policy(self: object) -> ModelLaneIntakePolicy:
        del self
        return policy

    monkeypatch.setattr(
        handler_create_ticket.HandlerCreateTicket, "_get_lane_intake_policy", _policy
    )


@pytest.fixture
def lane_intake_gate(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """node_repo_health_repair_effect's gate: a recording fake that admits."""
    from omnimarket.handlers.handler_lane_intake import (
        LaneIntakeGate,
        ModelLaneIntakePolicy,
    )

    policy = ModelLaneIntakePolicy(
        label=LANE_TEST_LABEL, stamp_prefix=LANE_TEST_STAMP_PREFIX
    )
    admitted: list[dict[str, Any]] = []

    def _policy(self: object) -> ModelLaneIntakePolicy:
        del self
        return policy

    def _admit(self: object, tool_input: dict[str, object], lane: str) -> None:
        del self
        admitted.append({"tool_input": tool_input, "lane": lane})

    monkeypatch.setattr(LaneIntakeGate, "policy", _policy)
    monkeypatch.setattr(LaneIntakeGate, "admit", _admit)
    return admitted


@pytest.fixture
def compaction_bus():
    """Close every in-memory compaction transport and its worker loop."""
    from tests.nodes.node_context_compaction_orchestrator.bus_fixture import BusHarness

    harnesses = []

    def factory(pack=None, **kwargs):
        harness = BusHarness(pack, **kwargs)
        harnesses.append(harness)
        return harness

    yield factory
    for harness in reversed(harnesses):
        harness.close()


@pytest.fixture
def host_capacity_overlay(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    lab_admit_limits: dict[str, float],
) -> Path:
    """The ``host_capacity`` overlay at the node's example values and this test's own load bar (OMN-23337).

    The pressure bars come from the settings store, which ``lab_admit_limits`` stands in for.
    """
    example = (
        Path(__file__).resolve().parents[1]
        / "src/omnimarket/nodes/node_host_capacity_compute/overlay.example.yaml"
    )
    root = tmp_path / "overlay_roots"
    target = root / "host_capacity" / "overlay.yaml"
    target.parent.mkdir(parents=True)
    target.write_text(
        example.read_text(encoding="utf-8") + "max_load_per_core: 0.25\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    return target


@pytest.fixture
def operator_command_surface(monkeypatch: pytest.MonkeyPatch) -> None:
    """OMN-26706: list and run the operator commands (`onex setup`, `onex models`).

    omnibase_core#2362 hides the INTERNAL command groups unless
    ``ONEX_CLI_SHOW_ALL_COMMANDS`` is on, and a locked core that carries it
    answers ``No such command 'setup'`` to every test that drives the setup walk.
    A test that needs the operator surface names it through this fixture instead
    of inheriting whatever the host environment carries; a subprocess it starts
    inherits the switch too.
    """
    monkeypatch.setenv("ONEX_CLI_SHOW_ALL_COMMANDS", "1")
