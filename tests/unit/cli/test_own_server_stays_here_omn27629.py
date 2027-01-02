# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC22: the cloud gets no address and no key of a server that a person runs.

Signed in, ``onex secret register-tenant-key`` sends to the cloud. The real command runs
here against the stand-in for onex-api. Failure modes, written before the code:

  B1  only private addresses are refused, and a public one goes out
  B2  ``--connection-id`` alone is not refused
  B3  an empty value counts as "not given"
  B4  the refusal comes after the key was read
  B5  the refusal comes after a request, or after the question for a model
  B6  the address, which can hold a password, is repeated on the screen or in a log
  B7  the operators' ways, ``--host`` and ``--store central``, are refused too (not
      signed in: tests/e2e/test_setup_tenant_endpoint_registration.py)
  B8  a hosted provider without the options is refused too
  B9  with a wrong ``--tenant`` or ``--expect-cloud`` as well, the key is read or sent
  B13 the tests pass for another reason, such as a missing sign-in
  B14 ``local`` or ``openai_compatible`` without the options is not refused
  B15 another spelling of the two gets past the check
  B16 the help offers the options without a word about the refusal

B11 and B12, the box on /config: test_key_in_cloud_too_omn27629.py.
"""

from __future__ import annotations

import json
import logging
from ipaddress import IPv4Address
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

from omnimarket.cli import cli_secret
from tests.e2e.test_setup_tenant_endpoint_registration import endpoint
from tests.unit.cli.onex_api_stand_in import OnexApiStandIn
from tests.unit.cli.test_cloud_key_address_omn27629 import cloud
from tests.unit.cli.test_omn20994_register_tenant_key_central import central
from tests.unit.routing.test_omn26688_ten_providers import _KeyInput

__all__ = ["central", "cloud"]  # fixtures, used by name below

pytestmark = pytest.mark.unit

_KEY = "placeholder-provider-key"
_SAID = (
    "Error: The cloud does not take your own server's address. Use this server from "
    "onex. Nothing was stored."
)
_PUBLIC = "https://models.example.test/v1"
_NETWORKS = vars(IPv4Address)["_constants"]
#: One host of each network that Python calls private, those of a home, an office, this
#: computer and a single cable among them, and one of a tailnet's, RFC 6598.
_PRIVATE = [
    str(network[network.num_addresses // 3])
    for network in (*_NETWORKS._private_networks, _NETWORKS._public_network)
]


def _run(stdin: _KeyInput, *args: str) -> Result:
    return CliRunner().invoke(
        cli_secret.secret_group,
        ["register-tenant-key", *args],
        input=stdin,
    )


@pytest.mark.parametrize(
    "args",
    [
        ("openrouter", "--base-url", _PUBLIC),
        ("openai_compatible", "--base-url", _PUBLIC, "--connection-id", "mine"),
        *(("openrouter", "--base-url", f"http://{host}:8000/v1") for host in _PRIVATE),
        ("openrouter", "--connection-id", "mine"),
        ("openrouter", "--base-url", ""),
        ("openrouter", "--connection-id", ""),
        ("local",),
        ("openai_compatible",),
        ("LOCAL",),
        (" local",),
        ("OpenAI_Compatible",),
        ("openai_compatible ",),
        ("openrouter", "--base-url", _PUBLIC, "--tenant", "their-team"),
        ("local", "--tenant", "their-team"),
        ("local", "--expect-cloud", "http://elsewhere", "my-team"),
    ],
    ids=lambda args: " ".join(args),
)
@pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])
def test_b1_to_b5_b9_b14_b15_an_own_server_is_refused_before_the_key_is_read(
    args: tuple[str, ...],
    terminal: bool,
    cloud: OnexApiStandIn,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def ask(question: str = "") -> str:
        asked.append(question)
        return _KEY

    monkeypatch.setattr(cli_secret, "getpass", ask)
    monkeypatch.setattr(cli_secret, "_ask_model", ask)
    monkeypatch.setattr(cli_secret, "_stdin_is_tty", lambda: terminal)
    stdin = _KeyInput(f"{_KEY}\n")
    result = _run(stdin, *args)
    assert result.output.strip() == _SAID
    assert result.exit_code == 1
    assert (stdin.asked, asked, cloud.arrived) == (0, [], [])


def test_b8_b13_a_hosted_provider_is_still_saved(cloud: OnexApiStandIn) -> None:
    """The same sign-in as above, without the two options."""
    stdin = _KeyInput(f"{_KEY}\n")
    result = _run(stdin, "openrouter", "--model", "m/chosen")
    assert result.exit_code == 0, result.output
    assert stdin.asked > 0
    assert list(cloud.store.secrets.values()) == [_KEY]


def test_b6_a_password_in_the_address_is_nowhere(
    cloud: OnexApiStandIn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    address = "https://name:placeholder-password@models.example.test/v1"
    result = _run(_KeyInput(f"{_KEY}\n"), "openai_compatible", "--base-url", address)
    assert result.exit_code == 1
    assert "placeholder-password" not in result.output + caplog.text
    assert cloud.arrived == []


@pytest.mark.parametrize("way", ["host", "central"])
def test_b7_an_operator_on_a_lab_host_keeps_both_options_while_signed_in(
    way: str,
    cloud: OnexApiStandIn,
    central: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _remote, bus, _local = central
    table = tmp_path / "lab_run_hosts.yaml"
    table.write_text("hosts:\n  - name: first\n    target: first-machine\n", "utf-8")
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(table))
    chosen = {"host": ("--host", "first"), "central": ("--store", "central")}[way]
    with endpoint(_KEY, "server-model") as (url, _seen):
        result = _run(
            _KeyInput(f"{_KEY}\n"),
            *("openai_compatible", "--tenant", "acme", "--model", "server-model"),
            *("--base-url", url, "--connection-id", "mine"),
            *chosen,
        )
    assert result.exit_code == 0, result.output
    shown = json.loads(result.output)
    assert (shown["base_url"], shown["connection_id"]) == (url, "mine")
    assert len(bus.events) == 1
    assert cloud.arrived == []


def test_b16_the_help_of_both_options_says_so() -> None:
    result = _run(_KeyInput(""), "--help")
    said = " ".join(result.output.split())
    for option, following in (
        ("--base-url", "--connection-id"),
        ("--connection-id", "--expected-version"),
    ):
        about = said.split(f" {option} TEXT ", 1)[1].split(f" {following} ", 1)[0]
        assert about.endswith("Not for the cloud: refused when you are signed in."), (
            about
        )
