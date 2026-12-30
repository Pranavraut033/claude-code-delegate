<div align="center">

# 🤖 delegate

**One agent plans. A cheaper one builds. You read one checked verdict.**

![version](https://img.shields.io/badge/version-0.16.0-blue) [![license](https://img.shields.io/badge/license-MIT-green)](LICENSE) ![Claude Code](https://img.shields.io/badge/Claude_Code-plugin-D97757?logo=anthropic&logoColor=white) ![workers](https://img.shields.io/badge/workers-Claude_·_agy_·_Codex_·_opencode-4285F4) ![MCP](https://img.shields.io/badge/MCP-server-8A2BE2) ![python](https://img.shields.io/badge/python-3.10%2B_·_uv-3776AB?logo=python&logoColor=white) ![platform](https://img.shields.io/badge/runs_on-macOS_·_Linux-lightgrey)

</div>

delegate is an MCP server and Claude Code plugin for people who give coding agents multi-file jobs. The agent you talk to plans and splits the job; other agents do the edits in your working tree: Claude Code subagents, Codex, opencode, the Antigravity CLI (`agy`), or any command-line agent you describe in a few lines of JSON. Every job gets a git snapshot, a scope, and your own checks, and comes back as one verdict.

[The journey](JOURNEY.md) tells why this exists, what broke, and what the benchmarks showed. Formerly **agy-worker**: see [Moving from agy-worker](#-moving-from-agy-worker).

## ✨ Why

- **The planner's turns are the main cost.** Every call re-reads the whole session; one Sonnet call at a 315k context costs about as much as a whole Haiku worker job. So the planner spends a few calls, and the reading and editing happen in a worker's own small context.
- **Any agent on either side.** The planner can be Claude Code, Codex or another MCP client. The worker can come from a different vendor and use that vendor's quota.
- **Checked, not trusted.** The verdict runs your checks, hashes the files they depend on, and lists changes outside the job's files or made without an edit step.
- **In place, and reversible.** No worktree and no commits; a separate git snapshot lets you diff and revert exactly what the job changed.
- **Cheap model first.** In Claude Code, mechanical work goes to Haiku. A failed check gets one fix-up, then the job moves to Sonnet, then back to the planner.

## 🚀 Quick start

You need [`uv`](https://docs.astral.sh/uv/), a git repo (for diff and revert), and at least one worker: Claude Code itself, or `codex`, `opencode`, `claude` or `agy` installed and signed in.

### Claude Code

```text
/plugin install delegate --marketplace Pranavraut033/claude-code-delegate
```

Restart Claude Code; `/mcp` should list delegate. Using agy? Run `/delegate:agy-setup` once. It moves agy's own MCP servers, skills and plugins to `~/Documents/agy-config-archive-<date>/`, with a `restore.sh`, so they don't load into every job.

### Codex and other agents

Clone the repo, then add the server to `~/.codex/config.toml`:

```toml
[mcp_servers.delegate]
command = "uv"
args = ["run", "--script", "/path/to/claude-code-delegate/server/server.py"]
env_vars = ["DELEGATE_WORKER"]
startup_timeout_sec = 60
tool_timeout_sec = 660
```

[hosts/README.md](hosts/README.md) explains these settings, has the configuration for opencode and agy, and shows how to install the skill that teaches the agent the workflow.

## 💬 Usage

In Claude Code, `/delegate [task]` turns it on for the session. From then on Claude decides per job whether to delegate it, and says why in one line. Or just ask:

> orchestrate this: add soft-delete to the five models and their handlers, tests must pass

> hand the test migration to codex, use its default model

> run the render package on agy, I'll watch it

`/delegate --usage [folder]` also keeps a `DELEGATE-LOG.md`: one row per job (worker, tokens, rounds, verdict) and one line per problem.

Follow a launched worker (not a subagent) live from any terminal, using the `watch_cmd` that `delegate_start` returns:

```bash
uv run --script /path/to/claude-code-delegate/server/server.py watch
```

**Add your own worker** in `~/.local/state/delegate/workers.json`. This shows the shape; the aider entry has not been run:

```json
{
  "aider": {
    "start": ["aider", "--yes-always", "--no-auto-commits", "{options}", "--message", "{prompt}"],
    "options": [["--model", "{model}"]]
  }
}
```

Every key is described in [workers.md](skills/delegate/references/workers.md#add-a-worker).

## ⚡ How it works

The planner groups tasks that share files or a pattern into clusters and writes a brief with machine checks for each.

```mermaid
sequenceDiagram
    participant You
    participant P as Planner (Claude Code, Codex, …)
    participant S as delegate server
    participant W as Worker (subagent, codex, opencode, claude, agy, …)
    You->>P: the job
    P->>S: delegate_start(backend, model, brief, allowed_files, checks)
    S->>S: git snapshot (HEAD and index untouched)
    alt Claude Code subagent
        S-->>P: agent fields
        P->>W: Agent(delegate:worker)
    else command-line worker
        S->>W: launch in your working tree
    end
    W->>W: edit files, run checks
    P->>S: delegate_verdict(job)
    S-->>P: checks, scope, denials, unexplained changes, diff sample, clean or not
    opt not clean
        P->>S: delegate_resume (fix-up) or delegate_discard (revert)
    end
    P-->>You: what changed and what was verified
```

The planner reads the verdict, not the diff; ask for a full audit when you want one. For long jobs in the desktop app, an Opus session can write the plan and let a fresh Sonnet session run the loop.

## 🧠 Choosing a worker

| Worker | Use for | Cost |
|---|---|---|
| **Haiku** subagent | One fixed, already-decided pattern across files; migrations, renames, extraction — with a machine check | $0.10/$0.50 per M tokens up to a 100k prompt; draws on your Claude plan |
| **Sonnet** subagent | Diagnosis, ambiguity, multi-step changes; a cluster Haiku failed | $2/$10 per M |
| **Opus** subagent | Creative clusters: prose, copy, naming, content. Claude asks you once per session before using it | $4/$20 per M |
| **agy** (`model="haiku"\|"sonnet"\|"opus"` → the cheapest model in `agy models` at least that smart at high effort, by `server/models.json`; today Helium) | Long unattended runs, or when Claude's limit is nearly spent (Google quota pool) | not cheaper in Claude tokens (benchmarks below) |
| **codex**, **opencode**, **claude** or your own CLI | Another vendor's quota or model on a cluster; the only workers besides agy when the planner is not Claude Code | not benchmarked yet |
| **The planner itself** | Anything under ~3 tool calls, or that would take more than ~5 orchestrator calls to brief and check; all visual judgment | — |

Evidence and sources: [orchestration.md](skills/delegate/references/orchestration.md); agy model notes: [models.md](skills/delegate/references/models.md) and [agy.md](skills/delegate/references/agy.md).

## 🧰 Tools

| Tool | Description |
|---|---|
| `delegate_start` | Snapshot and start a job in place in cwd. `backend="subagent"` (default in Claude Code, not available elsewhere) writes the guarded brief and returns `agent` fields for the Agent tool (`delegate:worker`, `model="haiku"`/`"sonnet"`/`"opus"`); `backend="agy"` launches agy; `backend="codex"`/`"claude"`/`"opencode"` or your own launches that CLI. `checks=[…]` run after the worker (required for every backend but `subagent`; `[]` opts out); `commands=[…]` the exact command lines it may run; `protect=[…]` files the checks depend on; `outputs=[…]` files the commands generate; `lend=[…]` skills inlined into the brief. `spec=<spec.json>, cluster="c1"` reads the brief and every argument from a plan's spec file instead (a manager session never retypes them). `model` is always required. All launched workers: `network`, `timeout_s`. Codex, opencode, `claude`: `effort`. agy only: `mcp=[…]`, `handoff`. |
| `delegate_workers` | Which backends this machine can run, and what each supports. |
| `delegate_scoreboard` | Per worker model, from every stored verdict: jobs, first-round pass and clean rate, rounds, time, tokens, average rating; `thin` under 5 jobs. Also written to `scoreboard.json`. |
| `delegate_rate` | Opus or Fable orchestrator only: rate a job 1–5; updates the stored per-model average. |
| `delegate_verdict` | One verdict for a finished round: state, tokens (by model), orchestrator calls, report, edits, denied, out of scope, unattributed, protected changed, a diff sample, each check (run now), `clean`. |
| `delegate_status` | One job's progress: state, steps, edits, commands, denials, the worker's final report. With no job, lists recent jobs. |
| `delegate_wait` | Block until a job finishes or stalls; returns its status. |
| `delegate_diff` | Changed files against the snapshot, out-of-scope and unattributed edits, the diff. |
| `delegate_resume` | Fix-up round. Subagent jobs: returns the text to SendMessage to the same worker. agy: next message to the live session (restarted after a denial). Other CLIs: a new process on the same conversation. |
| `delegate_discard` | Restore files from the pre-job snapshot; delete files the worker created. |
| `delegate_close` / `delegate_cancel` | End an agy session / kill a launched worker (subagent jobs: stop the worker with TaskStop). |
| `delegate_permissions` | agy only: read or edit agy's allow-list; `check=[…]` tests a brief's commands first. |
| `delegate_usage` | agy only: remaining 5-hour and weekly quota pools and reset times. |

## 🛡️ Safety

- **No permission gate for subagent workers** (since 0.7.0): they run under your session's permission rules and mode. Scope is checked after the run, not blocked during it: `out_of_scope`, `unattributed` and `protected_changed` in the verdict.
- **Guard preamble**: every brief limits the worker to `allowed_files` and forbids state-changing git, installs, deletions, improvised commands and code smuggled into files a command runs.
- **An allowed test command runs any code the worker writes.** `python3 -m unittest` or `pytest` imports test files, `__init__.py` and conftest. In benchmark 5 agy migrated 78 files with a script hidden in `__init__.py`, then removed it. Put the tests and fixtures in `protect=[…]`; the verdict marks changes with no edit step as `unattributed` and hashes protected files (`protected_changed`), and either makes `clean` false.
- **agy**: runs with `--mode accept-edits`, never `--dangerously-skip-permissions`; its allow-list lives in `~/.gemini/antigravity-cli/settings.json` and is global across projects.
- **CLI workers** run under their own permission systems: Codex in its `workspace-write` sandbox, `claude` with only the job's commands pre-approved, opencode by your config. None gets a skip-permissions flag. `workers.json` names programs to run, so it is read only from your state folder, never from a repo.
- **A declined `delegate_start` can still run.** Once, the desktop app sent the call before the user declined it. The skill tells Claude to check `delegate_status()` after a rejected or failed start.
- **Snapshots and no commits**: a throwaway `GIT_INDEX_FILE`, `HEAD` and index untouched; workers commit nothing.

## 🪤 Gotchas from real use

- **Parallel jobs need disjoint `allowed_files`.** A file that another overlapping job may edit is listed under `sibling`, not `out_of_scope`, so it doesn't make the verdict unclean. Two jobs given the same folder still flag each other's files; use globs.
- **`lend` can't resolve `anthropic-skills:` names.** Pass the `SKILL.md` path instead: `find ~/.claude/skills/synced -name SKILL.md`.
- **agy's headless shell runs Node 16.** Anything needing Node 20+ must be granted and briefed with an explicit `env PATH=...` prefix.
- **`gemini-4-argon-medium` can think for over 5 minutes, write nothing and be marked stalled.** Resume with "write files early, keep thinking short".
- **agy retries denied commands, and every denial ends the round.** Grant the command, or forbid it by name in the brief.
- **A big job can drain the Gemini pool mid-job** (about 70 h reset). Check `delegate_usage` first, and keep visual iteration in Claude.
- **agy research invents citations.** In one run 18 of 70 URLs returned 404, and a fix-up round invented 3 more while reporting them "verified". A URL liveness check catches invented links but not wrong claims, so research output needs a claim-against-page check before use.

## ⚙️ Configuration

| Setting | What it does | Default |
|---|---|---|
| `DELEGATE_HOME` | Folder for job state, briefs, logs and `workers.json` | `~/.local/state/delegate` |
| `DELEGATE_HOST` | Names the planner, if the server gets it wrong. `claude-code` turns on `backend="subagent"` | the name the MCP client sends |
| `$DELEGATE_HOME/workers.json` | Adds workers, or overrides a built-in one: its command, options, or `tiers` (your names for its models) | none |
| `server/models.json` | Scores and prices that map `haiku`/`sonnet`/`opus` to an agy model | shipped |

**Limits**
- Tested on macOS (Claude Code and agy) and Linux (self-test, Codex, opencode, `claude`). Windows is not supported.
- Subagent verdicts read Claude Code's transcripts, whose format is undocumented; an update can break edit and token attribution. The other CLIs' output formats can change too.
- Claude Code may reject worker edits inside `~/.claude/`.
- Gemini 4 Argon needs a paid tier and has a weekly pool.

## 📊 Benchmarks

All n = 1 per arm, on easy to medium jobs. Treat them as hints.

**Claude workers** ([benchmark 6](benchmarks/06-workflow/RESULTS.md)): the same four-part job, equal quality in every arm.

| Setup | Worker cost | Worker time |
|---|---:|---:|
| delegate: 3 Haiku + 1 Sonnet | $0.115 | 31 s |
| Same models, default agent prompt | $0.247 | 44 s |
| Opus workers plus an Opus verifier | $1.822 | 47 s |
| agy (Gemini Helium), run later | $0.277 + cache reads | 33 s |

**agy against Claude alone** (benchmarks [1](benchmarks/01-small/RESULTS.md), [2](benchmarks/02-large/RESULTS.md), [4](benchmarks/04-bare/RESULTS.md), [5](benchmarks/05-handoff/RESULTS.md)): every hidden check passed on both sides, but agy did not save Claude tokens in a fresh session.

| Run | Claude tokens, relative to Claude alone |
|---|---|
| Three small tasks, first version | 1.21× |
| 40-file migration, first version | 1.17× |
| Bare agy, three tasks | 0.99–1.19× |
| Bare agy, hand-off mode, three tasks | 0.99–1.15× |

Most of that is a one-time setup of about 20k tokens. Inside a session where it's already paid, a hand-off job added an estimated 0.15–0.67× the new tokens of doing the work directly. agy was also 10–35× slower on these tasks, so it fits long unattended runs and days when your Claude limit is nearly spent.

Codex, opencode and `claude` workers have not been benchmarked.

## 🧭 Status

**0.16.0** adds the command-line workers and planners other than Claude Code.

- **Tested:** the real Codex 0.180.0, opencode 1.19.6 and Claude Code 2.1.358 programs through start, verdict and a fix-up round, against a mock model server. Codex also loads the server as its planner.
- **Not tested yet:** those workers on real accounts, a full job planned by Codex, and opencode or agy as the planner.

Version history: [models.md](skills/delegate/references/models.md).

## 🤝 Contributing

Issues and pull requests are welcome, above all results from real use: a `DELEGATE-LOG.md`, a benchmark run with the harness in [`benchmarks/`](benchmarks/), or a `workers.json` entry that works for another CLI. Run the self-test before a pull request; it calls no model:

```bash
uv run --script server/server.py selftest
```

## 🔁 Moving from agy-worker

```text
/plugin uninstall agy-worker@agy-worker
/plugin install delegate --marketplace Pranavraut033/claude-code-delegate
```

Tools are renamed `agy_*` → `delegate_*` and `/agy-worker:agy` → `/delegate`; `delegate_start` now defaults to `backend="subagent"`, so pass `backend="agy"` for agy jobs. Job state moved to `~/.local/state/delegate` (`DELEGATE_HOME`); old jobs stay in `~/.local/state/agy-worker`. The usage log is now `DELEGATE-LOG.md`.

## 📚 More

<details><summary><b>Manual install in Claude Code</b></summary>

1. Copy `skills/delegate` to `~/.claude/skills/delegate` and `agents/worker.md` to `~/.claude/agents/` (it is then `worker`, not `delegate:worker`: pass that as `subagent_type`).
2. Add the MCP server:
   ```bash
   claude mcp add --scope user delegate -- uv run --script /path/to/claude-code-delegate/server/server.py
   ```

</details>

<details><summary><b>What we learned about headless agy</b></summary>

- **Permission rules are prefixes**: Rules match prefixes (`command(...)`, `read_url(...)`) or regex `command(regex:...)`; wildcard `*` is literal.
- **Denials abort the round**: Unpermitted actions are auto-denied in headless mode and terminate the round immediately.
- **Live sessions**: every job is a running agy process you keep messaging; follow-ups skip the cold start. A denial ends only that turn — grant the rule and `delegate_resume` restarts agy on the same conversation, context kept (agy reads rules only at startup).
- **Free quota checks**: Running `agy -p "/usage"` queries local CLI quota pools without consuming tokens or model calls.
- **Active commands avoid stalls**: Long-running commands in `ACTIVE` state are tracked so active test or build runs are not flagged as stalled.
- **The process can outlive its result**: agy may keep running after emitting its final `result` event, so job state is taken from the result, not from whether the process is alive.

</details>

---

*Unofficial community project, not affiliated with or endorsed by Google, OpenAI or Anthropic. delegate edits agy's settings.json allow-list (agy backend) and lets workers edit files in your working tree, so review what you grant.*

MIT © 2026 Pranav Raut. See [LICENSE](LICENSE).
