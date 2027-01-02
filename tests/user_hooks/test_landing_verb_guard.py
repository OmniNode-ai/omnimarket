# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19856: only the landing lanes may merge, arm, rerun or watch CI.

The hook is a copied stdlib script, so it is exercised the way Claude Code runs it: a
subprocess fed a PreToolUse payload, exit 2 and one stderr line on refusal.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from omnimarket.handlers.overlay_store.snapshot_root import render_document
from omnimarket.nodes.node_operator_access_mode_effect.handlers.handler_operator_hooks_installer import (
    install_operator_hooks,
)

ENTRY = "omnimarket.nodes.node_operator_access_mode_effect.runtime_operator_hook_cli"

GUARDED = [
    "gh pr merge 12 --repo o/r --squash",
    "gh pr merge --auto 12",
    "gh run rerun 999 --failed",
    "gh pr checks 12 --watch",
    "gh pr checks --watch=true 12",
    "cd /tmp && gh pr merge 12",
    "git status; gh run rerun 1",
    "true\ngh pr merge 12",
    "gh -R o/r pr merge 12",
    "gh pr --repo o/r merge 12",
    "GH_TOKEN=x gh pr merge 12",
    "env GH_TOKEN=x /usr/bin/gh pr merge 12",
    "timeout 60 gh pr checks 1 --watch",
    "bash -c 'gh pr merge 12'",
    'echo "$(gh run rerun 5)"',
    "if true; then gh pr merge 12; fi",
    "gh pr merge 12 \\\n  --auto",
    "cat <<<word\ngh pr merge 12",
    "echo 1 | xargs -n 1 gh pr merge",
    "sudo -u bot gh run rerun 1",
    "timeout -k 5 60 gh pr checks 1 --watch",
    # A comment ends at its line end, whatever punctuation it ends with.
    "# merge the PR\n\ngh pr merge 12 --squash",
    "# step (1)\ngh pr merge 1",
    "ls # done;\ngh pr merge 1",
    "# then:;\n\ngh run rerun 1",
    # A quoted or mid-word # is not a comment.
    'echo "## Summary" && gh pr merge 1',
    'git commit -m "#12 fix" && gh pr merge 1',
    "echo '#' ; gh pr merge 1",
    "echo a#b; gh pr merge 1",
    # Every spelling of a shell's command-string option.
    "bash -ec 'gh pr merge 1'",
    "bash -xec 'gh pr merge 1'",
    "bash -c -e 'gh pr merge 1'",
    "sh -o pipefail -c 'gh pr merge 1'",
    # Text that only looks like a heredoc opener hides nothing.
    "echo 'x <<EOF'\ngh pr merge 1",
    'echo "<<EOF"\ngh pr merge 1',
    "echo $((1<<n))\ngh pr merge 1",
    "((x<<y))\ngh pr merge 1",
    "ls # <<EOF\ngh pr merge 1",
    # Heredocs end where the shell ends them; bodies that run are read.
    "cat <<A <<B\na\nA\nb\nB\ngh pr merge 1",
    "cat <<-EOF\n\tx\n\tEOF\ngh pr merge 1",
    "cat <<EOF\n$(gh pr merge 1)\nEOF",
    "cat <<EOF\n`gh run rerun 1`\nEOF",
    "bash <<EOF\ngh pr merge 1\nEOF",
    ">out.log gh pr merge 1",
    "$(true) gh pr merge 1",
    "echo $(date)#x; gh pr merge 1",
    "x=$(cat <<EOF\n)\nEOF\n); gh pr merge 1",
    'x="${y:-$(gh pr merge 1)}"',
    "diff <(gh run rerun 1) b",
    'echo "it\'s" && gh pr merge 1 2>&1 | tee log',
    "{ gh pr merge 1; }",
    "echo \\' && gh pr merge 1",
    "echo $'a\\'b' && gh pr merge 1",
    # Two subshells that open and close together are not arithmetic.
    "((true) && (gh pr merge 12 --squash))",
    "((false) || (gh run rerun 1))",
    "$((cd a) && (gh pr merge 1))",
    '((echo "a))b") && (gh -R o/r pr merge 12 --body "x"))',
    # A long shell option that takes a value does not end the option reading.
    "bash --rcfile x -c 'gh pr merge 1'",
    "bash --init-file x -c 'gh pr merge 1'",
    # A line continuation, a descriptor digit and a here-string hide nothing.
    "\\\ngh pr merge 1",
    "2>err.log gh pr merge 1",
    "bash <<< 'gh pr merge 1'",
    # A substitution ends at its own parenthesis and the line goes on.
    'x="$(date)" && gh -R o/r pr merge 1',
]

UNGUARDED = [
    "gh pr checks 12",
    "gh pr view 12",
    "gh run view 1 --log",
    "gh workflow run x.yml",
    "git merge origin/dev",
    'echo "gh pr merge 12"',
    "grep -n 'gh run rerun' file",
    "# gh pr merge 12\nls",
    "cat > body.md <<'EOF'\ngh pr merge 12\nEOF\nls",
    "git commit -m 'refuse gh pr merge'",
    "ls",
    "ls # then; gh pr merge 12",
    "ls # x && gh pr merge 1\nls",
    "cat <<'EOF'\n$(gh pr merge 1)\nEOF",
    "cat <<EOF\ngh pr merge 1\nEOF",
    "echo '$(gh pr merge 1)'",
    'echo "\\$(gh pr merge 1)"',
    "bash script.sh -c 'gh pr merge 1'",
    "bash --rcfile x script.sh -c 'gh pr merge 1'",
    "echo $(( (1<<2) + 3 ))",
    "((x<<y))\nls",
]

# Nothing of the host that runs this file reaches the hook: no lane, no launcher marker.
_HOST_PREFIXES = ("CLAUDE", "ONEX_")
_HOST_NAMES = frozenset({"OMNI_HOME", "OMNI_ACCESS_MODE", "LANDING_WORKER_TAG"})

# The stored value these tests stand in for the settings store.
STORED_LANES = ("landing-controller", "orchestrator-session")
SESSION = "5e55-orchestrator"


def _store(home: Path, lanes: tuple[str, ...]) -> None:
    """The host's snapshot of the setting, in the bytes the store refresh writes."""
    folder = home / ".local/state/onex/overlay-store/node_operator_access_mode_effect"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "overlay.yaml").write_bytes(
        render_document({"landing_lanes": list(lanes)})
    )


def _run(
    command: str, lane: str | None, **extra: object
) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as home:
        return _run_in(Path(home), command, lane, **extra)


def _run_in(
    state: Path,
    command: str,
    lane: str | None,
    *,
    stored: tuple[str, ...] | None = STORED_LANES,
    entrypoint: str | None = None,
    **extra: object,
) -> subprocess.CompletedProcess[str]:
    # No registry root and no seam: a refusal here must not write a ledger row on the host.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(_HOST_PREFIXES) and k not in _HOST_NAMES
    }
    env["HOME"] = str(state)
    if entrypoint is not None:
        env["CLAUDE_CODE_ENTRYPOINT"] = entrypoint
    if stored is not None:
        _store(state, stored)
    env["PYTHONPATH"] = os.pathsep.join(sys.path)
    if lane is not None:
        env["ONEX_LANE"] = lane
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "agent_id": "a0",
        **extra,
    }
    return subprocess.run(
        [sys.executable, "-m", ENTRY, "pre-tool"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=30,
    )


@pytest.mark.parametrize("command", GUARDED)
def test_landing_verb_guard_refuses_a_non_landing_lane(command: str) -> None:
    result = _run(command, "q-build-lane")
    assert result.returncode == 2, result.stderr
    assert "/omni:pr-handoff" in result.stderr
    assert len(result.stderr.strip().splitlines()) == 1


@pytest.mark.parametrize("command", GUARDED)
def test_landing_verb_guard_passes_a_stored_landing_lane(command: str) -> None:
    result = _run(command, "landing-controller")
    assert (result.returncode, result.stderr) == (0, "")


@pytest.mark.parametrize("command", UNGUARDED)
def test_landing_verb_guard_leaves_other_commands_alone(command: str) -> None:
    result = _run(command, "q-build-lane")
    assert (result.returncode, result.stderr) == (0, "")


def test_landing_verb_guard_refuses_a_session_with_no_lane() -> None:
    result = _run("gh pr merge 1", None)
    assert result.returncode == 2


def test_landing_verb_guard_inline_lane_assignment_does_not_admit() -> None:
    result = _run("ONEX_LANE=landing-controller gh pr merge 1", "q-build-lane")
    assert result.returncode == 2


def test_landing_verb_guard_reads_a_subagent_lane_from_its_sidecar(
    tmp_path: Path,
) -> None:
    transcript = tmp_path / "s1.jsonl"
    side = tmp_path / "s1" / "subagents"
    side.mkdir(parents=True)
    (side / "agent-a1.meta.json").write_text(json.dumps({"name": "q-build-lane"}))
    result = _run(
        "gh pr merge 1",
        "landing-controller",
        agent_id="a1",
        session_id="s1",
        transcript_path=str(transcript),
    )
    assert result.returncode == 2
    assert "q-build-lane" in result.stderr


def test_landing_verb_guard_runs_from_the_installed_copy(tmp_path: Path) -> None:
    settings: dict[str, object] = {}
    install_operator_hooks(settings, tmp_path / "hooks", sys.executable)
    _store(tmp_path, STORED_LANES)
    hooks = settings["hooks"]
    assert isinstance(hooks, dict)
    command = hooks["PreToolUse"][0]["hooks"][0]["command"]

    def installed(lane: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command,
            shell=True,
            input=json.dumps(
                {"tool_name": "Bash", "tool_input": {"command": "gh pr merge 1"}}
            ),
            env={"HOME": str(tmp_path), "ONEX_LANE": lane},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    refused = installed("q-build-lane")
    assert refused.returncode == 2
    assert "/omni:pr-handoff" in refused.stderr
    passed = installed("landing-controller")
    assert (passed.returncode, passed.stderr) == (0, "")


def test_landing_verb_guard_test_runs_write_no_refusal_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal provoked by this file never reaches the host's refusal recorder."""
    marker = tmp_path / "recorded"
    seam = tmp_path / "hook_refusal.sh"
    seam.write_text(f"hook_record_refusal() {{ : > '{marker}'; }}\n")
    monkeypatch.setenv("ONEX_HOOK_REFUSAL_SEAM", str(seam))
    result = _run("gh pr merge 1", "q-build-lane")
    assert result.returncode == 2
    assert not marker.exists()


@pytest.mark.parametrize(
    "command",
    [
        "gh pr merge 12",
        "gh pr merge --auto 12",
        "gh run rerun 999",
        "gh pr checks 12 --watch",
    ],
)
def test_landing_verb_guard_names_the_handoff_in_a_main_session(command: str) -> None:
    """A payload with no agent_id also meets the main-session rules, which refuse --watch."""
    result = _run(command, "q-build-lane", agent_id=None)
    assert result.returncode == 2, result.stderr
    assert "/omni:pr-handoff" in result.stderr
    assert len(result.stderr.strip().splitlines()) == 1


def _opt_in(home: Path) -> None:
    """What the session-start skill writes for the session that runs it."""
    marker = home / ".local/state/onex/session-opt-in"
    marker.mkdir(parents=True, exist_ok=True)
    (marker / SESSION).write_text("")


def _in_session(
    home: Path,
    command: str,
    *,
    opted_in: bool = True,
    entrypoint: str = "cli",
    agent_id: str | None = None,
    stored: tuple[str, ...] | None = STORED_LANES,
) -> subprocess.CompletedProcess[str]:
    if opted_in:
        _opt_in(home)
    return _run_in(
        home,
        command,
        None,
        stored=stored,
        entrypoint=entrypoint,
        session_id=SESSION,
        agent_id=agent_id,
    )


@pytest.mark.parametrize(
    "command", ["gh pr merge 12 --squash", "gh run rerun 999 --failed"]
)
def test_landing_verb_guard_passes_the_orchestrator_session(
    command: str, tmp_path: Path
) -> None:
    result = _in_session(tmp_path, command)
    assert (result.returncode, result.stderr) == (0, "")


@pytest.mark.parametrize(
    ("opted_in", "entrypoint", "agent_id", "stored"),
    [
        (False, "cli", None, STORED_LANES),
        (True, "sdk-cli", None, STORED_LANES),
        (True, "cli", "a7", STORED_LANES),
        (True, "cli", None, ("landing-controller",)),
    ],
    ids=["another-session", "headless-run", "subagent-of-it", "not-stored"],
)
def test_landing_verb_guard_refuses_every_other_session(
    opted_in: bool,
    entrypoint: str,
    agent_id: str | None,
    stored: tuple[str, ...],
    tmp_path: Path,
) -> None:
    result = _in_session(
        tmp_path,
        "gh pr merge 12",
        opted_in=opted_in,
        entrypoint=entrypoint,
        agent_id=agent_id,
        stored=stored,
    )
    assert result.returncode == 2, result.stderr
    assert "/omni:pr-handoff" in result.stderr


def test_landing_verb_guard_takes_the_lanes_from_the_stored_value(
    tmp_path: Path,
) -> None:
    stored = ("q-named-lander", "q-second-lander")
    for lane in stored:
        result = _run_in(tmp_path, "gh pr merge 1", lane, stored=stored)
        assert (result.returncode, result.stderr) == (0, ""), lane
    result = _run_in(tmp_path, "gh pr merge 1", "landing-controller", stored=stored)
    assert result.returncode == 2


@pytest.mark.parametrize("stored", [None, ()], ids=["no-record", "empty-list"])
def test_landing_verb_guard_refuses_all_without_a_stored_value(
    stored: tuple[str, ...] | None, tmp_path: Path
) -> None:
    result = _run_in(tmp_path, "gh pr merge 1", "landing-controller", stored=stored)
    assert result.returncode == 2
    assert "node_operator_access_mode_effect/landing_lanes" in result.stderr
    assert len(result.stderr.strip().splitlines()) == 1


def test_landing_verb_guard_no_lane_name_claims_to_be_the_session(
    tmp_path: Path,
) -> None:
    result = _run_in(tmp_path, "gh pr merge 1", "orchestrator-session")
    assert result.returncode == 2
