---------------------------- MODULE PausedBefore -----------------------------
(* The paused launcher in the finished model (../placer_start). Nothing of the
   finished model is changed: one property is added. A launcher marks, pauses,
   its lease lapses, another placer takes the line, and the first one wakes and
   makes the first physical start. Expected result: VIOLATED. *)
EXTENDS PlacerStart

NoStartAfterTakeover ==
  [][\A s \in SendIds :
       (sends[s].st # "running" /\ sends'[s].st = "running")
         => line.owner = sends[s].by]_vars
=============================================================================
