# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cloud work in the onex TUI (OMN-27629 C1-C5): which environment this onex uses,
the task types the gateway takes, where cloud runs are saved, and the onex CLI's own
plain cloud lines.

The onex TUI sends a cloud task by running ``onex cloud delegate ... --json`` with
``--output-dir`` set to :func:`cloud_runs_dir`.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from omnimarket.nodes.node_onex_setup_effect.handlers.cloud_receipt import (
        _Environment,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_cloud_failure_cause import (
        ModelCloudFailureCause,
    )

__all__ = [
    "CLOUD_KEPT_OUT",
    "CLOUD_OWN_LINES",
    "CLOUD_SIGN_IN_FIRST",
    "cloud_blocker",
    "cloud_failure_line",
    "cloud_failure_turns_off",
    "cloud_key_page",
    "cloud_run_failure",
    "cloud_runs_dir",
    "next_task_type",
    "run_environment",
    "task_types",
]

#: The starts of the onex CLI's own cloud sentences: shown as they are. Anything
#: else (a gateway's or provider's words) goes to the log only.
CLOUD_OWN_LINES: Final[tuple[str, ...]] = (
    " needs a cloud key: run ",
    "Your saved cloud key is for ",
    "onex cannot tell which gateway",
    " did not accept your cloud key: run ",
    "Cloud work needs you to sign in to ",
    " did not answer: check ",
    " gave no clear answer, so your task may have started: ",
    " stopped answering, but your task may still finish: ",
    " did not send its result: get it later with ",
)
#: The words key for "sign in first" (OMN-27629 E1, E2, E4, E9, E10).
CLOUD_SIGN_IN_FIRST: Final[str] = "cloud_sign_in_first"
#: The words key for "every task stays on own models" (OMN-26620 AC220).
CLOUD_KEPT_OUT: Final[str] = "cloud_own_models_only"
#: The words key for each of CLOUD_OWN_LINES, in the same order. The TUI has its own
#: words for them, because it never shows a terminal command.
CLOUD_OWN_WORDS: Final[tuple[str, ...]] = (
    "cloud_needs_setup",
    "cloud_other_environment",
    "cloud_unknown_environment",
    "cloud_key_rejected",  # E15: the gateway refused the saved key
    CLOUD_SIGN_IN_FIRST,  # E17's onex CLI refusal, reached from the TUI
    "cloud_no_answer",  # AC7: a gateway that does not answer
    "cloud_no_clear_answer",
    "cloud_stopped_answering",
    "cloud_ended_no_result",
)
_FIRST_MANUAL_TASK_TYPE: Final[str] = "summarization"


def cloud_runs_dir() -> Path:
    """Where the onex TUI keeps cloud runs: ``~/.onex/cloud-runs/<run id>/``."""
    return Path.home() / ".onex" / "cloud-runs"


def _this_environment() -> tuple[str, _Environment | None]:
    """The environment this onex uses, by name and as the file declares it."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
        chosen_environment_name,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        load_sign_in_environments,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
        StoreSignInSession,
    )

    try:
        default, environments = load_sign_in_environments()
        saved = StoreSignInSession(onex_home=Path.home() / ".onex").chosen_environment()
    except Exception:  # an unreadable file: customers' prod, with no address
        return "prod", None
    name = chosen_environment_name(saved, default)
    return name, environments.get(name)


def run_environment() -> tuple[str, str | None]:
    """(environment name, its dashboard) this onex uses; prod when unreadable."""
    name, environment = _this_environment()
    return name, environment.dashboard if environment else None


#: The person's Cloud choice, per environment (YES OMN27629-CLAUDE-CLOUD): saved
#: by shift+tab in the onex TUI and `onex delegation cloud on|off`, read by
#: Claude Code's prompt hook for every prompt.
CLOUD_CHOICE_FILE: Final[str] = "cloud.json"


def cloud_choice_path() -> Path:
    return Path.home() / ".onex" / CLOUD_CHOICE_FILE


def _read_choices() -> dict[str, object]:
    try:
        saved = json.loads(cloud_choice_path().read_text())
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def cloud_saved(environment: str | None = None) -> bool:
    """Whether the person turned Cloud on for ``environment`` (this one when None)."""
    name = environment or run_environment()[0]
    return _read_choices().get(name) is True


def save_cloud(on: bool, environment: str | None = None) -> None:
    """Save the Cloud choice for ``environment``; the file is replaced whole."""
    name = environment or run_environment()[0]
    choices = _read_choices()
    choices[name] = on
    path = cloud_choice_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".cloud-")
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(choices, stream)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def cloud_where_and_flag(environment: str | None = None) -> tuple[str, str]:
    """("DEV", " --dev") off prod; ("OmniNode", "") on prod. A name of a person's own has no flag."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
        FLAG_OFF_PROD,
        badge_for,
    )

    name = environment or run_environment()[0]
    return badge_for(name) or "OmniNode", FLAG_OFF_PROD.get(name, "")


def run_gateway() -> str | None:
    """The gateway of the environment this onex uses; None when unreadable."""
    environment = _this_environment()[1]
    return environment.gateway if environment else None


def cloud_key_page() -> str:
    """Where a person makes a cloud key for the environment this onex uses."""
    environment = _this_environment()[1]
    return environment.key_page if environment else "your OmniNode dashboard"


def _saved_cloud_key() -> object | None:
    """The cloud key saved on this computer; None when there is none, or it is unreadable."""
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    try:
        return StoreGatewayCredential(
            onex_home=Path.home() / ".onex"
        ).load_read_credential()
    except Exception:
        return None


def cloud_ready() -> bool:
    """Whether a cloud sign-in is saved for this environment's gateway."""
    gateway = run_gateway()
    if not gateway:
        return False
    saved = _saved_cloud_key()
    return str(getattr(saved, "base_url", "")).rstrip("/") == gateway.rstrip("/")


def cloud_blocker() -> str | None:
    """Why cloud work cannot start on this computer now, as the onex TUI's words
    key; None when it can (OMN-27629 E1-E5, E10, E16).

    Read from this computer only, never the network. First the person's own rule that
    every task stays on models they run (OMN-26620 AC220). Then the onex sign-in for this
    environment: cloud runs for a signed-in account, as GitHub Copilot CLI's
    /delegate and Codex cloud need their own sign-in. Then a cloud key saved for
    this environment's gateway. Anything unreadable counts as not ready.
    """
    from omnimarket.handlers.model_scope_record import only_own_models

    if only_own_models():
        return CLOUD_KEPT_OUT
    try:
        from omnimarket.nodes.node_onex_sign_in_effect.cli import signed_in_account

        signed_in = signed_in_account() is not None
    except Exception:  # a damaged sign-in is no sign-in, never a crash (E10)
        signed_in = False
    if not signed_in:
        return CLOUD_SIGN_IN_FIRST
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        load_sign_in_environments,
    )

    gateway = run_gateway()
    if not gateway:
        return "cloud_not_set_up"
    saved = _saved_cloud_key()
    # Nothing saved, or unreadable (E3), or not the key cloud work sends.
    if getattr(saved, "api_key", None) is None:
        return "cloud_not_set_up"
    stored = str(getattr(saved, "base_url", "")).rstrip("/")
    if stored == gateway.rstrip("/"):
        return None
    try:
        _default, environments = load_sign_in_environments()
        known = {e.gateway.rstrip("/") for e in environments.values()}
    except Exception:
        known = set()
    return "cloud_other_environment" if stored in known else "cloud_not_set_up"


def team_run() -> bool:
    """Whether this onex was started with --dev or --staging (the team's flags)."""
    from omnimarket.handlers.adapter_run_environment import (
        run_environment,
    )

    return bool(run_environment())


def task_types() -> list[str]:
    """Auto, then the existing manual choices in their original order."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    try:
        from omnimarket.cli.cli_cloud import _public_task_classes

        found = sorted(_public_task_classes())
    except Exception:
        found = []
    if _FIRST_MANUAL_TASK_TYPE in found:
        found.remove(_FIRST_MANUAL_TASK_TYPE)
        found.insert(0, _FIRST_MANUAL_TASK_TYPE)
    return [tui_design().words["cloud_type_auto"], *found]


def next_task_type(current: str, types: list[str]) -> str:
    """The type after ``current``, round to the first."""
    if current not in types:
        return types[0]
    return types[(types.index(current) + 1) % len(types)]


def cloud_run_failure(
    document: Mapping[str, object], where: str
) -> ModelCloudFailureCause:
    """Why a cloud run failed, as ``onex cloud delegate --json`` told it, and the line that
    says it: the same in the onex TUI and in the Claude Code hook (OMN-27629 AC7)."""
    from omnimarket.nodes.node_onex_setup_effect.container.container_cloud_failure_cause import (
        CLOUD_FAILURE_CAUSE,
    )

    return CLOUD_FAILURE_CAUSE.of_document(document, where)


def cloud_failure_line(err: str, where: str) -> str | None:
    """The onex TUI's own words for a cloud refusal in the onex CLI's error text,
    else None. The TUI never shows a terminal command (operator 2026-12-15)."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    words = tui_design().words
    said = err.replace("Error: ", " ")
    for own_line, key in zip(CLOUD_OWN_LINES, CLOUD_OWN_WORDS, strict=True):
        if own_line in said:
            return str(words[key]).format(where=where)
    from omnimarket.handlers.gateway_prompt import TOO_LONG

    return str(words["cloud_too_long"]) if TOO_LONG in said else None


def cloud_failure_turns_off(err: str) -> bool:
    """Whether a cloud failure means cloud cannot run until the person acts: a
    refused key or a missing sign-in (OMN-27629 E7, E15). The TUI then shows Local."""
    said = err.replace("Error: ", " ")
    return any(start in said for start in (CLOUD_OWN_LINES[3], CLOUD_OWN_LINES[4]))
