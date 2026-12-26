# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Look that the built package of onex holds exactly the written list (OMN-26620 AC238)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from omnimarket.nodes.node_onex_release_parts_effect.handlers.release_parts_common import (
    SYSTEMS,
    ReleaseRefusedError,
    project_of,
)
from omnimarket.nodes.node_onex_release_parts_effect.models.model_onex_release_parts import (
    ModelOnexPartsCheckWheelRequest,
    ModelOnexPartsCheckWheelResult,
)


def _check_wheel(package_dir: Path, dist: Path) -> str:
    """The built package holds the written list, byte for byte, and it is a list."""
    wheels = sorted(dist.glob("omninode_onex-*.whl"))
    if len(wheels) != 1:
        raise ReleaseRefusedError(
            f"{dist} holds {len(wheels)} wheels of onex instead of one."
        )
    written = (package_dir / "parts.json").read_bytes()
    with zipfile.ZipFile(wheels[0]) as archive:
        held = [
            archive.read(name)
            for name in archive.namelist()
            if name.endswith(".dist-info/extra_metadata/parts.json")
        ]
    if held != [written]:
        raise ReleaseRefusedError(
            f"{wheels[0].name} does not hold the list that was written."
        )
    told = json.loads(written)
    version = project_of(package_dir)["version"]
    if (told.get("format"), told.get("onex")) != (1, version) or set(
        told.get("systems", {})
    ) != set(SYSTEMS):
        raise ReleaseRefusedError(f"{wheels[0].name} holds no list for onex {version}.")
    return f"{wheels[0].name} holds the written list."


class HandlerOnexReleasePartsCheckWheel:
    """Refuses the release when the wheel does not hold the written list."""

    def handle(
        self, request: ModelOnexPartsCheckWheelRequest
    ) -> ModelOnexPartsCheckWheelResult:
        return ModelOnexPartsCheckWheelResult(
            text=_check_wheel(request.package_dir, request.dist)
        )
