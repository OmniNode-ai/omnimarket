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
"""

from __future__ import annotations

import json
import stat
import urllib.parse
from pathlib import Path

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


@pytest.mark.parametrize("page", [[], "x", None, 7, {"keys": 3}, {"keys": [7]}])
def test_h4_a_page_of_keys_that_is_not_one_is_refused(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch, page: object
) -> None:
    vars(realm)["_jwks"] = page
    base._browser(monkeypatch, realm)
    _refused(home, "did not verify")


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
    assert "cancelled in the browser" in result.output
    assert "\x1b" not in result.output
    assert "\x07" not in result.output
