<div align="center">

<img src="docs/images/hero.svg" alt="A planner agent sends a brief to delegate, which hands it to a worker agent, checks the result and returns one verdict" width="100%">

# delegate

**One agent plans. A cheaper one builds. You read one checked verdict.**

![version](https://img.shields.io/badge/version-0.17.0-blue) [![license](https://img.shields.io/badge/license-MIT-green)](LICENSE) ![Claude Code](https://img.shields.io/badge/Claude_Code-plugin-D97757?logo=anthropic&logoColor=white) ![MCP](https://img.shields.io/badge/MCP-server-8A2BE2) ![platform](https://img.shields.io/badge/runs_on-macOS_·_Linux-lightgrey)

[Quick start](#quick-start) · [Usage](#usage) · [Workers](#workers) · [Reference](docs/reference.md) · [The story](JOURNEY.md)

</div>

An MCP server and Claude Code plugin for multi-file jobs. Keep your main agent for planning, and let Claude subagents, Codex, opencode, agy or your own CLI do the edits.

- **Fewer expensive turns.** Workers do the reading and editing in their own context.
- **Checked, not trusted.** Your tests decide, and changes out of scope are flagged.
- **Easy to undo.** In a git repo, every job starts with a snapshot you can restore. Nothing is committed.
- **Your setup stays yours.** Workers start bare or with your own config, per job. Your config files are not changed.

## How it works

<img src="docs/images/steps.svg" alt="Four steps: plan, snapshot, build, verdict" width="100%">

## Quick start

Paste this into Claude Code, Codex, opencode, agy or any other agent that supports MCP:

```text
Install delegate for this agent: read https://raw.githubusercontent.com/Pranavraut033/claude-code-delegate/main/INSTALL.md and follow it.
```

Your agent sets itself up and tells you when to restart it. You need [`uv`](https://docs.astral.sh/uv/), `git` and at least one signed-in worker.

<details><summary><b>Rather do it by hand?</b></summary>

| Agent | Setup |
|---|---|
| **Claude Code** | `/plugin install delegate --marketplace Pranavraut033/claude-code-delegate` |
| **Codex** | [config.toml entry](INSTALL.md#codex) |
| **opencode** | [opencode.json entry](INSTALL.md#opencode) |
| **agy** | [mcp_config.json entry](INSTALL.md#antigravity-cli-agy) |
| **Others** | [any MCP client](INSTALL.md#any-other-agent-with-mcp-support) |

</details>

## Usage

Just ask. In Claude Code you can also type `/delegate [task]`.

> orchestrate this: add soft-delete to the five models, tests must pass

> hand the test migration to codex, use its default model

Follow any launched worker live with the `watch_cmd` you get back:

<div align="center">
<img src="docs/images/watch.png" alt="Terminal output of delegate watch: each worker step, then the check result and a clean verdict" width="720">

<sub>Real <code>watch</code> output. The worker here is a scripted demo.</sub>
</div>

## Workers

| Worker | Good for |
|---|---|
| **Claude Haiku** | One decided pattern across many files |
| **Claude Sonnet** | Diagnosis and multi-step changes |
| **Claude Opus** | Creative writing; asks you first |
| **agy** (Gemini) | Long unattended runs, or when your Claude limit is low |
| **Codex**, **opencode**, `claude -p` | Another vendor's model or quota, or a planner that isn't Claude Code |
| **Your own CLI** | [A few lines of JSON](skills/delegate/references/workers.md#add-a-worker) |

> [!NOTE]
> The Codex, opencode and `claude -p` workers are new in 0.16. They were tested with the real programs against a mock model server, not yet on real accounts.

## Does it save anything?

On one four-part job, all setups gave equal quality (one run each). This is the workers' cost only: the planner's own tokens are extra, and doing the job without workers was not measured.

| Setup | Worker cost |
|---|---:|
| **delegate, Haiku and Sonnet** | **$0.12** |
| Same models, default agent prompt | $0.25 |
| Opus workers and an Opus verifier | $1.82 |

For small jobs, doing the work directly is often cheaper. agy did not save Claude tokens in fresh sessions. [All benchmarks](docs/reference.md#benchmarks)

## Learn more

- [Reference](docs/reference.md): tools, configuration, safety, gotchas
- [Install and update](INSTALL.md) and [other workers](skills/delegate/references/workers.md)
- [The journey](JOURNEY.md): what broke and what we learned
- [Changelog](CHANGELOG.md)
- [Moving from agy-worker](docs/reference.md#moving-from-agy-worker)

## Contributing

Issues and pull requests are welcome, especially results from real use. Run the self-test first; it calls no model:

```bash
uv run --script server/server.py selftest
```

---

<sub>Unofficial community project, not affiliated with Google, OpenAI or Anthropic. Workers edit files in your working tree, so review what you grant. MIT © 2026 Pranav Raut, see [LICENSE](LICENSE).</sub>
