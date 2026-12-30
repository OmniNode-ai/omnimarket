# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed transport/auth failure for GitHub API calls (OMN-23854).

Held here so callers can distinguish a transport failure from an empty
result (repo has no open PRs) without importing the node's protocol module.
"""

from __future__ import annotations

from collections.abc import Mapping


class GitHubTransportError(Exception):
    """Raised when a GitHub API call fails due to a transport or auth error.

    Distinct from an empty result (repo has no open PRs), so callers can
    abort rather than silently treating an outage as an empty list.
    """


class GitHubNotFoundError(GitHubTransportError):
    """GitHub answered HTTP 404: the read's subject does not exist (OMN-27042).

    A subclass, so a caller that treats every failed read alike still catches it; the
    gateway handler turns it into a typed ``not_found`` result instead of a fault.
    """

    def __init__(self, message: str, *, http_status: int = 404) -> None:
        super().__init__(message)
        self.http_status = http_status


class GitHubRateLimitedError(GitHubTransportError):
    """GitHub refused for quota: HTTP 429, or 403 with no calls remaining (OMN-26674).

    A subclass, so a caller that treats every failed read alike still catches it; the
    gateway handler turns it into a typed ``rate_limited`` result instead of a fault.
    """

    def __init__(
        self,
        message: str,
        *,
        http_status: int,
        retry_after_seconds: int | None = None,
        remaining: int | None = None,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.retry_after_seconds = retry_after_seconds
        self.remaining = remaining


def _header_int(headers: Mapping[str, str], name: str) -> int | None:
    for key, value in headers.items():
        if key.lower() == name:
            try:
                return int(value.strip())
            except ValueError:
                return None
    return None


def refusal_error(
    status: int, headers: Mapping[str, str], message: str
) -> GitHubTransportError:
    """The typed error for a non-2xx answer: 404 not found, a quota refusal, or a fault.

    HTTP 429 is a quota refusal; so is 403 carrying ``x-ratelimit-remaining: 0`` or a
    ``retry-after`` header. A plain 403 and every 5xx stay a transport fault.
    """
    if status == 404:
        return GitHubNotFoundError(message)
    retry_after = _header_int(headers, "retry-after")
    remaining = _header_int(headers, "x-ratelimit-remaining")
    if status == 429 or (status == 403 and (remaining == 0 or retry_after is not None)):
        return GitHubRateLimitedError(
            message,
            http_status=status,
            retry_after_seconds=retry_after,
            remaining=remaining,
        )
    return GitHubTransportError(message)


__all__ = [
    "GitHubNotFoundError",
    "GitHubRateLimitedError",
    "GitHubTransportError",
    "refusal_error",
]
