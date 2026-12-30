# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The image-time manifest takes its package list from a declared value and is never built empty (OMN-26424, AC5).

The build argument PREBUILT_ACTIVE_RUNTIME_PACKAGES is declared by the register's declared_build_args list (the declared
line is spelled here as the contract). The runtime image refuses to build the manifest on an empty set, and the composed
runtime build passes the set the runtime policy declares and stops when that is empty.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from omnimarket.nodes.node_undeclared_read_check_compute.handlers import (
    HandlerUndeclaredReadCheck,
)
from omnimarket.nodes.node_undeclared_read_check_compute.models import (
    ModelUndeclaredReadCheckRequest,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "Dockerfile.runtime").read_text()
COMPOSED = (ROOT / ".github" / "workflows" / "runtime-boot-composed.yml").read_text()
ARG = "PREBUILT_ACTIVE_RUNTIME_PACKAGES"
REGISTER = {
    "schema_version": 1,
    "declared_build_args": [
        f"OmniNode-ai/omnibase_infra:docker/Dockerfile.runtime {ARG}=omnibase_infra,omnimarket"
    ],
}


def _judge(added: str):
    path = "Dockerfile.runtime"
    text = (
        f"diff --git a/{path} b/{path}\nindex 1111111..2222222 100644\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -10,0 +10,1 @@ FROM x\n+{added}\n"
    )
    return HandlerUndeclaredReadCheck().handle(
        ModelUndeclaredReadCheckRequest(
            diff_text=text, overlay_documents={"declared_settings": REGISTER}
        )
    )


def test_the_dockerfile_reads_the_declared_build_argument() -> None:
    assert re.search(rf"^ARG {ARG}=", DOCKERFILE, re.MULTILINE)
    result = _judge(f'ARG {ARG}=""')
    assert len(result.reads) == 1, "positive control: the read is found"
    assert not result.refused


def test_a_build_argument_under_another_name_is_refused() -> None:
    assert _judge('ARG PREBUILT_PACKAGES=""').refused


def test_the_dockerfile_refuses_an_empty_package_set() -> None:
    assert re.search(r'case "\$\{active\}" in\s+""\|', DOCKERFILE)
    assert "no usable active package set for the prebuilt manifest" in DOCKERFILE
    assert "exit 1" in DOCKERFILE.split("no usable active package set")[1][:300]


def test_the_composed_build_passes_the_declared_set_and_stops_on_empty() -> None:
    assert f'--build-arg {ARG}="$active"' in COMPOSED
    assert "ONEX_ACTIVE_RUNTIME_PACKAGES=" in COMPOSED
    block = COMPOSED.split('if [ -z "$active" ]')[1][:200]
    assert "exit 1" in block
