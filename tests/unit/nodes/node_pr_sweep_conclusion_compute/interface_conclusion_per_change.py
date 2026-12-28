# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""# Interface of the sweep conclusion change (frozen beside the checks)

Names, shapes and meaning only.

## 1. Shared types: `omnimarket.models.model_pr_sweep_conclusion`
All models are `ConfigDict(frozen=True, extra="forbid")`.

`EnumPrMergeAction(StrEnum)`, what the merge step did with one change:
MERGED_NOW="merged_now", ENQUEUED="enqueued", ALREADY_QUEUED="already_queued",
AUTO_MERGE_ARMED="auto_merge_armed", PREVIEW="preview", HELD="held", CAPPED="capped",
DISARMED="disarmed", FAILED="failed", RAISED="raised".

`EnumPrNotConfirmedReason(StrEnum)`:
QUEUED="queued", UNREAD="unread", TARGET_MISSING="target_missing", OTHER_TARGET="other_target",
CLOSED_UNMERGED="closed_unmerged", PREVIEW="preview", HELD="held", CAPPED="capped",
DISARMED="disarmed", FAILED="failed".

`ModelPrChangeRef` (identity of one change): `repo: str`, `pr_number: int`.

`ModelPrMergeOutcome` (one line per candidate of the merge step):
`repo: str`, `pr_number: int`, `target_branch: str | None` (the expected target, from the inventory),
`action: EnumPrMergeAction`, `node_id: str | None = None`.

`ModelPrMergedRead` (one answer of the read after the round):
`node_id: str` (the returned id), `repo: str | None`, `pr_number: int | None`,
`target_branch: str | None`, `state: str | None` ("OPEN" | "MERGED" | "CLOSED" as GitHub says),
`merged_at: str | None` (ISO 8601 text as GitHub says).

`ModelPrChangeConclusion`: `repo: str`, `pr_number: int`, `confirmed: bool`,
`reason: EnumPrNotConfirmedReason | None` (None when confirmed).

## 2. Node `node_pr_sweep_conclusion_compute` (pure compute)
Models in `...node_pr_sweep_conclusion_compute.models.model_pr_sweep_conclusion`:
- `ModelPrSweepConclusionRequest`: `candidates: tuple[ModelPrChangeRef, ...]`,
  `outcomes: tuple[ModelPrMergeOutcome, ...]`, `reads: tuple[ModelPrMergedRead, ...]`, `is_preview: bool`.
- `ModelPrSweepConclusionResult`: `conclusions: tuple[ModelPrChangeConclusion, ...]`,
  one per candidate, in candidate order.

Module `...node_pr_sweep_conclusion_compute.handlers.handler_pr_sweep_conclusion`:
- `conclude(candidate: ModelPrChangeRef, outcomes: tuple[ModelPrMergeOutcome, ...],
  reads: tuple[ModelPrMergedRead, ...], is_preview: bool) -> ModelPrChangeConclusion`
  (outcomes and reads are those of the whole round).
- `class HandlerPrSweepConclusion` (no constructor arguments),
  `def handle(self, request: ModelPrSweepConclusionRequest) -> ModelPrSweepConclusionResult`.

## 3. Merge effect `node_pr_lifecycle_merge_effect`
- `models.model_merge_receipt.ModelPrMergeReceipt`: `node_id: str`, `action: EnumPrMergeAction`,
  `detail: str` (the human-readable text the adapter returns today).
- `ProtocolGitHubMergeAdapter.merge_pr(repo, pr_number, use_merge_queue) -> ModelPrMergeReceipt`;
  `post_pr_comment` unchanged.
- `ModelPrMergeResult`: field `merged` removed; added `action: EnumPrMergeAction` (required) and
  `node_id: str | None = None`; every other field unchanged.

## 4. Batched read (extends `node_pr_watcher_closure_reconcile_effect`)
- `ModelPrNodeState` gains `repository: str | None = None` ("owner/name"), `pr_number: int | None = None`,
  `base_ref_name: str | None = None`.
- `ProtocolPrNodeStateReader.read_states(node_ids)` and
  `GithubGraphqlNodeStatesReader(token, call=graphql)` keep their signatures.

## 5. Orchestrator `node_pr_lifecycle_orchestrator`
- `MergeResult`: `outcomes: tuple[ModelPrMergeOutcome, ...] = ()`; `prs_merged` and `prs_failed` removed.
- `HandlerPrLifecycleOrchestrator.__init__` gains the keyword `merged_reader`, an object with
  `read_states(node_ids: Sequence[str]) -> Mapping[str, ModelPrNodeState | None]`.
  One call carries at most `policy.batch_size` ids of the closure reconcile contract.
- `_call_merge_fanout(...)` keeps its signature and returns `MergeResult`.
- `ModelPrLifecycleResult` gains `prs_not_confirmed: tuple[ModelPrChangeRef, ...] = ()`.
- `result.json` and the completed payload built by `consumer.py` gain the key `prs_not_confirmed`,
  a list of `{"repo": ..., "pr_number": ...}`.
"""
