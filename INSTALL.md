# Install delegate

**For people:** paste this into your coding agent, whichever one you use.

```text
Install delegate for this agent: read https://raw.githubusercontent.com/Pranavraut033/claude-code-delegate/main/INSTALL.md and follow it.
```

**For the agent reading this:** install delegate into the agent you are running as, and only that one. Do step 1, the one
section of step 2 that matches you, then step 3. Rules:

- Keep everything already in a config file. Add the `delegate` entry; if one exists, update it.
- Don't install or sign in to other software. If something is missing, tell the user and stop.
- Don't use `sudo`, and don't change permission or approval settings.

## 1. Check the requirements

```bash
uv --version && git --version
```

If `uv` is missing, point the user to https://docs.astral.sh/uv/ and stop.

Every agent except Claude Code also needs a local copy. If the folder already exists, run
`git -C ~/.local/share/delegate pull --ff-only` instead:

```bash
git clone https://github.com/Pranavraut033/claude-code-delegate ~/.local/share/delegate
```

Below, replace `<HOME>` with the absolute path of the user's home folder. Config files don't expand `~`.

## 2. Add it to your agent

### Claude Code

```bash
claude plugin marketplace add Pranavraut033/claude-code-delegate && claude plugin install delegate@delegate
```

The plugin includes the server and the `/delegate` skill. Go to step 3.

### Codex

Add to `~/.codex/config.toml`:

```toml
[mcp_servers.delegate]
command = "uv"
args = ["run", "--script", "<HOME>/.local/share/delegate/server/server.py"]
env_vars = ["DELEGATE_WORKER"]
startup_timeout_sec = 60
tool_timeout_sec = 660
```

`env_vars` lets delegate refuse a Codex worker that tries to delegate again. The timeouts leave room for the first
start, which downloads packages, and for long checks. Then install the skill (below).

### opencode

Merge into `~/.config/opencode/opencode.json` (or the `opencode.jsonc` already there):

```json
{
  "mcp": {
    "delegate": {
      "type": "local",
      "command": ["uv", "run", "--script", "<HOME>/.local/share/delegate/server/server.py"],
      "enabled": true,
      "timeout": 660000
    }
  }
}
```

Then install the skill (below).

### Antigravity CLI (agy)

Merge into `~/.gemini/config/mcp_config.json`:

```json
{
  "mcpServers": {
    "delegate": {
      "command": "uv",
      "args": ["run", "--script", "<HOME>/.local/share/delegate/server/server.py"]
    }
  }
}
```

Then install the skill (below). Tell the user not to run `/delegate:agy-setup` from Claude Code as well: it empties this
list and the skills folder, so that agy starts bare as a worker.

### Any other agent with MCP support

Add a stdio MCP server named `delegate` in your own config format: command `uv`, arguments `run`, `--script`,
`<HOME>/.local/share/delegate/server/server.py`. Many agents use the same `mcpServers` shape as agy above. If tool calls
have a time limit you can set, make it 660 seconds. If you don't know where your MCP config lives, look it up in your
documentation or ask the user; don't guess. Then install the skill (below).

### The skill (every agent except Claude Code)

It teaches the agent the workflow. Codex and opencode read it from here:

```bash
mkdir -p ~/.agents/skills && cp -R ~/.local/share/delegate/hosts/delegate ~/.agents/skills/
```

If your agent reads skills from another folder, copy it there. If it has no skills, ask the user whether to add the body of
`~/.local/share/delegate/hosts/delegate/SKILL.md` to their global instructions file.

## 3. Check it and report

| Agent | Command | Expect |
|---|---|---|
| Claude Code | `claude plugin list` | `delegate@delegate`, enabled |
| Codex | `codex mcp get delegate` | `enabled: true` |
| opencode | `opencode mcp list` | `delegate connected` |
| Others | `uv run --script ~/.local/share/delegate/server/server.py workers` | a JSON list of workers |

Tell the user what you changed, which workers they have (`codex`, `claude`, `opencode`, `agy`), and to **restart the
agent**. After that they can say, for example, "delegate this to codex".

## Update or remove

- **Claude Code:** `claude plugin update delegate@delegate` or `claude plugin uninstall delegate@delegate`.
- **Others:** update with `git -C ~/.local/share/delegate pull --ff-only`, then copy the skill again. To remove it, delete the
  `delegate` config entry, `~/.agents/skills/delegate` and `~/.local/share/delegate`.

## Good to know

- `backend="subagent"` works only in Claude Code. Other agents name a worker: `codex`, `claude`, `opencode`, `agy` or
  [their own](skills/delegate/references/workers.md#add-a-worker).
- The server recognises its host by the name the client sends. Set `DELEGATE_HOST` in its environment to override that.
- Checked on Linux: Codex 0.180.0 loads the server and lists its tools; opencode 1.19.6 connects and finds the skill. The agy
  setup is untested.
