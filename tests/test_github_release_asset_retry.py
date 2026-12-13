# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Public asset reads recover from gateway failures and retain refusal bounds."""

from __future__ import annotations

import io
import urllib.error
import urllib.parse
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from omnimarket import github_api
from omnimarket.models.model_release_asset_retry_policy import (
    load_release_asset_retry_policy,
)

_POLICY = load_release_asset_retry_policy()

pytestmark = pytest.mark.unit

_URL = "https://github.com/OmniNode-ai/omnidash/releases/download/v1.1.11/bundle.tar.gz"


def _http_error(status: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(_URL, status, "asset refused", Message(), None)


@pytest.mark.parametrize("status", [502, 503, 504, 618])
@pytest.mark.parametrize("failures", [1, 2])
def test_gateway_failure_recovers_before_writing_asset(
    status: int, failures: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_url = Mock(
        side_effect=[
            *(_http_error(status) for _ in range(failures)),
            io.BytesIO(b"verified later"),
        ]
    )
    monkeypatch.setattr("omnimarket.github_api.urllib.request.urlopen", open_url)
    sleep = Mock()
    monkeypatch.setattr("omnimarket.github_api.time.sleep", sleep)
    destination = tmp_path / "cache" / "bundle.tar.gz"

    github_api.download_release_asset(_URL, destination)

    assert destination.read_bytes() == b"verified later"
    assert open_url.call_count == failures + 1
    assert sleep.call_args_list == [call(d) for d in _POLICY.delays_seconds[:failures]]
    for request_call in open_url.call_args_list:
        assert request_call.args[0].get_method() == "GET"
        assert request_call.args[0].full_url == _URL
        assert request_call.kwargs == {"timeout": 30.0}


@pytest.mark.parametrize("status", [502, 503, 504, 618])
def test_persistent_gateway_failure_stops_after_the_declared_attempts(
    status: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = _http_error(status)
    open_url = Mock(side_effect=error)
    monkeypatch.setattr("omnimarket.github_api.urllib.request.urlopen", open_url)
    sleep = Mock()
    monkeypatch.setattr("omnimarket.github_api.time.sleep", sleep)
    destination = tmp_path / "bundle.tar.gz"

    with pytest.raises(github_api.GitHubApiError) as refused:
        github_api.download_release_asset(_URL, destination)

    assert refused.value.status_code == status
    assert refused.value.__cause__ is error
    assert open_url.call_count == _POLICY.attempts
    assert sleep.call_args_list == [call(d) for d in _POLICY.delays_seconds]
    assert not destination.exists()


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 501])
def test_other_http_failures_are_not_retried(
    status: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_url = Mock(side_effect=_http_error(status))
    monkeypatch.setattr("omnimarket.github_api.urllib.request.urlopen", open_url)

    with pytest.raises(github_api.GitHubApiError) as refused:
        github_api.download_release_asset(_URL, tmp_path / "bundle.tar.gz")

    assert refused.value.status_code == status
    assert open_url.call_count == 1


def test_network_errors_are_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_url = Mock(side_effect=urllib.error.URLError("connection refused"))
    monkeypatch.setattr("omnimarket.github_api.urllib.request.urlopen", open_url)

    with pytest.raises(github_api.GitHubApiError, match="connection refused"):
        github_api.download_release_asset(_URL, tmp_path / "bundle.tar.gz")

    assert open_url.call_count == 1


def test_non_https_url_is_refused_before_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_url = Mock()
    monkeypatch.setattr("omnimarket.github_api.urllib.request.urlopen", open_url)

    with pytest.raises(github_api.GitHubApiError, match="non-https"):
        github_api.download_release_asset(
            "http://example.com/asset", tmp_path / "asset"
        )

    open_url.assert_not_called()


def test_local_write_failure_does_not_download_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_url = Mock(return_value=io.BytesIO(b"asset"))
    monkeypatch.setattr("omnimarket.github_api.urllib.request.urlopen", open_url)
    write_bytes = Mock(side_effect=OSError("disk full"))
    monkeypatch.setattr(Path, "write_bytes", write_bytes)

    with pytest.raises(github_api.GitHubApiError, match="disk full"):
        github_api.download_release_asset(_URL, tmp_path / "asset")

    assert open_url.call_count == 1
    assert write_bytes.call_args_list == [call(b"asset")]


def test_jwt_expiry_recovers_with_a_fresh_public_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"{_URL}?download=1"
    expired_body = io.BytesIO()
    expiry = urllib.error.HTTPError(
        "https://example.com/expired-release-asset",
        618,
        "jwt:expired",
        Message(),
        expired_body,
    )
    open_url = Mock(side_effect=[expiry, io.BytesIO(b"release bytes")])
    monkeypatch.setattr("omnimarket.github_api.urllib.request.urlopen", open_url)
    sleep = Mock()
    monkeypatch.setattr("omnimarket.github_api.time.sleep", sleep)
    destination = tmp_path / "bundle.tar.gz"

    github_api.download_release_asset(url, destination)

    assert destination.read_bytes() == b"release bytes"
    assert open_url.call_count == 2
    sleep.assert_not_called()
    first_request = open_url.call_args_list[0].args[0]
    second_request = open_url.call_args_list[1].args[0]
    assert first_request.full_url == url
    original = urllib.parse.urlsplit(first_request.full_url)
    refreshed = urllib.parse.urlsplit(second_request.full_url)
    assert refreshed._replace(query=original.query) == original
    query = urllib.parse.parse_qsl(refreshed.query)
    assert query[0] == ("download", "1")
    assert len(query) == 2
    assert first_request.get_header("Authorization") is None
    assert second_request.get_header("Authorization") is None
    assert expired_body.closed


def test_persistent_jwt_expiry_stops_after_one_refresh_and_the_declared_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expiries = [
        urllib.error.HTTPError(
            f"https://example.com/expired-release-asset-{i}",
            618,
            "jwt:expired",
            Message(),
            io.BytesIO(),
        )
        for i in range(_POLICY.attempts + 1)
    ]
    open_url = Mock(side_effect=expiries)
    monkeypatch.setattr("omnimarket.github_api.urllib.request.urlopen", open_url)
    sleep = Mock()
    monkeypatch.setattr("omnimarket.github_api.time.sleep", sleep)
    destination = tmp_path / "bundle.tar.gz"
    destination.write_bytes(b"existing")

    with pytest.raises(github_api.GitHubApiError) as refused:
        github_api.download_release_asset(_URL, destination)

    assert refused.value.status_code == 618
    assert refused.value.__cause__ is expiries[-1]
    assert open_url.call_count == _POLICY.attempts + 1
    assert sleep.call_args_list == [call(d) for d in _POLICY.delays_seconds]
    assert destination.read_bytes() == b"existing"
