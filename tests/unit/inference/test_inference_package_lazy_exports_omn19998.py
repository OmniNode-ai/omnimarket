# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Importing one omnimarket.inference submodule must not build the whole package.

The composed-runtime boot check holds the kernel to a 1 s event-loop hold. The
handler import chain of the review gateway reaches
``omnimarket.inference.provider_response_error`` through the BYOK discovery
module, and an eager package ``__init__`` built every task-class pydantic model
on the loop (1.049 s measured on the CI runner). The package names stay
importable; they load on first use.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

_HEAVY = (
    "omnimarket.inference.task_class_authority",
    "omnimarket.inference.protocol_config",
    "omnimarket.inference.openrouter_models",
    "omnimarket.inference.adapter_inference_bridge",
)


def _run(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.mark.unit
def test_submodule_import_does_not_load_heavy_siblings() -> None:
    result = _run(
        "import sys\n"
        "import omnimarket.inference.provider_response_error\n"
        f"loaded = [m for m in {_HEAVY!r} if m in sys.modules]\n"
        "assert not loaded, loaded\n"
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.unit
def test_byok_discovery_import_does_not_load_task_class_authority() -> None:
    result = _run(
        "import sys\n"
        "import omnimarket.handlers.routing.byok_model_discovery\n"
        "assert 'omnimarket.inference.task_class_authority' not in sys.modules\n"
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.unit
def test_package_names_still_resolve_lazily() -> None:
    result = _run(
        "import omnimarket.inference as inf\n"
        "for name in inf.__all__:\n"
        "    assert getattr(inf, name) is not None, name\n"
        "assert 'omnimarket.inference.task_class_authority' in __import__('sys').modules\n"
        "try:\n"
        "    inf.not_a_real_name\n"
        "except AttributeError:\n"
        "    pass\n"
        "else:\n"
        "    raise SystemExit('missing name did not raise')\n"
    )
    assert result.returncode == 0, result.stderr
