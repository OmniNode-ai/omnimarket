# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 E17 (YES OMN27629-CLOUD-SIGNIN-EDGES): `onex cloud delegate` with the
saved key needs the onex sign-in for that environment, as the onex TUI does.

Failures these catch: a saved key sending a task for a signed-out person; the
refusal not naming the environment or the sign-in command; a sign-in for another
environment counting; the team's explicit --api-key-file/--base-url path refused.
The command's real wiring runs; only the HTTP client is substituted.
"""

from __future__ import annotations

import contextlib
import io
import json
import shlex
import socket
import threading
import uuid
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

import click
import httpx
import pytest
import yaml
from click.testing import CliRunner, Result
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import SecretStr

from omnimarket.cli.cli_cloud import cloud_group
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    cloud_failure_line,
    cloud_where_and_flag,
)
from omnimarket.nodes.node_onex_setup_effect.handlers import cloud_receipt
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from tests.unit.cli.test_cli_cloud import _BASE_URL, _KEY, _ack, _factory, _status
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _sign_in,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _dev(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", "dev")
    for name in ("ONEX_API_BASE_URL", "ONEX_API_KEY_FILE", "ONEX_ENVIRONMENTS_FILE"):
        monkeypatch.delenv(name, raising=False)


def _saved_key(tmp_path: Path) -> None:
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    StoreGatewayCredential(onex_home=tmp_path / ".onex").save_api_key(
        tenant_slug="team", api_key=_KEY, base_url=_BASE_URL
    )


def _delegate(tmp_path: Path, *extra: str) -> tuple[Result, list[object]]:
    factory, made = _factory()
    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "Summarize this.",
            "--task-type",
            "summarization",
            "--output-dir",
            str(tmp_path / "runs"),
            *extra,
        ],
        obj={"transport_factory": factory},
    )
    return result, made


def test_e17_a_saved_key_without_the_sign_in_sends_nothing(tmp_path: Path) -> None:
    _saved_key(tmp_path)
    result, made = _delegate(tmp_path)
    assert result.exit_code != 0
    out = result.output
    assert "Cloud work needs you to sign in to DEV first: run" in out, out
    assert "run onex --dev login" in out, out
    assert not made


def test_e17_a_sign_in_for_prod_does_not_count_on_dev(tmp_path: Path) -> None:
    _saved_key(tmp_path)
    _sign_in(tmp_path, "prod")
    result, made = _delegate(tmp_path)
    assert result.exit_code != 0
    assert "sign in to DEV first" in result.output
    assert not made


def test_e17_signed_in_with_a_saved_key_sends_the_task(tmp_path: Path) -> None:
    _saved_key(tmp_path)
    _sign_in(tmp_path)
    result, made = _delegate(tmp_path)
    assert result.exit_code == 0, result.output
    assert len(made) == 1


def test_e17_explicit_key_and_gateway_flags_need_no_sign_in(tmp_path: Path) -> None:
    key_file = tmp_path / "key"
    key_file.write_text(_KEY)
    key_file.chmod(0o600)  # the onex CLI refuses a key others can read
    result, made = _delegate(
        tmp_path, "--api-key-file", str(key_file), "--base-url", _BASE_URL
    )
    assert result.exit_code == 0, result.output
    assert len(made) == 1


# --- Amendment 13 A2 (AC7): a gateway that does not answer ---
#
# Failures these catch: an error code in place of a sentence; a task that may have started
# called "did not answer", so the person sends and pays twice; a run that was accepted named
# without its id or with another gateway's command; a slow run or a plain refusal called an
# outage; the key, the task or the gateway's own text in a line.

_RUN_ID = "88ceab3f-37b3-4125-bc67-4c46a19eee5b"
_TASK = "SYNTHETIC_TASK_TEXT"
_GATEWAY_TEXT = "SYNTHETIC_GATEWAY_TEXT"
_ACCEPTED = _ack(correlation_id=uuid.UUID(_RUN_ID)).model_dump(mode="json")


class _Gateway:
    """A gateway on this computer. ``send``, ``check`` and ``fetch`` say how it answers a
    task, a status check and a receipt: a dict (200), an HTTP number, ``"page"`` (200 with
    a web page), a pair of a number and a dict, ``"silent"`` or ``"hang up"``. A list is
    one of these for each time it is asked; the last one stays."""

    def __init__(self, send: object, check: object = 502, fetch: object = 502) -> None:
        self.answers = {"POST": send, "status": check, "receipt": fetch}
        self.asked: list[str] = []
        self._stop = threading.Event()

    def __enter__(self) -> _Gateway:
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self, how: object) -> None:
                if how == "silent":
                    gateway._stop.wait(20)
                    return
                if how == "hang up":
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                page = f"<html>{_GATEWAY_TEXT}</html>".encode()
                code, how = how if isinstance(how, tuple) else (200, how)
                body = json.dumps(how).encode() if isinstance(how, dict) else page
                self.send_response(how if isinstance(how, int) else code)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("content-length") or 0))
                gateway.asked.append("task")
                self._answer(gateway.answers["POST"])

            def do_GET(self) -> None:
                step = self.path.split("?")[0].rsplit("/", 1)[-1]
                gateway.asked.append(step)
                how = gateway.answers.get(step, 502)
                if isinstance(how, list):
                    how = how.pop(0) if len(how) > 1 else how[0]
                self._answer(how)

            def log_message(self, *args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._server.shutdown()
        self._server.server_close()


def _closed_port() -> str:
    """An address of this computer where nothing listens."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{probe.getsockname()[1]}"


def _ours(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: str, url: str) -> None:
    """Make ``url`` the gateway of our environment ``env``, with a key and a sign-in for it."""
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        SHIPPED_ENVIRONMENTS_FILE,
    )

    document = yaml.safe_load(SHIPPED_ENVIRONMENTS_FILE.read_text())
    document["environments"][env]["gateway"] = url
    own = tmp_path / "environments.yaml"
    own.write_text(yaml.safe_dump(document))
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(own))
    monkeypatch.setenv("ONEX_ENV", env)
    StoreGatewayCredential(onex_home=tmp_path / ".onex").save_api_key(
        tenant_slug="team", api_key=_KEY, base_url=url
    )
    _sign_in(tmp_path, env)


def _said(result: Result) -> str:
    """The one line onex ends with; it exits 1 and shows nothing it should not."""
    assert result.exit_code == 1, result.output
    line = result.output.strip().splitlines()[-1]
    assert line.startswith("Error: "), result.output
    for raw in ("ONEX_CORE", "ONEX_MARKET", _KEY, _TASK, _GATEWAY_TEXT, "Traceback"):
        assert raw not in result.output
    return line.removeprefix("Error: ")


def _send(*extra: str) -> Result:
    limits = ["--timeout", "2", "--poll-interval", "0.5", "--output-dir", "runs"]
    task = ["delegate", _TASK, "--task-type", "summarization"]
    return CliRunner().invoke(cloud_group, [*task, *limits, *extra])


_NAMES = [("dev", "DEV", " --dev"), ("staging", "STAGING", " --staging")]
_NAMES.append(("prod", "OmniNode", ""))
#: JSON, but not the gateway's answer: a portal or a proxy can send it with a 200.
_OTHER_JSON = {"ok": True, "detail": _GATEWAY_TEXT}
#: Cloudflare stands in front of our gateways and answers with these for a gateway that it
#: cannot reach, that is too slow or that breaks off (YES CLOUDFLARE-CODES).
_CLOUDFLARE = (520, 521, 522, 523, 524, 525, 526, 530)
#: Their neighbours, and an overloaded gateway: they answered, so they keep their number.
_NOT_AN_OUTAGE = (500, 501, 505, 519, 527, 529, 531)
_UNCLEAR = (
    " gave no clear answer, so your task may have started: look at your dashboard "
    "before you send it again."
)


@pytest.mark.parametrize(("env", "where", "flag"), _NAMES)
def test_cloud_error_lines_plain_a_gateway_that_is_not_there(
    env: str,
    where: str,
    flag: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing was sent, so the person may simply try again."""
    _ours(tmp_path, monkeypatch, env, _closed_port())
    assert _said(_send()) == (
        f"{where} did not answer: check your internet connection, then try again."
    )


@pytest.mark.parametrize(
    "how", ["silent", "hang up", "page", _OTHER_JSON, 502, 503, 504, *_CLOUDFLARE]
)
def test_cloud_error_lines_plain_no_clear_answer_to_a_task_that_was_sent(
    how: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task may have started: the line never says to try again."""
    with _Gateway(how) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        said = _said(_send())
    assert gateway.asked.count("task") == 1
    assert said == "DEV" + _UNCLEAR


@pytest.mark.parametrize(
    "how", ["silent", "hang up", "page", _OTHER_JSON, 502, 503, 504, *_CLOUDFLARE]
)
def test_cloud_error_lines_plain_a_gateway_that_stops_after_it_took_the_task(
    how: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the status check fails just as the time limit ends (silent)."""
    with _Gateway(_ACCEPTED, check=how) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        said = _said(_send())
    assert said == (
        "DEV stopped answering, but your task may still finish: get it later with "
        f"onex --dev cloud receipt {_RUN_ID}."
    )


@pytest.mark.parametrize(
    "error", [httpx.WriteError, httpx.WriteTimeout, httpx.ReadError]
)
def test_cloud_error_lines_plain_a_task_that_went_out_in_part_may_have_started(
    error: type[httpx.TransportError], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connection broke while the task was being written, or right after it: part of
    it, or all of it, can be at the gateway, so the line never says to try again."""

    def breaks(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            raise error("broken", request=request)
        return httpx.Response(502, request=request)

    _ours(tmp_path, monkeypatch, "dev", _closed_port())
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", breaks)
    assert _said(_send()) == "DEV" + _UNCLEAR


def test_cloud_error_lines_plain_the_command_keeps_the_onex_folder_that_was_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without it the shown command would look for the key in another folder."""
    home = str(tmp_path / ".onex")
    with _Gateway(_ACCEPTED) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        said = _said(_send("--onex-home", home))
    assert said.endswith(f"onex --dev cloud receipt {_RUN_ID} --onex-home {home}.")


@pytest.mark.parametrize(("env", "where", "flag"), _NAMES)
def test_cloud_error_lines_plain_a_finished_run_whose_receipt_does_not_come(
    env: str,
    where: str,
    flag: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _Gateway(_ACCEPTED, check=_done(), fetch=503) as gateway:
        _ours(tmp_path, monkeypatch, env, gateway.url)
        monkeypatch.setenv("ONEX_ENV", "")  # saved with onex settings, no flag typed
        StoreSignInSession(onex_home=tmp_path / ".onex").choose_environment(env)
        said = _said(_send())
    assert said == (
        f"Your task has ended, but {where} did not send its result: get it later with "
        f"onex{flag} cloud receipt {_RUN_ID}."
    )


def _done(status: str = "completed") -> dict[str, object]:
    return (
        _status(status)
        .model_copy(update={"correlation_id": uuid.UUID(_RUN_ID)})
        .model_dump(mode="json")
    )


def test_cloud_error_lines_plain_a_slow_run_is_not_an_outage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway answers every check; the run is only still going when time is up."""
    with _Gateway(_ACCEPTED, check=_done("published")) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        result = _send()
    assert result.exit_code == 1
    assert "was still 'published' after 2s" in result.output
    assert "stopped answering" not in result.output


@pytest.mark.parametrize("number", [400, *_NOT_AN_OUTAGE])
def test_cloud_error_lines_plain_a_plain_refusal_is_not_an_outage(
    number: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _Gateway(number) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        result = _send()
    assert result.exit_code == 1
    assert f"with {number}" in result.output or f"{number}." in result.output
    for words in ("did not answer", "no clear answer", "stopped answering"):
        assert words not in result.output


def test_cloud_error_lines_plain_a_refused_key_keeps_its_own_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _Gateway(401) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        assert _said(_send()).startswith("DEV did not accept your cloud key: run ")


def _typed(tmp_path: Path, url: str) -> list[str]:
    key_file = tmp_path / "my key"
    key_file.write_text(_KEY)
    key_file.chmod(0o600)
    return ["--base-url", url, "--api-key-file", str(key_file)]


#: Amendment 17. An address can hold a password in more shapes than a rule can list, so the
#: tests plant a user name, a password and a host name in many addresses and look for each
#: of them wherever onex writes. Ways it can fail, listed before the code:
#: 1. a shape that no rule expects puts the password on the screen;
#: 2. the line is clean, but a log keeps the address from the text of the error;
#: 3. both are clean, but the error that the command raises holds the address;
#: 4. the command that gets a result later repeats the typed address;
#: 5. one of our gateways with something added to it is taken for ours, or shown;
#: 6. onex cannot read the address, and the error about that quotes it, in the log of the
#:    launcher too;
#: 7. two readers of an address disagree, and the task goes out all the same;
#: 8. one command is right and another one is not: login has the errors of the key check,
#:    and an address that was saved earlier is read by the key store first;
#: 9. the screen and a log are decided in two places, and only one of them is right;
#: 10. an error that no rule knows quotes the address: the settings file is damaged there,
#:     or another library reads it;
#: 11. other code writes such an error to the log by itself: the reader of the settings file,
#:     for every command at a terminal;
#: 12. a person's own environments file names a gateway with a password in it;
#: 13. it has an environment with a name of its own: a line names a flag that onex has not.
_USER, _PASS, _HOST = "PLANTEDUSER", "PLANTEDPASS", "plantedhost"
_PLANTED = (_USER, _PASS, _HOST)
_AT = f"{_USER}:{_PASS}@"
_NOT_SHOWN = "The gateway at the address you typed (not shown)"
#: LIVE is the host and port of the gateway on this computer.
_ODD_ADDRESSES = [
    # a user name or password in front of the host
    f"http://{_AT}LIVE",
    f"http://{_PASS}@LIVE",
    f"http://:{_PASS}@LIVE",
    f"http://{_USER}:{_PASS}:{_PASS}@LIVE",
    f"http://{_USER}@{_PASS}@LIVE",
    f"http://{_USER}:it's{_PASS}@LIVE",
    f'http://{_USER}:a"{_PASS}@LIVE',
    f"http://{_USER}:<{_PASS}>@LIVE",
    f"http://{_USER}:my {_PASS}@LIVE",
    f"http://{_USER}:my\t{_PASS}@LIVE",
    f"http://{_USER}:my\n{_PASS}@LIVE",
    f"http://{_USER}:a/{_PASS}@LIVE",
    f"http://{_USER}:a?{_PASS}@LIVE",
    f"http://{_USER}:a#{_PASS}@LIVE",
    f"http://{_USER}:a\\{_PASS}@LIVE",
    f"http://{_USER}:a%40{_PASS}@LIVE",
    f"http://{_USER}:[{_PASS}]@LIVE",
    f"http://{_USER}:\u00e9\U0001f600{_PASS}@LIVE",
    f"http://{_USER}%3A{_PASS}%40LIVE",
    f"http://{_USER}:{_PASS}\uff20LIVE",
    # no scheme, or an odd one
    f"{_AT}LIVE",
    f"//{_AT}LIVE",
    f"/{_AT}LIVE",
    f"http:/{_AT}LIVE",
    f"http:{_AT}LIVE",
    f"http:///{_AT}LIVE",
    f"HTTP://{_AT}LIVE",
    f"https://{_AT}LIVE",
    f"ftp://{_AT}LIVE",
    f" http://{_AT}LIVE ",
    f"'http://{_AT}LIVE'",
    f"<http://{_AT}LIVE>",
    f"http://http://{_AT}LIVE",
    # behind the host
    f"http://LIVE/https://{_AT}{_HOST}",
    f"http://LIVE/https:/{_AT}{_HOST}",
    f"http://LIVE//{_AT}{_HOST}",
    f"http://LIVE/{_AT}{_HOST}",
    f"http://LIVE/https%3A%2F%2F{_USER}%3A{_PASS}%40{_HOST}",
    f"http://LIVE/https%253A%252F%252F{_USER}%253A{_PASS}%2540{_HOST}",
    f"http://LIVE/{_PASS}",
    f"http://LIVE/gateway;key={_PASS}",
    f"http://LIVE/gateway?api_key={_PASS}",
    f"http://LIVE?{_PASS}",
    f"http://LIVE/gateway#token={_PASS}",
    f"http://LIVE/#{_AT}{_HOST}",
    # an address that cannot be read or found
    f"http://{_AT}LIVE:{_PASS}",
    f"http://{_AT}{_HOST}:99999",
    f"http://{_AT}[::1",
    f"http://{_AT}",
    f"http://{_HOST}.invalid:{_PASS}",
    f"http://{_PASS}",
    _PASS,
    f"http://{'x' * 300}{_PASS}",
    f"http://LIVE/{_PASS}{'x' * 70000}",
    "",
    " ",
    # white space of any kind: text that is cut at a space then shows the rest
    f" http://{_AT}LIVE",
    f"http://{_USER}:my\u00a0{_PASS}@LIVE",
    f"http://{_USER}:my\u3000{_PASS}@LIVE",
    f"http://{_USER}:my\u2028{_PASS}@LIVE",
    f"http://LIVE/my {_PASS}",
    # no scheme: onex puts one in front to compare it, and then cannot read it
    f"{_USER}:[{_PASS}@LIVE",
    f"{_USER}:{_PASS}]@LIVE",
    f"{_USER}:{_PASS}\uff20LIVE",
    f"{_PASS}[abc",
    f"[{_PASS}]",
    f"\u00a0http://{_AT}[LIVE",
    # an international name in its coded form, with a character no name may have
    f"http://xn--{_PASS}-1c8g.invalid:9",
    f"http://xn--{_PASS}",
    # just short enough by itself, too long with the path of a request
    f"http://LIVE/{_PASS}{'x' * 65450}",
    # a byte that is not text, as an old terminal can send it
    f"http://{_USER}:my {_PASS}\udce9@LIVE",
    f"http://LIVE/{_PASS}\udce9",
]

_TYPED_LINES = {
    "closed": f"{_NOT_SHOWN} did not answer: check that address and your internet "
    "connection, then try again.",
    "502": _NOT_SHOWN + _UNCLEAR,
    "quiet": f"{_NOT_SHOWN} stopped answering, but your task may still finish: get it "
    f"later with onex --dev cloud receipt {_RUN_ID} --api-key-file KEY_FILE, and add "
    "the same --base-url.",
}


def _everything_seen(
    tmp_path: Path, address: str, command: str = "delegate"
) -> tuple[str, str]:
    """The error of an ``onex cloud`` command for this address, and all that a person or a
    log gets to see of it."""
    typed = _typed(tmp_path, address)
    limits = ["--timeout", "2", "--poll-interval", "0.5", "--output-dir", "runs"]
    task = ["delegate", _TASK, "--task-type", "summarization", *limits]
    args = {
        "delegate": [*task, *typed],
        "delegate, saved key": [*task, *typed[:2]],
        "delegate, saved address": task,
        "receipt": ["receipt", _RUN_ID, "--output-dir", "runs", *typed],
        "login": ["login", "--api-key-stdin", *typed[:2]],
    }[command]
    screen = CliRunner().invoke(cloud_group, args, input=_KEY)
    assert screen.exit_code == 1, screen.output
    raised = (
        CliRunner()
        .invoke(cloud_group, args, input=_KEY, standalone_mode=False)
        .exception
    )
    line = repr(raised)  # not onex's own error: the launcher logs its text
    if isinstance(raised, click.ClickException):
        line = raised.format_message()
    line = line.replace(shlex.quote(typed[-1]), "KEY_FILE")
    return line, "\n".join([screen.output, _log(tmp_path), line])


@pytest.mark.parametrize(
    ("command", "state"),
    [
        *(("delegate", state) for state in ("closed", "502", "quiet")),
        *(
            (command, state)
            for command in (
                "delegate, saved key",
                "delegate, saved address",
                "receipt",
                "login",
            )
            for state in ("closed", "502")
        ),
    ],
)
def test_cloud_error_lines_plain_no_part_of_a_typed_address_is_written(
    command: str, state: str, tmp_path: Path
) -> None:
    """All addresses in one test, so that one run names every shape that shows."""
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    store = StoreGatewayCredential(onex_home=tmp_path / ".onex")
    store.save_api_key(tenant_slug="team", api_key=_KEY, base_url="http://127.0.0.1:9")
    wrong: list[str] = []
    reached = 0
    with _Gateway(502 if state == "502" else _ACCEPTED, check=502) as gateway:
        url = _closed_port() if state == "closed" else gateway.url
        live = url.removeprefix("http://")
        for odd in _ODD_ADDRESSES:
            address = odd.replace("LIVE", live)
            if command == "delegate, saved address":
                if not odd.strip():
                    continue  # counts as no key: the line asks for one
                store.save_api_key(tenant_slug="team", api_key=_KEY, base_url=address)
            gateway.asked.clear()
            line, seen = _everything_seen(tmp_path, address, command)
            words = (*_PLANTED, live)
            found = [word for word in words if word.lower() in seen.lower()]
            # what is known of the task decides the line, whatever the address looks like
            right = _TYPED_LINES[state if "task" in gateway.asked else "closed"]
            reached += bool(gateway.asked)
            if found or line != right or "onex cloud\n" not in _log(tmp_path):
                wrong.append(f"{odd[:80]!a}: {found or 'another line'}: {line[:160]!a}")
            (tmp_path / ".onex" / "logs" / "onex.log").unlink(missing_ok=True)
    assert not wrong, f"{len(wrong)} of {len(_ODD_ADDRESSES)}:\n" + "\n".join(wrong)
    assert (reached >= 15) is (state != "closed"), reached


#: No port, a full-width @, a bracket that is never closed, and an address that only one
#: of the two readers refuses.
_UNREADABLE = [
    f"http://127.0.0.1:{_PASS}",
    f"http://{_USER}:{_PASS}\uff20127.0.0.1:9",
    f"http://{_AT}[::1",
    f"http://{_USER}:[{_PASS}]@127.0.0.1:9",
]


@pytest.mark.parametrize("address", _UNREADABLE)
@pytest.mark.parametrize("command", ["delegate", "login", "receipt"])
def test_cloud_error_lines_plain_the_launcher_says_and_logs_no_unreadable_address(
    command: str,
    address: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from omnimarket.nodes.node_onex_sign_in_effect import launcher

    typed = _typed(tmp_path, address)
    words = {
        "delegate": ["delegate", _TASK, "--task-type", "summarization", *typed],
        "login": ["login", "--api-key-stdin", *typed[:2]],
        "receipt": ["receipt", _RUN_ID, "--output-dir", "runs", *typed],
    }[command]
    monkeypatch.setattr("sys.stdin", io.StringIO(_KEY))
    with pytest.raises(SystemExit) as ended:
        launcher.main(["cloud", *words])
    assert ended.value.code == 1
    shown = capsys.readouterr()
    assert shown.err.strip().splitlines()[-1] == f"Error: {_TYPED_LINES['closed']}"
    seen = shown.out + shown.err + _log(tmp_path)
    assert not [word for word in (*_PLANTED, "127.0.0.1") if word in seen]


def test_cloud_error_lines_plain_nothing_goes_to_an_address_one_reader_refuses(
    tmp_path: Path,
) -> None:
    """httpx reads this address and would send the task; Python's own reader refuses it."""
    with _Gateway(_ACCEPTED, check=502) as gateway:
        address = gateway.url.replace("//", f"//{_USER}:[{_PASS}]@")
        line, _ = _everything_seen(tmp_path, address)
        assert gateway.asked == []
    assert line == _TYPED_LINES["closed"]


def _saved(address: str) -> object:
    from omnibase_infra.gateway.models.model_gateway_api_key import (
        ModelGatewayApiKeyCredential,
    )

    return ModelGatewayApiKeyCredential(
        tenant_slug="team",
        base_url=f"{address}\udce9",
        api_key=SecretStr(_KEY),
        api_key_ref="saved",
    )


def _while_it_was_handled(address: str) -> object:
    """Python keeps the first error behind the second one."""
    try:
        return httpx.URL(address)
    except httpx.InvalidURL:
        return dict[str, str]()["no address"]


def _several(address: str) -> None:
    """Calls that run side by side end in a group of errors."""
    try:
        httpx.URL(address)
    except httpx.InvalidURL as error:
        raise ExceptionGroup("two calls", [error]) from None


def _planted(seen: str) -> list[str]:
    """A name can be logged in small letters: that counts too."""
    return [word for word in _PLANTED if word.lower() in seen.lower()]


@pytest.mark.parametrize(
    ("read", "kind"),
    [
        (httpx.URL, "InvalidURL"),
        (lambda text: urlsplit(text).port, "ValueError"),
        (lambda _: urlopen(_PASS), "ValueError"),
        (lambda _: urlopen(f"{_USER}:{_PASS}"), "URLError"),
        (_several, "InvalidURL"),
        (_while_it_was_handled, "InvalidURL"),
        (_saved, "ModelGatewayApiKeyCredential: base_url string_unicode"),
    ],
)
def test_cloud_error_lines_plain_the_launchers_log_keeps_only_the_kind(
    read: Callable[[str], object],
    kind: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another command can fail on an address that is saved: its error quotes it too."""
    from omnimarket.nodes.node_onex_sign_in_effect import launcher

    def breaks(_args: list[str]) -> None:
        try:
            read(f"http://127.0.0.1:{_PASS}")
        except Exception as error:
            raise RuntimeError(f"no answer: {error}") from error

    monkeypatch.setattr(launcher, "hand_over", breaks)
    with pytest.raises(SystemExit):
        launcher.main(["doctor"])
    assert "RuntimeError" in _log(tmp_path)
    assert any(line.endswith(kind) for line in _log(tmp_path).splitlines())
    assert not _planted(_log(tmp_path))


#: Commands that read the settings, and some that only show the label at a terminal.
_COMMANDS = [
    ["--version"],
    ["cloud", "status"],
    ["cloud", "logout"],
    ["cloud", "receipt", _RUN_ID],
    ["cloud", "delegate", _TASK, "--task-type", "summarization"],
    ["cloud", "login", "--api-key-stdin", "--base-url", "http://127.0.0.1:9"],
    ["settings"],
    ["doctor"],
    ["models", "list"],
    ["login"],
    ["logout"],
    ["delegate", _TASK],
]


def _seen_by_every_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> dict[str, str]:
    """What the screen and all logs hold after each command, run as at a terminal."""
    from omnimarket.nodes.node_onex_sign_in_effect import launcher

    monkeypatch.setattr(launcher, "_person_reads_stderr", lambda: True)
    monkeypatch.delenv("ONEX_ENV", raising=False)  # the label then reads the settings
    monkeypatch.chdir(tmp_path)
    logs = tmp_path / ".onex" / "logs"
    seen = {}
    for words in _COMMANDS:
        monkeypatch.setattr("sys.stdin", io.StringIO(_KEY))
        with contextlib.suppress(SystemExit):
            launcher.main(words)
        shown = capfd.readouterr()
        kept = [one for one in logs.rglob("*") if one.is_file()]
        text = "".join(one.read_text(errors="replace") for one in kept)
        seen[" ".join(words)] = shown.out + shown.err + text
        for one in kept:
            one.unlink()
    return seen


@pytest.mark.parametrize(
    "damaged",
    [
        f'"https://team:{_PASS}-an-ordinary-long-word@{_HOST}',
        f'"https://team:a {_PASS}@{_HOST}',
        f'"https://team:a/{_PASS}@{_HOST}"\n# caf\udce9',
        f'"https://{_HOST}/{_PASS}"\n# caf\udce9',
        f"https: {_PASS}: {_HOST}",
        f"*{_PASS}",
        f"!{_PASS} {_HOST}",
        f"\t{_PASS}@{_HOST}",
        f"https://{_PASS}\x01@{_HOST}",
        f"[{_PASS}, {_HOST}]",
        f"\n- {_PASS}",
    ],
)
def test_cloud_error_lines_plain_a_damaged_settings_file_is_not_quoted(
    damaged: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    settings = tmp_path / ".onex" / "config.yaml"
    settings.parent.mkdir()
    text = (
        f"gateway:\n  tenant_slug: team\n  api_key_ref: saved\n  base_url: {damaged}\n"
    )
    settings.write_bytes(text.encode(errors="surrogateescape"))
    seen = _seen_by_every_command(tmp_path, monkeypatch, capfd)
    assert not {words: _planted(text) for words, text in seen.items() if _planted(text)}


@pytest.mark.parametrize(
    "entry",
    [
        {"gateway": f"https://team:{_PASS}@{_HOST}"},
        {"gateway": [f"https://team:{_PASS}@{_HOST}"]},
        f"https://team:{_PASS}@{_HOST}",
    ],
    ids=["fields missing", "a list", "not a mapping"],
)
def test_cloud_error_lines_plain_a_damaged_environments_file_is_not_quoted(
    entry: object,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    own = tmp_path / "environments.yaml"
    own.write_text(
        yaml.safe_dump({"default_environment": "dev", "environments": {"dev": entry}})
    )
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(own))
    seen = _seen_by_every_command(tmp_path, monkeypatch, capfd)
    assert not {words: _planted(text) for words, text in seen.items() if _planted(text)}


def test_cloud_error_lines_plain_an_environment_of_its_own_name_gets_no_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """onex has --dev, --staging and --prod only: a command with another one fails."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_sign_in_failure import (
        HandlerSignInFailure,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        load_sign_in_environments,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_failure import (
        ModelSignInFailureRequest,
    )

    with _Gateway(_ACCEPTED, check=502) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        own = tmp_path / "environments.yaml"
        document = yaml.safe_load(own.read_text())
        document["environments"]["mine"] = document["environments"].pop("dev")
        document["default_environment"] = "mine"
        own.write_text(yaml.safe_dump(document))
        monkeypatch.delenv("ONEX_ENV", raising=False)
        later, _ = _everything_seen(tmp_path, gateway.url)
    mine = load_sign_in_environments()[1]["mine"]
    refused = ModelOnexError("no", error_code=EnumCoreErrorCode.AUTHENTICATION_ERROR)
    at_login = HandlerSignInFailure().handle(
        ModelSignInFailureRequest(error=refused, key_for=mine)
    )
    assert "MINE stopped answering" in later
    assert f"get it later with onex cloud receipt {_RUN_ID}" in later
    assert "MINE did not accept" in at_login.line
    assert "run onex login --api-key-stdin" in at_login.line
    assert "run onex cloud login --api-key-stdin" in cloud_receipt._needs_a_key(mine)
    assert cloud_receipt._sign_in_command(mine) == "onex login"
    assert cloud_where_and_flag("mine") == ("MINE", "")
    assert cloud_where_and_flag("staging") == ("STAGING", " --staging")
    assert cloud_where_and_flag("prod") == ("OmniNode", "")


@pytest.mark.parametrize("before_the_host", [_AT, f"{_USER}@"])
def test_cloud_error_lines_plain_a_password_in_the_own_environments_file_is_not_shown(
    before_the_host: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _Gateway(_ACCEPTED, check=502) as listens:
        url = listens.url.replace("//", f"//{before_the_host}")
        _ours(tmp_path, monkeypatch, "dev", url)
        seen = "".join(
            _everything_seen(tmp_path, url, command)[1]
            for command in ("delegate", "delegate, saved address", "receipt", "login")
        )
    assert _NOT_SHOWN in seen
    assert not _planted(seen)


def test_cloud_error_lines_plain_every_place_that_logs_keeps_the_address_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """Every place of the onex log that a command of the cloud lines or the label reaches.
    The name that each one writes under is asked for too: a silent place proves nothing."""
    from omnimarket.cli import cli_cloud
    from omnimarket.nodes.node_onex_sign_in_effect import launcher

    address = f"http://{_USER}:a/{_PASS}@{_HOST}"
    settings = tmp_path / ".onex" / "config.yaml"
    own = tmp_path / "environments.yaml"
    receipt = ["cloud", "receipt", _RUN_ID]

    def saved(more: str = "") -> None:
        text = f'gateway:\n  tenant_slug: team\n  api_key_ref: a\n  base_url: "{address}"\n'
        settings.write_bytes((text + more).encode(errors="surrogateescape"))

    def breaks(*_args: object) -> None:
        raise LookupError(address)

    def unknown_error() -> None:
        monkeypatch.setattr(cli_cloud, "_migrate_once", breaks)

    def not_a_file() -> None:
        settings.unlink()
        settings.mkdir()

    def damaged_environments() -> None:
        own.write_text(f'environments:\n  dev:\n    gateway: "{address}\n')
        monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(own))

    key = _typed(tmp_path, address)[2:]
    places: dict[str, tuple[Callable[[], None], list[str], str]] = {
        "a cloud line": (
            lambda: None,
            [*receipt, "--base-url", address, *key],
            "cloud",
        ),
        "the launcher": (unknown_error, receipt, "LookupError"),
        "the reader of the settings": (
            lambda: saved("# caf\udce9\n"),
            ["--version"],
            "onex sign-in",
        ),
        "the settings cannot be opened": (not_a_file, ["--version"], "onex sign-in"),
        "the doctor": (damaged_environments, ["doctor"], "onex doctor"),
    }
    monkeypatch.setattr(launcher, "_person_reads_stderr", lambda: True)
    monkeypatch.delenv("ONEX_ENV", raising=False)  # the label then reads the settings
    settings.parent.mkdir()
    found = {}
    for place, (prepare, words, name) in places.items():
        if settings.is_dir():
            settings.rmdir()
        saved()
        prepare()
        with contextlib.suppress(SystemExit):
            launcher.main(words)
        capfd.readouterr()  # what the doctor shows is older and not part of this
        kept = _log(tmp_path)
        if name not in kept or _planted(kept):
            found[place] = kept[-400:]
        (tmp_path / ".onex" / "logs" / "onex.log").unlink(missing_ok=True)
    assert not found


def test_cloud_error_lines_plain_an_unknown_error_of_the_gateway_code_has_no_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No list of errors that quote an address is complete. Kind and place are enough."""
    from omnimarket.cli import cli_cloud
    from omnimarket.nodes.node_onex_sign_in_effect import launcher

    def breaks(*_args: object) -> None:
        raise LookupError(f"nobody knows {_PASS}")

    monkeypatch.setattr(cli_cloud, "_migrate_once", breaks)
    with pytest.raises(SystemExit):
        launcher.main(["cloud", "receipt", _RUN_ID])
    assert "LookupError" in _log(tmp_path)
    assert "omnimarket.cli.cli_cloud" in _log(tmp_path)
    assert _PASS not in _log(tmp_path)


def test_cloud_error_lines_plain_the_launchers_log_keeps_every_other_error_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also one that was raised, on purpose without its cause, after an address was read."""
    from omnimarket.nodes.node_onex_sign_in_effect import launcher

    def breaks(_args: list[str]) -> None:
        try:
            httpx.URL(f"http://127.0.0.1:{_PASS}")
        except httpx.InvalidURL:
            raise KeyError("the setting that support looks for") from None

    monkeypatch.setattr(launcher, "hand_over", breaks)
    with pytest.raises(SystemExit):
        launcher.main(["doctor"])
    assert "KeyError: 'the setting that support looks for'" in _log(tmp_path)
    assert "Traceback" in _log(tmp_path)
    assert _PASS not in _log(tmp_path)


def test_cloud_error_lines_plain_only_our_exact_gateway_has_a_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _Gateway(_ACCEPTED, check=502) as gateway:
        _ours(tmp_path, monkeypatch, "staging", gateway.url)
        for same in (gateway.url, f"{gateway.url}/"):
            line, _ = _everything_seen(tmp_path, same)
            assert line == (
                "STAGING stopped answering, but your task may still finish: get it later "
                f"with onex --staging cloud receipt {_RUN_ID} --base-url {gateway.url} "
                "--api-key-file KEY_FILE."
            )
        host = gateway.url.removeprefix("http://")
        for other in (f"http://{_AT}{host}", f"http://{host}/{_PASS}"):
            line, seen = _everything_seen(tmp_path, other)
            assert line == _TYPED_LINES["quiet"].replace("--dev", "--staging")
            assert not [word for word in (*_PLANTED, host) if word in seen]


def test_cloud_error_lines_plain_a_saved_address_is_not_shown_either(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It was typed at onex cloud login; the shown command finds it by itself."""
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    store = StoreGatewayCredential(onex_home=tmp_path / ".onex")
    with _Gateway(_ACCEPTED, check=502) as gateway:
        url = gateway.url.replace("//", f"//{_AT}")
        store.save_api_key(tenant_slug="team", api_key=_KEY, base_url=url)
        said = _said(_send())
    assert said == (
        f"{_NOT_SHOWN} stopped answering, but your task may still finish: get it later "
        f"with onex --dev cloud receipt {_RUN_ID}."
    )
    store.save_api_key(tenant_slug="team", api_key=_KEY, base_url=_UNREADABLE[0])
    assert _said(_send()) == _TYPED_LINES["closed"]
    assert not [word for word in _PLANTED if word in _log(tmp_path)]


def _log(tmp_path: Path) -> str:
    """What onex keeps for support, in the home folder of this test."""
    log = tmp_path / ".onex" / "logs" / "onex.log"
    return log.read_text() if log.exists() else ""


@pytest.mark.parametrize(
    ("how", "cause"),
    [
        ("hang up", "RemoteProtocolError"),
        (502, "ONEX_CORE_205_SERVICE_UNAVAILABLE 502"),
        ("page", "PARSING_ERROR"),
        (_OTHER_JSON, "ModelCloudDelegationReceipt: workflow_id missing"),
    ],
)
def test_cloud_error_lines_plain_the_cause_is_kept_for_support(
    how: object, cause: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The line says nothing of the cause, so the log must: without it nobody can see why.
    What the gateway sent, the task and the key stay out of it."""
    monkeypatch.setenv("HOME", str(tmp_path))
    with _Gateway(502, fetch=how) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        ask = ["receipt", _RUN_ID, "--output-dir", "runs"]
        _said(CliRunner().invoke(cloud_group, ask))
    kept = _log(tmp_path)
    assert cause in kept
    for private in (_KEY, _TASK, _GATEWAY_TEXT):
        assert private not in kept


def test_cloud_error_lines_plain_the_number_is_kept_at_login_too(
    tmp_path: Path,
) -> None:
    with _Gateway(502) as gateway:
        address = gateway.url.replace("//", f"//{_USER}:my {_PASS}@")
        _, seen = _everything_seen(tmp_path, address, "login")
    assert "ONEX_CORE_205_SERVICE_UNAVAILABLE 502" in seen


def test_cloud_error_lines_plain_the_gateways_own_words_are_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They can repeat the task, and half a character in them (an emoji that a proxy cut
    in two) cannot be written: the person then saw a traceback in place of the line."""
    detail = f"{_GATEWAY_TEXT} failed for {_TASK} \ud83d"
    with _Gateway((502, {"detail": detail})) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        assert _said(_send()) == "DEV" + _UNCLEAR
    assert "502" in _log(tmp_path)
    assert _TASK not in _log(tmp_path)
    assert _GATEWAY_TEXT not in _log(tmp_path)


def test_cloud_error_lines_plain_a_key_that_no_header_can_hold_is_not_kept(
    tmp_path: Path,
) -> None:
    """The error of the web client then quotes the whole key."""
    with _Gateway(502) as gateway:
        typed = _typed(tmp_path, gateway.url)
        Path(typed[-1]).write_text("onxk_SYNTHETIC\x01KEY")
        result = _send(*typed)
    assert "SYNTHETIC" not in result.output + _log(tmp_path)


def test_cloud_error_lines_plain_a_log_that_cannot_be_written_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _Gateway(502) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        (tmp_path / ".onex" / "logs").write_text("a file where the folder should be")
        assert _said(_send()) == "DEV" + _UNCLEAR


def test_cloud_error_lines_plain_half_a_character_is_logged_and_stops_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.handlers.cli_failure import log_detail

    log_detail("onex", "cut in the middle \ud83d of it")
    assert "cut in the middle" in _log(tmp_path)
    monkeypatch.setattr(Path, "home", _no_home)
    log_detail("onex", "nowhere to write this")


def _no_home() -> Path:
    raise RuntimeError("Could not determine home directory.")


def test_cloud_error_lines_plain_a_refused_key_names_the_gateway_that_was_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plain onex with ``--base-url`` of dev's gateway: dev refused, prod was never asked."""
    with _Gateway(401) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        monkeypatch.setenv("ONEX_ENV", "")
        said = _said(_send(*_typed(tmp_path, gateway.url)))
    assert said == (
        "DEV did not accept your cloud key: run onex --dev cloud login --api-key-stdin "
        "and paste a new one from https://dev.app.omninode.ai/app/api-keys."
    )


def test_cloud_error_lines_plain_a_gateway_that_cannot_be_reached_in_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No connection was made, so nothing was sent."""

    def slow(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    _ours(tmp_path, monkeypatch, "dev", _closed_port())
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", slow)
    assert _said(_send()) == (
        "DEV did not answer: check your internet connection, then try again."
    )


def test_cloud_error_lines_plain_an_unreadable_environments_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "environments.yaml"
    broken.write_text("environments: [")
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(broken))
    assert _said(_send(*_typed(tmp_path, _closed_port()))) == (
        "OmniNode Cloud did not answer: check your internet connection, then try again."
    )


@pytest.mark.parametrize(
    "how", ["closed", "hang up", "page", _OTHER_JSON, 502, 503, 504, *_CLOUDFLARE]
)
@pytest.mark.parametrize("command", ["login", "receipt"])
def test_cloud_error_lines_plain_login_and_receipt_only_ask(
    command: str, how: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither sends a task, so both may say to try again."""
    ask = {
        "login": ["login", "--api-key-stdin"],
        "receipt": ["receipt", _RUN_ID, "--output-dir", "runs"],
    }[command]
    with _Gateway(502, fetch=how) as gateway:
        gateway.answers["whoami"] = how
        _ours(
            tmp_path,
            monkeypatch,
            "dev",
            _closed_port() if how == "closed" else gateway.url,
        )
        result = CliRunner().invoke(cloud_group, ask, input=_KEY)
    assert _said(result) == (
        "DEV did not answer: check your internet connection, then try again."
    )


@pytest.mark.parametrize("number", _NOT_AN_OUTAGE)
def test_cloud_error_lines_plain_login_a_plain_500_is_not_an_outage(
    number: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _Gateway(502) as gateway:
        gateway.answers["whoami"] = number
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        result = CliRunner().invoke(
            cloud_group, ["login", "--api-key-stdin"], input=_KEY
        )
    assert result.exit_code == 1
    assert str(number) in result.output
    assert "did not answer" not in result.output


@pytest.mark.parametrize("number", _CLOUDFLARE)
def test_cloud_error_lines_plain_the_tui_knows_cloudflares_numbers(
    number: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The onex TUI reads what the onex CLI prints. It said "could not start" for a task
    that may be running."""
    with _Gateway(number) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        assert cloud_failure_line(_send().stderr, "DEV") == "DEV" + _UNCLEAR
        gateway.answers |= {"POST": _ACCEPTED, "status": number}
        said = cloud_failure_line(_send().stderr, "DEV")
    assert said == (
        "DEV stopped answering, but your task may still finish: look for it on your "
        "dashboard before you send it again."
    )


def test_cloud_error_lines_plain_a_number_in_the_gateways_words_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway that answered with a 500 and quotes another one's 522."""
    quoted = "the gateway failed to submit the delegation with 522. answered HTTP 522;"
    with _Gateway((500, {"detail": quoted})) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        result = _send()
    assert result.exit_code == 1
    assert "with 500." in result.output
    assert "no clear answer" not in result.output


@pytest.mark.parametrize("with_a_key", [False, True])
def test_cloud_error_lines_plain_the_second_sentence_is_for_a_person_with_a_key(
    with_a_key: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Amendment 13 C2: who signed in with a key is told why they are asked again."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers import api_key_sign_in

    _saved_key(tmp_path)
    monkeypatch.setattr(
        api_key_sign_in, "api_key_sign_in_present", lambda *_home: with_a_key
    )
    said = _said(_send())
    assert said.startswith(
        "Cloud work needs you to sign in to DEV first: run onex --dev login."
    )
    assert ("An API key sign-in covers delegation with your key" in said) is with_a_key


@pytest.mark.parametrize(("env", "where", "flag"), _NAMES)
@pytest.mark.parametrize("command", ["delegate", "receipt"])
def test_cloud_error_lines_plain_a_machines_credential_is_named_before_the_fix(
    command: str,
    env: str,
    where: str,
    flag: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OMN-18422 AC4 and OMN-27629 AC1: without the reason, a person who did set up this
    computer reads only that it "needs a cloud key"."""
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    page = {
        "dev": "https://dev.app.omninode.ai/app/api-keys",
        "staging": "https://staging.app.omninode.ai/app/api-keys",
        "prod": "https://app.omninode.ai/app/api-keys",
    }[env]
    StoreGatewayCredential(onex_home=tmp_path / ".onex").save(
        tenant_slug="team",
        client_id="team-machine",
        client_secret="made-up",
        token_endpoint="https://auth.example/token",
        base_url="https://gateway.example",
        edge_instance_id="edge-1",
    )
    monkeypatch.setenv("ONEX_ENV", env)
    asked = ["delegate", _TASK] if command == "delegate" else ["receipt", _RUN_ID]
    assert _said(CliRunner().invoke(cloud_group, asked)) == (
        "this computer holds a client-credential pair, not the dashboard API key this "
        f"command presents. {where} needs a cloud key: run onex{flag} cloud login "
        f"--api-key-stdin and paste one from {page}."
    )


@pytest.mark.parametrize("command", ["delegate", "receipt"])
def test_cloud_error_lines_plain_a_key_file_is_checked_before_the_address(
    command: str, tmp_path: Path
) -> None:
    """A key file that others can read is said first, as before, also when the address
    beside it cannot be read; a person would hear of it only on the next try."""
    key = tmp_path / "key"
    key.write_text(_KEY)
    key.chmod(0o644)
    typed = ["--base-url", "http://[not-an-address", "--api-key-file", str(key)]
    asked = [_TASK] if command == "delegate" else [_RUN_ID]
    said = _said(CliRunner().invoke(cloud_group, [command, *asked, *typed]))
    assert said.endswith(f"Fix with: chmod 600 {key}")


# --- Amendment 24 (AC7): a task that has ended, and a damaged saved address ---
#
# Ways it can fail, listed before the code:
# 1. the gateway said that the task ended, and onex says that it may still finish;
# 2. that is right for a task that worked and wrong for one that failed, or for only one of
#    the ways in which a result can stay away;
# 3. the gateway answered a check, but never said that the task ended, or said it of
#    another task, and onex says so;
# 4. a gateway that refuses with words of its own loses them;
# 5. the TUI does not know the sentence and says that the task could not start;
# 6. a typed address is shown, or the hint to add it again is missing or not needed;
# 7. onex cloud status ends in the general error when the saved address holds half a
#    character, also when the environment cannot be read;
# 8. the address is then on the screen or in the log;
# 9. a settings file that cannot be read at all loses its own sentence, which says to correct
#    the file: a new key would not help there, because it is saved in the same file.

_ENDED = "Your task has ended, but "
_NO_RESULT = " did not send its result: "


@pytest.mark.parametrize("status", ["completed", "failed"])
@pytest.mark.parametrize("how", ["silent", "hang up", "page", _OTHER_JSON, 503, 522])
def test_cloud_error_lines_plain_ended_task_whose_result_stays_away(
    how: object, status: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _Gateway(_ACCEPTED, check=_done(status), fetch=how) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        said = _said(_send("--timeout", "5"))
    assert gateway.asked[-1] == "receipt"
    assert said == (
        f"{_ENDED}DEV{_NO_RESULT}get it later with onex --dev cloud receipt {_RUN_ID}."
    )
    in_the_tui = cloud_failure_line(f"Error: {said}", "DEV")
    assert in_the_tui == f"{_ENDED}DEV{_NO_RESULT}look for it on your dashboard."


def test_cloud_error_lines_plain_ended_task_keeps_the_options_that_were_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The address is our own staging gateway: it has a name, and the command shows it."""
    home = str(tmp_path / ".onex")
    with _Gateway(_ACCEPTED, check=_done(), fetch=503) as gateway:
        _ours(tmp_path, monkeypatch, "staging", gateway.url)
        typed = _typed(tmp_path, gateway.url)
        said = _said(_send(*typed, "--onex-home", home))
    assert said == (
        f"{_ENDED}STAGING{_NO_RESULT}get it later with onex --staging cloud receipt "
        f"{_RUN_ID} {shlex.join(typed)} --onex-home {home}."
    )


def test_cloud_error_lines_plain_not_an_ended_task_when_the_gateway_never_said_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It answered one check, the task was still running then, and it stopped after that."""
    with _Gateway(_ACCEPTED, check=[_done("published"), 503]) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        said = _said(_send("--timeout", "30"))
    assert gateway.asked.count("status") == 2
    assert said == (
        "DEV stopped answering, but your task may still finish: get it later with "
        f"onex --dev cloud receipt {_RUN_ID}."
    )


@pytest.mark.parametrize("other", ["workflow_id", "correlation_id"])
def test_cloud_error_lines_plain_not_an_ended_task_when_another_task_ended(
    other: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway mixes up its answers: nothing is known of the task that it took."""
    another = _done() | {other: str(uuid.uuid4())}
    with _Gateway(_ACCEPTED, check=another, fetch=503) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        said = _said(_send("--timeout", "5"))
    assert gateway.asked[-1] == "receipt"
    assert said == (
        "DEV stopped answering, but your task may still finish: get it later with "
        f"onex --dev cloud receipt {_RUN_ID}."
    )


@pytest.mark.parametrize("number", [400, 500])
def test_cloud_error_lines_plain_ended_task_a_refusal_keeps_its_words(
    number: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _Gateway(_ACCEPTED, check=_done(), fetch=number) as gateway:
        _ours(tmp_path, monkeypatch, "dev", gateway.url)
        result = _send()
    assert result.exit_code == 1
    assert f"with {number}" in result.output or f"{number}." in result.output
    assert _ENDED not in result.output


@pytest.mark.parametrize(("env", "flag"), [("prod", ""), ("dev", " --dev")])
@pytest.mark.parametrize("status", ["completed", "failed"])
def test_cloud_error_lines_plain_ended_task_does_not_show_a_typed_address(
    status: str, env: str, flag: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    monkeypatch.setenv("ONEX_ENV", env)
    with _Gateway(_ACCEPTED, check=_done(status), fetch=503) as gateway:
        host = gateway.url.removeprefix("http://")
        address = f"http://{_AT}{host}"
        typed, seen = _everything_seen(tmp_path, address)
        StoreGatewayCredential(onex_home=tmp_path / ".onex").save_api_key(
            tenant_slug="team", api_key=_KEY, base_url=address
        )
        saved, more = _everything_seen(tmp_path, address, "delegate, saved address")
    assert "receipt" in gateway.asked
    line = (
        f"{_ENDED}the gateway at the address you typed (not shown){_NO_RESULT}get it "
        f"later with onex{flag} cloud receipt {_RUN_ID}"
    )
    assert typed == f"{line} --api-key-file KEY_FILE, and add the same --base-url."
    assert saved == f"{line}."  # onex finds a saved address by itself
    assert not [word for word in (*_PLANTED, host) if word in (seen + more).lower()]
    assert not _planted(seen + more)


_KEY_PAGES = {
    "dev": "https://dev.app.omninode.ai/app/api-keys",
    "staging": "https://staging.app.omninode.ai/app/api-keys",
    "prod": "https://app.omninode.ai/app/api-keys",
}
#: Half a character, written as the settings file can hold it: only the check of the
#: address refuses it.
_HALF = f'"https://{_AT}{_HOST}.example\\ud83d"'.encode()
_LOG_IN = (
    "Run 'onex cloud login --base-url <gateway origin> --tenant-slug <slug> "
    "--api-key-stdin' and paste the onxk_ key you created in the dashboard."
)


def _damaged_address(tmp_path: Path, address: bytes) -> None:
    _saved_key(tmp_path)
    settings = tmp_path / ".onex" / "config.yaml"
    whole = settings.read_bytes()
    assert _BASE_URL.encode() in whole
    settings.write_bytes(whole.replace(_BASE_URL.encode(), address))


@pytest.mark.parametrize(("env", "where", "flag"), _NAMES)
def test_cloud_error_lines_plain_damaged_address_status_asks_for_a_key(
    env: str, where: str, flag: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _damaged_address(tmp_path, _HALF)
    monkeypatch.setenv("ONEX_ENV", env)
    result = CliRunner().invoke(cloud_group, ["status"])
    assert _said(result) == (
        f"{where} needs a cloud key: run onex{flag} cloud login --api-key-stdin and "
        f"paste one from {_KEY_PAGES[env]}."
    )
    assert not _planted(result.output + _log(tmp_path))


def test_cloud_error_lines_plain_damaged_address_status_without_an_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _damaged_address(tmp_path, _HALF)
    broken = tmp_path / "environments.yaml"
    broken.write_text("environments: [")
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(broken))
    result = CliRunner().invoke(cloud_group, ["status"])
    assert _said(result) == _LOG_IN
    assert not _planted(result.output + _log(tmp_path))


def test_cloud_error_lines_plain_not_a_damaged_address_no_key_without_an_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No key is saved, and onex has no environment to name: the line of before, which
    says that there is no key, not the one for a damaged address."""
    broken = tmp_path / "environments.yaml"
    broken.write_text("environments: [")
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(broken))
    result = CliRunner().invoke(cloud_group, ["status"])
    assert result.exit_code == 1
    assert "this machine holds no gateway credential" in result.output
    assert _LOG_IN not in result.output


def _status_at_a_terminal(
    flag: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> str:
    """The last line of ``onex cloud status`` as a person starts it: with the flag, at a
    terminal, and with the launcher's log. No part of the address is on the screen or in
    a log."""
    from omnimarket.nodes.node_onex_sign_in_effect import launcher

    monkeypatch.setattr(launcher, "_person_reads_stderr", lambda: True)
    monkeypatch.setenv("ONEX_ENV", "")
    with pytest.raises(SystemExit) as ended:
        launcher.main([*flag.split(), "cloud", "status"])
    assert ended.value.code == 1
    shown = capfd.readouterr()
    logs = (tmp_path / ".onex" / "logs").rglob("*")
    kept = "".join(one.read_text(errors="replace") for one in logs if one.is_file())
    assert not _planted(shown.out + shown.err + kept)
    return shown.err.strip().splitlines()[-1].removeprefix("Error: ")


@pytest.mark.parametrize(("env", "where", "flag"), _NAMES)
def test_cloud_error_lines_plain_damaged_address_through_the_launcher(
    env: str,
    where: str,
    flag: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    _damaged_address(tmp_path, _HALF)
    assert _status_at_a_terminal(flag, tmp_path, monkeypatch, capfd) == (
        f"{where} needs a cloud key: run onex{flag} cloud login --api-key-stdin and "
        f"paste one from {_KEY_PAGES[env]}."
    )


@pytest.mark.parametrize(
    "damage", [b"\xff", b"\x01"], ids=["not text", "a control sign"]
)
def test_cloud_error_lines_plain_not_a_damaged_address_but_a_damaged_file(
    damage: bytes,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    _damaged_address(tmp_path, f"https://{_AT}{_HOST}.example".encode() + damage)
    said = _status_at_a_terminal(" --dev", tmp_path, monkeypatch, capfd)
    assert said.startswith("onex could not read ~/.onex/config.yaml.")
    assert said.endswith("Correct it, or move it aside, then try again.")


def test_cloud_error_lines_plain_not_a_damaged_address_status_is_as_before(
    tmp_path: Path,
) -> None:
    _saved_key(tmp_path)
    result = CliRunner().invoke(cloud_group, ["status"])
    assert result.exit_code == 0
    assert result.output == (
        f"gateway base_url: {_BASE_URL}\n"
        "tenant_slug:      team\n"
        "api_key:          stored by reference (not shown)\n"
    )
