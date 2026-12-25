# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Check the generated skill a user installs in each host."""

from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.handlers import skill_adapter_generator as generator
from omnimarket.models.agent_performance_review.model_install_host_skill_request import (
    ModelInstallHostSkillRequest,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.cli import (
    performance_review_group,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_install_host_skill import (
    InstallHostSkill,
)


@pytest.mark.unit
def test_both_host_skills_match_the_shared_contracts(tmp_path: Path) -> None:
    handler = InstallHostSkill()
    codex_request = ModelInstallHostSkillRequest(host="codex", project=tmp_path)
    codex = handler.handle(codex_request).path
    claude = handler.handle(
        ModelInstallHostSkillRequest(host="claude-code", project=tmp_path)
    ).path
    expected = generator.render_shared_mcp_skill(generator.NODES_DIR, codex)
    assert codex.read_text() == claude.read_text() == expected
    assert "start_task" in expected
    assert "finish_task" in expected
    assert "baseline_missing" in expected
    assert "Rate this task" in expected
    assert "run_codex_runtime_request" not in expected
    assert handler.handle(codex_request).path == codex
    codex.write_text("User-authored project skill")
    with pytest.raises(FileExistsError):
        handler.handle(codex_request)
    assert codex.read_text() == "User-authored project skill"


@pytest.mark.unit
@pytest.mark.parametrize("host", ["codex", "claude-code"])
def test_install_skill_cli_uses_packaged_skill(host: str, tmp_path: Path) -> None:
    result = CliRunner().invoke(
        performance_review_group,
        ["install-skill", "--host", host, "--project", str(tmp_path)],
    )
    assert result.exit_code == 0, result.output
    installed = Path(result.output.strip())
    assert installed.is_file()
    assert "start_task" in installed.read_text()


@pytest.mark.unit
def test_invalid_mcp_declarations_report_the_contract(tmp_path: Path) -> None:
    node = generator.APR_NODES[0]
    (tmp_path / node).mkdir()
    (tmp_path / node / "contract.yaml").write_text("mcp: {}\n")
    with pytest.raises(ValueError, match=node):
        generator.render_shared_mcp_skill(tmp_path, tmp_path / "unused")
