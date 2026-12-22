# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The store wiring logs one line naming the store it reads, and no address, login or secret (OMN-27896).

The line is emitted once per process for each distinct store, so each test starts with that memory empty: any
earlier test in the same worker process that wired the same store would otherwise leave this one no line to read.
"""

from __future__ import annotations

import logging

import pytest

from omnimarket.handlers.overlay_store.backend_in_memory import BackendInMemory
from omnimarket.handlers.overlay_store.backend_postgres import BackendPostgres
from omnimarket.handlers.overlay_store.backend_valkey import BackendValkey
from omnimarket.handlers.overlay_store.store_backend_registry import (
    StoreWiringRefusedError,
)
from omnimarket.handlers.overlay_store.store_wiring import (
    _log_store_once,
    build_overlay_store,
)

pytestmark = pytest.mark.unit

LOGGER_NAME = "omnimarket.handlers.overlay_store.store_wiring"
ADDRESS = "store-address.example.invalid"
PORT = "61234"
LOGIN = "store-login-name"
SECRET = "store-secret-value"

BACKENDS = {
    "store_valkey": BackendValkey(client_factory=lambda **_: object()),
    "store_postgres": BackendPostgres(),
    "store_in_memory": BackendInMemory(),
}


def _bootstrap(kind: str, **extra: str) -> dict[str, str]:
    return {
        "ONEX_SETTINGS_STORE_KIND": kind,
        "ONEX_SETTINGS_STORE_ADDRESS": ADDRESS,
        "ONEX_SETTINGS_STORE_PORT": PORT,
        "ONEX_SETTINGS_STORE_LOGIN": LOGIN,
        **{f"ONEX_SETTINGS_STORE_{name}": value for name, value in extra.items()},
    }


def _build(bootstrap: dict[str, str]) -> None:
    build_overlay_store(
        bootstrap,
        backends=BACKENDS,
        fetch_secrets=lambda names: dict.fromkeys(names, SECRET),
    )


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == LOGGER_NAME]


@pytest.fixture(autouse=True)
def _capture_info(caplog: pytest.LogCaptureFixture) -> None:
    _log_store_once.cache_clear()
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)


def test_an_earlier_test_wired_the_in_memory_store() -> None:
    """Stands for any earlier test of the same worker process that wired this store (the next one is that store)."""
    _build(_bootstrap("store_in_memory"))


@pytest.mark.parametrize(
    ("kind", "extra", "expected"),
    [
        (
            "store_valkey",
            {"DATABASE": "7", "KEY_PREFIX": "lane-a:settings"},
            "settings store: kind=store_valkey name=lane-a:settings database=7",
        ),
        (
            "store_postgres",
            {"DATABASE": "lane_b_settings"},
            "settings store: kind=store_postgres name=lane_b_settings",
        ),
        (
            "store_in_memory",
            {},
            "settings store: kind=store_in_memory name=store_in_memory",
        ),
    ],
)
def test_wiring_logs_one_line_naming_the_store(
    caplog: pytest.LogCaptureFixture,
    kind: str,
    extra: dict[str, str],
    expected: str,
) -> None:
    _build(_bootstrap(kind, **extra))

    assert _lines(caplog) == [expected]
    for hidden in (ADDRESS, PORT, LOGIN, SECRET):
        assert hidden not in caplog.text


def test_wiring_the_same_store_again_adds_no_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bootstrap = _bootstrap("store_valkey", DATABASE="3", KEY_PREFIX="lane-c:settings")

    _build(bootstrap)
    _build(bootstrap)

    assert len(_lines(caplog)) == 1


def test_a_refused_wiring_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(StoreWiringRefusedError):
        _build(_bootstrap("store_valkey", DATABASE="4"))

    assert _lines(caplog) == []
