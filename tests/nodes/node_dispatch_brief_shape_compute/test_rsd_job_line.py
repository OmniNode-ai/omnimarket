# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The `rsd-job:` line of a code job's order: every named refusal, the short forms and the repair of a live fault."""

from __future__ import annotations

import importlib

import pytest
import yaml

from omnimarket.nodes.node_dispatch_brief_shape_compute import (
    NodeDispatchBriefShapeCompute,
)
from omnimarket.nodes.node_dispatch_brief_shape_compute.handlers.handler_rsd_job_line import (
    HandlerRsdJobLine,
)
from omnimarket.nodes.node_dispatch_brief_shape_compute.models.model_rsd_job_line import (
    ModelRsdJobLineRequest,
    ModelRsdJobLineResult,
)

pytestmark = pytest.mark.unit

HANDLER = HandlerRsdJobLine()
VALID = "rsd-job: kind=decision ticket=OMN-123 contract=contracts/OMN-123.yaml decision=decide checks=pytest"


def run(text: str, **kwargs: str | None) -> ModelRsdJobLineResult:
    return HANDLER.handle(ModelRsdJobLineRequest(text=text, **kwargs))


@pytest.mark.parametrize(
    ("text", "kwargs", "applies", "kind", "reason"),
    [
        ("", {}, False, "", ""),
        ("hello", {}, False, "", ""),
        ("hello", {"repo": "omni"}, True, "", "rsd-job-missing"),
        ("hello", {"repo": "  "}, False, "", ""),
        ("fix-site: src/x.py", {}, True, "", "rsd-job-missing"),
        ("creates: src/x.py", {}, True, "", "rsd-job-missing"),
        ("- fix-site: omni@dev:src/x.py", {}, True, "", "rsd-job-missing"),
        ("  * creates: omni@dev:src/x.py", {}, True, "", "rsd-job-missing"),
        ("> fix-site: omni@dev:src/x.py", {}, False, "", ""),
        ("no fix-site: omni@dev:src/x.py", {}, False, "", ""),
        ("```\n" + VALID + "\n```", {"repo": "omni"}, True, "", "rsd-job-missing"),
        ("~~~\n" + VALID + "\n~~~", {"repo": "omni"}, True, "", "rsd-job-missing"),
        ("> " + VALID, {"repo": "omni"}, True, "", "rsd-job-missing"),
        (VALID + "\n" + VALID, {"repo": "omni"}, True, "decision", "rsd-job-twice"),
        ("rsd-job:", {"repo": "omni"}, True, "", "rsd-job-kind"),
        (
            "rsd-job: kind=bogus ticket=OMN-1 contract=c decision=d checks=t",
            {"repo": "omni"},
            True,
            "bogus",
            "rsd-job-kind",
        ),
        (
            "rsd-job: kind=decision contract=c decision=d checks=t",
            {"repo": "omni"},
            True,
            "decision",
            "rsd-job-ticket",
        ),
        (
            "rsd-job: kind=decision ticket=123 contract=c decision=d checks=t",
            {"repo": "omni"},
            True,
            "decision",
            "rsd-job-ticket",
        ),
        (
            VALID,
            {"repo": "omni", "ticket": "OMN-999"},
            True,
            "decision",
            "rsd-job-ticket-differs",
        ),
        (
            "rsd-job: kind=decision kind=frame ticket=OMN-1 contract=c decision=d checks=t",
            {"repo": "omni"},
            True,
            "frame",
            "rsd-job-cell-twice",
        ),
        (
            "rsd-job: kind=decision ticket=OMN-1 decision=d checks=t",
            {"repo": "omni"},
            True,
            "decision",
            "rsd-job-cell-missing",
        ),
        (
            "rsd-job: kind=decision ticket=OMN-1 contract=none decision=d checks=t",
            {"repo": "omni"},
            True,
            "decision",
            "rsd-job-cell-missing",
        ),
        (
            "rsd-job: kind=decision ticket=OMN-1 contract=c decision=none checks=t",
            {"repo": "omni"},
            True,
            "decision",
            "rsd-job-cell-missing",
        ),
        (
            "rsd-job: kind=decision ticket=OMN-1 contract=c decision=d checks=none",
            {"repo": "omni"},
            True,
            "decision",
            "rsd-job-cell-missing",
        ),
        (
            "rsd-job: kind=decision ticket=OMN-1 contract=<contract> decision=d checks=t",
            {"repo": "omni"},
            True,
            "decision",
            "rsd-job-cell-missing",
        ),
        (
            "rsd-job: kind=live-fault ticket=OMN-1",
            {"repo": "omni"},
            True,
            "live-fault",
            "rsd-job-live-fault-without-reason",
        ),
        (
            "rsd-job: kind=live-fault ticket=OMN-1 why=<why>",
            {"repo": "omni"},
            True,
            "live-fault",
            "rsd-job-live-fault-without-reason",
        ),
        (
            "rsd-job: none",
            {"repo": "omni"},
            True,
            "none",
            "rsd-job-none-without-reason",
        ),
        (
            "rsd-job: none why=",
            {"repo": "omni"},
            True,
            "none",
            "rsd-job-none-without-reason",
        ),
        (
            "rsd-job: none why=<why>",
            {"repo": "omni"},
            True,
            "none",
            "rsd-job-none-without-reason",
        ),
        (
            "rsd-job: none why=docs only\nfix-site: src/x.py",
            {},
            True,
            "none",
            "rsd-job-none-but-code",
        ),
        (
            "rsd-job: none why=docs only\ncreates: src/x.ts",
            {},
            True,
            "none",
            "rsd-job-none-but-code",
        ),
        (
            "rsd-job: none why=docs only\n- fix-site: omni@dev:src/x.py",
            {"repo": "omni"},
            True,
            "none",
            "rsd-job-none-but-code",
        ),
        (
            "rsd-job: none why=docs only\n* creates: `omni@dev:src/x.py`",
            {"repo": "omni"},
            True,
            "none",
            "rsd-job-none-but-code",
        ),
        (
            "rsd-job: none why=docs only\nfix-site: omni@dev:src/x.py:12-20",
            {"repo": "omni"},
            True,
            "none",
            "rsd-job-none-but-code",
        ),
        (
            "rsd-job: kind=reading ticket=OMN-1 why=second reader\nfix-site: omni@dev:src/x.py",
            {"repo": "omni"},
            True,
            "reading",
            "",
        ),
        (
            "rsd-job: kind=reading ticket=OMN-1\nfix-site: omni@dev:src/x.py",
            {"repo": "omni"},
            True,
            "reading",
            "rsd-job-reading-without-reason",
        ),
        (
            "rsd-job: kind=reading ticket=OMN-2 why=second reader",
            {"repo": "omni", "ticket": "OMN-1"},
            True,
            "reading",
            "rsd-job-ticket-differs",
        ),
        ("rsd-job: none why=docs only\n- fix-site: docs/x.yaml", {}, True, "none", ""),
        ("rsd-job: none why=docs only\nfix-site: docs/x.yaml", {}, True, "none", ""),
        ("rsd-job: none why=docs only", {"repo": "omni"}, True, "none", ""),
        (
            "RSD-JOB: kind=decision ticket=OMN-123 contract=c decision=d checks=t",
            {"repo": "omni"},
            True,
            "decision",
            "",
        ),
        (
            "rsd-job: kind=live-fault ticket=OMN-1 why=crash on start",
            {"repo": "omni"},
            True,
            "live-fault",
            "",
        ),
        (
            "rsd-job: kind=test ticket=OMN-1 contract=none decision=d checks=t",
            {"repo": "omni"},
            True,
            "test",
            "",
        ),
        (
            "rsd-job: kind=repair ticket=OMN-1 contract=none decision=d checks=t",
            {"repo": "omni"},
            True,
            "repair",
            "",
        ),
        (
            "rsd-job: kind=frame ticket=OMN-1 contract=c decision=none checks=t",
            {"repo": "omni"},
            True,
            "frame",
            "",
        ),
    ],
)
def test_rsd_job_line_cases(text, kwargs, applies, kind, reason):
    result = run(text, **kwargs)
    assert result.applies is applies
    assert result.kind == kind
    assert result.reason == reason
    assert result.detail
    assert "\n" not in result.detail
    assert len(result.detail) <= 200


@pytest.mark.parametrize(
    "kind", ["decision", "frame", "wiring", "effect", "repair", "test"]
)
def test_rsd_job_line_passes_each_kind(kind):
    result = run(
        f"rsd-job: kind={kind} ticket=OMN-1 contract=c decision=d checks=t", repo="omni"
    )
    assert result.applies is True
    assert result.kind == kind
    assert result.reason == ""


def test_rsd_job_line_live_fault_flag():
    result = run("rsd-job: kind=live-fault ticket=OMN-1 why=crash", repo="omni")
    assert result.live_fault is True
    assert result.reason == ""


def test_rsd_job_line_a_reading_is_no_live_fault():
    assert (
        run("rsd-job: kind=reading ticket=OMN-1 why=x", repo="omni").live_fault is False
    )


def test_rsd_job_line_a_refused_none_names_the_form_of_a_reading():
    detail = run("rsd-job: none why=x\nfix-site: src/x.py").detail
    assert "kind=reading ticket=OMN-<n> why=<words>" in detail


def test_rsd_job_line_no_repo_detail():
    assert run("").detail == "no repository is named"


def test_rsd_job_line_missing_detail_has_example():
    assert "rsd-job:" in run("hello", repo="omni").detail


def test_rsd_job_line_large_text():
    text = "x" * 200_000 + "\n" + VALID
    result = run(text, repo="omni")
    assert result.reason == ""
    assert len(result.detail) <= 200


def test_rsd_job_line_is_reached_by_the_operation_the_contract_declares() -> None:
    contract = yaml.safe_load(
        NodeDispatchBriefShapeCompute.contract_path.read_text(encoding="utf-8")
    )
    (entry,) = [
        e
        for e in contract["handler_routing"]["handlers"]
        if e["operation"] == "check_rsd_job_line"
    ]
    handler = getattr(
        importlib.import_module(entry["handler"]["module"]), entry["handler"]["name"]
    )()
    module, _, name = entry["input_model"].rpartition(".")
    request = getattr(importlib.import_module(module), name)
    assert (
        handler.handle(request(text="hello", repo="omni")).reason == "rsd-job-missing"
    )
    assert handler.handle(request(text=VALID, repo="omni")).reason == ""
