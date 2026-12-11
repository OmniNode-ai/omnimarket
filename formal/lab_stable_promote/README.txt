LabStablePromote: promotion and rollback of the lab stable pin (OMN-27239, plan section 4.3)
Files: LabStablePromote.tla (model), base.cfg and base_rollback_at_quota.cfg (design), M1..M4 (one mutant per
knob), wit_*.cfg (witnesses), run_tlc.sh (runs the matrix, writes results/), results/SUMMARY.txt (sha256 of
the model, each config and each output), VERDICT.txt (verdict and the requirements the node builds to).
Run: TLA2TOOLS_JAR=<jar> JAVA=<java> formal/lab_stable_promote/run_tlc.sh
Followed: formal/throughput_tick and formal/lander_lease.
