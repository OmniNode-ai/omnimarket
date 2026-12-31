# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain: the contract's routes, from the start in onex to the key on the computer (OMN-28737)."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_key_to_computer_effect.handlers.handler_key_lock import (
    HandlerKeyLock,
)
from tests.nodes.node_key_to_computer_effect.composition import served, switched
from tests.nodes.node_key_to_computer_effect.support import (
    PLANTED,
    PROVIDER,
    Computer,
    Host,
    b64,
    code_of,
)

pytestmark = pytest.mark.integration
CONTRACT = yaml.safe_load(
    (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_key_to_computer_effect/contract.yaml"
    ).read_text(encoding="utf-8")
)


@pytest.mark.parametrize("environment", ["dev", "staging"])
async def test_a_key_goes_from_the_start_in_onex_to_the_computer_once(
    host: Host, tmp_path: Path, environment: str
) -> None:
    account, computer = host.account_with_key(), Computer()
    route = CONTRACT["endpoints"]
    cloud_key, person = {"x-api-key": "k"}, {"authorization": "Bearer t"}
    api, state = switched(host, tmp_path, f"environment: {environment}\n")
    assert (state.environment, state.open) == (environment, True)
    async with served(api, account) as http:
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
    assert sent.headers["cache-control"] == "no-store"
    bound = {
        "account": account,
        "environment": environment,
        "provider": PROVIDER,
        "request": request_id,
    }
    opened = computer.open(sent.json()["sealed_key"], **bound)
    assert opened == PLANTED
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
