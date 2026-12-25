# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Install the skill shipped in this distribution for one project and host."""

import os
from importlib.resources import files
from tempfile import NamedTemporaryFile

from omnimarket.models.agent_performance_review.model_install_host_skill_request import (
    ModelInstallHostSkillRequest,
)
from omnimarket.models.agent_performance_review.model_install_host_skill_result import (
    ModelInstallHostSkillResult,
)


class InstallHostSkill:
    """Atomically publish a packaged skill without replacing authored files."""

    def handle(
        self, request: ModelInstallHostSkillRequest
    ) -> ModelInstallHostSkillResult:
        slug = "agent-performance-review"
        layouts = {
            "codex": (".agents", f"codex/skills/{slug}/SKILL.md"),
            "claude-code": (".claude", f"claude_code/{slug}_SKILL.md"),
        }
        if request.host not in layouts:
            raise ValueError(f"Unknown skill host {request.host!r}")
        host_directory, resource = layouts[request.host]
        root = request.project.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"Project must be a directory: {request.project}")
        parent = root / host_directory / "skills" / slug
        if not parent.resolve().is_relative_to(root):
            raise ValueError("Skill directory resolves outside the project")
        content = files("omnimarket.adapters").joinpath(resource).read_bytes()
        parent.mkdir(parents=True, exist_ok=True)
        destination = parent / "SKILL.md"
        with NamedTemporaryFile(dir=parent) as temp:
            temp.write(content)
            temp.flush()
            try:
                os.link(temp.name, destination)
            except FileExistsError:
                if (
                    destination.is_symlink()
                    or not destination.is_file()
                    or destination.read_bytes() != content
                ):
                    raise FileExistsError(
                        f"Different skill already exists at {destination}"
                    ) from None
        return ModelInstallHostSkillResult(path=destination)
