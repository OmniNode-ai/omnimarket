# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The locked omnimemory removes a password from an address with no path (OMN-28274)."""

from __future__ import annotations

import pytest
from omnimemory.adapters.adapter_error_sanitizer import sanitize_error

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("port", ["", ":5432"], ids=["no_port", "port"])
def test_locked_sanitizer_removes_password_when_no_path_follows(port: str) -> None:
    marker = "Zq7invented"
    userinfo = "svc" + ":" + marker
    address = "postgresql" + "://" + userinfo + "@" + "db.invalid" + port

    message = sanitize_error(Exception(f"connect failed for {address}"))

    assert marker not in message
    assert "[REDACTED]" in message
