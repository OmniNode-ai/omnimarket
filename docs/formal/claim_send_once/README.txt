ClaimSendOnce: one claim of a stored approval allows one request
===============================================================

Files
-----
ClaimSendOnce.tla   the model; its header says what it models. It adapts design B of
                    consume_once/ConsumeOnce.tla (mark before the act) as its own module
Model.cfg           the design: two calls, two grants, two restarts, one stale write
mut_*.cfg           planted wrong designs; each must violate a property
obs_*.cfg           observations of identical calls sharing one write id; no error
wit_sends.cfg       reachability witness: violated, so a request can be sent
results/            one TLC output per configuration

The results come from TLC (tla2tools v1.8.0, in a container) run while the design was made.
They were not run again when the files were added here, and no test reads them.

Not modelled: the read of the ticket, a command delivered twice by the write node, the
stored verdict record, and liveness.
