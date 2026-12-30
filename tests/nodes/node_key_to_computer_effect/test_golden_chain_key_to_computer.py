# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain: the contract's routes, from the start in onex to the key on the computer (OMN-28737)."""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi import FastAPI, Request, Response

from omnimarket.nodes.node_key_to_computer_effect.handlers.handler_key_lock import (
    HandlerKeyLock,
)
from omnimarket.nodes.node_key_to_computer_effect.handlers.handler_key_to_computer_api import (
    HandlerKeyToComputerApi,
)
from omnimarket.nodes.node_key_to_computer_effect.models.model_key_to_computer import (
    ModelKeyToComputerSwitch,
)
from tests.nodes.node_key_to_computer_effect.composition import build_container
from tests.nodes.node_key_to_computer_effect.support import (
    LIMITS,
    PLANTED,
    PROVIDER,
    Computer,
    Host,
    b64,
    code_of,
    sign_in,
)

pytestmark = pytest.mark.integration
CONTRACT = yaml.safe_load(
    (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_key_to_computer_effect/contract.yaml"
    ).read_text(encoding="utf-8")
)


def _served(host: Host, account: str, switch: Path) -> httpx.AsyncClient:
    """The router in an app whose middleware stands for onex-api's checked sign-in."""
    api = HandlerKeyToComputerApi(build_container(host, LIMITS))
    state = api.handle(ModelKeyToComputerSwitch(overlay_file=str(switch)))
    assert (state.environment, state.open) == ("dev", True)
    app = FastAPI()

    @app.middleware("http")
    async def signed_in(
        request: Request, go_on: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.tenant_id = account
        if "authorization" in request.headers:
            request.state.oidc_claims = sign_in()
        return await go_on(request)

    app.include_router(api.router(cloud_key=[], person=[], responses={}))
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://api")


async def test_a_key_goes_from_the_start_in_onex_to_the_computer_once(
    host: Host, tmp_path: Path
) -> None:
    switch = tmp_path / "switch.yaml"
    switch.write_text("environment: dev\n", encoding="utf-8")
    account, computer = host.account_with_key(), Computer()
    route = CONTRACT["endpoints"]
    cloud_key, person = {"x-api-key": "k"}, {"authorization": "Bearer t"}
    async with _served(host, account, switch) as http:
        started = await http.post(
            route["start_request"]["path"],
            headers=cloud_key,
            json={
                "provider": PROVIDER,
                "public_key": b64(computer.public),
                "computer_name": "desk",
            },
        )
        assert started.status_code == 201, started.text
        request_id = started.json()["request_id"]
        secret = {"collect_secret": started.json()["collect_secret"]}
        collect = route["collect_key"]["path"].format(request_id=request_id)
        early = await http.post(collect, headers=cloud_key, json=secret)
        assert early.json() == {"status": "waiting"}
        shown = await http.get(
            route["show_request"]["path"].format(request_id=request_id), headers=person
        )
        assert shown.json()["computer_name"] == "desk"
        answered = await http.post(
            route["answer_request"]["path"].format(request_id=request_id),
            headers=person,
            json={"answer": "yes", "code": code_of(request_id, computer.public)},
        )
        assert answered.json() == {"state": "approved"}
        assert host.key_reads == []
        sent = await http.post(collect, headers=cloud_key, json=secret)
        again = await http.post(collect, headers=cloud_key, json=secret)
    assert PLANTED not in sent.text
    bound = {
        "account": account,
        "environment": "dev",
        "provider": PROVIDER,
        "request": request_id,
    }
    assert computer.open(sent.json()["sealed_key"], **bound) == PLANTED
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "KEY_SEND_USED"
    assert len(host.key_reads) == 1


def test_the_code_of_a_fixed_example() -> None:
    """onex works out the same code from the same example."""
    request_id, public = "00000000-0000-4000-8000-000000000001", bytes(range(32))
    assert HandlerKeyLock.code_for(request_id, public) == "PJKP-NZNW"
    assert code_of(request_id, public) == "PJKP-NZNW"


def test_the_contract_names_handlers_that_exist() -> None:
    for row in CONTRACT["handler_routing"]["handlers"]:
        module = importlib.import_module(row["handler"]["module"])
        assert callable(getattr(module, row["handler"]["name"]).handle)
        for name in (row["input_model"], row["output_model"]):
            place, _, model = name.rpartition(".")
            assert getattr(importlib.import_module(place), model).model_fields
