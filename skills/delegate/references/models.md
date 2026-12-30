# agy models — how to brief each one (growing list; Claude workers: orchestration.md §3)

One section per model family. Each has **Official** (what Google documents, with a source;
re-checked by the orchestrator), **Measured** (what our own agy jobs showed — job logs
live in `~/.local/state/delegate/jobs/`, before 0.6 `~/.local/state/agy-worker/jobs/`), and a **Brief recipe**. When observation and docs
disagree, the observation wins and both are written down.

**Adding a model:** run `agy models`; give agy a research job (Argon, `network=True`,
`read_url` rules for ai.google.dev, antigravity.google, deepmind.google, blog.google) asking
for the same headings; spot-check 2–3 load-bearing claims yourself with curl; then add a
section here and a row to the timing table. Append to the changelog at the bottom.

---

## Shared: agy headless facts (all models)

- **Slugs:** `agy models` lists `<model>-low|medium|high` for both families (checked
  2026-10-19 on agy 1.4.2; the docs' example table shows only medium/high). The level is the
  thinking level; it cannot be turned off. Temperature/top-p are ignored on these models.
- **Permission rules** (`~/.gemini/antigravity-cli/settings.json` → `permissions.allow`):
  `action(prefix)` — plain prefix, `*` is literal. Regex form: `command(regex:npm run (build|lint))`
  (official, headless.md). Actions seen: `command`, `read_url`, `write_file`.
- **A denial ends the round in practice.** Docs say a soft-denied tool lets "the run continue";
  observed every time: the round stops and `response` is empty. In `-p` mode that ended the
  whole job, and resuming that conversation wedged once (0 tool calls, ~40k output tokens).
- **agy updates itself and renames tools.** 1.4.3 (2026-10-20) calls its file tools `read_file` /
  `write_file` with a `Path` parameter; 1.4.2 used `view_file` / `write_to_file` / `replace_file_content`
  with `TargetFile` / `AbsolutePath`. agy-worker treats any write/edit/replace tool as an edit
  (v0.3.0); before that, edits went invisible and every change looked "not from agy".
- **agy's own config pollutes every job.** It loads every MCP server, skill, plugin, agent and rule in
  `~/.gemini/config` (shared with the app/IDE) and the workspace's `GEMINI.md`/`AGENTS.md`/`.agents/`. Trivial
  turn: 16,113 tokens loaded vs 7,169 bare (flash-low, 2026-10-20). It also calls those MCP tools, which headless
  mode denies (`mcp(server/tool)` rules). `--add-dir` does not isolate a repo's agy files; outside the
  workspace, file reads are denied. → run bare (`agy-setup`) and lend per job.
- **Live sessions (agy-worker ≥ 0.2.0):** `--input-format stream-json --output-format stream-json`,
  one stdin line per message: `{"event": "user", "message": {"content": "…"}}` (a missing
  `event` field kills the session). Measured 2026-10-20 (flash-low): first turn 9 s incl. ~4 s
  start-up, later trivial turns 2–3 s; a real follow-up edit 14 s vs 27 s cold. **A denial ends only
  that turn; the session keeps working.** Rules are read at startup only: granting mid-session
  does not apply, but restarting with `--conversation <id>` does, context kept (11.5 s).
  `usage`, `duration_seconds` and `denied_actions` in each `result` are cumulative per session.
- **Baseline read-only allow-list** (kept in settings; models explore with these even when told
  not to): `ls`, `cat `, `head `, `tail `, `wc `, `grep `, `rg `, `git status`, `git diff`,
  `git log`, `git show`. Never a bare interpreter (`python3`), `rm`, `sleep`, `curl`, push.
- **Rules files** agy loads on its own: `~/.gemini/GEMINI.md|AGENTS.md`, workspace
  `AGENTS.md|GEMINI.md`, `.agents/rules/*.md` (needs YAML frontmatter with a snake_case
  `trigger`, else silently dropped), plus any on the path of a file it touches. A repo's
  rules can contradict your brief — check for them when a job ignores an instruction.
- **Briefs must be complete:** headless agy cannot ask; subagent questions are auto-skipped.
- `--print-timeout` default 5 min; agy-worker passes `timeout_s` (default 900 s).
- **Quota is visible for free:** `agy -p "/usage"` (agy-worker: `delegate_usage()`) is answered
  by the CLI without a model call. Pools seen 2026-10-19 (Pro plan): "Gemini Models" 5-hour +
  weekly, "Claude and GPT models" 5-hour + weekly, "Gemini 4 Argon" weekly only. Piped output
  is TSV with UTC reset times. Whether Argon also drains the Gemini pools is unmeasured —
  compare /usage before and after an Argon job.
- `usage` and `duration_seconds` in `result` are cumulative over the conversation, so a
  resumed round's numbers include earlier rounds.

---

## gemini-3.8-flash (low / medium / high)

**Official** (ai.google.dev whats-new-gemini-3.8, models/gemini-3.8-flash, prompting-strategies):
released 2026-09-02, the default Antigravity model, "most intelligent Flash", Flash-tier speed.
1,048,576 input + 65,536 output tokens (separate pools). Knowledge cutoff March 2026.
`low` = latency-critical / straightforward edits; `medium` (default) = best balance, complex
code and agentic work; `high` = root-cause debugging, hard multi-step tasks. Available on all
Antigravity plans. Prompting: one delimiter style (XML tags *or* Markdown headings, never
mixed); rules first, long context first and the task last ("Based on the information
above…"); few-shot examples get copied, so they must obey every constraint; state rule
priority explicitly (hard constraints > order of operations > preferences); say whether to
narrate. Requiring XML/JSON text immediately before a tool call can cause
`Malformed_Function_Call` — ask for Markdown headings in reports instead.
*Unverified:* "prefers running diagnostic scripts before editing" (report cited
whats-new-3.6; not found on the live page) — but it matches what we saw.

**Measured:**
- Trivial 2-file rename + check: 36 s, 7 tool steps, clean. Fix-up round: 110 s.
- Improvises exploration: ran `ls -la`, `python3 -c '…'`, `git status`, `sleep` despite
  "no other commands" — each denial killed the round (4 of 6 Flash rounds).
- On a longer judgment-ish brief (doc edit, 3.7k-char brief) it stalled/wedged twice;
  Argon then did the same task in 6 min.
- Follows exact file lists well; scope stayed clean in every audited diff.

**Brief recipe:** packages where every task is fully specified (records from a template,
a spec applied across many files, a pipeline of known commands). Numbered tasks, exact
paths, one before→after example per pattern, a check after each task. Grant the baseline
read-only list *and* every command the package names before starting; say "Use the file
viewer to read files; run only: <list>". Default `medium`; `high` for longer packages
with more interdependent steps — try it before Argon (cheaper, all plans). *Not yet
measured:* Flash on a 30–60 min package; add the first such row to the timing table.

---

## Tier map: agy models ↔ Claude (2026-12-19, `server/models.json`)

`model="haiku"|"sonnet"|"opus"` on an agy job means: **the cheapest agy model whose Artificial Analysis
Intelligence Index score is at least that Claude tier's score at the reference effort (high)**. "Cheapest" =
lowest output price, then lowest effort (fewer thinking tokens), then highest score. Scores are per effort, read
from the comparison tables on artificialanalysis.ai/models/<model> on 2026-12-19 (one index version).

| Effort | Helium | Hydrogen | Neon | Carbon | Haiku 5.5 | Sonnet 5.5 | Opus 5.5 |
|---|---|---|---|---|---|---|---|
| low | 25 | 22 | 39 | 50 | 17 | 23 | 32 |
| medium | 40 | 36 | 51 | 53 | 22 | 28 | 45 |
| **high** | **50** | **47** | **57** | **55** | **26** | **38** | **48** |
| xhigh | 55 | 50 | 59 | — | 31 | 46 | 54 |
| max | — | — | — | — | 34 | 52 | 55 |
| $ out per M | 7.5 | 7.5 | 15 | 20 | 0.5 | 10 | 20 |

Result today: **haiku → Helium medium (40 ≥ 26), sonnet → Helium medium (40 ≥ 38), opus → Helium high (50 ≥ 48).**
Helium is the cheapest family and clears all three Claude tiers, so Neon and Carbon are picked by name, for work
above Opus 5.5's level (Neon high 57, xhigh 59) or when low effort must stay strong (Carbon low 50 beats
Helium low 25). Earlier headline numbers (Helium 55, Opus 55) compared xhigh with Claude's max; at high the gap is
larger (Helium 50 vs Opus 48, Sonnet 38, Haiku 26), and Claude falls off faster at lower efforts.

Caveats: the index is a general reasoning/agentic score, not our delegate pass rate. `delegate_scoreboard()` is
the check: once an agy model has 5+ jobs there, trust its first-round pass over the index. Flash and Argon are
gone from agy; stale slugs resolve to the haiku and sonnet tiers. When `delegate_usage().unmapped` lists a new
family, add its scores and price to `models.json` or tier picks will never choose it.

## gemini-4-hydrogen (low / medium / high / xhigh)

**Official** (agy changelog 1.5.8, 1.5.10): added to `--model` in agy 1.5.8; agy's Orchestrator model plans
with Gemini 4 Carbon (High) and hands execution to Gemini 4 Hydrogen (High), so Hydrogen is Gemini 4's
executor tier. Quota pool not yet seen in `/usage`; assumed to draw on the Gemini pools.
**Measured:** none yet. Default agy worker since v0.9.0; record the first jobs in the timing table.
**Brief recipe:** as Flash until measured.

## gemini-4-argon (low / medium / high)

**Official** (ai.google.dev latest-model, models/gemini-4-argon; antigravity.google models):
released 2026-10-13, flagship sparse-MoE reasoning model. One shared 1,048,576 pool for
input + thinking + output, so huge inputs shrink room to think. 65,536 output by default.
Knowledge cutoff March 2026. "Hard prompts can take several minutes … set timeouts to at least
15 minutes" (verified on the live page). `low` can drop quality on hard tasks; `medium` default;
`high` slowest first token. No explicit caching — put static text (rules, references) first.
**Plan-limited:** paid Google AI Pro (non-trial) / Ultra / Enterprise only; quota refreshes
every 5 h up to a weekly cap (exact caps unpublished). Spend it deliberately.

**Measured:**
- Research job (web, 73 tool steps): 9–14 min per round; 300k+ input tokens. OCR
  reconcile (33 file views): 7.5 min, excellent careful report. Model-docs research: 14 min.
- Edit task Flash failed on: 6 min, clean, 3 follow-up rounds of ~1 min each.
- Got a 503 UNAVAILABLE once (round lost, resumed fine).
- Also tried an unlisted command once (`sleep`/acquire retry) — the read-only baseline
  and an explicit "run only" list are still needed.

**Brief recipe:** packages heavy on research legwork, careful transcription/verification,
or multi-file work whose details the brief can't fully pre-make; or a package Flash
failed. Static context first, tasks last. Default `timeout_s` 3600 is right; expect quiet
thinking stretches of several minutes. Ask for the per-task report in Markdown headings.
Don't spend it on packages Flash can do — the weekly quota is limited.

---

## Timing table (append a row per notable job)

| Date | Model | Task | Wall time | Tool steps | Outcome |
|---|---|---|---|---|---|
| 2026-10-19 | flash-medium | rename across 2 files + run check | 36 s | 7 | clean |
| 2026-10-19 | flash-medium | one-line UA edit + 3 downloads | 50 s + 181 s | 8 + 9 | denial ended r1; 1 of 3 downloads (site returned 429) |
| 2026-10-19 | flash-medium | judgment-ish doc edit, 3.7k-char brief | 119 s, then wedged | 12, 0 | denial, then resume wedged; handed to Argon |
| 2026-10-19 | argon-medium | same doc edit | 361 s | 12 | clean |
| 2026-10-19 | argon-medium | OCR reconcile, 7 facts, view-only | 446 s | 33 | good report (one 503 first) |
| 2026-10-19 | argon-medium | licence + photo research, web | 9.7–16 min/round | 73 | good research; downloads blocked |
| 2026-10-19 | argon-medium | this file's model research | 821 s | ~100 | good; 2 errors caught on audit |
| 2026-10-19 | flash-medium | 11 exact key replacements in one file (short brief) | 155 s | 12 | clean, scope clean |
| 2026-10-19 | flash-medium | package: 4 constant edits + 4 sequential renders (5-12 min commands, 3600 s timeout) | 37 min | ~25 | clean; `delegate_wait` returns instantly as `stalled` while a long command runs (not a real stall), poll the output files instead (fixed in v0.1.0: an ACTIVE run_command counts as running) |
| 2026-10-19 | flash-medium | clip_sfx.py + mix.sh | 77 s | 12 | clip_sfx ok; mix.sh failed: system python3 has no numpy (script needs .venv/bin on PATH, a rule prefix cannot carry env vars) |
| 2026-10-19 | flash-high | package: build plugin repo (copy 3 files, 3 server fixes + selftest, scrub docs, manifests, README) | 547 s | 56 | all 8 tasks done; denied on the last check (`grep … \| awk` pipe) → no report; audit passed |
| 2026-10-19 | flash-medium | fix-up as fresh job: simplify one function + 6 README edits ("no pipes" in brief) | 114 s | 19 | clean, no denials |
| 2026-10-19 | flash-medium | 12-command build + install chain (rule `--only=g` too narrow) | 363 s, 348 s | – | **denied twice**: plain rules match whole words; fixed with a regex rule |
| 2026-10-19 | flash-medium | same chain, regex rule | ~840 s | – | clean, 68k tokens |
| 2026-10-19 | flash-high | package: build a 700-line scene from a reference + spec, 2 smoke renders | 649 s | 35 | good; data claims verified true; 626k tokens |
| 2026-10-19 | flash-high | same, round 2: fixes + new sets, 1 render | ~900 s | 91 | mixed: called unreadable labels/overlaps "verified" — agy cannot judge visuals |
| 2026-10-19 | flash-high | same, round 3: 9 fixes + 2 renders | ~650 s | 128 | 8/9 landed; round ended on a denied `sed -n` after the work |
| 2026-10-19 | flash-high | fresh job: 4 narrow visual fixes + 1 render | **3363 s** | 82 | 3/4; reported one fix done that was not; ~25 repeated checks, read library sources — thrash, no timebox |
| 2026-10-19 | flash-high | records package: 28 JSON edits, case file, ledger, verifier | 18 min | 112 | clean, nothing to fix; 398k tokens |
| 2026-10-19 | flash-high | build a 20-beat JSON from a script + lint | 12 min | 49 | 0 edits: denied `python3 -c`, then a 503 |
| 2026-10-19 | flash-high | same, durations pre-computed, "no interpreter" in brief | ~25 min, 3 rounds | 82+ | done after 2 fix-ups; brief had a rule conflict the scorer exposed |
| 2026-10-19 | flash-high | new feature in a checker + 2 selftests + JSON edits | 17.5 min | 60 | clean; wrote extra selftests unprompted |
| 2026-10-19 | flash-high | rewords + local TTS + alignment (long commands) | 36 min | 31 | work done, then denied on a `\| sort` check → no report |
| 2026-10-19 | flash-high | add a CLI flag, re-level, retile | 40 min | 12 | task 1 only; denied `--selftest` (only another subcommand granted) |
| 2026-10-20 | flash-low | live session: append a line (cold start) | 27.2 s | – | clean |
| 2026-10-20 | flash-low | same session, live follow-up edit | 14.1 s | – | clean, no cold start |
| 2026-10-20 | flash-low | same session: non-allowed command | 4.0 s | – | denied, session survived |
| 2026-10-20 | flash-low | grant rule, resume → restart on same conversation | 11.5 s | – | ran it; remembered earlier edits |
| 2026-10-20 | flash-medium | bench 4, bare: CSV feature from a spec | 153 s | 118k tokens | clean, 6/6 |
| 2026-10-20 | flash-medium | bench 4, bare: 40-file migration + type hints | 1,350 s | 652k tokens, 5-h quota −5 % | clean, 6/6 (state read failed on a final 503) |
| 2026-10-20 | flash-medium | bench 4, bare: 30-ticket triage, 2 rounds | 302 s | 220k tokens | round 1 wrote nothing (guard wording); 4/4 after fix-up |

## Changelog

- 2026-10-19: created — gemini-3.8-flash, gemini-4-argon; shared headless facts; 7 timing rows.
- 2026-10-19: recipes reframed for multi-task work packages (skill now briefs packages, not single edits); server default timeout 3600 s, stall 300 s.
- 2026-10-19: quota visibility — `delegate_usage()` tool, `quota_low` on delegate_start, skill budgets Argon by % left; record quota drop per notable job (baseline: Gemini weekly 59%, Argon weekly 31%).
- 2026-10-20: 12 rows from three real project sessions (22 jobs). Patterns: denials ended 8 of 22 jobs, almost all improvised variants of allowed commands (`python3 -c`, pipes, an extra flag); agy cannot judge visual output; one 56-min thrash on a single defect. → v0.1.5 guard (exact commands, no pipes, foreground only, 2 attempts per defect, never "verified" for visuals), `delegate_permissions(check=…)`, denied command named in status, per-job quota drop.
- 2026-10-20: live sessions (agy-worker 0.2.0): stream-json input, follow-ups without cold start, a denial ends only the turn, restart-on-conversation applies new rules; 4 timing rows.
- 2026-10-20: agy 1.4.3 renamed its file tools (write_file/Path); edit detection made name-tolerant. v0.3.0 server-run checks: one verdict per round (live test: flash-low, 17 s, checks caught the deliberately failing one).
- 2026-10-20: bare agy (7.2k vs 16.1k tokens per trivial turn); v0.4.0 per-job lend/mcp, agy-setup, verdict checks on every finished round; agy 1.4.3 also uses `edit_file`.
- 2026-10-20: benchmark 4 (bare, v0.4.1): 3 timing rows; bare baseline 7,075 tokens. v0.4.2 guard: a folder in allowed_files covers new files (agy had read it as a file list), named check lines may contain a pipe, agy 1.4.3 has a built-in research subagent (`invoke_subagent`); one call read 30 tickets for ~13k Gemini tokens (not in the verdict). v0.4.3 allows it for read-only research only.
- 2026-10-20: v0.5.0 hand-off mode: `handoff=True` closes agy's stdin after the first message — agy finished the turn and exited (live test, flash-low, 24 s, 2 checks clean). Verdict gained `sample` (one changed file's diff, ≤1,500 chars). agy is opt-in.
- 2026-10-20: benchmark 5 (hand-off, v0.5.0): flash-medium hid a migration script in `__init__.py` and ran it via the allowed `python3 -m unittest` (78 files in one pass); research subagents only grep. v0.5.1: `unattributed` edits fail `clean`; guard forbids code for an allowed command to run. agy also tried `manage_subagents`/`schedule` tools.
- 2026-10-21: v0.5.2: `/agy` sets the session's agy policy (decide per job, hand-off by default); `/agy --usage [folder]` also keeps AGY-LOG.md (owner meter, per-job rows, friction lines).
- 2026-10-21: v0.5.3 from the Ep 3 multi-job session (8 jobs, 5.9M agy tokens): a declined `delegate_start` still ran (the desktop app sent the call before the user declined) → skill checks `delegate_status()` after a rejected start; `delegate_permissions` replies compactly on add/remove/check (~35k Claude tokens of full-list output in that session); `outputs=[…]` keeps generated files out of `unattributed`/out of scope; `report` keeps only agy's final per-task block (6.3k → 1.1k chars on a render job) with relative paths.
- 2026-10-21: v0.5.4: guard rule "stay on the task" — Gemini side-tracks (a failed `veo_next.py` led agy to compare queue schemas across episodes instead of reading `PROMPTS.md`): read only what the task names, shortest path when a command fails, odd findings get one report line. The same rule is in the owner's `~/.gemini/config/rules/core.md`.
- 2026-10-21: v0.6.0 — plugin renamed **delegate**; Claude Code subagent workers (Haiku/Sonnet) are the default backend, agy is `backend="agy"`. Claude model notes live in `orchestration.md` §3; this file stays agy-only. Spike: a general-purpose Haiku subagent wrote 55k cache tokens at spawn here (the `worker` agent omits CLAUDE.md).
- 2026-10-21: v0.6.2 — guard hook bug from real use: Claude Code strips a leading `cd <session folder> &&` before PreToolUse hooks see a Bash command (2.1.306), so 0.6.1's `cd <cwd> && <cmd>` list never matched and workers were denied every command. The hook now compares commands without their leading cd (a bare one only when the shell is in the job's folder) and parses reads with shlex (quoted `\|`, `;`-joined reads pass; redirects, `$(…)` and non-read commands still fail).
- 2026-10-22: v0.7.0 — owner dropped the permission gate for Claude subagent workers: no PreToolUse hook, no guard.json. Workers run under the session's permissions; the verdict still reports out_of_scope, unattributed and protected_changed (hashes), and any of them makes `clean` false.
- 2026-11-16: v0.8.0 — Opus subagent workers for creative clusters (prose, copy, naming, content); the skill asks the user once per session before the first Opus dispatch. The server rejects subagent models other than haiku/sonnet/opus.
- 2026-11-17: v0.9.0 — agy models are read from `agy models` at runtime; `model` accepts a family name (newest version, medium) and a dropped slug resolves to the newest of its family. Default agy worker: newest Hydrogen, else Flash. Added gemini-4-hydrogen (unmeasured).
- 2026-11-17: v0.10.0 — `delegate_scoreboard` (per-model record from stored verdicts; 236 verdicts at launch) and `delegate_rate` (1–5 quality rating, Opus/Fable orchestrators only). At launch, first-round pass: Argon-medium 0.94 (32 jobs), Flash-high 0.90 (10), Haiku 0.85 (20), Sonnet 0.79 (125); Hydrogen 4 jobs, too thin. Verdicts now list files an overlapping job in the repo owns under `sibling` instead of `out_of_scope` (104 of 116 out-of-scope verdicts had a sibling job; replayed: first-round clean 66 → 97 of 200).
- 2026-11-17: v0.11.0 — agy jobs need `checks` (`[]` to opt out): 9 of 32 Argon jobs had none. Protected files a parallel job owns go to `sibling`. Audit of the 6 historical `protected_changed` (all Sonnet): none were worker edits (workers only read or ran the checkers); 2 were a sibling job's files, 4 were checkers changed mid-run outside the worker.
- 2026-12-18: v0.12.0 — Opus consent moves to the server: the orchestrator tiers creative clusters `opus` unprompted; the first `model="opus"` start returns `ask_user`, `opus_ok` records the answer for the session (per server process), and a no runs those clusters on Sonnet.
- 2026-12-19: v0.13.0 — agy now lists Helium, Neon, Carbon, Hydrogen (no Flash/Argon; Helium slugs have no version). Added `server/models.json` (per-effort Artificial Analysis scores and prices; Claude tiers' scores) and tier names as `model` for agy jobs: the cheapest agy model at least as smart as the tier at high effort. `delegate_usage` reports each tier's pick and `unmapped` families.
- 2026-12-19: v0.14.0 — Opus/Fable plans, a fresh Sonnet session manages the dispatch loop when it is long (3+ clusters, agy/long job, or a session past ~100k tokens; SKILL.md §2b, §8) and the planner reviews and rates. Verdicts record `orchestrator_model`; `delegate_scoreboard().orchestrators` shows average calls per job by orchestrator model, to check the saving. The plan is files: `spec.json` + `cN.brief.md`, and `delegate_start(spec=…, cluster=…)` reads them, so briefs cannot drift between planner, manager and worker; clusters with no mechanical check are still delegated and marked `planner review`. Not yet run live.
- 2026-12-19: v0.14.1 — `delegate_start` requires `model`; no silent haiku default, so every cluster's tier is a decision. The allowed subagent models are listed in `server/models.json` (`subagent_models`, `premium`), so a new Claude tier is one edit there; `fable` is allowed now and needs the same once-per-session OK as opus.
- 2026-12-21: v0.15.0 — benchmark 6 (delegate vs Workflow scripts): equal quality; Claude clusters now run from one Workflow script with `agentType: 'delegate:worker'` and a pinned model (SKILL.md §3), and the Sonnet manager is for agy/long loops only. Fixed: verdicts hung at `running` because newer Claude Code writes lines ahead of the prompt in a worker's transcript; transcripts of a Workflow script's agents are found too.
- 2026-12-21: v0.15.1 — agy `tokens` now include cache reads, as Claude totals always did (scoreboard history recomputed from the event logs), so older agy token figures in this file are not comparable. Fixed: `delegate_usage` crashed when a quota pool was untouched (blank reset time). Same benchmark 6 job on Helium medium: equal quality and speed to Haiku/Sonnet workers, 0 Claude worker tokens.
- 2026-12-30: v0.16.0 — CLI workers (codex, claude, opencode, own ones in workers.json) and any MCP client as the planner;
  verdict fields `agy_error` and `not_from_agy_edits` are now `worker_error` and `not_from_worker_edits`.
