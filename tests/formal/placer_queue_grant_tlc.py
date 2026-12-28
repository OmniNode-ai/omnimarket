# SPDX-License-Identifier: MIT
"""Run TLC over docs/formal/placer_queue_grant and write its configs and results.

Usage: ``TLA2TOOLS_JAR=<jar> JAVA=<java> python3 -m tests.formal.placer_queue_grant_tlc [case ...]``.
One case at a time, ``-Xmx4g``, at most 4 workers, states on disk, 9 minute limit.
Every fault changes one knob of the case Model and is checked against the one
rule it names; it may break other rules too, which its case does not check.
(successor_without_lease also raises two bounds, refuses_all also watches for
the clean story.) Model is each fault's restored control.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "docs" / "formal"
MODEL_DIR = ROOT / "placer_queue_grant"
RESULTS = MODEL_DIR / "results"
MODEL = "PlacerQueueGrant.tla"
MODULES = (
    MODEL_DIR / MODEL,
    MODEL_DIR / "Reach.tla",
    ROOT / "placer_grant" / "PlacerGrant.tla",
)
LIMIT_SECONDS = 540

# Bounds are model parameters, not operating limits.
DESIGN: dict[str, object] = {
    "AssignAndMarkOneWrite": True,
    "NoRoundWriter": True,
    "GrantWritten": True,
    "IdentityBeforeSend": True,
    "SettleBy": '"identity"',
    "AgeAsksSlot": True,
    "AgeWaitsForSlot": True,
    "WrapperIsNotEvidence": True,
    "FirstReportMade": True,
    "MomentKept": True,
    "UnreadSaysSo": True,
    "Grants": True,
    "NeedsLiveLease": True,
    "CasOnGeneration": True,
    "LineKeyCompared": True,
    "TakeoverHoldsMark": True,
    "SettledOnceGuard": True,
    "LateReceiptsOnly": False,
    "HeldAll": True,
    "SeenCarried": True,
    "PassSplit": False,
    "LapseAtReport": True,
    "ReviewSettles": True,
    "ReviewKeepsMark": True,
    "PendingRevision": True,
    "OldReceiptEndsNothing": True,
    "TextThroughRow": True,
    "Audit": False,
    "AuditNeedsReading": True,
    "AuditIsRecord": True,
    "AgeNeverAsks": False,
    "DiesOnLapse": False,
    "Verdicts": False,
    "SkipCompare": '"none"',
    "ClaimCompletes": '"none"',
    "MarkRefusesVerdict": True,
    "Repairs": False,
    "SourceCompared": True,
    "Incoming": False,
    "RejectedTouches": '"none"',
    "FinalStamped": True,
    "PassMovesMoment": False,
    "SkipOpen": '"none"',
    "NewTextOpensReview": False,
    "ConsumeNeedsLease": True,
    "ExitRecorded": True,
    "ReopenNumber": '"new"',
    "ReopenTakesLiveRun": False,
    "MaxGen": 2,
    "MaxSend": 2,
    "MaxLaunch": 2,
    "MaxEdit": 1,
    "MaxAtt": 1,
    "MaxMom": 2,
    "Lapses": True,
    "Crashes": False,
    "Deaths": False,
    "Edits": True,
    "Dups": True,
    "Lost": True,
    "Outage": True,
    "Patient": False,
    "Watch": '"none"',
}
RULES = (
    "TypeOK",
    "AtMostOneStart",
    "AtMostOneStartPerGrant",
    "NoExecWithoutItsGrant",
    "NoStaleExec",
    "OneAnswerPerGrant",
    "NoStaleSettle",
    "UnresolvedStaysHeld",
    "EveryHeldNamed",
    "EveryPassReports",
    "FirstMomentKept",
    "UnreadIsNotEmpty",
    "NoForeignSettle",
    "NoUnleasedSettle",
    "NoSupersededWrite",
    "SettledOnce",
    "SettleEnabled",
    "StartSeenCarried",
    "AgedPassRevokes",
    "StaleRepairRefused",
    "TextMatchesRow",
    "ValidAuthorityStarts",
    "ReviewReceiptSettles",
    "HeldHasMoment",
    "PendingOnlyBesideAGrant",
    "OpenedTextLeavesNoOldStart",
)
PROPERTIES = (
    "SendNumberOnlyGrows",
    "MarkKeptByTakeover",
    "ReadAbsentKeepsMark",
    "RunningKeepsItsRevision",
    "PendingNotEndedByOldReceipt",
    "ExitOnlyOnDeadRun",
    "MarkedLineKeptByVerdict",
    "RejectedTextTouchesNothing",
    "AcceptedRevisionNeverLost",
    "NewRevisionStaysStartable",
    "NewAttemptOnlyAfterTheRun",
    "Projection",
)
# the grant model has no verdict, repair or audited exit: those scopes check its
# rules on the mapped state, without the step-by-step projection
NO_PROJECTION = tuple(name for name in PROPERTIES if name != "Projection")

# scope name -> constants added to the design; each carries every rule
SCOPES: dict[str, dict[str, object]] = {
    "pass": {"PassSplit": True, "Dups": False, "Edits": False},
    "pending": {"MaxEdit": 2, "Dups": False, "Outage": False},
    "audit": {"Audit": True, "Deaths": True, "Dups": False},
    "verdicts": {"Verdicts": True, "Dups": False, "Outage": False},
    # one lapse: at two the scope did not end within the time limit
    "repairs": {
        "Repairs": True,
        "MaxEdit": 2,
        "Dups": False,
        "Outage": False,
        "MaxMom": 1,
    },
    # two attempts per line, so that a failed run with an attempt left is reached
    "retry": {"MaxAtt": 2, "Dups": False, "Outage": False},
    "incoming": {"Incoming": True, "Dups": False, "Outage": False},
    # duplicate delivery with the unreadable target off; Model is the reverse
    "duplicates": {"Outage": False},
    # two revisions after one start: "pending" itself did not end in nine minutes
    "pending_narrow": {"MaxEdit": 2, "Dups": False, "Outage": False, "Lapses": False},
    # a third lease, so that the text that opened a finally failed line can start;
    # one lapse and a reachable target keep it within the time limit
    "reopened": {"MaxGen": 3, "MaxMom": 1, "Dups": False, "Outage": False},
    # audited exit, deaths and verdicts together: a reopen after an exit needs all
    # three. Left out: duplicates, new texts, the unreadable target and every lapse
    # but one; with all of those on the combined case did not end in nine minutes.
    "exit_reopen": {
        "Audit": True,
        "Deaths": True,
        "Verdicts": True,
        "Dups": False,
        "Edits": False,
        "Outage": False,
        "MaxMom": 1,
    },
}
PROJECTED = ("pass", "pending", "pending_narrow", "duplicates", "reopened", "retry")

# planted version -> (scope, changed constants, the rule that must refuse it)
PLANTED: dict[str, tuple[str, dict[str, object], str]] = {
    "p01_decided_line_left_out": ("", {"HeldAll": False}, "EveryHeldNamed"),
    "p01_seen_start_not_carried": ("", {"SeenCarried": False}, "StartSeenCarried"),
    "p01_lapse_as_read": ("pass", {"LapseAtReport": False}, "EveryHeldNamed"),
    "p02_review_not_settled": ("", {"ReviewSettles": False}, "ReviewReceiptSettles"),
    "p02_absent_drops_mark": ("", {"ReviewKeepsMark": False}, "ReadAbsentKeepsMark"),
    "p03_revision_replaces_running": (
        "",
        {"PendingRevision": False},
        "RunningKeepsItsRevision",
    ),
    "p03_old_receipt_ends_pending": (
        "",
        {"OldReceiptEndsNothing": False},
        # a "refused" receipt drops the grant beside the waiting text one step
        # sooner; the case ..._by_its_rule checks the older rule on its own
        "PendingOnlyBesideAGrant",
    ),
    "p04_text_without_row": ("", {"TextThroughRow": False}, "TextMatchesRow"),
    "p05_exit_without_reading": (
        "audit",
        {"AuditNeedsReading": False},
        "ExitOnlyOnDeadRun",
    ),
    "p05_exit_is_no_record": (
        "audit",
        {"AuditIsRecord": False},
        "UnresolvedStaysHeld",
    ),
    "p06_age_never_asks": ("", {"AgeNeverAsks": True}, "AgedPassRevokes"),
    "p06_authority_dies_on_lapse": (
        "",
        {"DiesOnLapse": True},
        "ValidAuthorityStarts",
    ),
    "p08_reopen_marked_done": (
        "verdicts",
        {"MarkRefusesVerdict": False},
        "MarkedLineKeptByVerdict",
    ),
    "p09_claim_alone_completes": (
        "verdicts",
        {"ClaimCompletes": '"read"'},
        "NewRevisionStaysStartable",
    ),
    "p09_claim_by_lane_name": (
        "verdicts",
        {"ClaimCompletes": '"name"'},
        # the same step breaks NewRevisionStaysStartable; this rule is listed first
        "AcceptedRevisionNeverLost",
    ),
    "p10_source_not_compared": (
        "repairs",
        {"SourceCompared": False},
        "StaleRepairRefused",
    ),
    **{
        f"p11_{kind}_not_compared": (
            "verdicts",
            {"SkipCompare": f'"{kind}"'},
            "AcceptedRevisionNeverLost",
        )
        for kind in ("complete", "refuse", "withdraw", "replace", "reopen")
    },
    "p12_rejected_text_refuses_line": (
        "incoming",
        {"RejectedTouches": '"state"'},
        # the same step breaks AcceptedRevisionNeverLost; this rule is listed first
        "RejectedTextTouchesNothing",
    ),
    "p12_rejected_text_drops_lease": (
        "incoming",
        {"RejectedTouches": '"lease"'},
        "RejectedTextTouchesNothing",
    ),
    "r1_final_without_moment": ("", {"FinalStamped": False}, "HeldHasMoment"),
    "r1_pass_writes_newer_moment": (
        "",
        {"PassMovesMoment": True},
        "FirstMomentKept",
    ),
    "r2_release_leaves_text_waiting": (
        "",
        {"SkipOpen": '"release"'},
        "PendingOnlyBesideAGrant",
    ),
    "r2_reset_leaves_text_waiting": (
        "",
        {"SkipOpen": '"reset"'},
        "PendingOnlyBesideAGrant",
    ),
    "r2_exit_leaves_text_waiting": (
        "audit",
        {"SkipOpen": '"exit"'},
        "PendingOnlyBesideAGrant",
    ),
    "r4_retry_leaves_text_waiting": (
        "retry",
        {"SkipOpen": '"retry"'},
        "PendingOnlyBesideAGrant",
    ),
    "r5_consume_after_lease_end": (
        "",
        {"ConsumeNeedsLease": False},
        "Projection",
    ),
    # the rule before this one: the exit keeps nothing and a reopen keeps the number
    "p13_exit_leaves_no_record": (
        "exit_reopen",
        {"ExitRecorded": False},
        "AtMostOneStart",
    ),
    # the record is kept and the reopen does not read it
    "p13_reopen_keeps_number": (
        "exit_reopen",
        {"ReopenNumber": '"same"'},
        "AtMostOneStart",
    ),
    # a line withdrawn after its exit and then reopened keeps the number
    "p13_withdrawn_reopen_keeps_number": (
        "exit_reopen",
        {"ReopenNumber": '"from_review_only"'},
        "AtMostOneStart",
    ),
    "r3_new_text_opens_unexcluded_line": (
        "",
        {"NewTextOpensReview": True},
        "OpenedTextLeavesNoOldStart",
    ),
}
# witness -> (scope, rule that is violated exactly when the story exists)
NEW_REACHED: dict[str, tuple[str, str, str]] = {
    "review_settled": ("", "reviewSettled", "NeverReviewSettled"),
    "pending_opened": ("", "pendingOpened", "NeverPendingOpened"),
    "pending_starts": ("", "none", "NeverPendingStarts"),
    "pending_replaced": ("pending", "pendingReplaced", "NeverPendingReplaced"),
    "two_edits": ("pending", "none", "NeverTwoEdits"),
    "audited_exit": ("audit", "none", "NeverAuditedExit"),
    "stale_refused": ("verdicts", "staleRefused", "NeverStaleRefused"),
    "repair_refused": ("repairs", "repairRefused", "NeverRepairRefused"),
    "rejected_then_done": ("incoming", "none", "NeverRejected"),
    "lapse_while_reading": ("pass", "lapseWhileReading", "NeverLapseWhileReading"),
    "failed_line_opened": ("", "failedOpened", "NeverFailedOpened"),
    "reopened_starts": ("exit_reopen", "none", "NeverReopenedStarts"),
    "new_text_starts_after_failed": (
        "reopened",
        "failedOpened",
        "NeverNewStartsAfterFailed",
    ),
}

# fault name -> (changed constants, the one rule it must break)
FAULTS: dict[str, tuple[dict[str, object], str]] = {
    "assign_mark_split": ({"AssignAndMarkOneWrite": False}, "Projection"),
    "round_writer": ({"NoRoundWriter": False}, "AtMostOneStart"),
    "consume_not_stored": ({"GrantWritten": False}, "NoExecWithoutItsGrant"),
    "identity_collapsed": ({"IdentityBeforeSend": False}, "AtMostOneStart"),
    "stale_receipt_credited": ({"SettleBy": '"lane"'}, "NoStaleSettle"),
    "age_marks_row_only": ({"AgeAsksSlot": False}, "NoStaleExec"),
    "age_frees_without_answer": ({"AgeWaitsForSlot": False}, "NoStaleExec"),
    "wrapper_credited": ({"WrapperIsNotEvidence": False}, "NoStaleExec"),
    "first_report_left_out": ({"FirstReportMade": False}, "EveryPassReports"),
    "moment_set_anew": ({"MomentKept": False}, "FirstMomentKept"),
    "unread_is_empty": ({"UnreadSaysSo": False}, "UnreadIsNotEmpty"),
    "refuses_all": ({"Grants": False, "Watch": '"clean"'}, "NeverClean"),
    "older_mark_credited": ({"SettleBy": '"older"'}, "NoStaleSettle"),
    "foreign_receipt_credited": ({"LineKeyCompared": False}, "NoForeignSettle"),
    "settle_without_lease": ({"NeedsLiveLease": False}, "NoUnleasedSettle"),
    # the added projection step keeps the lease guard, so this is not one of its steps.
    # Three generations, so that a successor's lease can lapse at all.
    "successor_without_lease": (
        {"NeedsLiveLease": False, "MaxGen": 3, "MaxMom": 3},
        "Projection",
    ),
    "cas_mark_only": ({"CasOnGeneration": False}, "NoSupersededWrite"),
    "takeover_drops_mark": ({"TakeoverHoldsMark": False}, "MarkKeptByTakeover"),
    "second_settle": ({"SettledOnceGuard": False}, "SettledOnce"),
    "receipts_after_takeover_only": ({"LateReceiptsOnly": True}, "SettleEnabled"),
}
REACHED: dict[str, tuple[str, str]] = {
    "clean": ("clean", "NeverClean"),
    "race": ("race", "NeverRace"),
    "stale_equal_text": ("staleEqualText", "NeverStaleEqualText"),
    "unresolved_hold": ("none", "NeverUnresolvedHold"),
    "revoke_then_takeover": ("revokedTakeover", "NeverRevokedTakeover"),
    "late_receipt": ("none", "NeverLateReceipt"),
    "late_start_after_lapse": ("lateAfterLapse", "NeverLateAfterLapse"),
    "late_start_after_age": ("lateAfterAge", "NeverLateAfterAge"),
    "crash_before_commit": ("cutBeforeCommit", "NeverDoneAfterCutBeforeCommit"),
    "crash_after_commit": ("cutAfterCommit", "NeverDoneAfterCutAfterCommit"),
    "crash_after_consume": ("cutAfterConsume", "NeverHeldAfterCutAfterConsume"),
    "crash_after_start": ("cutAfterStart", "NeverDoneAfterCutAfterStart"),
    "settle_receipt_then_takeover": ("receiptFirst", "NeverSettledReceiptThenTakeover"),
    "settle_takeover_then_receipt": (
        "takeoverFirst",
        "NeverSettledTakeoverThenReceipt",
    ),
    "held_reassigned_with_receipt": ("none", "NeverHeldReassignedWithReceipt"),
}
# Stories that need an order of steps; their properties live in Reach.tla.
ORDERED = (
    "NeverStartAfterSlotWasTaken",
    "NeverSettledAfterCrashMidRun",
    "NeverHeldWithReceiptAfterCrashMidRun",
)


def cases() -> dict[
    str, tuple[dict[str, object], tuple[str, ...], tuple[str, ...], str]
]:
    """name -> (constants, invariants, properties, expected rule or PASS)."""
    # duplicate delivery and an unreadable target together did not end in nine
    # minutes with the rules of the twelve points, so Model leaves duplicates out
    found = {"Model": ({**DESIGN, "Dups": False}, RULES, PROPERTIES, "PASS")}
    for scope, change in SCOPES.items():
        if scope == "pending":  # its witnesses only; see "pending_narrow"
            continue
        props = PROPERTIES if scope in PROJECTED else NO_PROJECTION
        found[f"Model_{scope}"] = ({**DESIGN, **change}, RULES, props, "PASS")
    for name, (scope, change, rule) in PLANTED.items():
        props = PROPERTIES if scope in ("", *PROJECTED) else NO_PROJECTION
        constants = {**DESIGN, **SCOPES.get(scope, {}), **change}
        found[name] = (constants, RULES, props, rule)
    for name, (scope, watch, rule) in NEW_REACHED.items():
        constants = {**DESIGN, **SCOPES.get(scope, {}), "Watch": f'"{watch}"'}
        found[f"wit_{name}"] = (constants, (rule,), (), rule)
    found["strict_projection"] = (DESIGN, (), ("ProjectionStrict",), "ProjectionStrict")
    for name, (change, rule) in FAULTS.items():
        inv = () if rule in PROPERTIES else (rule,)
        prop = (rule,) if rule in PROPERTIES else ()
        constants = {**DESIGN, **change}
        # refuses_all passes "never clean": the fault is that the story is gone
        expected = "PASS" if name == "refuses_all" else rule
        found[f"mut_{name}"] = (constants, inv, prop, expected)
        # The restored control of every other fault IS the case Model: the same
        # constants, with this rule among all the others. refuses_all's is wit_clean.
    for name, (watch, rule) in REACHED.items():
        stopped = {"Crashes": True, "Deaths": True} if name.startswith("crash") else {}
        found[f"wit_{name}"] = (
            {**DESIGN, **stopped, "Watch": f'"{watch}"'},
            (rule,),
            (),
            rule,
        )
    # the new number given while the earlier run lives; checked on its own rule,
    # because a verdict that changes a marked line breaks an older rule as well
    found["p13_number_while_run_lives"] = (
        {**DESIGN, **SCOPES["exit_reopen"], "ReopenTakesLiveRun": True},
        (),
        ("NewAttemptOnlyAfterTheRun",),
        "NewAttemptOnlyAfterTheRun",
    )
    constants = found["p03_old_receipt_ends_pending"][0]
    found["p03_old_receipt_ends_pending_by_its_rule"] = (
        constants,
        (),
        ("PendingNotEndedByOldReceipt",),
        "PendingNotEndedByOldReceipt",
    )
    # point 3: a revision after the start is pending, so this old story is gone
    constants, inv, prop, _ = found["wit_held_reassigned_with_receipt"]
    found["wit_held_reassigned_with_receipt"] = (
        {**constants, "Dups": False},
        inv,
        prop,
        "PASS",
    )
    found["wit_start_after_slot_was_taken"] = (
        DESIGN,
        (),
        ("NeverStartAfterSlotWasTaken",),
        "NeverStartAfterSlotWasTaken",
    )
    stopped_after = {
        **DESIGN,
        "Crashes": True,
        "Deaths": True,
        "Watch": '"cutAfterStart"',
    }
    # violated: a successor settles that line by the mark's identity
    found["chk_no_settle_after_crash_mid_run"] = (
        stopped_after,
        (),
        ("NeverSettledAfterCrashMidRun",),
        "NeverSettledAfterCrashMidRun",
    )
    # where the statement by lease generation differs from the one on the mark
    found["old_statement_by_generation"] = (
        {**DESIGN, "Watch": '"genSettle"'},
        ("NoStaleSettleByGeneration",),
        (),
        "NoStaleSettleByGeneration",
    )
    found["wit_held_with_receipt_after_crash"] = (
        stopped_after,
        ("NeverHeldWithReceiptAfterCrashMidRun",),
        (),
        "NeverHeldWithReceiptAfterCrashMidRun",
    )
    return found


def _text(value: object) -> str:
    return str(value).upper() if isinstance(value, bool) else str(value)


def config(
    constants: dict[str, object], inv: tuple[str, ...], prop: tuple[str, ...]
) -> str:
    lines = [f"CONSTANT {key} = {_text(value)}" for key, value in constants.items()]
    lines.append("SPECIFICATION Spec")
    lines += [f"INVARIANT {name}" for name in inv]
    lines += [f"PROPERTY {name}" for name in prop]
    lines.append("CHECK_DEADLOCK FALSE")
    return "\n".join(lines) + "\n"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(name: str, jar: str, java: str) -> str:
    constants, inv, prop, expected = cases()[name]
    cfg = MODEL_DIR / f"{name}.cfg"
    cfg.write_text(config(constants, inv, prop))
    model = "Reach.tla" if any(p in ORDERED for p in (*inv, *prop)) else MODEL
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for source in (*MODULES, cfg):
            shutil.copy(source, work / source.name)
        started = time.monotonic()
        try:
            done = subprocess.run(
                [
                    java,
                    "-Xmx4g",
                    "-XX:+UseParallelGC",
                    "-XX:ParallelGCThreads=4",
                    "-cp",
                    jar,
                    "tlc2.TLC",
                    "-config",
                    cfg.name,
                    "-workers",
                    "4",
                    "-metadir",
                    str(work / "states"),
                    model,
                ],
                cwd=work,
                capture_output=True,
                text=True,
                timeout=LIMIT_SECONDS,
                check=False,
            )
            output, code = done.stdout + done.stderr, done.returncode
        except subprocess.TimeoutExpired as error:
            output, code = str(error.stdout or ""), None
        seconds = round(time.monotonic() - started)
    output = output.replace(tmp, "<work>")
    # no local path or machine line is recorded
    output = re.sub(r"jar:file:[^!]*!", "jar:file:<jar>!", output)
    output = re.sub(r"/tmp/tlc-\d+", "<tlc>", output)
    output = re.sub(r" \[pid: \d+\] \([^)]*\)\.", ".", output)
    # one newline at the end and none at a line's end, so that the commit hooks
    # leave the recorded bytes, and therefore their digest, as they are
    output = "\n".join(line.rstrip() for line in output.splitlines()).rstrip("\n")
    output += "\n"
    (RESULTS / f"{name}.out").write_text(output)
    counts = re.findall(r"(\d+) states generated, (\d+) distinct states", output)
    states, distinct = counts[-1] if counts else ("?", "?")
    broken = re.search(r"(?:Invariant|Action property) (\w+) is violated", output)
    if code is None:
        result = "DID-NOT-END"
    elif broken:
        result = f"VIOLATED {broken.group(1)}"
    elif code == 0 and "No error has been found" in output:
        result = "PASS"
    else:
        # a property from an INSTANCE is reported by its line, not its name
        line = re.search(
            r"Action property line (\d+).*? of module (\w+) is violated", output
        )
        result = "ERROR"
        if line and line[2] == "PlacerGrant":
            # a step of the grant model itself: the property asked for it
            result = f"VIOLATED {prop[0]}" if prop else "ERROR"
        elif line:
            text = (ROOT / "placer_queue_grant" / f"{line[2]}.tla").read_text()
            named = re.findall(
                r"^(\w+) ==", "\n".join(text.splitlines()[: int(line[1])]), re.M
            )
            result = f"VIOLATED {named[-1] if named else prop[0]}"
    want = "PASS" if expected == "PASS" else f"VIOLATED {expected}"
    return (
        f"{name} cfg_sha256={sha(cfg)} out_sha256={sha(RESULTS / f'{name}.out')} "
        f"states={states} distinct={distinct} seconds={seconds} "
        f"result={result} expected={want.replace(' ', ':')} ok={'yes' if result == want else 'NO'}"
    )


def main(argv: list[str]) -> int:
    jar = os.environ.get("TLA2TOOLS_JAR")
    java = os.environ.get("JAVA") or shutil.which("java")
    if not jar or not java:
        raise SystemExit("set TLA2TOOLS_JAR and JAVA")
    RESULTS.mkdir(exist_ok=True)
    header = [f"tlc: jar_sha256={sha(Path(jar))}"] + [
        f"model: {m.name} sha256={sha(m)}" for m in MODULES
    ]
    failed = 0
    for name in argv or list(cases()):
        summary = RESULTS / "SUMMARY.txt"
        line = run(name, jar, java)
        print(line, flush=True)
        failed += line.endswith("ok=NO")
        kept = []
        if summary.exists():
            kept = [
                row
                for row in summary.read_text().splitlines()
                if not row.startswith(("tlc:", "model:", f"{name} "))
            ]
        summary.write_text("\n".join([*header, *kept, line]) + "\n")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
