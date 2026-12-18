# Stopped-run table for the codererun3-1620 run (OMN-26661, AC1)

Source: lane codestop-1720, read 2026-11-24T17:14Z to 17:20Z on the host that ran the trial, from the run's kept per-run records (`out/*.json`, `agg.txt`, `harness4.py`, `req/`) and the run report `codererun3-1620-2026-11-24T1654Z.md`. Every figure below was computed in the shell from those records by that lane; this change copies the result and does not recompute it, because the raw per-run folder was not kept beyond the host that ran it (see the last section). Of 36 runs, 4 ended on a final answer (all Qwen3.8-27B) and 32 stopped on a harness limit: 18 Inkling-2-Mini (16 on the 30-turn limit, 2 on the 600 s wall) and 14 Qwen3.8-27B (all on the 30-turn limit).

Gate reading: this file is the AC1 table that the local Done gate item `dod-omn26661-ac1-stopped-run-table` reads. It carries one row per stopped run and the per-model rates. The AC1 falsifier "a cause not shown by its transcript" holds only for the causes the kept records can show: reading, editing and waiting for tokens. `repeating` and `tool error` are shown for no run and are not excluded for any run, because the kept records hold tool names and token counts, not commands, tool outputs or reasoning. A rerun that keeps the full message list per turn is what closes that gap (AC5).

## How the columns are made (read before the table)
- tok/s = completion tokens / `agent_wall_s` of the run. It is a lower bound on generation speed: the wall includes prompt processing of the whole conversation each turn (about 14,000 to 16,000 prompt tokens per turn on average), tool execution time, and 4 (Inkling) or 2 (Qwen) runs sharing a server. The kept data has no per-turn time, so generation speed alone cannot be separated out.
- tok/turn = completion tokens / turns.
- "result tok median" = for each turn, the next turn's prompt tokens minus this turn's prompt tokens minus this turn's completion tokens: the size of the tool result the model received. A proxy (chat-template overhead is inside it). `bash` results are cut by the harness to 4000 chars (first 1500 + last 2500, `trunc` in `harness4.py`), `read_file` to 300 lines or 9000 chars; "at cap" counts results of 900 tokens or more, which is where a 4000-char cut lands.
- "repeated sizes" = results of 200 tokens or more whose exact token size equals an earlier result in the same run; a weak sign of the same output twice, not proof (commands are not kept).
- cause: the five names of AC1 are reading, editing, repeating, waiting for tokens, tool error. From the kept data: reading = only bash/read_file calls, no write, no changed file; editing = a changed file; waiting for tokens = the run ended on the wall clock inside long generations; repeating and tool error are not shown for any run (see section 3).

## Table of the 32 stopped runs

| run | model | stop | turns | wall s | completion tok | tok/s | tok/turn | result tok median (cap ~1000-1400) | results at cap | repeated sizes | file changed | grader rc | doing when stopped (from kept data) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| r0-code-1_r0 | Inkling-2-Mini | max_turns | 30 | 166 | 1983 | 11.9 | 66 | 1265 | 22/29 | 1 | 0 | 2 | reading (bash 31, no write) |
| r0-code-1_r1 | Inkling-2-Mini | max_turns | 30 | 73 | 2223 | 30.4 | 74 | 1343 | 21/29 | 0 | 0 | 2 | reading (bash 31, no write) |
| r0-code-1_r2 | Inkling-2-Mini | max_turns | 30 | 36 | 2116 | 58.0 | 71 | 1279 | 22/29 | 3 | 0 | 2 | reading (bash 31, no write) |
| r1-code-0_r0 | Inkling-2-Mini | max_turns | 30 | 432 | 14371 | 33.3 | 479 | 435 | 12/29 | 0 | 0 | 1 | reading (bash 30, no write) |
| r1-code-0_r1 | Inkling-2-Mini | wall_timeout | 28 | 586 | 33198 | 56.6 | 1186 | 500 | 8/27 | 0 | 0 | 1 | waiting for tokens (long reasoning turns: max single turn 6616 tok) after reading only |
| r1-code-0_r2 | Inkling-2-Mini | max_turns | 30 | 153 | 10105 | 65.9 | 337 | 523 | 13/29 | 0 | 0 | 1 | reading (bash 30, no write) |
| r2-code-0_r0 | Inkling-2-Mini | wall_timeout | 29 | 672 | 26561 | 39.5 | 916 | 472 | 10/28 | 0 | 0 | 2 | waiting for tokens (long reasoning turns: max single turn 8159 tok) after reading only |
| r2-code-0_r1 | Inkling-2-Mini | max_turns | 30 | 340 | 24215 | 71.2 | 807 | 278 | 10/29 | 1 | 1 | 2 | editing (changed 1 file via bash, grader still failed) |
| r2-code-0_r2 | Inkling-2-Mini | max_turns | 30 | 244 | 21464 | 88.0 | 715 | 503 | 8/29 | 0 | 0 | 2 | reading (bash 30, no write) |
| r3-code-0_r0 | Inkling-2-Mini | max_turns | 30 | 329 | 10167 | 30.9 | 339 | 859 | 14/29 | 2 | 0 | 1 | reading (bash 30, no write) |
| r3-code-0_r1 | Inkling-2-Mini | max_turns | 30 | 81 | 5289 | 65.0 | 176 | 1002 | 15/29 | 0 | 0 | 1 | reading (bash 30, no write) |
| r3-code-0_r2 | Inkling-2-Mini | max_turns | 30 | 72 | 4801 | 66.4 | 160 | 907 | 15/29 | 0 | 0 | 1 | reading (bash 30, no write) |
| r3-code-1_r0 | Inkling-2-Mini | max_turns | 30 | 140 | 6857 | 48.8 | 229 | 1009 | 16/29 | 4 | 0 | 1 | reading (bash 30, no write) |
| r3-code-1_r1 | Inkling-2-Mini | max_turns | 30 | 91 | 6988 | 77.0 | 233 | 884 | 14/29 | 1 | 0 | 1 | reading (bash 29/read_file 1, no write) |
| r3-code-1_r2 | Inkling-2-Mini | max_turns | 30 | 90 | 6357 | 70.4 | 212 | 959 | 15/29 | 0 | 0 | 1 | reading (bash 24/read_file 6, no write) |
| r4-code-0_r0 | Inkling-2-Mini | max_turns | 30 | 129 | 4891 | 37.8 | 163 | 1006 | 16/29 | 0 | 0 | 1 | reading (bash 32, no write) |
| r4-code-0_r1 | Inkling-2-Mini | max_turns | 30 | 167 | 11374 | 68.1 | 379 | 1148 | 18/29 | 0 | 0 | 1 | reading (bash 30, no write) |
| r4-code-0_r2 | Inkling-2-Mini | max_turns | 30 | 102 | 7592 | 74.3 | 253 | 783 | 12/29 | 1 | 0 | 1 | reading (bash 30, no write) |
| r0-code-1_r0 | Qwen3.8-27B | max_turns | 30 | 214 | 2128 | 9.9 | 71 | 1070 | 16/29 | 0 | 0 | 2 | reading (bash 23/read_file 12, no write) |
| r0-code-1_r1 | Qwen3.8-27B | max_turns | 30 | 189 | 2457 | 13.0 | 82 | 1097 | 20/29 | 0 | 0 | 2 | reading (bash 38, no write) |
| r0-code-1_r2 | Qwen3.8-27B | max_turns | 30 | 233 | 2174 | 9.3 | 72 | 1034 | 19/29 | 3 | 0 | 2 | reading (bash 31/read_file 1, no write) |
| r2-code-0_r0 | Qwen3.8-27B | max_turns | 30 | 223 | 2365 | 10.6 | 79 | 445 | 8/29 | 0 | 0 | 2 | reading (bash 29/read_file 1, no write) |
| r2-code-0_r1 | Qwen3.8-27B | max_turns | 30 | 247 | 2158 | 8.7 | 72 | 446 | 4/29 | 1 | 0 | 2 | reading (bash 29/read_file 1, no write) |
| r2-code-0_r2 | Qwen3.8-27B | max_turns | 30 | 285 | 2654 | 9.3 | 88 | 347 | 5/29 | 0 | 0 | 2 | reading (bash 28/read_file 3, no write) |
| r3-code-0_r0 | Qwen3.8-27B | max_turns | 30 | 112 | 2259 | 20.3 | 75 | 323 | 4/29 | 0 | 0 | 1 | reading (bash 27/read_file 3, no write) |
| r3-code-0_r1 | Qwen3.8-27B | max_turns | 30 | 141 | 2633 | 18.7 | 88 | 289 | 4/29 | 0 | 1 | 0 | editing (edit_file used, passed grader at turn cap) |
| r3-code-0_r2 | Qwen3.8-27B | max_turns | 30 | 80 | 2357 | 29.3 | 79 | 459 | 5/29 | 0 | 0 | 1 | reading (bash 29/read_file 2, no write) |
| r3-code-1_r0 | Qwen3.8-27B | max_turns | 30 | 98 | 2318 | 23.7 | 77 | 811 | 13/29 | 1 | 0 | 1 | reading (bash 30, no write) |
| r3-code-1_r1 | Qwen3.8-27B | max_turns | 30 | 52 | 2436 | 46.7 | 81 | 711 | 9/29 | 0 | 0 | 1 | reading (bash 27/read_file 10, no write) |
| r3-code-1_r2 | Qwen3.8-27B | max_turns | 30 | 92 | 2729 | 29.8 | 91 | 791 | 12/29 | 1 | 0 | 1 | reading (bash 25/read_file 6, no write) |
| r4-code-0_r1 | Qwen3.8-27B | max_turns | 30 | 253 | 2507 | 9.9 | 84 | 806 | 14/29 | 0 | 0 | 1 | reading (bash 32/read_file 1, no write) |
| r4-code-0_r2 | Qwen3.8-27B | max_turns | 30 | 49 | 2346 | 48.2 | 78 | 728 | 12/29 | 0 | 0 | 1 | reading (bash 23/read_file 8, no write) |

| model | stopped runs | completion tok | wall s | tok/s (sum tok / sum wall) | turns | tok/turn | prompt tok/turn | tool results at cap | results <=15 tok |
|---|---|---|---|---|---|---|---|---|---|
| Inkling-2-Mini | 18 | 200552 | 3906 | 51.3 | 537 | 373.5 | 15974 | 261 of 519 | 51 |
| Qwen3.8-27B | 14 | 33521 | 2266 | 14.8 | 420 | 79.8 | 14375 | 145 of 406 | 0 |

Per model, stopped runs only: Inkling-2-Mini 18 runs, 200,552 completion tokens in 3,906 s = 51.3 tok/s (per-run 11.9 to 88.0, median 61.5), 373.5 tok/turn over 537 turns; Qwen3.8-27B 14 runs, 33,521 completion tokens in 2,266 s = 14.8 tok/s (per-run 8.7 to 48.2, median 15.9), 79.8 tok/turn over 420 turns. All 36 runs, from the codererun3 report section 5.1: Inkling 11,141 completion tokens per run, Qwen 2,086. Inkling's tok/turn is 4.7 times Qwen's: Inkling runs with default reasoning effort, Qwen in non-thinking mode (`enable_thinking false`). Per-model tok/s above are not comparable as model speeds: different servers (vLLM for Inkling, llama.cpp for Qwen), different concurrency.

Causes counted over the 32: reading 30, editing 2 (one Inkling edit through bash that did not pass, one Qwen `edit_file` that passed at the turn cap), waiting for tokens 2 (the two Inkling wall_timeout runs, which were also reading: neither changed a file). Repeating: 0 shown. Tool error: 0 shown (0 invalid tool calls in all 1,042 calls of the 36 runs; no `request_error`, `length`, `empty_turn` or `context_budget` stop in any run; largest prompt in a stopped run 41,669 tokens against budgets of 200,000 and 100,000).

## Causes the kept records cannot show
- Repeating: 0 shown. For no one of the 32 runs can it be shown or excluded. The kept record of a run holds, per turn, the finish reason, prompt tokens, completion tokens, tool names and the first 200 characters of assistant text, and no command text or tool output, so a run that ran the same command twice looks the same as one that ran two different commands. The "repeated sizes" column is a weak sign only.
- Tool error: 0 shown. For no one of the 32 runs can it be shown or excluded per run. The record holds no tool output, so a failed command is not told from a command that printed nothing. What the record does show is run-wide: 0 invalid tool calls in all 1,042 calls of the 36 runs, and no request-error stop.
- The rows above therefore name only the causes the kept records can show (reading 30, editing 2, waiting for tokens 2). A rerun that keeps the full message list per turn is what closes this gap.

## What the readings support, and what they do not
- 32 of 36 runs ended on the harness's 30-turn (30 runs) or 600 s (2 runs) limit. For those runs the readings support "ended by a limit, reading or generating at that moment", not "failed". The Inkling 0 of 18 and Qwen 5 of 18 are readings of this harness at these limits with prompts that name no file.
- What each run was doing is known to the level of tool names and token counts only. Commands, tool outputs and reasoning were not kept, so "repeating" and "tool error" can be neither shown nor excluded per run, and AC1's falsifier ("a cause not shown by its transcript") fails for any cause beyond reading/editing/waiting; a rerun that keeps the full message list per turn is needed to close it.
- tok/s here is a wall-clock rate including prompt processing, tools and shared-server load; it is not a generation speed. n = 18 Inkling and 14 Qwen stopped runs, one rep set per task, one time of day; the per-run tok/s spreads 11.9 to 88.0 and 8.7 to 48.2.
- The "at cap" and "result tok" columns are token-delta proxies, not read outputs.
- Nothing here ranks the models. Qwen's 4 final-answer runs and 1 turn-limit pass came on the three tasks (r1-code-0, r3-code-0, r4-code-0) where its first edit fell at turn 3 to 21; the other three tasks were not passed by either.
- Old run (6 of 22): not read at source; item 4 is a comparison against the harness copies and the reports on the run host only.
- Qwen thinking mode was not measured in codererun3 (its report says so); no reading here about it.
