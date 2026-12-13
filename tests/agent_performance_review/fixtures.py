# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Synthetic requests for the native review models and their callers."""

import sys
from collections.abc import Callable


def macos_only[Test: Callable[..., object]](test: Test) -> Test:
    """Exclude Seatbelt tests from pytest collection on other platforms."""
    test.__dict__["__test__"] = sys.platform == "darwin"
    return test


def start_body() -> dict[str, object]:
    return {
        "request_id": "request-1",
        "title": "Edit the report",
        "goal": "Make the report readable",
        "category": "writing",
        "success_criteria": ["Use plain language"],
    }


def finish_body() -> dict[str, object]:
    return {"task_id": "task-1", "event_id": "finish-1", "result": "Edited the report"}


def rating_rows() -> dict[str, int]:
    return {"run_overall": 5, "quality": 4, "speed": 3, "resource_efficiency": 1}


def submission_body() -> dict[str, object]:
    return {
        "goal_met": "yes",
        "failure_reasons": [],
        "ratings": rating_rows(),
        "revision": 1,
    }


def form_settings() -> dict[str, object]:
    return {
        "bind_host": "127.0.0.1",
        "port": 8910,
        "startup_timeout_s": 10,
        "probe_timeout_s": 3,
        "read_timeout_s": 20,
        "max_body_bytes": 8192,
    }
