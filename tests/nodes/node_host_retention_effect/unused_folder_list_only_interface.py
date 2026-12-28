# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""# Interface: the `read` operation of `node_host_retention_effect`

Names, types, order and meaning of what the checks call. Behaviour is in the accepted first slice.

## Modules and names

| Thing | Name |
| -- | -- |
| Contract operation | `read`, an entry of `handler_routing.handlers` naming the handler and the two models below |
| Handler module | `omnimarket.nodes.node_host_retention_effect.handlers.handler_host_folder_read` |
| Handler class | `HandlerHostFolderRead` |
| Model module | `omnimarket.nodes.node_host_retention_effect.models.model_host_folder_read` |
| Models | `ModelHostFolderReadRequest`, `ModelHostFolderReadResult`, `ModelHostFolderParent`, `ModelHostFolderCandidate` |

All models are frozen and refuse unknown fields.

## Handler

    HandlerHostFolderRead(*, references=None, ports=None, clock=time.monotonic, proc_root="/proc")
    handle(request: ModelHostFolderReadRequest) -> ModelHostFolderReadResult

Every constructor argument has a default, so the class is constructible with no argument.

* `references`: `Callable[[], ProcessReferences | None]`, the node's existing process reading type. `None` result: the process table is
  unreadable. A non-empty `unreadable`: some process refused a read. When the argument is given it is used as it is.
* When `references` is not given, the handler reads the process table under `proc_root`, laid out as Linux `/proc` (`<pid>/cmdline`,
  `environ`, `cwd`, `root`, `maps`, `fd/`, `stat`, `status`; `self`; `locks`). The reader's own process is `os.getpid()`.
* `ports`: the node's existing `HostRetentionPorts`. The facts the read takes from it:
  * mounts of every container, running or stopped: `ports.superseded.mount_sources()`
  * unit file texts: `ports.unit_files.unit_texts(row.unit_roots)`
  * live lane names: `ports.lane_liveness.live_lanes(row.lane_run_roots, row.receipt_roots)`; a lane name names a folder the way the
    node's age classes already match it

  Each returns `None` when it cannot be read.
* `clock`: the only clock a time limit is measured on.

## Request: `ModelHostFolderReadRequest`, in this order

| Field | Type | Default | Meaning |
| -- | -- | -- | -- |
| `host_name` | `str` (not empty) | required | the host whose retention row is read |
| `overlay_file` | `str` | `""` | as in `ModelHostRetentionRequest` |
| `parents` | `tuple[str, ...]` | `()` | absolute parent folders; empty: derived from the row |
| `class_budget_seconds` | `float`, `>= 0` | required | the time limit of the run; `0` is no limit |

## Result: `ModelHostFolderReadResult`, in this order

| Field | Type | Meaning |
| -- | -- | -- |
| `host` | `str` | the request's `host_name` |
| `status` | `"ok"`, `"no_parents_declared"`, `"refused"` | |
| `refusals` | `tuple[str, ...]` | texts of a refusal |
| `reading_scope` | `"single_reading"` | what `unused` rests on: this one reading |
| `parents` | `tuple[ModelHostFolderParent, ...]` | one per parent |
| `folders` | `tuple[ModelHostFolderCandidate, ...]` | one per discovered candidate; no order is promised |

`ModelHostFolderParent`: `path: str`, `listing: "complete" | "incomplete"`, `reason: str` (`""` when complete; `parent_is_symlink`;
`survey_cut_off`; other codes are free).

`ModelHostFolderCandidate`, in this order:

| Field | Type | Meaning |
| -- | -- | -- |
| `path` | `str` | the parent path joined with the entry name |
| `parent` | `str` | the parent's path as reported in `parents` |
| `result` | `"used"`, `"unused"`, `"not_seen"` | |
| `scope` | `"ok"`, `"incomplete"`, `"blocked"` | |
| `folder_class` | `str` | the class (`class` is a reserved word) |
| `reason` | `str` | a reason code, `""` when none; `survey_cut_off` is the one code the slice names for a folder |
| `device` | `int or None` | `st_dev` of the entry itself (not followed) |
| `inode` | `int or None` | `st_ino` of the entry itself |
| `owner_uid` | `int or None` | `st_uid` of the entry itself |
| `signature` | `str or None` | the whole-tree write signature |
| `bytes_apparent` | `int or None` | |
| `bytes_would_come_back` | `int or None` | |
| `outside_linked_files` | `int or None` | regular files (counted by inode) with a hard link outside the folder |
| `outside_links_in_package_store` | `int or None` | of those outside links (counted by path), how many lie under the store |

## Choices made where the accepted text leaves a name or a source open

1. The handler, module and model names above; the operation entry carries no new topic requirement.
2. `ReadRequest` is `ModelHostFolderReadRequest`; `host_name` and `overlay_file` are the retention request's own words.
3. "Every path the row declares" is what the node's settings reading returns for `declared_paths_of=row` (a cold store source glob is not one).
4. "The host's declared package store" is every `uv_caches[].path` of the row.
5. Result field names `parents`, `folders`, `reading_scope`, `folder_class`, `reason`, `device`, `inode`, `owner_uid`, `signature`.
6. Process facts beyond the existing `ProcessReferences` are tested through `proc_root`, the name the node already uses for its
   superseded folder port.
7. The status `refused` with `refusals` is the retention result's own form.
"""
