# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 (build review 3 of 9fece842): how the cloud key is taken, named and sent.

Failures these catch: ``onex cloud login --api-key-stdin`` echoing the key to a person
at a terminal; a missing-key or wrong-key line that is two or three sentences or
carries an internal error code; a saved key sent to another environment's gateway
because ``ONEX_API_BASE_URL`` (or ``--base-url``) names it.
"""

from __future__ import annotations

import os
import pty
import re
import select
import sys
import time
from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner

from omnimarket.cli import cli_cloud
from omnimarket.cli.cli_cloud import cloud_group

pytestmark = pytest.mark.unit

_KEY = "onxk_SYNTHETICKEY0123456789"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in (
        "ONEX_ENV",
        "ONEX_ENVIRONMENTS_FILE",
        "ONEX_API_BASE_URL",
        "ONEX_API_KEY_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", "")  # the undo removes anything a test sets


def _save_key(home: Path, base_url: str) -> None:
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    StoreGatewayCredential(onex_home=home / ".onex").save_api_key(
        tenant_slug="acme", api_key=_KEY, base_url=base_url
    )


def _sentences(text: str) -> int:
    return len(re.findall(r"[.!?](?:\s|$)", text.strip()))


def test_the_key_is_never_echoed_to_a_terminal(tmp_path: Path) -> None:
    """With stdin a terminal the key is typed with echo off: it never reaches the screen."""
    pid, master = pty.fork()
    if pid == 0:  # child: a real onex cloud login on the pseudo-terminal
        os.environ["HOME"] = str(tmp_path)
        code = (
            "from omnimarket.cli.cli_cloud import cloud_group; "
            "cloud_group(['login','--base-url','http://127.0.0.1:1',"
            "'--tenant-slug','acme','--api-key-stdin'])"
        )
        os.execv(sys.executable, [sys.executable, "-c", code])
    seen = b""
    # A person types after the prompt shows, once echo is off; a command that prints no
    # prompt (and so never turns echo off) gets the key after a short wait.
    waited = time.monotonic() + 5
    while b"hidden)" not in seen and time.monotonic() < waited:
        ready, _, _ = select.select([master], [], [], 0.2)
        if ready:
            try:
                seen += os.read(master, 4096)
            except OSError:
                break
    os.write(master, (_KEY + "\n").encode())
    os.write(master, b"\x04")  # end of input, for a reader that reads to the end
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        ready, _, _ = select.select([master], [], [], 1.0)
        if not ready:
            continue
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        seen += chunk
    else:
        os.kill(pid, 9)
    os.waitpid(pid, 0)
    text = seen.decode(errors="replace")
    assert _KEY not in text
    assert "Stored the OmniNode API key" in text


def test_a_piped_key_is_read_as_before(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        cloud_group,
        [
            "login",
            "--base-url",
            "http://127.0.0.1:1",
            "--tenant-slug",
            "acme",
            "--api-key-stdin",
            "--onex-home",
            str(tmp_path / ".onex"),
        ],
        input=_KEY,
    )
    assert result.exit_code == 0, result.output
    assert _KEY not in result.output


@pytest.mark.parametrize(
    ("env", "where", "flag"), [(None, "OmniNode", ""), ("dev", "DEV", " --dev")]
)
def test_the_no_key_line_is_one_plain_sentence(
    env: str | None, where: str, flag: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if env:
        monkeypatch.setenv("ONEX_ENV", env)
    said = (
        CliRunner()
        .invoke(cloud_group, ["status"])
        .output.strip()
        .removeprefix("Error: ")
    )
    assert said == (
        f"{where} needs a cloud key: run onex{flag} cloud login --api-key-stdin "
        "and paste one from your OmniNode dashboard."
    )
    assert _sentences(said) == 1
    assert "ONEX_CORE" not in said


def test_the_delegate_no_key_line_is_the_same_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_ENV", "dev")
    with pytest.raises(click.ClickException) as refused:
        cli_cloud._resolve_credential(onex_home=None, base_url=None, api_key_file=None)
    assert refused.value.format_message() == (
        "DEV needs a cloud key: run onex --dev cloud login --api-key-stdin "
        "and paste one from your OmniNode dashboard."
    )


@pytest.mark.parametrize(
    ("target", "name"),
    [
        ("https://staging.api.omninode.ai", "STAGING"),
        ("https://api.omninode.ai", "OmniNode"),
    ],
)
def test_a_saved_dev_key_is_never_sent_to_another_environments_gateway(
    target: str, name: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ONEX_API_BASE_URL (the --base-url variable) cannot carry the key elsewhere."""
    _save_key(tmp_path, "https://dev.api.omninode.ai")
    monkeypatch.setenv("ONEX_API_BASE_URL", target)
    sent: list[dict[str, Any]] = []

    def factory(**kwargs: Any) -> Any:
        sent.append(kwargs)
        raise AssertionError("a client was built: the key would have been sent")

    result = CliRunner().invoke(
        cloud_group,
        ["delegate", "hi", "--task-type", "summarization"],
        obj={"transport_factory": factory},
    )
    assert result.exit_code != 0
    assert sent == []
    said = result.output.strip().removeprefix("Error: ")
    flag = "" if name == "OmniNode" else f" --{name.lower()}"
    assert said == (
        f"Your saved cloud key is for DEV, not {name}: run onex{flag} cloud login "
        f"--api-key-stdin and paste a key for {name}."
    )
    assert _sentences(said) == 1


def test_a_saved_key_still_goes_to_its_own_gateway_and_to_a_self_hosted_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _save_key(tmp_path, "https://gateway.example.test")
    url, key = cli_cloud._resolve_credential(
        onex_home=None, base_url="https://other.example.test", api_key_file=None
    )
    assert url == "https://other.example.test"
    assert getattr(key, "get_secret_value", lambda: key)() == _KEY


def test_a_saved_dev_key_is_never_sent_through_the_base_url_flag_either(
    tmp_path: Path,
) -> None:
    _save_key(tmp_path, "https://dev.api.omninode.ai")

    def factory(**kwargs: Any) -> Any:
        raise AssertionError("a client was built: the key would have been sent")

    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "hi",
            "--task-type",
            "summarization",
            "--base-url",
            "https://api.omninode.ai",
        ],
        obj={"transport_factory": factory},
    )
    assert result.exit_code != 0
    assert result.output.strip().removeprefix("Error: ") == (
        "Your saved cloud key is for DEV, not OmniNode: run onex cloud login "
        "--api-key-stdin and paste a key for OmniNode."
    )


@pytest.mark.parametrize(
    ("env", "where", "flag"), [("dev", "DEV", " --dev"), (None, "OmniNode", "")]
)
def test_a_key_the_gateway_refuses_at_login_is_one_plain_sentence(
    env: str | None,
    where: str,
    flag: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Saving a key checks it with the gateway; a refusal never shows the gateway's
    address, an internal credential reference, an error code or its own text."""
    from tests.nodes.node_onex_sign_in_effect.test_onex_environments_omn27629 import (
        _RefusingGateway,
    )

    if env:
        monkeypatch.setenv("ONEX_ENV", env)
    with _RefusingGateway() as url:
        result = CliRunner().invoke(
            cloud_group,
            [
                "login",
                "--base-url",
                url,
                "--api-key-stdin",
                "--onex-home",
                str(tmp_path / ".onex"),
            ],
            input=_KEY,
        )
    assert result.exit_code != 0
    said = result.output.strip().removeprefix("Error: ")
    assert said == (
        f"{where} did not accept your cloud key: run onex{flag} cloud login "
        "--api-key-stdin and paste a new one from your OmniNode dashboard."
    )
    for raw in ("ONEX_CORE", "127.0.0.1", "unverified", "SYNTHETIC", _KEY, "reference"):
        assert raw not in said


def test_no_saved_key_and_one_of_our_gateways_by_base_url_is_the_same_plain_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_ENV", "dev")
    with pytest.raises(click.ClickException) as refused:
        cli_cloud._resolve_credential(
            onex_home=None, base_url="https://api.omninode.ai", api_key_file=None
        )
    said = refused.value.format_message()
    assert said == (
        "OmniNode needs a cloud key: run onex cloud login --api-key-stdin "
        "and paste one from your OmniNode dashboard."
    )
    assert "ONEX_CORE" not in said
