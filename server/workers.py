"""Command-line agents the server can launch as workers: how to start each one and how to read its output.

A worker is a dict (see WORKERS). Add or override one without touching this file in $DELEGATE_HOME/workers.json:

    {"aider": {"start": ["aider", "--yes-always", "--no-auto-commits", "{options}", "--message", "{prompt}"],
               "options": [["--model", "{model}"]], "format": "text"}}

Every round is one process, run in the job's folder: `start` for round 1, `resume` for later ones.
  start / resume  argv. "{options}" expands to the lists below; "{session}" and "{prompt}" are filled in.
                  Without "{prompt}" the brief goes to stdin. No `resume`: the worker takes no fix-up rounds.
  options         groups of arguments; a group is dropped when a placeholder in it ({model}, {effort}) is empty.
  network         arguments added when the job was started with network=True.
  bare            arguments that leave out the user's own setup (config="bare"). No `bare`: only config="user" works.
  allow           [flag, template] pre-approving the job's exact command lines, e.g. ["--allowedTools", "Bash({command})"].
  format          which parser reads stdout: codex, claude, opencode, or text (no edit attribution).
  stall_s         seconds without output before the job reads as stalled.
  tiers           optional {"haiku": "<model>", …}: names delegate_start accepts for this worker's own models.
"""
import json, os, re, shlex, shutil
from pathlib import Path

WORKERS = {
    # captured on codex-cli 0.180.0. `exec resume` has no --sandbox flag, so both rounds set it through -c
    "codex": {
        "start": ["codex", "exec", "--json", "--skip-git-repo-check", "{options}", "-"],
        "resume": ["codex", "exec", "resume", "--json", "--skip-git-repo-check", "{options}", "{session}", "-"],
        "options": [["-c", 'sandbox_mode="workspace-write"'], ["-c", 'approval_policy="never"'],
                    ["-m", "{model}"], ["-c", 'model_reasoning_effort="{effort}"']],
        "network": ["-c", "sandbox_workspace_write.network_access=true"],
        "bare": ["--ignore-user-config"],  # config.toml, so also custom providers and the default model; sign-in stays
        "format": "codex"},
    # captured on Claude Code 2.1.358. For hosts without Claude Code's Agent tool
    "claude": {
        "start": ["claude", "-p", "--output-format", "stream-json", "--verbose", "{options}"],
        "resume": ["claude", "-p", "--output-format", "stream-json", "--verbose", "--resume", "{session}", "{options}"],
        "options": [["--permission-mode", "acceptEdits"], ["--strict-mcp-config"],
                    ["--disallowedTools", "Agent", "Task", "Workflow"],
                    ["--model", "{model}"], ["--effort", "{effort}"]],
        "network": ["--allowedTools", "WebFetch", "WebSearch"],
        "allow": ["--allowedTools", "Bash({command})"],
        "bare": ["--safe-mode"],  # no CLAUDE.md, skills, plugins, hooks; sign-in and permissions stay
        "format": "claude"},
    # captured on opencode 1.19.6. It prints a tool only once it has finished, so a long command is silent
    "opencode": {
        "start": ["opencode", "run", "--format", "json", "{options}"],
        "resume": ["opencode", "run", "--format", "json", "--session", "{session}", "{options}"],
        "options": [["--model", "{model}"], ["--variant", "{effort}"]],
        "format": "opencode", "stall_s": 1800},
}
RESERVED = ("subagent", "agy")  # backends server.py runs itself


def load(home):
    """Built-in workers plus the user's workers.json; a known name overrides only the keys it gives.
    Read from the user's own state folder only: a repo must not be able to say what gets executed."""
    out = {k: dict(v) for k, v in WORKERS.items()}
    p = Path(home) / "workers.json"
    if p.exists():
        for name, w in json.loads(p.read_text()).items():
            if name in RESERVED:
                raise ValueError(f"{p}: {name!r} is a built-in backend and cannot be redefined")
            w = {**out.get(name, {}), **w}
            if not w.get("start"):
                raise ValueError(f"{p}: worker {name!r} has no `start` command")
            if w.setdefault("format", "text") not in PARSERS:
                raise ValueError(f"{p}: worker {name!r}: format must be one of {sorted(PARSERS)}")
            out[name] = w
    return out


def binary(w):
    exe = os.path.expanduser(w["start"][0])
    return shutil.which(exe) or shutil.which(exe, path=str(Path.home() / ".local/bin"))


def argv(w, prompt, model="", effort="", session="", network=False, commands=(), bare=False):
    """The command for one round, and what to write to its stdin."""
    fill = {"{model}": model or "", "{effort}": effort or "", "{session}": session or "", "{prompt}": prompt}

    def sub(a):  # one pass, so a placeholder inside the brief is not expanded
        return re.sub("|".join(map(re.escape, fill)), lambda m: fill[m[0]], a)
    opts = []
    for group in w.get("options") or []:
        if all(fill[k] for a in group for k in ("{model}", "{effort}") if k in a):
            opts += [sub(a) for a in group]
    if bare:
        opts += w.get("bare") or []
    if network:
        opts += w.get("network") or []
    if commands and w.get("allow"):
        flag, tmpl = w["allow"]
        opts += [flag, *(tmpl.replace("{command}", c) for c in commands)]
    tmpl = w["resume"] if session else w["start"]
    out = [x for a in tmpl for x in (opts if a == "{options}" else [sub(a)])]
    out[0] = binary(w) or out[0]
    return out, None if any("{prompt}" in a for a in tmpl) else prompt


def env():
    """The worker's environment. DELEGATE_WORKER makes a delegate server the worker may load refuse new jobs;
    the CLAUDE* names identify the calling session and would make a nested `claude` think it is part of it."""
    drop = {"CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION"}
    return {**{k: v for k, v in os.environ.items() if k not in drop}, "DELEGATE_WORKER": "1"}


# --- parsers: one round's stdout -> the same shape for every worker ---------------------------------------------

def _new():
    # tokens_cumulative: the count covers the whole session so far, not this round
    return {"steps": [], "edits": [], "commands": [], "denied": [], "session": None, "report": None,
            "tokens": None, "tokens_cumulative": False, "error": None, "denied_last": False}


def _lines(text):
    for ln in text.splitlines():
        try:
            d = json.loads(ln)
        except json.JSONDecodeError:
            continue  # half-written last line, or a stray log line
        if isinstance(d, dict):
            yield d


def _step(r, tool, state, target):
    s = {"tool": tool, "state": state, "target": target or ""}
    r["steps"].append(s)
    return s


def _deny(r, tool, target, why):
    r["denied"].append({"action": "command" if tool == "command" else tool, "command": target, "reason": why[:200]})
    r["denied_last"] = True


def _unwrap(cmd):
    """codex logs `/bin/bash -lc 'cat a.py'` for `cat a.py`."""
    try:
        w = shlex.split(cmd)
    except ValueError:
        return cmd
    return w[2] if len(w) == 3 and w[1] in ("-lc", "-c") else cmd


def parse_codex(text):
    r, live = _new(), {}
    r["tokens_cumulative"] = True
    for d in _lines(text):
        t, it = d.get("type"), d.get("item") or {}
        kind = it.get("type")
        if t == "thread.started":
            r["session"] = d.get("thread_id")
        elif t == "turn.completed":
            u = d.get("usage") or {}
            r["tokens"] = (u.get("input_tokens") or 0) + (u.get("output_tokens") or 0)  # input includes cached
            r["error"] = None  # earlier errors were retries that worked
        elif t == "turn.failed":
            r["error"] = (d.get("error") or {}).get("message") or "turn failed"
        elif t == "error":
            r["error"] = d.get("message")
        elif t == "item.started" and kind == "command_execution":
            live[it.get("id")] = _step(r, "command", "ACTIVE", _unwrap(it.get("command") or ""))
        elif t == "item.completed" and kind == "command_execution":
            cmd, out = _unwrap(it.get("command") or ""), it.get("aggregated_output") or ""
            s = live.pop(it.get("id"), None) or _step(r, "command", "DONE", cmd)
            s["state"] = "DONE" if it.get("status") == "completed" else "ERROR"
            if it.get("status") == "declined" or (s["state"] == "ERROR" and re.search(
                    r"denied by sandbox|rejected by|approval policy", out[:500], re.I)):
                _deny(r, "command", cmd, out or "declined")
            else:
                r["commands"].append(cmd)
                r["denied_last"] = False
        elif t == "item.completed" and kind == "file_change":
            ok = it.get("status") == "completed"
            for c in it.get("changes") or []:
                _step(r, "edit", "DONE" if ok else "ERROR", c.get("path"))
                if ok:
                    r["edits"].append(c.get("path"))
        elif t == "item.completed" and kind == "mcp_tool_call":
            _step(r, "mcp", "ERROR" if it.get("status") == "failed" else "DONE", f"{it.get('server')}/{it.get('tool')}")
        elif t == "item.completed" and kind == "agent_message":
            r["report"], r["denied_last"] = it.get("text"), False
    return r


def parse_claude(text):
    r, live = _new(), {}
    for d in _lines(text):
        r["session"] = d.get("session_id") or r["session"]
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        blocks = msg.get("content") if isinstance(msg.get("content"), list) else []
        if d.get("type") == "assistant":
            for b in blocks:
                if b.get("type") == "tool_use":
                    i = b.get("input") or {}
                    live[b.get("id")] = _step(r, "command" if b.get("name") == "Bash" else b.get("name"), "ACTIVE",
                                              i.get("file_path") or i.get("notebook_path") or i.get("command")
                                              or i.get("pattern") or i.get("path") or i.get("url"))
                elif b.get("type") == "text" and (b.get("text") or "").strip():
                    r["report"], r["denied_last"] = b["text"], False
        elif d.get("type") == "user":
            for b in blocks:
                s = live.pop(b.get("tool_use_id"), None) if b.get("type") == "tool_result" else None
                if s is None:
                    continue
                s["state"] = "ERROR" if b.get("is_error") else "DONE"
                out = b["content"] if isinstance(b.get("content"), str) else json.dumps(b.get("content"))
                # Claude's own refusals open this way; "Permission denied" inside a command's output is just a failure
                if b.get("is_error") and re.match(r"(Permission|Claude requested permission|This command requires)\b"
                                                  r"(?! denied\b)", out):
                    _deny(r, s["tool"], s["target"], out)
                    continue
                if s["tool"] == "command":
                    r["commands"].append(s["target"])
                elif s["tool"] in ("Edit", "Write", "MultiEdit", "NotebookEdit") and s["state"] == "DONE":
                    r["edits"].append(s["target"])
        elif d.get("type") == "result" or "permission_denials" in d:
            u = d.get("usage") or {}
            r["tokens"] = sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                       "cache_read_input_tokens", "output_tokens"))
            r["report"] = d.get("result") or r["report"]
            if d.get("is_error"):
                r["error"] = str(d.get("result") or d.get("subtype") or "error")[:400]
    return r


def parse_opencode(text):
    r = _new()
    for d in _lines(text):
        r["session"] = d.get("sessionID") or r["session"]
        t, part = d.get("type"), d.get("part") or {}
        if t == "tool_use":
            st = part.get("state") or {}
            i, tool, bad = st.get("input") or {}, part.get("tool"), st.get("status") == "error"
            target = i.get("filePath") or i.get("command") or i.get("path") or i.get("pattern") or i.get("url") or ""
            tool = "command" if tool == "bash" else tool
            patched = re.findall(r"(?m)^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+?)\s*$", i.get("patchText") or "")
            _step(r, tool, "ERROR" if bad else "DONE", target or ", ".join(patched))
            if bad and re.search(r"rejected permission|permission.{0,40}(denied|prevents)|rule which prevents",
                                 st.get("error") or "", re.I):
                _deny(r, tool, target, st["error"])
                continue
            r["denied_last"] = False
            if tool == "command":
                r["commands"].append(target)
            elif not bad and tool in ("write", "edit", "multiedit"):
                r["edits"].append(target)
            elif not bad:
                r["edits"] += patched
        elif t == "text":
            r["report"], r["denied_last"] = part.get("text"), False
        elif t == "step_finish":
            r["tokens"] = (r["tokens"] or 0) + ((part.get("tokens") or {}).get("total") or 0)
        elif t == "error":
            e = d.get("error") or {}
            r["error"] = str((e.get("data") or {}).get("message") or e.get("name") or e)[:400]
    return r


def parse_text(text):
    return {**_new(), "report": re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text).strip() or None}


PARSERS = {"codex": parse_codex, "claude": parse_claude, "opencode": parse_opencode, "text": parse_text}
