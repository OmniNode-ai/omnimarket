# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A dashboard started by an older onex is replaced, not reported as unreadable (OMN-25070).

Seen 2026-12-02 on the operator's Mac: the Dashboard tab showed the local
dashboard running, then "could not be read" on every open, because the running
process came from code without the one-time open route. Restarting from the tab
started the same old code again. Readiness only checked the tenant, so an
outdated server counted as ready and was never replaced.

Failure modes:
  V1 the running server does not say which dashboard protocol it serves
  V2 a server that names no protocol, or another one, counts as ready
  V3 a server that names this protocol is replaced anyway (control)
  V4 opening an outdated dashboard fails instead of replacing it and opening the new one
  V5 the outdated server is asked for an open code with the token
  V6 a replacement that is still outdated is replaced again and again
  V7 the running server does not say which dashboard pages it serves
  V8 a server with the current protocol but older pages counts as ready, so an
     upgrade keeps showing the old dashboard until someone restarts it
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from omnimarket.nodes.node_local_dashboard_serve_effect import bundle
from omnimarket.nodes.node_local_dashboard_serve_effect.handlers import (
    handler_local_dashboard_serve as serve,
)
from omnimarket.nodes.node_onex_setup_effect.handlers import (
    handler_setup_dashboard as setup,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_dashboard_process import (
    ModelSetupDashboardProcess,
)

pytestmark = pytest.mark.unit

TOKEN = "planted-token-for-the-outdated-server-test"
OLD_PORT = 41001
NEW_PORT = 41002
# 3: the one-time open carries a run id an earlier server ignores (OMN-26620).
PROTOCOL = 3
PAGES = bundle.load_pin().version


def test_v7_the_catalogue_answer_names_the_pages_served() -> None:
    app = serve.create_dashboard_app(
        handler=object(), tenant="t", topic_map={}, pages_version="v9.9.9"
    )
    assert TestClient(app).get("/projections").json()["dashboard_pages"] == "v9.9.9"


def test_v8_a_server_with_older_pages_is_not_ready(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    handler = _handler(monkeypatch, tmp_path)
    _servers(
        monkeypatch,
        {
            OLD_PORT: {
                "tenant": "00000000-0000-0000-0000-000000000001",
                "topics": [],
                "dashboard_protocol": PROTOCOL,
                "dashboard_pages": "v0.0.1-older",
            }
        },
    )
    assert handler._ready(_record(OLD_PORT, 501)) is False


def test_v1_the_catalogue_answer_names_the_protocol_served() -> None:
    app = serve.create_dashboard_app(handler=object(), tenant="t", topic_map={})
    answer = TestClient(app).get("/projections")
    assert answer.status_code == 200
    assert answer.json()["dashboard_protocol"] == PROTOCOL


class _Store:
    def __init__(self, db: Path) -> None:
        self.db_path = db

    async def get_secret(self, _ref: str) -> str:
        return TOKEN


def _record(port: int, pid: int) -> ModelSetupDashboardProcess:
    return ModelSetupDashboardProcess(
        pid=pid,
        process_stamp=f"stamp-{pid}",
        url=f"http://127.0.0.1:{port}",
        credential_ref="setup.dashboard.session",
        tenant_id="00000000-0000-0000-0000-000000000001",
    )


def _servers(
    monkeypatch: pytest.MonkeyPatch,
    answers: dict[int, dict[str, object] | httpx.TimeoutException],
) -> list[tuple[str, str]]:
    """Serve a fake catalogue or timeout at each port and record each request."""
    asked: list[tuple[str, str]] = []
    real = httpx.Client

    def route(request: httpx.Request) -> httpx.Response:
        asked.append((request.method, f"{request.url.port}{request.url.path}"))
        catalogue = answers[request.url.port]
        if isinstance(catalogue, httpx.TimeoutException):
            raise catalogue
        if request.url.path == "/projections":
            return httpx.Response(200, json=catalogue)
        if request.url.path == "/local-open" and "dashboard_protocol" in catalogue:
            return httpx.Response(200, json={"code": "one-use"})
        return httpx.Response(404, json={})

    monkeypatch.setattr(
        setup.httpx, "Client", lambda **_kw: real(transport=httpx.MockTransport(route))
    )
    return asked


def _handler(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> setup.HandlerSetupDashboard:
    handler = setup.HandlerSetupDashboard(
        onex_home=tmp_path, store=_Store(tmp_path / "d.sqlite")
    )
    identity = type("I", (), {"tenant_uuid": "00000000-0000-0000-0000-000000000001"})()
    monkeypatch.setattr(setup, "read_local_tenant_identity", lambda **_kw: identity)
    monkeypatch.setattr(setup, "_stamp", lambda pid: f"stamp-{pid}")
    return handler


@pytest.mark.parametrize(
    "catalogue",
    [
        {"tenant": "00000000-0000-0000-0000-000000000001", "topics": []},
        {
            "tenant": "00000000-0000-0000-0000-000000000001",
            "topics": [],
            "dashboard_protocol": -1,
        },
    ],
    ids=["no-protocol", "other-protocol"],
)
def test_v2_an_outdated_server_is_not_ready(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, catalogue: dict[str, object]
) -> None:
    handler = _handler(monkeypatch, tmp_path)
    _servers(monkeypatch, {OLD_PORT: catalogue})
    assert handler._ready(_record(OLD_PORT, 501)) is False


def test_v3_a_current_server_is_ready(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    handler = _handler(monkeypatch, tmp_path)
    _servers(
        monkeypatch,
        {
            OLD_PORT: {
                "tenant": "00000000-0000-0000-0000-000000000001",
                "topics": [],
                "dashboard_protocol": PROTOCOL,
                "dashboard_pages": PAGES,
            }
        },
    )
    assert handler._ready(_record(OLD_PORT, 501)) is True


def _outdated_then(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    replacement: dict[str, object],
    *,
    old_timeout: httpx.TimeoutException | None = None,
) -> tuple[setup.HandlerSetupDashboard, list[tuple[str, str]], list[str]]:
    handler = _handler(monkeypatch, tmp_path)
    old = {"tenant": "00000000-0000-0000-0000-000000000001", "topics": []}
    asked = _servers(monkeypatch, {OLD_PORT: old_timeout or old, NEW_PORT: replacement})
    current = {"record": _record(OLD_PORT, 501)}
    events: list[str] = []
    monkeypatch.setattr(handler, "_read", lambda: current["record"])

    def start() -> None:
        events.append("start")
        current["record"] = _record(NEW_PORT, 502)

    # The parent has no start seam. Its open path must still reach the old server.
    monkeypatch.setattr(handler, "start", start, raising=False)
    return handler, asked, events


@pytest.mark.parametrize("timed_out", [False, True], ids=["outdated", "timeout"])
def test_v4_v5_an_outdated_dashboard_is_replaced_then_opened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, timed_out: bool
) -> None:
    handler, asked, events = _outdated_then(
        monkeypatch,
        tmp_path,
        {
            "tenant": "00000000-0000-0000-0000-000000000001",
            "topics": [],
            "dashboard_protocol": PROTOCOL,
            "dashboard_pages": PAGES,
        },
        old_timeout=httpx.ReadTimeout("no answer") if timed_out else None,
    )
    found = handler.open_address()
    assert events == ["start"]
    assert ("GET", f"{OLD_PORT}/projections") in asked
    assert found is not None
    assert found[1].get_secret_value() == f"http://127.0.0.1:{NEW_PORT}/?open=one-use"
    assert ("POST", f"{OLD_PORT}/local-open") not in asked


def test_v6_a_replacement_that_is_still_outdated_is_replaced_once_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    handler, asked, events = _outdated_then(
        monkeypatch,
        tmp_path,
        {"tenant": "00000000-0000-0000-0000-000000000001", "topics": []},
    )
    with pytest.raises(RuntimeError):
        handler.open_address()
    assert events == ["start"]
    assert not any(path.endswith("/local-open") for _m, path in asked)
