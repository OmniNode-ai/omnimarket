# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A headless browser for the Keycloak sign-in pages (OMN-25070 end-to-end tests).

It does what a person does in a browser, over HTTP with a cookie jar: it opens
the address, fills Keycloak's own login form, accepts the consent page if one
is shown, and follows the redirect back to the CLI's loopback callback. Nothing
about Keycloak is stubbed: the pages, the session cookie, the PKCE check and
the redirect validation are Keycloak's.

Two uses:

* ``python keycloak_form_browser.py <url> &`` as ``$BROWSER``: Python's
  ``webbrowser.open`` runs it in the background for ``onex login``'s browser
  flow. The account comes from ``ONEX_E2E_USERNAME`` and ``ONEX_E2E_PASSWORD``.
* :func:`approve` from the test process, for the code flow's verification page.
"""

from __future__ import annotations

import html
import os
import re
import sys
import urllib.parse

import httpx

_FORM = re.compile(r"<form[^>]*\baction=\"([^\"]+)\"[^>]*>(.*?)</form>", re.S | re.I)
_INPUT = re.compile(r"<input[^>]*>", re.I)
_ATTR = re.compile(r"(\w[\w-]*)=\"([^\"]*)\"")


def _forms(page: str) -> list[tuple[str, dict[str, str], str]]:
    found = []
    for action, body in _FORM.findall(page):
        fields: dict[str, str] = {}
        for tag in _INPUT.findall(body):
            attrs = dict(_ATTR.findall(tag))
            if "name" in attrs and attrs.get("type") != "submit":
                fields[attrs["name"]] = html.unescape(attrs.get("value", ""))
        found.append((html.unescape(action), fields, body))
    return found


def _step(
    client: _Browser, response: httpx.Response, username: str, password: str
) -> httpx.Response | None:
    """Submit the next form on a Keycloak page, or None when there is none."""
    for action, fields, body in _forms(response.text):
        # Keycloak's consent form posts to a path, not a full address.
        action = urllib.parse.urljoin(str(response.url), action)
        if 'name="username"' in body and 'name="password"' in body:
            fields.update({"username": username, "password": password})
            return client.post(action, data=fields)
        if 'name="accept"' in body:
            fields["accept"] = "Yes"
            return client.post(action, data=fields)
        if 'name="device_user_code"' in body:
            return client.post(action, data=fields)
    return None


class _Browser:
    """Keeps every cookie Keycloak sets, Secure ones included.

    Keycloak marks its session cookies Secure; a browser still sends them to
    http://127.0.0.1 (a secure context), httpx's jar does not. So the jar here
    is a plain name-to-value map sent on every request, as a browser would.
    """

    def __init__(self) -> None:
        self._client = httpx.Client(follow_redirects=False, timeout=15.0)
        self.jar: dict[str, str] = {}

    def __enter__(self) -> _Browser:
        return self

    def __exit__(self, *exc: object) -> None:
        self._client.close()

    def get(self, url: str) -> httpx.Response:
        return self._send("GET", url, None)

    def post(self, url: str, data: dict[str, str]) -> httpx.Response:
        return self._send("POST", url, data)

    def _send(
        self, method: str, url: str, data: dict[str, str] | None
    ) -> httpx.Response:
        headers = (
            {"Cookie": "; ".join(f"{k}={v}" for k, v in self.jar.items())}
            if self.jar
            else {}
        )
        response = self._client.request(method, url, data=data, headers=headers)
        for header in response.headers.get_list("set-cookie"):
            name, _, rest = header.partition("=")
            value = rest.split(";", 1)[0]
            if value:
                self.jar[name.strip()] = value
            else:
                self.jar.pop(name.strip(), None)
        return response


def _is_callback(url: str) -> bool:
    """The CLI's loopback callback; Keycloak may itself be on 127.0.0.1 in tests."""
    parts = urllib.parse.urlsplit(url)
    return parts.hostname == "127.0.0.1" and parts.path == "/callback"


def _walk(
    url: str, username: str, password: str, *, loopback_ok: bool
) -> httpx.Response:
    with _Browser() as client:
        response = client.get(url)
        for _ in range(12):
            if _is_callback(str(response.url)):
                return response
            location = response.headers.get("location")
            if response.is_redirect and location:
                target = urllib.parse.urljoin(str(response.url), location)
                if _is_callback(target) and not loopback_ok:
                    raise SystemExit(f"unexpected loopback redirect: {target}")
                response = client.get(target)
                continue
            if _is_callback(str(response.url)):
                return response
            following = _step(client, response, username, password)
            if following is None:
                return response
            response = following
        raise SystemExit("the sign-in pages did not finish in 12 steps")


def approve(url: str, username: str, password: str) -> str:
    """Approve a code sign-in at its verification address; return the final page text."""
    return _walk(url, username, password, loopback_ok=False).text


def main() -> int:
    url = sys.argv[1]
    final = _walk(
        url,
        os.environ["ONEX_E2E_USERNAME"],
        os.environ["ONEX_E2E_PASSWORD"],
        loopback_ok=True,
    )
    record = os.environ.get("ONEX_E2E_CALLBACK_LOG")
    if record:
        with open(record, "w", encoding="utf-8") as log:
            log.write(f"{final.status_code} {final.headers.get('location', '')}")
    return 0 if final.status_code in (200, 303) else 1


if __name__ == "__main__":
    sys.exit(main())
