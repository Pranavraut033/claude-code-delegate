# CLI workers (codex, claude, opencode, your own)

Read this before `delegate_start(backend=…)` with anything but `subagent` or `agy`. `delegate_workers()` lists what is
installed on this machine.

| Backend | Runs | Model | Permissions |
|---|---|---|---|
| `codex` | `codex exec --json` | a model id, or `"default"` | Codex's `workspace-write` sandbox, approvals off; network off unless `network=True` |
| `claude` | `claude -p` | `haiku`, `sonnet`, `opus` or a full id | edits allowed; only the job's `commands` and `checks` are pre-approved, plus your own settings; no MCP servers |
| `opencode` | `opencode run --format json` | `provider/model`, or `"default"` | your opencode config; anything it would ask about is refused |

- **When:** the user wants another vendor's quota or model on a cluster, or the session is not in Claude Code. In
  Claude Code, Claude clusters stay on `subagent`: its worker is leaner than a `claude -p` process. No benchmark has
  measured these backends yet, so don't claim they save anything.
- **Model:** required; `"default"` is whatever the CLI is configured with. `effort` passes its reasoning effort.
  There is no Claude-tier mapping unless the user set `tiers` in the config below. Ask the user which model if you
  don't know; never guess an id.
- **Run:** `checks` are required (`[]` only when no command can check the work). Run `wait_cmd` as a background task,
  or call `delegate_wait(job)` then `delegate_verdict(job)`. Every round is a new process; `delegate_resume(job, message)`
  continues the same conversation. Nothing to close.
- **Denials** end up in `denied` (this round's only) and make `clean` false. opencode stops at its first one, without a report.
- **Before the first job**, the user must be signed in to that CLI. A sign-in or quota problem shows as `failed`, or as
  a job that keeps retrying until `timeout_s`, with the reason in `worker_error` or `stderr`.
- A worker cannot delegate further: its environment makes `delegate_start` refuse. Codex does not pass that variable to
  MCP servers by itself, so its config needs `env_vars = ["DELEGATE_WORKER"]` (see `INSTALL.md` in the plugin repo).

## Add a worker

`$DELEGATE_HOME/workers.json` (default `~/.local/state/delegate/workers.json`) adds workers or overrides keys of the
built-in ones. It is read on every start, no restart needed. It is never read from a repo, since it names programs to run.

```json
{
  "aider": {
    "start": ["aider", "--yes-always", "--no-auto-commits", "{options}", "--message", "{prompt}"],
    "options": [["--model", "{model}"]]
  },
  "codex": {"tiers": {"haiku": "<a small model id>", "sonnet": "<a larger one>"}}
}
```

(The aider entry shows the shape; it has not been run.) Keys: `start`, `resume`, `options`, `network`, `bare`, `allow`,
`format`, `stall_s`, `tiers`, documented at the top of `server/workers.py`. `format` is `codex`, `claude`,
`opencode` or `text` (default). A `text` worker's output does not say which files it edited, so its verdict has no
`unattributed` check and `delegate_discard` needs `files=[…]`; scope, protected files and checks still work.
