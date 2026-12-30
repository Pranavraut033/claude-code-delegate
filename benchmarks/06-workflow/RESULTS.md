# Benchmark 6: delegate loop vs Workflow scripts (ultracode)

Run 2026-12-21, delegate 0.14.1 plus the transcript fix below, Opus 5.6 orchestrator, under `~/agy-bench/workflow/`. n = 1 per arm.
Plan and decision rule: `PLAN.md`. Token counts per worker: `raw.txt`.

| Arm | Workers | Hidden checks c1 / c2 | Tickets: category, urgency exact | Scope | Worker tokens | Worker cost | Worker wall |
|---|---|---|---|---|---:|---:|---:|
| D delegate loop | 3 Haiku + 1 Sonnet, `delegate:worker` | 6/6, 5/5 | 28/30, 28/30 | clean | 464k | $0.115 | 31 s |
| W tiered script | 3 Haiku + 1 Sonnet, default agent | 6/6, 5/5 | 28/30, 29/30 | clean | 1,383k | $0.247 | 44 s |
| U ultracode default | 4 Opus + 1 Opus verifier | 6/6, 5/5 | 28/30, 29/30 | clean | 1,326k | $1.822 | 47 s |
| **H delegate + script** | 3 Haiku + 1 Sonnet, `delegate:worker` | 6/6, 5/5 | 28/30, 27/30 | clean | 522k | $0.115 | 155 s |

Cost = list price (5-minute cache writes), workers only. All arms missed the same two ticket categories (01, 12), both arguable.
No arm needed a fix-up.

**Orchestrator turns** (one turn re-reads this session's context, ~165k tokens, about $0.03-0.05): D 3 plus up to one wake-up per worker
notice; H 3 plus one notice, whatever the cluster count; W and U 2 (launch, check).

## What it says
- **Quality was equal**, but the job was easy enough that every arm hit the ceiling. It cannot show whether Opus is better on hard work.
- **Default ultracode cost 16x D** for the same result, verifier included; its verifier found no blocking problem because there was none.
- **A tiered script without `delegate:worker` cost 2.1x**: default agents start with a prompt of about 40k tokens or more, delegate's with far less.
- **H keeps D's worker cost with a fixed number of turns**, and gives verified verdicts (4/4 `clean`).
- By the rule: scripts should run the Claude clusters, "always set the model" must survive, and the verdict stays. No arm had a
  failure for the verdict to catch, so its value was not tested here.

## Bugs found
- Verdicts hung at `running` for every subagent job: current Claude Code writes lines before the prompt in the worker's transcript, and the server
  read only line 1. Fixed, with workflow transcripts (`subagents/workflows/<run>/`) supported and a self-test for both.
- D's c3/c4 verdicts were not `clean`: my spec gave both the whole `summaries/` folder. H used file globs and was clean.

## Deviations and limits
- H was added after the plan. W and U ran at the same time as each other and overlapped D's end, so wall times are approximate.
- D's and H's verdicts were read with the fixed server code run from the repo, because the session's server was still 0.14.1.
- The Sonnet manager and agy were not run. Limiting the manager to agy and long jobs rests on the turn count above, not a measurement.

## Addendum: the same job on agy (arm A, run later the same day)
Same four briefs and checks, `backend="agy"`; the server picked Gemini Helium medium for both tiers. Four parallel jobs, one waiter, no fix-ups.

| Worker tokens | D: Claude workers | A: agy workers |
|---|---:|---:|
| Claude | 464,462 | 0 |
| Gemini | 0 | 378,482 |
| of which new input (uncached + cache writes) | 100,797 | 102,133 |
| of which cache reads | 345,165 | 259,824 |
| of which output (agy: thinking included) | 18,500 | 16,525 |
| Worker cost, list price | $0.115 | $0.277 + cache reads (price not in `models.json`) |
| Orchestrator turns (Opus) | 4 | 5 (one was the allow-list change) |
| Longest worker | 31 s | 33 s |
| Hidden checks c1 / c2 | 6/6, 5/5 | 6/6, 5/5 |
| Tickets: category, urgency exact | 28/30, 28/30 | 29/30, 29/30 |

Per agy job (uncached input / cache reads / output): c1 26,428 / 73,341 / 3,983; c2 32,726 / 100,391 / 4,070; c3 21,320 / 42,876 / 4,117;
c4 21,659 / 43,216 / 4,355. Gemini quota: 5-hour 100% to 98%, weekly 38% to 37% (shared with other sessions).

- agy moved all worker tokens off Claude at equal quality and speed. Orchestration stays on Claude either way.
- **`tokens` in verdicts and the scoreboard is not comparable across backends:** agy's total leaves out cache reads, Claude's includes them.
  agy's verdicts said 118,658 in all here; on Claude's counting it is 378,482. Fixed in v0.15.1.
- Correction (2026-12-30): arm H's wall time was listed as 56 s; `raw.txt` has 155 s.
- n = 1, an easy job. agy had one MCP server enabled (unrelated to the job), so it was not fully bare. c1 to c4 had 5 allow-list rules, removed after.
