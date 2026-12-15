# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for node_kb_document_classify_compute pure compute node."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_kb_document_classify_compute.handlers.handler_kb_document_classify import (
    HandlerKbDocumentClassify,
)
from omnimarket.nodes.node_kb_document_classify_compute.models import (
    EnumKbDocumentVerdict,
    EnumKbRefreshDecision,
    ModelKbDocument,
    ModelKbDocumentClassifyRequest,
    ModelKbDocumentClassifyResult,
    ModelKbRefreshState,
)

pytestmark = pytest.mark.unit

_RETIRE_NAME = "onex-api"

_DOC_OUTDATED = """\
---
title: Getting Started
---

# Getting Started

This guide explains how to use onex-api for integration.

Call the onex-api endpoint to begin.
"""

_DOC_CURRENT = """\
---
title: Architecture Overview
---

# Architecture Overview

This document describes the system architecture.

No legacy references here.
"""

_DOC_RETIRED = """\
---
title: Legacy Guide
status: retired
---

# Legacy Guide

This guide is no longer maintained.
"""

_DOC_HISTORY_ONLY = """\
---
title: Platform Guide
---

# Platform Guide

This is the current platform guide.

## History

Previously the system used onex-api for all calls.

## Current Architecture

We now use the new API gateway.
"""

_DOC_CLEAN = """\
---
title: Deployment Runbook
---

# Deployment Runbook

Follow these steps to deploy.
"""


def _make_request(
    documents: tuple[ModelKbDocument, ...],
    *,
    retired_names: tuple[str, ...] = (_RETIRE_NAME,),
    refresh: ModelKbRefreshState | None = None,
) -> ModelKbDocumentClassifyRequest:
    return ModelKbDocumentClassifyRequest(
        documents=documents,
        retired_names=retired_names,
        refresh=refresh
        or ModelKbRefreshState(
            automation_branch="kb/refresh-retired-names",
            branch_exists=False,
            open_pr_numbers=(),
        ),
    )


def _handle(request: ModelKbDocumentClassifyRequest) -> ModelKbDocumentClassifyResult:
    return HandlerKbDocumentClassify().handle(request)


class TestDocumentClassification:
    """Tests for per-document verdict classification."""

    def test_outdated_document_plain_mention(self) -> None:
        doc = ModelKbDocument(path="docs/getting-started.md", text=_DOC_OUTDATED)
        result = _handle(_make_request((doc,)))
        assert len(result.classifications) == 1
        assert result.classifications[0].verdict is EnumKbDocumentVerdict.OUTDATED
        assert result.classifications[0].current_reference_count == 2

    def test_current_document_no_mentions(self) -> None:
        doc = ModelKbDocument(path="docs/architecture.md", text=_DOC_CURRENT)
        result = _handle(_make_request((doc,)))
        assert len(result.classifications) == 1
        assert result.classifications[0].verdict is EnumKbDocumentVerdict.CURRENT
        assert result.classifications[0].current_reference_count == 0

    def test_retired_document_front_matter(self) -> None:
        doc = ModelKbDocument(path="docs/legacy-guide.md", text=_DOC_RETIRED)
        result = _handle(_make_request((doc,)))
        assert len(result.classifications) == 1
        assert result.classifications[0].verdict is EnumKbDocumentVerdict.RETIRED

    def test_history_section_mention_not_counted(self) -> None:
        doc = ModelKbDocument(path="docs/platform-guide.md", text=_DOC_HISTORY_ONLY)
        result = _handle(_make_request((doc,)))
        assert len(result.classifications) == 1
        assert result.classifications[0].verdict is EnumKbDocumentVerdict.CURRENT
        assert result.classifications[0].current_reference_count == 0

    def test_total_count_over_four_documents(self) -> None:
        docs = (
            ModelKbDocument(path="docs/getting-started.md", text=_DOC_OUTDATED),
            ModelKbDocument(path="docs/architecture.md", text=_DOC_CURRENT),
            ModelKbDocument(path="docs/legacy-guide.md", text=_DOC_RETIRED),
            ModelKbDocument(path="docs/platform-guide.md", text=_DOC_HISTORY_ONLY),
        )
        result = _handle(_make_request(docs))
        assert len(result.classifications) == 4
        assert result.current_reference_count == sum(
            c.current_reference_count for c in result.classifications
        )
        verdicts = {c.path: c.verdict for c in result.classifications}
        assert verdicts["docs/getting-started.md"] is EnumKbDocumentVerdict.OUTDATED
        assert verdicts["docs/architecture.md"] is EnumKbDocumentVerdict.CURRENT
        assert verdicts["docs/legacy-guide.md"] is EnumKbDocumentVerdict.RETIRED
        assert verdicts["docs/platform-guide.md"] is EnumKbDocumentVerdict.CURRENT


class TestRefreshDecision:
    """Tests for refresh decision logic."""

    def test_stale_branch_no_open_pr_yields_open_pr(self) -> None:
        refresh = ModelKbRefreshState(
            automation_branch="kb/refresh-retired-names",
            branch_exists=True,
            open_pr_numbers=(),
        )
        doc = ModelKbDocument(path="docs/getting-started.md", text=_DOC_OUTDATED)
        result = _handle(_make_request((doc,), refresh=refresh))
        assert result.refresh_decision is EnumKbRefreshDecision.OPEN_PR

    def test_genuinely_open_pr_yields_already_open(self) -> None:
        refresh = ModelKbRefreshState(
            automation_branch="kb/refresh-retired-names",
            branch_exists=True,
            open_pr_numbers=(42,),
        )
        doc = ModelKbDocument(path="docs/getting-started.md", text=_DOC_OUTDATED)
        result = _handle(_make_request((doc,), refresh=refresh))
        assert result.refresh_decision is EnumKbRefreshDecision.ALREADY_OPEN

    def test_no_branch_no_pr_yields_open_pr(self) -> None:
        refresh = ModelKbRefreshState(
            automation_branch="kb/refresh-retired-names",
            branch_exists=False,
            open_pr_numbers=(),
        )
        doc = ModelKbDocument(path="docs/getting-started.md", text=_DOC_OUTDATED)
        result = _handle(_make_request((doc,), refresh=refresh))
        assert result.refresh_decision is EnumKbRefreshDecision.OPEN_PR


class TestPrBody:
    """Tests for pr_body content."""

    def test_pr_body_contains_count_line(self) -> None:
        docs = (
            ModelKbDocument(path="docs/getting-started.md", text=_DOC_OUTDATED),
            ModelKbDocument(path="docs/architecture.md", text=_DOC_CURRENT),
            ModelKbDocument(path="docs/legacy-guide.md", text=_DOC_RETIRED),
            ModelKbDocument(path="docs/platform-guide.md", text=_DOC_HISTORY_ONLY),
        )
        result = _handle(_make_request(docs))
        assert result.current_reference_count == 2
        assert (
            "Current references to retired names outside History: 2" in result.pr_body
        )

    def test_pr_body_count_matches_total(self) -> None:
        doc = ModelKbDocument(path="docs/getting-started.md", text=_DOC_OUTDATED)
        result = _handle(_make_request((doc,)))
        count_line = (
            f"Current references to retired names outside History: "
            f"{result.current_reference_count}"
        )
        assert count_line in result.pr_body
        assert result.current_reference_count == 2
