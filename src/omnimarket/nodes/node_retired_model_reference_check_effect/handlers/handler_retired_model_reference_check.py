# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reject retired-model references, including comments and dated evidence.

Deployment model identifiers belong in external contract overlays. The evidence
repository exception does not apply to any file in this repository.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import yaml
from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_core.utils.util_safe_yaml_loader import load_yaml_content_as_model
from omnibase_core.validation.hardcoded_model_config.handler import added_entries
from omnibase_core.validation.hardcoded_model_config.models import (
    ModelHardcodedModelConfigBaseline,
)
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from ..models.model_retired_model_reference_check import (
    ModelRetiredModelReferenceCheckRequest,
    ModelRetiredModelReferenceCheckResult,
)

RETIRED = re.compile(r"gpt[\s_-]*oss", re.IGNORECASE)


def _strings(node: object) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [
            s for key, value in node.items() for s in (*_strings(key), *_strings(value))
        ]
    if isinstance(node, list):
        return [s for item in node for s in _strings(item)]
    return []


def violations(root: Path, paths: list[Path]) -> list[str]:
    found = []
    for path in paths:
        if not path.is_file() or path.is_symlink():
            continue
        relative = str(path.relative_to(root))
        if RETIRED.search(relative):
            found.append(f"{relative}: retired-model reference in filename")
        contents = path.read_bytes().decode("utf-8", errors="replace")
        raw_matches = False
        for number, line in enumerate(contents.splitlines(), 1):
            if RETIRED.search(line):
                found.append(f"{relative}:{number}: retired-model reference")
                raw_matches = True
        # Keep the original parsed-YAML protection: escapes in keys and values
        # must not become a way around the stronger comment/history check.
        try:
            if path.suffix in {".yaml", ".yml"}:
                parsed = list(yaml.safe_load_all(contents))
            elif path.suffix == ".json":
                parsed = json.loads(contents)
            else:
                parsed = None
        except (yaml.YAMLError, json.JSONDecodeError):
            if relative.startswith("src/omnimarket/"):
                found.append(f"{relative}: cannot inspect invalid structured content")
            parsed = None
        if not raw_matches and any(RETIRED.search(s) for s in _strings(parsed)):
            found.append(f"{relative}: retired-model reference in parsed content")
    return found


_HARDCODED_BASELINE = "config/hardcoded_model_config_baseline.yaml"


def _check_hardcoded_baseline(
    root: Path, base_ref: str
) -> ModelRetiredModelReferenceCheckResult:
    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=root, env=scrub_git_location_env(), text=True
        ).strip()

    try:
        current = load_yaml_content_as_model(
            (root / _HARDCODED_BASELINE).read_text(encoding="utf-8"),
            ModelHardcodedModelConfigBaseline,
        )
        revision = git(
            "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}"
        )
        has_baseline = git(
            "ls-tree", "--name-only", revision, "--", _HARDCODED_BASELINE
        )
        if not has_baseline:
            return ModelRetiredModelReferenceCheckResult(
                admitted=True,
                exit_code=0,
                output_lines=(
                    f"Initial model-config baseline: {len(current.entries)} entries.",
                ),
            )
        previous = load_yaml_content_as_model(
            git("show", f"{revision}:{_HARDCODED_BASELINE}"),
            ModelHardcodedModelConfigBaseline,
        )
    except (OSError, ValueError, subprocess.CalledProcessError, ModelOnexError):
        return ModelRetiredModelReferenceCheckResult(
            admitted=False,
            exit_code=1,
            output_lines=(f"Cannot read {_HARDCODED_BASELINE} or its base revision.",),
        )

    grown = added_entries(list(previous.entries), list(current.entries))
    if grown:
        return ModelRetiredModelReferenceCheckResult(
            admitted=False,
            exit_code=1,
            output_lines=tuple(
                f"{entry.path}: baseline entry added ({entry.family}, {entry.content_sha1})"
                for entry in grown
            ),
        )
    return ModelRetiredModelReferenceCheckResult(
        admitted=True,
        exit_code=0,
        output_lines=(
            f"Model-config baseline: {len(current.entries)} entries, zero added.",
        ),
    )


class HandlerRetiredModelReferenceCheck:
    """Read repository content and refuse every retired-model reference."""

    def handle(
        self, request: ModelRetiredModelReferenceCheckRequest
    ) -> ModelRetiredModelReferenceCheckResult:
        root = Path(request.repo_root).resolve()
        if request.hardcoded_baseline_base is not None:
            return _check_hardcoded_baseline(root, request.hardcoded_baseline_base)
        if request.paths:
            paths = [root / path for path in request.paths]
        else:
            result = subprocess.run(
                ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                cwd=root,
                capture_output=True,
                check=True,
            )
            paths = [
                root / name.decode() for name in result.stdout.split(b"\0") if name
            ]
        found = violations(root, paths)
        return ModelRetiredModelReferenceCheckResult(
            admitted=not found, exit_code=int(bool(found)), output_lines=tuple(found)
        )
