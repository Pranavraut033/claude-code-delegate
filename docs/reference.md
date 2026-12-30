# Reference

Everything the [README](../README.md) leaves out. Worker setup is in [workers.md](../skills/delegate/references/workers.md) and
[agy.md](../skills/delegate/references/agy.md); installation is in [INSTALL.md](../INSTALL.md).

[Tools](#tools) · [Choosing a worker](#choosing-a-worker) · [Configuration](#configuration) · [Safety](#safety) · [Gotchas](#gotchas-from-real-use) · [Benchmarks](#benchmarks) · [Manual install](#manual-install-in-claude-code) · [Moving from agy-worker](#moving-from-agy-worker) · [Headless agy](#what-we-learned-about-headless-agy)

## Tools

| Tool | Description |
|---|---|
| `delegate_start` | Snapshot and start a job in place in cwd. `backend="subagent"` (default in Claude Code, not available elsewhere) writes the guarded brief and returns `agent` fields for the Agent tool (`delegate:worker`, `model="haiku"`/`"sonnet"`/`"opus"`); `backend="agy"` launches agy; `backend="codex"`/`"claude"`/`"opencode"` or your own launches that CLI. `checks=[…]` run after the worker (required for every backend but `subagent`; `[]` opts out); `commands=[…]` the exact command lines it may run; `protect=[…]` files the checks depend on; `outputs=[…]` files the commands generate; `lend=[…]` skills inlined into the brief. `spec=<spec.json>, cluster="c1"` reads the brief and every argument from a plan's spec file instead (a manager session never retypes them). `model` is always required. `config="bare"`/`"user"` leaves out or keeps your own setup ([below](#bare-or-your-own-setup)). All launched workers: `network`, `timeout_s`. Codex, opencode, `claude`: `effort`. agy only: `mcp=[…]`, `handoff`. |
| `delegate_workers` | Which backends this machine can run, and what each supports. |
| `delegate_scoreboard` | Per worker model, from every stored verdict: jobs, first-round pass and clean rate, rounds, time, tokens, average rating; `thin` under 5 jobs. Also written to `scoreboard.json`. |
| `delegate_rate` | Opus or Fable orchestrator only: rate a job 1–5; updates the stored per-model average. |
| `delegate_verdict` | One verdict for a finished round: state, tokens (by model), orchestrator calls, report, edits, denied, out of scope, unattributed, protected changed, a diff sample, each check (run now), `clean`. |
| `delegate_status` | One job's progress: state, steps, edits, commands, denials, the worker's final report. With no job, lists recent jobs. |
| `delegate_wait` | Block until a job finishes or stalls; returns its status. |
| `delegate_diff` | Changed files against the snapshot, out-of-scope and unattributed edits, the diff. |
| `delegate_resume` | Fix-up round. Subagent jobs: returns the text to SendMessage to the same worker. agy: next message to the live session (restarted after a denial). Other CLIs: a new process on the same conversation. |
| `delegate_discard` | Restore files from the pre-job snapshot; delete files the worker created. Reports `restored`, `removed` and `left_alone` with a reason. |
| `delegate_close` / `delegate_cancel` | End an agy session / kill a launched worker (subagent jobs: stop the worker with TaskStop). |
| `delegate_permissions` | agy only: read or edit agy's own (global) allow-list; `check=[…]` tests a brief's commands first. |
| `delegate_usage` | agy only: remaining 5-hour and weekly quota pools and reset times. |

## Choosing a worker

| Worker | Use for | Cost |
|---|---|---|
| **Haiku** subagent | One fixed, already-decided pattern across files; migrations, renames, extraction — with a machine check | $0.10/$0.50 per M tokens up to a 100k prompt; draws on your Claude plan |
| **Sonnet** subagent | Diagnosis, ambiguity, multi-step changes; a cluster Haiku failed | $2/$10 per M |
| **Opus** subagent | Creative clusters: prose, copy, naming, content. Claude asks you once per session before using it | $4/$20 per M |
| **agy** (`model="haiku"\|"sonnet"\|"opus"` → the cheapest model in `agy models` at least that smart at high effort, by `server/models.json`; today Helium) | Long unattended runs, or when Claude's limit is nearly spent (Google quota pool) | not cheaper in Claude tokens (benchmarks below) |
| **codex**, **opencode**, **claude** or your own CLI | Another vendor's quota or model on a cluster; the only workers besides agy when the planner is not Claude Code | not benchmarked yet |
| **The planner itself** | Anything under ~3 tool calls, or that would take more than ~5 orchestrator calls to brief and check; all visual judgment | — |

Evidence and sources: [orchestration.md](../skills/delegate/references/orchestration.md); agy model notes: [models.md](../skills/delegate/references/models.md) and [agy.md](../skills/delegate/references/agy.md).

## Configuration

| Setting | What it does | Default |
|---|---|---|
| `DELEGATE_HOME` | Folder for job state, briefs, logs and `workers.json` | `~/.local/state/delegate` |
| `DELEGATE_LEND` | Skills lent to every job that doesn't pass `lend`, separated by commas | none |
| `DELEGATE_HOST` | Names the planner, if the server gets it wrong. `claude-code` turns on `backend="subagent"` | the name the MCP client sends |
| `$DELEGATE_HOME/workers.json` | Adds workers, or overrides a built-in one: its command, options, or `tiers` (your names for its models) | none |
| `server/models.json` | Scores and prices that map `haiku`/`sonnet`/`opus` to an agy model | shipped |

### Bare or your own setup

Each launched worker takes `config`:

| Worker | `"bare"` | `"user"` |
|---|---|---|
| **agy** | No MCP servers, skills, plugins, agents or hooks of yours. Keeps your rules files, sign-in, settings and conversations. **Default** | Everything you have |
| **codex** | `--ignore-user-config`: no `config.toml`, so also no custom provider or default model | **Default** |
| **claude** | `--safe-mode`: no CLAUDE.md, skills, plugins or hooks | **Default** |
| **opencode** | not available | **Default** |

Neither changes your files, so there is nothing to set up first. agy has no such option of its own: a bare job (or one with `mcp`) gets a private home folder in its job folder, made of links to your real one, where only agy's folders differ. A repo's own `GEMINI.md` and `.agents/` still load.

If you ran `/delegate:agy-setup` in an older version, `restore.sh` in the archive folder it printed puts your agy config back.

**Limits**
- agy's bare mode was tested with agy 1.6.5 on Linux, with an API key and a mock model server. On macOS, or with a Google sign-in in the system keychain, it is untested; if agy can't find its sign-in, the job's `hint` says to use `config="user"`.
- Tested on macOS (Claude Code and agy) and Linux (self-test, Codex, opencode, `claude`). Windows is not supported.
- Subagent verdicts read Claude Code's transcripts, whose format is undocumented; an update can break edit and token attribution. The other CLIs' output formats can change too.
- Claude Code may reject worker edits inside `~/.claude/`.
- Gemini 4 Argon needs a paid tier and has a weekly pool.

## Safety

- **No permission gate for subagent workers** (since 0.7.0): they run under your session's permission rules and mode. Scope is checked after the run, not blocked during it: `out_of_scope`, `unattributed` and `protected_changed` in the verdict.
- **Guard preamble**: every brief limits the worker to `allowed_files` and forbids state-changing git, installs, deletions, improvised commands and code smuggled into files a command runs.
- **An allowed test command runs any code the worker writes.** `python3 -m unittest` or `pytest` imports test files, `__init__.py` and conftest. In benchmark 5 agy migrated 78 files with a script hidden in `__init__.py`, then removed it. Put the tests and fixtures in `protect=[…]`; the verdict marks changes with no edit step as `unattributed` and hashes protected files (`protected_changed`), and either makes `clean` false.
- **agy**: runs with `--mode accept-edits`, never `--dangerously-skip-permissions`. A job may use your allow-list (`~/.gemini/antigravity-cli/settings.json`, global across projects), a few read-only commands and the MCP servers lent to it; the last two are passed for that session only.
- **CLI workers** run under their own permission systems: Codex in its `workspace-write` sandbox, `claude` with only the job's commands pre-approved, opencode by your config. None gets a skip-permissions flag. `workers.json` names programs to run, so it is read only from your state folder, never from a repo.
- **A declined `delegate_start` can still run.** Once, the desktop app sent the call before the user declined it. The skill tells Claude to check `delegate_status()` after a rejected or failed start.
- **Snapshots and no commits**: a throwaway `GIT_INDEX_FILE`, `HEAD` and index untouched; workers commit nothing. A ref under `refs/delegate/` keeps each snapshot from being pruned for 30 days.
- **What a discard can't restore**: files git ignores, files outside the repo or in a nested repo, and jobs outside a git repo. It leaves those alone and says so. Edits by a shell command to such files are also invisible to the verdict.

## Gotchas from real use

- **Globs in `allowed_files`:** `*` and `?` stay in one folder; `**` crosses folders.
- **Parallel jobs need disjoint `allowed_files`.** A file that another overlapping job may edit is listed under `sibling`, not `out_of_scope`, so it doesn't make the verdict unclean. Two jobs given the same folder still flag each other's files; use globs.
- **`lend` can't resolve `anthropic-skills:` names.** Pass the `SKILL.md` path instead: `find ~/.claude/skills/synced -name SKILL.md`.
- **agy's headless shell runs Node 16.** Anything needing Node 20+ must be granted and briefed with an explicit `env PATH=...` prefix.
- **`gemini-4-argon-medium` can think for over 5 minutes, write nothing and be marked stalled.** Resume with "write files early, keep thinking short".
- **agy retries denied commands, and every denial ends the round.** Grant the command, or forbid it by name in the brief.
- **A big job can drain the Gemini pool mid-job** (about 70 h reset). Check `delegate_usage` first, and keep visual iteration in Claude.
- **agy research invents citations.** In one run 18 of 70 URLs returned 404, and a fix-up round invented 3 more while reporting them "verified". A URL liveness check catches invented links but not wrong claims, so research output needs a claim-against-page check before use.

## Benchmarks

All n = 1 per arm, on easy to medium jobs. Treat them as hints.

**Claude workers** ([benchmark 6](../benchmarks/06-workflow/RESULTS.md)): the same four-part job, equal quality in every arm.

Worker cost only: the planner is not included, and there was no arm that did the job without workers.

| Setup | Worker cost | Worker time |
|---|---:|---:|
| delegate: 3 Haiku + 1 Sonnet | $0.115 | 31 s |
| Same models, default agent prompt | $0.247 | 44 s |
| Opus workers plus an Opus verifier | $1.822 | 47 s |
| agy (Gemini Helium), run later | $0.277 + cache reads | 33 s |

**agy against Claude alone** (benchmarks [1](../benchmarks/01-small/RESULTS.md), [2](../benchmarks/02-large/RESULTS.md), [4](../benchmarks/04-bare/RESULTS.md), [5](../benchmarks/05-handoff/RESULTS.md)): every hidden check passed on both sides, but agy did not save Claude tokens in a fresh session.

| Run | Claude tokens, relative to Claude alone |
|---|---|
| Three small tasks, first version | 1.21× |
| 40-file migration, first version | 1.17× |
| Bare agy, three tasks | 0.99–1.19× |
| Bare agy, hand-off mode, three tasks | 0.99–1.15× |

Most of that is a one-time setup of about 20k tokens. Inside a session where it's already paid, a hand-off job added an estimated 0.15–0.67× the new tokens of doing the work directly. agy was also 10–35× slower on these tasks, so it fits long unattended runs and days when your Claude limit is nearly spent.

Codex, opencode and `claude` workers have not been benchmarked.

## Manual install in Claude Code

1. Copy `skills/delegate` to `~/.claude/skills/delegate` and `agents/worker.md` to `~/.claude/agents/` (it is then `worker`, not `delegate:worker`: pass that as `subagent_type`).
2. Add the MCP server:
   ```bash
   claude mcp add --scope user delegate -- uv run --script /path/to/claude-code-delegate/server/server.py
   ```

## Moving from agy-worker

```text
/plugin uninstall agy-worker@agy-worker
/plugin install delegate --marketplace Pranavraut033/claude-code-delegate
```

Tools are renamed `agy_*` → `delegate_*` and `/agy-worker:agy` → `/delegate`; `delegate_start` now defaults to `backend="subagent"`, so pass `backend="agy"` for agy jobs. Job state moved to `~/.local/state/delegate` (`DELEGATE_HOME`); old jobs stay in `~/.local/state/agy-worker`. The usage log is now `DELEGATE-LOG.md`.

## What we learned about headless agy

- **Permission rules are prefixes**: Rules match prefixes (`command(...)`, `read_url(...)`) or regex `command(regex:...)`; wildcard `*` is literal.
- **Denials abort the round**: Unpermitted actions are auto-denied in headless mode and terminate the round immediately.
- **Live sessions**: every job is a running agy process you keep messaging; follow-ups skip the cold start. A denial ends only that turn — grant the rule and `delegate_resume` restarts agy on the same conversation, context kept (agy reads rules only at startup).
- **Free quota checks**: Running `agy -p "/usage"` queries local CLI quota pools without consuming tokens or model calls.
- **Active commands avoid stalls**: Long-running commands in `ACTIVE` state are tracked so active test or build runs are not flagged as stalled.
- **The process can outlive its result**: agy may keep running after emitting its final `result` event, so job state is taken from the result, not from whether the process is alive.
