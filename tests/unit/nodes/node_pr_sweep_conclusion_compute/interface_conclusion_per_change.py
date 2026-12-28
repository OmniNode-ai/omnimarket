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
- `HandlerPrLifecycleOrchestrator.__init__` takes a REQUIRED parameter `container: ModelONEXContainer`
  and resolves the three providers of section 6 from it, once at the start of a run, before anything
  is merged. It has no `merged_reader` keyword.
- One `read_states` call carries at most `policy.batch_size` ids of the closure reconcile contract.
- A provider that cannot be resolved ends the run: `final_state` FAILED, `error_message` containing
  `merged_state_unreadable`, in the returned result and in `result.json`.
- `_call_merge_fanout(...)` keeps its signature and returns `MergeResult`.
- `ModelPrLifecycleResult` gains `prs_not_confirmed: tuple[ModelPrChangeRef, ...] = ()`.
- `result.json` and the completed payload built by `consumer.py` gain the key `prs_not_confirmed`,
  a list of `{"repo": ..., "pr_number": ...}`.

## 6. The three providers and their registration

Protocols (each name is the container key, so each is unique in the package):
- `omnimarket.protocols.protocol_pr_sweep_merged_reader.ProtocolPrSweepMergedReader`: the merged-state
  reader, `read_states(node_ids: Sequence[str]) -> Mapping[str, ModelPrNodeState | None]`.
- `omnimarket.protocols.protocol_pr_sweep_batched_read.ProtocolPrSweepBatchedRead`: the batched read
  through that reader, within the bound of section 5 and keeping the other batches when one fails.
- `omnimarket.protocols.protocol_pr_sweep_conclusion.ProtocolPrSweepConclusion`: the conclusion rule of
  section 2.
The method signatures of the last two are the builder's choice; no check calls them.

Registration, the one place that says which provider belongs to which protocol:
- `omnimarket.nodes.node_pr_lifecycle_orchestrator.plugin.register_pr_sweep_providers`,
  `async (container: ModelONEXContainer, *, merged_reader: ProtocolPrSweepMergedReader) -> None`.
  It registers all three with `container.service_registry.register_instance`, the given reader as the
  merged-state reader. The node's plugin (entry-point group `onex.domain_plugins`), `__main__.py`,
  `consumer.py` and the merge sweep planning construction all call it. Building a container with it
  needs no credential and makes no request.
"""
