LabStablePromote: promotion and rollback of the lab stable pin (OMN-27239, plan section 4.3)
Files: LabStablePromote.tla (model), base.cfg and base_rollback_at_quota.cfg (design), M1..M4 (one mutant per
knob), wit_*.cfg (witnesses), results/SUMMARY.txt (sha256 of
the model, each config and each output), VERDICT.txt (verdict and the requirements the node builds to).
Run each config of the matrix (base, base_rollback_at_quota, M1_no_fence, M2_no_watchdog, M3_no_quiesce,
M4_no_rollforward, wit_promoted, wit_restored, wit_stale_refused, wit_watchdog_used, wit_rolled_back_at_quota)
from formal/lab_stable_promote with:
  java -XX:+UseParallelGC -Xmx2g -cp tla2tools.jar tlc2.TLC -deadlock -config <cfg>.cfg -workers 2 LabStablePromote.tla
TLC exits 0 on no error and 12 on a violation (13 for a violated temporal property); the output goes to results/<cfg>.out.
Followed: formal/throughput_tick and formal/lander_lease.
