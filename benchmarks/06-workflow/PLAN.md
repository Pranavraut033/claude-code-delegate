# Benchmark 6 plan: delegate loop vs a Workflow script (ultracode)

Question: does a Workflow script replace the delegate plugin's orchestration for Claude workers, at equal quality?

**Job** (one repo, 4 clusters, disjoint folders): c1 CSV report (01-small T2, `shop_csv/`, haiku); c2 bug fixes
(01-small T3, `shop_bugs/`, sonnet); c3 tickets 00-14 and c4 tickets 15-29 (04-bare judgment, haiku).
Every arm gets the same task text (`tasks/cN.md`) and the same visible check per cluster.

| Arm | Orchestration | Worker models |
|---|---|---|
| D | delegate: `delegate_start` ×4, Agent ×4 (`delegate:worker`, medium effort), `delegate_verdict` ×4; at most one fix-up | tiers above |
| W | one Workflow script, 4 agents, effort medium, no delegate tools; checks run once by the orchestrator | tiers above |
| U | ultracode as it comes: one Workflow script, model and effort inherited (Opus), plus one batch verifier | inherited |

D is the direct loop (SKILL.md §3). The Sonnet-manager path (§8) is NOT measured. `lend=[]` in D, for parity.
Arms run one after another; fresh repo each. n = 1 per arm, no reruns.

**Measure:** orchestrator calls and tokens (this session's transcript between the arm's start and end marks); worker
tokens per model (transcripts, one count per message id); wall time; hidden checks; files changed out of scope; fix-ups.
Cost = list-price weighting of the same counts.

**Decision rule (fixed before running)**
- W matches D on hidden checks and scope, with fewer orchestrator calls → scripts should run the Claude clusters; the
  Sonnet manager has no case left for Claude-only jobs.
- W misses something D's verdict caught → keep the verdict as a required step after the script.
- U costs clearly more than W at equal quality → "always set the model" is the part of delegate that must survive.
- D equals or beats W on orchestrator calls → leave the skill alone.
