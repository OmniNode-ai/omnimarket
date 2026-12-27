# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded trial's eighteen planted faults: per node, the file and the text edits.

Three per node, written before the first run: a wrong value, a dropped effect and a
removed guard. ``replay.py`` applies one to the module text in memory only.
"""

FAULTS: dict[str, tuple[str, dict[str, list[tuple[str, str]]]]] = {
    "node_delegation_check_transition_effect": (
        "handlers/handler_delegation_check_regression.py",
        {
            "M1": [
                (
                    "            now=now,\n            events=tuple(events),",
                    "            now=now - timedelta(seconds=1),\n            events=tuple(events),",
                )
            ],
            "M2": [
                ("failures = self._write(events, alarms, fix_lanes)", "failures = []")
            ],
            "M3": [
                (
                    "        now = request.now\n        selected",
                    "        now = request.now\n        return ModelRegressionScanResult(now=now, events=(), flap_counts=(), alarms=(), fix_lanes=(), held_fixes=(), unread=(), skipped_seen=(), publish_failures=())\n        selected",
                )
            ],
        },
    ),
    "node_goal_verification_orchestrator": (
        "handlers/handler_goal_verification.py",
        {
            "M1": [
                (
                    '            recorded.attempts,\n            "start command published"',
                    '            recorded.attempts + 1,\n            "start command published"',
                )
            ],
            "M2": [("        self._publisher.publish(command)\n", "        pass\n")],
            "M3": [
                (
                    "if event.goal_id is None or event.contract_revision is None:\n            return self.decision(\n                EnumGoalVerificationAction.VERDICT_UNMATCHED,",
                    "if True:\n            return self.decision(\n                EnumGoalVerificationAction.VERDICT_UNMATCHED,",
                )
            ],
        },
    ),
    "node_contract_seams_reducer": (
        "handlers/handler_contract_seams.py",
        {
            "M1": [
                ("state=result.new_state if result.success else prior,", "state=prior,")
            ],
            "M2": [
                (
                    "failed_conditions=tuple(result.failed_conditions or ()),",
                    "failed_conditions=(),",
                )
            ],
            "M3": [
                (
                    "prior = request.state or self._fsm.initial_state",
                    "prior = self._fsm.initial_state",
                )
            ],
        },
    ),
    "node_pr_landing_reducer": (
        "handlers/handler_pr_landing_reducer.py",
        {
            "M1": [
                (
                    'if kind in SNAPSHOT_KINDS and not _newer(row, obs):\n        return _Drop("2"',
                    'if False:\n        return _Drop("2"',
                )
            ],
            "M2": [
                (
                    'correlated by command_id; recorded in every state with a row."""\n    if not _in_flight(row, obs):',
                    'correlated by command_id; recorded in every state with a row."""\n    if False:',
                )
            ],
            "M3": [
                (
                    'return _Move("completion_bound_expired", _S.NEEDS_AGENT, intents=(stalled,))',
                    'return _Move("completion_bound_expired", _S.NEEDS_AGENT, intents=())',
                )
            ],
        },
    ),
    "node_pr_landing_github_effect": (
        "handlers/handler_pr_landing_github.py",
        {
            "M1": [
                (
                    "    if state.head_sha != expected:\n        return (",
                    "    if False:\n        return (",
                )
            ],
            "M2": [
                (
                    "            return exchange.completed(not_modified=True, etag=etag)\n        try:\n            state = ModelGithubPrMergeStateFact",
                    "            return exchange.completed(not_modified=False, etag=etag)\n        try:\n            state = ModelGithubPrMergeStateFact",
                )
            ],
            "M3": [
                (
                    '    if state.draft:\n        return reasons.DRAFT, "the PR is a draft"',
                    '    if False:\n        return reasons.DRAFT, "the PR is a draft"',
                )
            ],
        },
    ),
    "node_pr_landing_orchestrator": (
        "orchestration/core.py",
        {
            "M1": [
                (
                    "    leg.want_read()\n    leg.dispatch(read_detail=message.read_detail)\n",
                    "    leg.dispatch(read_detail=message.read_detail)\n",
                )
            ],
            "M2": [
                (
                    "if gate is None or landing is None or landing.draft or landing.held:\n            return ModelPrLandingGateDecision()",
                    "if True:\n            return ModelPrLandingGateDecision()",
                )
            ],
            "M3": [
                (
                    "            self.emitted.append(ModelPrLandingMerged(**fields, merged_at=at))",
                    "            pass",
                )
            ],
        },
    ),
}
