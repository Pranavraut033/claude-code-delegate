# Run delegate from another agent

The server is a plain stdio MCP server, so any MCP client can plan and delegate, not only Claude Code. You need `uv`,
a clone of this repo, and at least one worker CLI signed in. Replace `/path/to` with the clone's folder.

What differs from Claude Code: `backend="subagent"` is not available (it needs Claude Code's Agent tool), so every
job names a backend: `codex`, `claude`, `opencode`, `agy`, or one of your own. The server recognises its host by the
name the client sends; set `DELEGATE_HOST` in the server's environment to override it.

**Codex**: `~/.codex/config.toml`

```toml
[mcp_servers.delegate]
command = "uv"
args = ["run", "--script", "/path/to/server/server.py"]
env_vars = ["DELEGATE_WORKER"]   # lets the server refuse a Codex worker that tries to delegate again
startup_timeout_sec = 60         # the first start downloads the server's packages
tool_timeout_sec = 660           # delegate_wait and the verdict's checks can take minutes
```

**opencode**: `opencode.json`

```json
{"mcp": {"delegate": {"type": "local", "command": ["uv", "run", "--script", "/path/to/server/server.py"], "enabled": true}}}
```

**Antigravity CLI and other clients that use an `mcpServers` list** (agy: `~/.gemini/config/mcp_config.json`)

```json
{"mcpServers": {"delegate": {"command": "uv", "args": ["run", "--script", "/path/to/server/server.py"]}}}
```

With agy as the host, don't run `/delegate:agy-setup`: it empties that list so that agy is bare as a worker.

**The skill.** `hosts/delegate/SKILL.md` is a short, host-neutral version of `/delegate`. Copy the folder to where your
agent reads skills (Codex: `~/.agents/skills/`), or paste its body into your `AGENTS.md`:

```bash
mkdir -p ~/.agents/skills && cp -r /path/to/hosts/delegate ~/.agents/skills/
```

**Tested so far:** Codex 0.180.0 loads the server and lists its tools. The opencode and agy host configurations are
untested.
