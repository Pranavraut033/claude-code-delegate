---
name: delegate
description: Plan a multi-file job on the strongest model, cut it into clusters of related tasks, and hand each cluster to the cheapest worker that will finish it — a Claude Code subagent on Haiku (mechanical), Sonnet (judgment) or Opus (creative, with the user's OK), the Antigravity CLI (agy), or another command-line agent (Codex, opencode) — through the delegate MCP server, which snapshots the tree, guards the worker, runs your checks and returns one verdict. Use when the user says /delegate, "orchestrate this", "fan this out to subagents", "hand this to agy/Gemini/codex/opencode", for multi-file builds or the same change across many files, long unattended runs (renders, build chains, test suites), reading volume too large for this session's context, or when Claude's usage limit is nearly spent. Not for work this session can finish in a few calls, and not for decisions — those stay here.
---

# /delegate — plan here, a cheap worker builds, one verdict comes back

Roles: **this session** plans, decides and writes each brief with machine checks; a **worker** does the
mechanical work in place; the **user** watches the run and reviews the diff; this session reads **one verdict**
(a light audit) and reads diffs only when the verdict flags something or the user asks. Evidence tags: [ours] =
our benchmarks and session logs (README, JOURNEY.md), [ext] = `references/orchestration.md`.

## Invocation

- **A prompt that says "you are the delegate manager"** — go to §8 and nothing else.
- **`/delegate [task]`** — from here on, decide for every job in this session whether to delegate it, by §0,
  and say in one line why or why not. With a task, start on it.
- **`/delegate --usage [folder]`** — the same, plus keep `DELEGATE-LOG.md` in `folder` (default: the repo
  root) for the user to hand back for review. Append only, never rewrite old rows:

```
## Owner meter
| when | Claude 5-hour % | Claude weekly % |          ← ask the user before the first job and after the last

## Jobs                                                ← one row per job, delegated or done by you
| # | job id | task | worker (haiku/sonnet/opus/agy/self) | rounds | worker tokens | orchestrator_calls |
  denials | state | clean | protected_changed / unattributed | checked on disk | cascade (re-tags) | fixes, by whom |

## Friction                                            ← one line per problem
- date | job id | guard / verdict / report / brief / tool bug | what happened | cost (calls, minutes)
```

Numbers come from the verdict, never from memory; rounds and tokens are cumulative per job, so log the final
values once. Don't edit the log while a worker runs (the scope check would flag it).

## 0. Do it yourself, or delegate?

Every call this session makes re-reads its whole context; that, not the worker's price, is the cost [ext: one
Sonnet call at 315k cached context ≈ $0.03, a whole Haiku job ≈ $0.02]. In a real 8-job session orchestration
took 13–34 calls per job [ours].
- **Do it yourself** when the job takes under ~3 tool calls, or when briefing and verifying it would take more
  than ~5 calls of yours. Say so in one line.
- **Delegate** when doing it here would pull 10+ files or heavy tool output into this context, when there are
  3+ independent clusters, or for long commands the worker can sit on [ext].
- **Never delegate** visual judgment (images, renders, layout): workers call broken output "verified" [ours].
- Decisions (content, naming, what goes where) are made here and written into the brief.

## 1. Plan into clusters

Plan on the strongest model available; if this session runs on a weaker one and the job is large, say so before
planning. Explore unfamiliar code with an Explore subagent, not by reading it all here.
- **Cluster = tasks that share files or one repeated pattern** ("add soft-delete to five models" is one cluster).
  One worker per cluster. Clusters that write to the same folder get file globs, not the folder, or each one's
  files come back `unattributed` in the other's verdict [ours]. Split only when write sets are disjoint, a dependency forces an order, or the size
  would push a worker past ~100k context.
- **One owner cluster** for migrations, lockfiles, dependency manifests and generated clients; no other cluster
  touches them.
- **Tier each cluster now**, not at dispatch: `haiku` = apply a fixed, already-decided pattern, no design calls,
  no unfamiliar contracts; `sonnet` = diagnosis, ambiguity, multi-step changes where a check can fail for a
  non-obvious reason; unsure → `sonnet`. `agy` per `references/agy.md` (Google quota, long unattended runs): give
  it a tier too, `model="haiku"|"sonnet"|"opus"`: the server picks the cheapest agy model at least as smart as that
  Claude tier at high effort, by `server/models.json` (today Helium; `"neon"`/`"carbon"` by name for harder work).
  `opus` = creative work where quality of voice and invention is the deliverable: prose, copy, naming
  candidates, story/game/world content, original design writing. Not for code that Sonnet can do.
- **Check the record:** `delegate_scoreboard()` gives per model `first_round_pass`, `avg_rounds`, time, tokens
  and `avg_rating`. Where a row is not `thin` (5+ jobs), let it overrule the rules above: a cheap model that
  passes the tier's kind of work goes first, one that keeps failing gets skipped.
- **Opus consent: you ask, the user never has to bring it up.** Tier every creative cluster `opus` on your own,
  whether or not the user mentioned Opus. The server asks for you: the first `model="opus"` start of the session
  returns `ask_user` and starts nothing. Ask that question once with AskUserQuestion, then start again with
  `opus_ok=true|false`. The server keeps the answer for the whole session (every later `/delegate` call, even
  after compaction), so never ask twice; after a no it runs those clusters on Sonnet and says so in `model_note`.
  Already running on Opus with one creative cluster → do it here instead.
- Write the plan to `.claude/plans/<slug>.md`: per cluster the tier, files it owns, tasks, acceptance checks and
  dependencies. The plan becomes the briefs.
- Before dispatch, run `git status` and tell the user which files with uncommitted work the workers will touch.
- Check `CLAUDE_CODE_SUBAGENT_MODEL` is unset or `inherit` (it can override the per-call model).
- At most **2–3 workers at once**, on disjoint files; a dependent cluster starts only after its prerequisite's
  checks pass [ext]. One cluster and an Opus session → just do it here.

## 2. Write the brief and the checks

`delegate_start(brief, cwd, allowed_files, backend="subagent"|"agy"|<CLI worker>, model=<tier from `server/models.json` `subagent_models`: haiku|sonnet|opus|fable> (required: the server errors without it and lists the current tiers), opus_ok=…, checks=[…],
commands=[…], protect=[…], outputs=[…], lend=[…])`. The server wraps the brief in the guard (scope, exact
commands, stay on task, no code smuggled into files a command runs, report shape) — don't repeat those.

```
# Context        static facts: what the project is, formats, where an example lives (exact paths)
# Goal           one sentence: the end state
# Tasks          numbered; each: files, the exact change (before → after for a pattern), done-means,
                 its check and what passing output looks like
# Order          which tasks depend on which; "run each task's check before the next"
# If blocked     "mark it BLOCKED with the reason and continue with the rest"
```

- **`checks`**: machine checks that print pass/fail (tests, a verifier, a lint, a tiny compare). The server runs
  them after the worker finishes, with your permissions, and puts each result in the verdict. Design the check
  before the task; derive invariants from the existing artefact, not from memory [ours: a spec error cost 2
  rounds]. The worker may run them too.
- **`commands`**: every other command line the tasks need, exactly as written (a venv or env var goes in the
  line: `.venv/bin/python3 tools/x.py`). Subagent workers run under this session's own permissions (no gate of
  the plugin's): a command your rules don't allow prompts the user or is refused, so name every one.
- **`protect`**: files the checks depend on (tests, fixtures, the verifier). The worker is told not to edit them
  and the verdict hashes them (`protected_changed`, which makes `clean` false) [ext: read-only tests are the measured fix for test tampering; ours:
  a worker once hid a migration script in `__init__.py` and ran it through the allowed test runner].
- **`outputs`**: files the commands generate (a timeline, a log, a mix), so they don't count as unattributed.
- **`lend`**: skills or files the job needs, inlined into the brief file (default: none, or the
  user's `DELEGATE_LEND`). Lend the one context doc a package needs, not the whole CLAUDE.md (subagent workers start without it).
- **`config`** (launched workers only): `"bare"` leaves out the user's own MCP servers, skills and plugins, `"user"`
  keeps them. Default: bare for agy, user for `codex`/`claude`; opencode has no bare mode. Pass it when the user asks.
- Point at exact paths and line ranges so the worker doesn't explore. Give numbers, not adjectives. When a bug
  has cost time, carry a short "rules that cost hours" block in every later brief in that area.

## 2b. Hand the loop to a Sonnet manager (Opus or Fable sessions, agy or long jobs)

**Claude-only clusters don't need this:** run them from one Workflow script (§3), which takes about 3 turns of yours
however many clusters there are. Use a manager only for a loop a script can't run: agy jobs (a script can't wait on
them), many dependent rounds, or no `Workflow` tool in this session.

The dispatch loop (start, wait, verdict, fix-up) is many cheap-judgment turns, and every turn re-reads this whole
context; on Opus that costs twice what it does on Sonnet. The hand-off itself costs a cold start, a plan
file and a final review, so it only pays off on a long loop. When you are **Opus or Fable**, `start_session` is
available (the desktop app) **and** the loop will be long (**3+ clusters**, an agy or other long-running job, or
this session already past ~100k tokens of context, where each of your turns is expensive), plan here and let a
Sonnet session run the loop. A 1–2 cluster job in a small session: skip this and run §3 yourself.
1. Write the plan as files, so the manager copies nothing: `.claude/plans/<slug>/spec.json` (top-level `cwd`,
   `opus_ok`, `lend`; per cluster `brief_file`, `allowed_files`, `model`, `checks`, `commands`, `protect`,
   `outputs`, and a ready-made `fixup` text for a failed check), one `cN.brief.md` per cluster, and `plan.md` with
   the order, the re-tag path (cluster → higher tier) and the invariants. The server reads the brief and arguments
   itself (`delegate_start(spec=…, cluster="c2")`), so a brief cannot drift on its way to the worker. If any
   cluster is `opus`, settle the Opus question now (§1) and write `opus_ok` into the spec: a new session starts
   with no answer on file.
   **The manager enforces, it does not judge, so put the verification in the plan.** Give every cluster a check
   that fails when the work is wrong (test command, typecheck, lint, an assertion script, even a `grep` for a
   required line), and end `plan.md` with `## Invariants / Do Not Break`, each written as a command in some
   cluster's `checks` where it can be. **No check possible?** Still delegate it, mark it `planner review`, and read
   its diff at review: reading is far cheaper than writing. Do a cluster yourself only when §0 says so (under ~3
   tool calls). The quality saving comes from sampling the risky parts, not from re-doing the cheap ones.
2. Start a fresh Sonnet session (`start_session`, model `sonnet`, fresh context) with this brief, filled in:
   `You are the delegate manager. Invoke the delegate skill and follow §8, Manager mode, only. Plan:
   <abs path to plan.md>, spec: <abs path to spec.json>. Write your report to <plan dir>/report.md.`
3. End your turn. When its note arrives, **review** (§8 closes the loop): read the report file; check every
   `planner review` invariant yourself; read the verdict `sample` for flagged clusters and the full diff for
   factual, user-facing or security work; then `delegate_rate` each job you read. Clusters the manager parked are yours: re-brief or do them here.

## 3. Run it

**Subagent worker (default).** `delegate_start` launches nothing: it snapshots the tree, writes `brief.md`, and
returns `agent`. Pass those fields straight to the Agent tool:
`Agent(subagent_type="delegate:worker", model=…, description=…, prompt=…, run_in_background=true)` — never a
fork (a fork inherits this whole context [ext]). The user watches the worker in the app. End your turn or do
other work; when its completion notice arrives, call `delegate_verdict(job)`.

**Two or more Claude clusters: one Workflow script** (when the `Workflow` tool is available; this section is the
instruction to use it, with or without ultracode). `delegate_start` every cluster in one message, then pass the
returned `agent` fields as `args`, unchanged:
```js
export const meta = { name: 'delegate-clusters', description: 'Run delegate workers on their briefs' }
return await parallel(args.map(a => () => agent(a.prompt, { label: a.description, model: a.model, agentType: 'delegate:worker' })))
```
On its one notice, `delegate_verdict` every job in one message. Always:
- **pass `model` and `agentType`.** Without `model` a script's agents inherit this session's model: the same job cost
  16× as much on Opus (verifier included), with no better result. Without `agentType` they load the full default prompt: 2× [ours,
  benchmark 6]. This holds under ultracode too: extra agents may review or research, but workers stay tiered;
- **take the verdict.** A script returns what its workers claim; only the verdict checks it;
- no `isolation: 'worktree'` (brief and verdict point at the main checkout), and only clusters with disjoint write
  sets in one script; a dependent cluster goes in the next script;
- fix-up: start a new job with the failing output in its brief (messaging a script's worker again is untested).

**agy worker.** `backend="agy"` launches the Antigravity CLI and returns `wait_cmd`/`watch_cmd`; permissions,
quota, models and the hand-off loop are in `references/agy.md`.

**Codex, opencode or another CLI worker.** Only when the user names one or wants that vendor's quota: `backend="codex"`
(`delegate_workers()` lists what is installed), `checks` required, `wait_cmd` as for agy. Read `references/workers.md` first.

**If `delegate_start` comes back rejected or as an error**, run `delegate_status()` before saying nothing
started (the desktop app once ran a declined call [ours]); cancel any job from the last minute that is yours.

## 4. Read the verdict (light audit by default)

`delegate_verdict(job)` runs the checks once and returns: `state`, `tokens` (and `tokens_by_model`),
`orchestrator_calls`, `report` (the worker's per-task block), `edits`, `denied`, `out_of_scope`, `unattributed`,
`protected_changed`, `sibling` (files an overlapping job in the repo owns; not this worker's scope problem), `stat`, `sample` (one changed file's diff, ≤1,500 chars), each check, `all_checks_pass`,
`clean`. Report in ≤3 lines: **done or not** (state, clean, checks, scope, denials) and **quality at a glance**
from `sample`. Then stop reading unless:
- `protected_changed` or `unattributed` is non-empty → say so, read one of those files. Before blaming the worker,
  check its `edits`: in the stored history every protected change came from a parallel job or a checker edited
  in this session mid-run. So don't edit a running job's protected files or checks yourself;
- `denied` is non-empty → the worker hit the guard; decide whether the brief missed a command;
- a check failed → §5.

**Rate it, if you are Opus or Fable.** `delegate_rate(job, score 1-5, rater="<your exact model id>", note)` on
what you read: 1 unusable, 2 heavy fixing, 3 usable with fixes, 4 good, 5 nothing to change. Send it in the same
message as your next call, never as a call of its own. Other models skip this; the server refuses them anyway.

**Full audit only on request**, or for factual, user-facing or security-relevant work, and always a short
consistency read across clusters when there was more than one: read `stat`, then `delegate_diff(job, files=[…])`
— full read for facts, user-visible text, security code and the first file of each new pattern; 1 in 5 of
repeated instances; skip generated outputs a checker validated. Visual output is always yours or the user's to
judge.

## 5. Fix-ups and the completion cascade

Cheap model first, escalate on evidence:
1. Checks fail → `delegate_resume(job, "<numbered fixes, with the failing output>")` returns a `send` text;
   SendMessage it to the **same worker** within ~5 minutes (its cache is still warm [ext]); verdict again.
2. Still failing, or BLOCKED for a judgment reason → re-tag the cluster: new `delegate_start` on `sonnet` with
   the verdict's findings in the brief.
3. Sonnet fails twice → `delegate_discard` what is worse than nothing, tell the user, do it yourself.
Each re-tag goes in the `--usage` log's cascade column, so the tiering in §1 gets better from real misses.
Haiku at low effort stops early or claims done without checking [ext]; the worker agent runs at medium effort
and must run its checks — a Haiku miss on a well-specified mechanical cluster is a brief problem first.

## 6. Session hygiene (cost)

- Plan in one session; dispatch from a small one (this skill + the plan file). `/clear` between unrelated
  phases; write the handoff into the project's STATE file. [ext; ours: a 540k context re-read ~315k per call]
- Don't switch model or effort mid-session — it drops the prompt cache. Neither do long idle gaps.
- Watch `orchestrator_calls` per job; a job above ~5 was probably cheaper done here.
- No polling loops: the completion notice (subagent) or the background `wait_cmd` (agy) wakes you once.

## 7. Finish

Workers commit nothing. Per cluster report what changed (`stat`), what you verified and how, rounds and worker
used, what is left. Commit only if the user asks and the repo's rules allow.

## 8. Manager mode (you were told you are the delegate manager)

You run a finished plan; you do not change it. Skip §§0–2b; read `plan.md` and `spec.json` named in your brief and execute them.
- Per cluster, in the plan's order and at most 3 workers at once: `delegate_start(spec=<spec.json>,
  cluster="<id>")` (never retype a brief or an argument), spawn the returned agent, wait for its notice,
  `delegate_verdict`, light audit by §4, and at most one fix-up round by §5: `delegate_resume` with the cluster's
  `fixup` text from the spec followed by the failing check output, and nothing else of your own. Re-tag a failed cluster up a tier **only** where the plan says to.
- **Stop and park the cluster (do not decide it yourself)** on: BLOCKED for a judgment reason; a second failed
  check; `protected_changed` or `unattributed` you cannot explain from `edits` and `sibling`; anything visual,
  factual, user-facing or security-relevant; a gap or contradiction in the brief; `quota_low`; the user pausing you.
- **A cluster passes only when `all_checks_pass` is `true` and nothing in `Invariants / Do Not Break` that
  names it is violated.** `null` (no checks ran) is not a pass: park it. A plausible diff is not evidence; do not
  weigh quality by reading it, only run the plan's checks and read `sample` for the report. Invariants marked
  `planner review` go in the report for the planner, unjudged.
- Never edit the plan, a brief, a check or scope; never commit; never discard work you did not start; never rate
  (the server refuses a non-Opus/Fable rater).
- Finish with the report at the path in your brief, ≤ 15 lines: per cluster the job id, worker, rounds, `clean`,
  checks, `stat`, and what is parked and why; then total `orchestrator_calls`. Your last message repeats its first
  lines. The planning session reviews and rates.
