# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Claude Code prompt goes to onex cloud when Cloud is saved on (OMN-27629,
YES OMN27629-CLAUDE-CLOUD, 2026-12-15).

The person's Cloud choice is saved per environment (``~/.onex/cloud.json``) by
shift+tab in the onex TUI and by ``onex delegation cloud on|off``. This reads
it for every prompt (C6). With Cloud off nothing changes (C9). When Cloud is on
but cannot run, the prompt runs on this computer with one line saying why (C1,
C3); a rejected key turns Cloud off (C5). A task runs here only when it is certain
that the cloud never took it (Amendment 26): a run the cloud started, or may have
started, is never also run here (C4), because the person could pay twice. The lines
name onex commands, since Claude Code runs in a terminal; they never carry provider or
gateway text.
"""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_hook_delegate_effect.models.model_cloud_run_end import (
    CloudOutcome,
    ModelCloudRunEnd,
)
from omnimarket.nodes.node_hook_delegate_effect.protocols.protocol_delegate_cli import (
    ProtocolDelegateCli,
)
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    CLOUD_KEPT_OUT,
    CLOUD_SIGN_IN_FIRST,
    cloud_blocker,
    cloud_key_page,
    cloud_runs_dir,
    cloud_saved,
    cloud_where_and_flag,
    run_environment,
)

#: C1: why Cloud cannot run here, by the reason cloud_blocker() names.
_BLOCKED: Final[dict[str, str]] = {
    CLOUD_KEPT_OUT: (
        "Cloud is off: only your own models may get a task, so onex kept this one on "
        "them; to allow cloud models again, run onex models only --clear."
    ),
    CLOUD_SIGN_IN_FIRST: (
        "Cloud is off: you are not signed in to {where}, so onex ran this on "
        "this computer; run onex{flag} login, then ask again."
    ),
    "cloud_not_set_up": (
        "Cloud is off: {where} needs a cloud key, so onex ran this on this "
        "computer; run onex{flag} cloud login --api-key-stdin and paste one from "
        "{page}."
    ),
    "cloud_other_environment": (
        "Cloud is off: your saved cloud key is for another environment, so onex "
        "ran this on this computer; run onex{flag} cloud login --api-key-stdin and "
        "paste a key for {where} from {page}."
    ),
}
_BLOCKED_ANY: Final[str] = (
    "Cloud is off for {where}, so onex ran this on this computer. Run "
    "onex{flag} doctor to see why."
)
#: The cloud waits the delegation's whole limit, so a run of up to that limit is
#: answered (OMN-21261 AC9; it waited 20 s less until 2026-12-19). The onex process
#: gets this much more to report and exit; the hook's own alarm is the limit plus
#: cli_claude_hook.GRACE_SECONDS (30 s), so the hook still has time to answer (C4).
_CLOUD_EXIT_MARGIN_S: Final[float] = 15.0


def cloud_first(
    cli: ProtocolDelegateCli, prompt: str, limit: float
) -> CloudOutcome | None:
    """None when Cloud is not saved on for this environment, so nothing changes.

    No task type is passed: `onex cloud delegate` picks it from the prompt, the
    same one a person typing that command gets (OMN-27629, OMN-21261 AC9). The
    hook used to pick it from the classifier's intent and, for an intent with no
    task class, sent the onex TUI's "Auto" label, which the command refuses.
    """
    # Here, not above: the container package loads the prompt handler, which loads this.
    from omnimarket.nodes.node_hook_delegate_effect.container.container_cloud_run_end import (
        CLOUD_RUN_END,
    )

    name = run_environment()[0]
    if not cloud_saved(name):
        return None
    where, flag = cloud_where_and_flag(name)
    why = cloud_blocker()
    if why is not None:
        return CloudOutcome(
            line=_BLOCKED.get(why, _BLOCKED_ANY).format(
                where=where, flag=flag, page=cloud_key_page()
            ),
            run_here=True,
        )
    wait = max(1, int(limit))
    ran = cli.run(
        [
            "cloud",
            "delegate",
            prompt,
            "--json",
            "--output-dir",
            str(cloud_runs_dir()),
            "--timeout",
            str(wait),
        ],
        wait + _CLOUD_EXIT_MARGIN_S,
    )
    signed_out = _BLOCKED[CLOUD_SIGN_IN_FIRST].format(where=where, flag=flag)
    return CLOUD_RUN_END.handle(
        ModelCloudRunEnd(
            ran=ran, name=name, where=where, flag=flag, signed_out=signed_out
        )
    )
