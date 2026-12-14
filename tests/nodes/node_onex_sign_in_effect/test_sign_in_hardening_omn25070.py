"""OMN-25070: odd replies, tokens and files around the sign-in.

Failure modes, each found by the reviews of 2026-12-01:
  H1  a state with odd characters kills the callback and the browser gets no answer.
  H2  a stray local request ends a sign-in that the real browser would finish.
  H3  a signed ID token with no expiry or no subject is accepted.
  H4  a page of keys that is not an object ends in a traceback.
  H5  an expiry that is not a whole number ends in a traceback.
  H6  a refresh that answers with another person's tokens is kept.
  H7  saving a sign-in rewrites another program's entry.
  H8  the folder that holds the tokens can be listed by other users.
  H9  a code whose times cannot be used ends in a traceback.
  H10 text from the sign-in server drives the terminal, or opens a non-web address.

And the four listed as open defects on #7229, 2026-12-02:
  H11 a credentials file others can read is signed out locally, never at the server.
  H12 a broken environments file prints a raw parser or validation dump.
  H13 a proxy page in place of the realm's keys signs the person out.
  H14 a refresh that sends no new refresh token signs the person out.
"""

from __future__ import annotations

import json
import stat
import time
import urllib.parse
from pathlib import Path

import click
import httpx
import jwt
import pytest
from click.testing import CliRunner, Result

from omnimarket.nodes.node_onex_sign_in_effect import cli as cli_sign_in
from omnimarket.nodes.node_onex_sign_in_effect.cli import login_command
from tests.nodes.node_onex_sign_in_effect import test_sign_in_omn25070 as base
from tests.nodes.node_onex_sign_in_effect.fake_sign_in_realm import FakeRealm

pytestmark = pytest.mark.unit

home = base.home
realm = base.realm


def _login(timeout: str = "10") -> Result:
    return CliRunner().invoke(login_command, ["--timeout", timeout])


def _refused(home: Path, said: str) -> None:
    result = _login()
    assert result.exit_code != 0
    assert "Traceback" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert said in result.output, result.output
    assert not (home / ".onex" / "credentials.json").exists()


@pytest.mark.parametrize("stray", ["state=%C3%A9&code=x", "state=no", "code=x", ""])
def test_h1_h2_a_stray_request_is_answered_and_the_sign_in_still_finishes(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch, stray: str
) -> None:
    _, opener = realm.browser()
    strays: list[int] = []

    def open_browser(url: str) -> bool:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        strays.append(
            httpx.get(f"{query['redirect_uri']}?{stray}", timeout=5).status_code
        )
        return bool(opener(url))

    monkeypatch.setattr(cli_sign_in.webbrowser, "open", open_browser)
    result = _login()
    assert strays == [400]
    assert result.exit_code == 0, result.output
    assert base._store(home).load("dev") is not None


def _claims(realm: FakeRealm, drop: str = "", **change: object) -> None:
    real = type(realm)._tokens

    def tokens(*, nonce: str | None) -> dict[str, object]:
        out = real(realm, nonce=nonce)
        for name in ("id_token", "access_token"):
            if name == "access_token" and "sub" not in change:
                continue
            found = jwt.decode(str(out[name]), options={"verify_signature": False})
            found.update(change)
            found.pop(drop, None)
            out[name] = jwt.encode(
                found, realm._key, algorithm="RS256", headers={"kid": "test-key"}
            )
        return out

    vars(realm)["_tokens"] = tokens


@pytest.mark.parametrize("missing", ["exp", "sub"])
def test_h3_an_id_token_without_it_is_refused(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    _claims(realm, drop=missing)
    base._browser(monkeypatch, realm)
    _refused(home, "did not verify")


@pytest.mark.parametrize("page", [[], "x", 7, {"keys": 3}, {"keys": [7]}])
def test_h4_a_page_of_keys_that_is_not_one_is_refused(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch, page: object
) -> None:
    vars(realm)["_jwks"] = page
    base._browser(monkeypatch, realm)
    _refused(home, "did not verify")


def test_h4_an_empty_page_of_keys_cannot_verify_the_id_token(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No body at all is no answer, as a proxy page is (H13): nothing is stored.
    vars(realm)["_jwks"] = None
    base._browser(monkeypatch, realm)
    _refused(home, "did not answer as a sign-in server")


@pytest.mark.parametrize(
    "sent", ["300.5", 300.5, "soon", None, [1], -5, 10**400, "1e999", "nan", True]
)
def test_h5_an_odd_expiry_still_signs_in(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch, sent: object
) -> None:
    real = type(realm)._tokens

    def tokens(*, nonce: str | None) -> dict[str, object]:
        return {**real(realm, nonce=nonce), "expires_in": sent}

    vars(realm)["_tokens"] = tokens
    base._browser(monkeypatch, realm)
    result = _login()
    assert result.exit_code == 0, result.output
    assert base._store(home).load("dev") is not None


@pytest.mark.parametrize("id_token", [True, False])
def test_h6_a_refresh_for_another_person_is_refused_and_not_kept(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch, id_token: bool
) -> None:
    realm.expires_in = 1
    base._signed_in(monkeypatch, realm, home)
    _claims(realm, sub="person-2")
    if not id_token:
        other = vars(realm)["_tokens"]

        def tokens(*, nonce: str | None) -> dict[str, object]:
            out = other(nonce=nonce)
            del out["id_token"]
            return dict(out)

        vars(realm)["_tokens"] = tokens
    with pytest.raises(Exception, match="another account"):
        cli_sign_in.signed_in_session()
    # Signed out, as after any refused refresh, and nothing of theirs is kept.
    stored = json.loads((home / ".onex" / "credentials.json").read_text())
    assert "sign-in-dev-access-token" not in stored
    assert "refresh-token-2" not in stored.values()


def test_h6_control_the_same_person_is_refreshed(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    realm.expires_in = 1
    base._signed_in(monkeypatch, realm, home)
    cli_sign_in.signed_in_session()
    assert realm.calls["refresh_token"] == 1


def test_h7_another_programs_entry_is_kept_as_it_was(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = home / ".onex" / "credentials.json"
    path.parent.mkdir()
    others = {"nested": {"a": [1, None]}, "number": 7, "flag": True, "text": "t"}
    path.write_text(json.dumps(others))
    path.chmod(0o600)
    base._signed_in(monkeypatch, realm, home)
    after = json.loads(path.read_text())
    assert {key: after.get(key) for key in others} == others


def test_h8_a_folder_made_by_the_sign_in_is_the_persons_alone(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    base._signed_in(monkeypatch, realm, home)
    assert stat.S_IMODE((home / ".onex").stat().st_mode) == 0o700


def test_h2_only_the_first_right_answer_counts(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: accepting a later answer must not mean accepting a second one."""
    _, opener = realm.browser(blocks=True)
    codes: list[int] = []

    def open_browser(url: str) -> bool:
        assert opener(url)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        again = urllib.parse.urlencode({"state": query["state"], "code": "auth-code-1"})
        codes.append(httpx.get(f"{query['redirect_uri']}?{again}").status_code)
        return True

    monkeypatch.setattr(cli_sign_in.webbrowser, "open", open_browser)
    assert _login().exit_code == 0
    assert codes == [400]
    assert realm.calls["authorization_code"] == 1


_OSC = "\x1b]0;PWNED\x07"


def _device(monkeypatch: pytest.MonkeyPatch, **change: object) -> list[float]:
    """The realm's code answer with ``change`` made to it; the waits asked for."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers import (
        handler_onex_sign_in as handler,
    )

    real = handler.HandlerOnexSignIn._device_from
    slept: list[float] = []

    def changed(
        self: handler.HandlerOnexSignIn, body: dict[str, object], verifier: str
    ) -> handler.DeviceSignIn:
        return real(self, {**body, **change}, verifier)

    monkeypatch.setattr(handler.HandlerOnexSignIn, "_device_from", changed)
    monkeypatch.setattr(handler.time, "sleep", slept.append)
    return slept


def _by_code() -> Result:
    result = CliRunner().invoke(login_command, ["--no-browser"])
    assert result.exception is None or isinstance(result.exception, SystemExit)
    return result


@pytest.mark.parametrize("sent", [10**12, 10**30, 10**400, "1e999", None, "x"])
def test_h9_a_code_whose_expiry_cannot_be_used_is_refused(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch, sent: object
) -> None:
    _device(monkeypatch, expires_in=sent)
    result = _by_code()
    assert result.exit_code != 0
    assert "sent no usable code" in result.output, result.output


@pytest.mark.parametrize("sent", [-5, -1, 10**30, 86400])
def test_h9_an_odd_polling_wait_is_bounded(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch, sent: int
) -> None:
    realm.device_answers = ["authorization_pending"]
    slept = _device(monkeypatch, interval=sent)
    result = _by_code()
    assert result.exit_code == 0, result.output
    assert slept
    assert all(1 <= wait <= 60 for wait in slept)


@pytest.mark.parametrize(
    "field", ["verification_uri", "verification_uri_complete", "user_code"]
)
def test_h10_text_of_a_code_cannot_drive_the_terminal(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    _device(monkeypatch, **{field: f"https://x.test/{_OSC}a"})
    result = _by_code()
    assert "\x1b" not in result.output
    assert "\x07" not in result.output


@pytest.mark.parametrize("address", ["file:///etc/passwd", "javascript:x", "ssh://h"])
@pytest.mark.parametrize("field", ["verification_uri", "verification_uri_complete"])
def test_h10_only_a_web_address_is_shown_or_opened(
    home: Path,
    realm: FakeRealm,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    address: str,
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(cli_sign_in.webbrowser, "open", opened.append)
    _device(monkeypatch, **{field: address})
    result = CliRunner().invoke(login_command, ["--code"])
    assert result.exit_code != 0
    assert opened == []
    assert address not in result.output


def test_h10_an_email_cannot_drive_the_terminal(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _claims(realm, email=f"a{_OSC}b@example.test")
    base._browser(monkeypatch, realm)
    result = _login()
    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output
    assert "\x07" not in result.output


def test_h10_a_browser_error_cannot_drive_the_terminal(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    def open_browser(url: str) -> bool:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        httpx.get(
            query["redirect_uri"],
            params={"state": query["state"], "error": f"no{_OSC}"},
            timeout=5,
        )
        return True

    monkeypatch.setattr(cli_sign_in.webbrowser, "open", open_browser)
    result = _login()
    assert result.exit_code != 0
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 4): the plain cancel words.
    assert "The sign-in was cancelled." in result.output
    assert "\x1b" not in result.output
    assert "\x07" not in result.output


# -- the four open defects listed on #7229 (2026-12-02) ----------------------

_PAGE = "<html><body>Sign in to the Wi-Fi to continue</body></html>"


def _tokens_left(home: Path) -> set[str]:
    path = home / ".onex" / "credentials.json"
    stored = json.loads(path.read_text()) if path.exists() else {}
    return {key for key in stored if key.startswith("sign-in-")}


@pytest.mark.parametrize(
    "args", [[], ["--environment", "staging"]], ids=["logout", "switch"]
)
def test_h11_a_loose_credentials_file_is_signed_out_locally(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    base._signed_in(monkeypatch, realm, home)
    path = home / ".onex" / "credentials.json"
    assert _tokens_left(home)
    path.chmod(0o644)
    command = cli_sign_in.settings_command if args else cli_sign_in.logout_command
    result = CliRunner().invoke(command, args)
    assert result.exit_code == 0, result.output
    if args:
        assert "Not signed in" in result.output
        assert "staging" in result.output
        assert base._store(home).chosen_environment() == "staging"
    else:
        assert "Signed out of dev on this machine." in result.output
        assert "server-side sign-out could not be confirmed" in result.output
    assert realm.calls.get("revoke", 0) == 0
    assert base._store(home).load("dev") is None


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("environments: [\n", "is not valid YAML"),
        (
            "environments:\n  dev: 3\ndefault_environment: dev\n",
            "has an environment entry onex cannot read",
        ),
        (
            "environments:\n  dev:\n    issuer: 7\ndefault_environment: dev\n",
            "validation errors for ModelSignInEnvironment",
        ),
    ],
)
def test_h12_a_broken_environments_file_gives_the_reference_diagnostic(
    home: Path, text: str, said: str
) -> None:
    (home / "environments.yaml").write_text(text)
    result = CliRunner().invoke(cli_sign_in.settings_command, [])
    assert result.exit_code != 0
    assert said in result.output, result.output
    assert str(home / "environments.yaml") in result.output


@pytest.mark.parametrize(
    ("value", "said"),
    [
        ("synthetic-private-value", "client_secret"),
        ('"synthetic-private-value', "is not valid YAML"),
    ],
    ids=["extra-field", "malformed-yaml"],
)
def test_h12_environment_error_does_not_show_a_client_secret(
    home: Path, value: str, said: str
) -> None:
    path = home / "environments.yaml"
    path.write_text(
        "environments:\n" + _GOOD_DEV + f"    client_secret: {value}\n"
        "default_environment: dev\n"
    )

    result = CliRunner().invoke(cli_sign_in.settings_command, [])

    assert result.exit_code == 1
    assert "synthetic-private-value" not in result.output
    assert said in result.output
    assert str(path) in result.output


def _proxy_at(monkeypatch: pytest.MonkeyPatch, realm: FakeRealm, ending: str) -> None:
    real = realm._handle

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(ending):
            return httpx.Response(
                200, text=_PAGE, headers={"Content-Type": "text/html"}
            )
        return real(request)

    monkeypatch.setattr(
        cli_sign_in,
        "_http",
        lambda: httpx.Client(transport=httpx.MockTransport(handle)),
    )


def test_h13_a_proxy_page_for_the_keys_preserves_the_session(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    realm.expires_in = 1
    base._signed_in(monkeypatch, realm, home)
    original = base._store(home).load("dev")
    assert original is not None
    time.sleep(1.2)
    _proxy_at(monkeypatch, realm, "/certs")
    with pytest.raises(
        click.ClickException, match="did not answer as a sign-in server"
    ):
        cli_sign_in.signed_in_session()
    assert base._store(home).load("dev") == original


def test_h13_control_a_proxy_page_at_sign_in_stores_nothing(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _proxy_at(monkeypatch, realm, "/certs")
    base._browser(monkeypatch, realm)
    _refused(home, "did not answer as a sign-in server")


@pytest.mark.parametrize("id_token", [True, False])
def test_h14_a_refresh_with_no_new_refresh_token_keeps_the_old_one(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch, id_token: bool
) -> None:
    realm.expires_in = 1
    base._signed_in(monkeypatch, realm, home)
    first = base._store(home).load("dev")
    assert first is not None
    real = type(realm)._tokens

    def tokens(*, nonce: str | None) -> dict[str, object]:
        out = dict(real(realm, nonce=nonce))
        out.pop("refresh_token")
        if not id_token:
            out.pop("id_token")
        return out

    vars(realm)["_tokens"] = tokens
    time.sleep(1.2)
    _, refreshed = cli_sign_in.signed_in_session()
    assert realm.calls["refresh_token"] == 1
    assert refreshed.refresh_token == first.refresh_token
    assert refreshed.access_token != first.access_token
    assert base._store(home).load("dev") == refreshed


_GOOD_DEV = (
    "  dev:\n    issuer: https://sign-in.test/realms/omninode\n    client_id: onex-cli\n"
    "    dashboard: https://dashboard.dev.test\n    gateway: https://gateway.dev.test\n"
)


@pytest.mark.parametrize(
    ("content", "said"),
    [
        (
            b"environments:\n  dev:\n    yes: x\ndefault_environment: dev\n",
            "keywords must be strings",
        ),
        (
            b"environments:\n  dev:\n    1: x\ndefault_environment: dev\n",
            "keywords must be strings",
        ),
        (b"\xff\xfe\x00environments: {}\n", "is not UTF-8 text"),
        (
            ("environments:\n" + _GOOD_DEV + "default_environment: [dev]\n").encode(),
            "default_environment",
        ),
    ],
    ids=["yes-key", "number-key", "not-utf8", "list-default"],
)
def test_h12_odd_keys_bytes_and_defaults_are_named_too(
    home: Path,
    realm: FakeRealm,
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
    said: str,
) -> None:
    (home / "environments.yaml").write_bytes(content)
    result = CliRunner().invoke(cli_sign_in.settings_command, [])
    assert result.exit_code != 0
    assert result.exception is None or isinstance(result.exception, SystemExit), (
        result.exception
    )
    assert said in result.output, result.output
    assert str(home / "environments.yaml") in result.output
    # The account line the app shows reads the same file and must not crash.
    assert cli_sign_in.signed_in_account() is None
