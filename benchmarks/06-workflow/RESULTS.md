# Benchmark 6: delegate loop vs Workflow scripts (ultracode)

Run 2026-12-21, delegate 0.14.1 plus the transcript fix below, Opus 5.6 orchestrator, under `~/agy-bench/workflow/`. n = 1 per arm.
Plan and decision rule: `PLAN.md`. Token counts per worker: `raw.txt`.

| Arm | Workers | Hidden checks c1 / c2 | Tickets: category, urgency exact | Scope | Worker tokens | Worker cost | Worker wall |
|---|---|---|---|---|---:|---:|---:|
| D delegate loop | 3 Haiku + 1 Sonnet, `delegate:worker` | 6/6, 5/5 | 28/30, 28/30 | clean | 464k | $0.115 | 31 s |
| W tiered script | 3 Haiku + 1 Sonnet, default agent | 6/6, 5/5 | 28/30, 29/30 | clean | 1,383k | $0.247 | 44 s |
| U ultracode default | 4 Opus + 1 Opus verifier | 6/6, 5/5 | 28/30, 29/30 | clean | 1,326k | $1.822 | 47 s |
| **H delegate + script** | 3 Haiku + 1 Sonnet, `delegate:worker` | 6/6, 5/5 | 28/30, 27/30 | clean | 522k | $0.115 | 56 s |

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
