#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp>=2.3,<3", "rich>=13"]
# ///
"""MCP server for the delegate plugin: hand a planned work package to a worker — a Claude Code subagent
(the session spawns it with the fields delegate_start returns), the Antigravity CLI (`agy`, launched here), or
any other command-line agent described in workers.py (codex, claude, opencode, your own) — then check it with
one verdict. The caller can be any MCP client, not only Claude Code.

    uv run --script server.py                # stdio MCP server
    uv run --script server.py selftest       # snapshot/discard check, no agy
    uv run --script server.py watch [job]    # live view of a job for humans
    uv run --script server.py wait <job>     # block until a job ends (background waiter)
    uv run --script server.py usage          # agy quota left
    uv run --script server.py workers        # which workers this machine can run

Workers edit in place. Before each job the whole working tree is snapshotted into a git tree
object through a throwaway index (HEAD, branch and the real index are never touched), so
delegate_diff shows exactly what changed and delegate_discard can put the worker's files back.
Job state lives on disk under $DELEGATE_HOME/jobs, so jobs outlive a server restart.
"""
import hashlib, itertools, json, os, re, shlex, shutil, signal, subprocess, sys, tempfile, threading, time, uuid
from datetime import datetime, timezone
from pathlib import Path

import workers

BASELINE = ["command(ls)", "command(cat )", "command(head )", "command(tail )", "command(wc )",
            "command(grep )", "command(rg )", "command(git status)", "command(git diff)",
            "command(git log)", "command(git show)"]  # read-only; models explore with these even when told not to

JOBS = Path(os.environ.get("DELEGATE_HOME") or Path.home() / ".local/state/delegate") / "jobs"
AGY = shutil.which("agy") or str(Path.home() / ".local/bin/agy")
SETTINGS = Path.home() / ".gemini/antigravity-cli/settings.json"
AGY_MCP = Path.home() / ".gemini/config/mcp_config.json"  # agy's global MCP list (CLI, app and IDE share it)
CLAUDE_JSON = Path.home() / ".claude.json"
# skills every job borrows unless the caller passes lend=[…]: none, or the user's own list in $DELEGATE_LEND
DEFAULT_LEND = tuple(x.strip() for x in os.environ.get("DELEGATE_LEND", "").split(",") if x.strip())
KEEP_DAYS = 30  # how long a job's snapshot is protected from git's pruning
MODEL_MAP = Path(__file__).with_name("models.json")  # agy family -> Claude tier, plus measured index scores
EFFORTS = ("low", "medium", "high", "xhigh")
_FLAGS = set()  # what `agy --help` lists, read once per server process
_MODELS = []  # `agy models` slugs, read once per server process
OPUS_OK = {}  # {"ok": bool} once the user answered: one server process = one Claude session
WRITE_TOOLS = {"replace_file_content", "multi_replace_file_content", "write_to_file", "sed_file",
               "notebook_edit"}
LOW_PCT = 20  # delegate_start flags a pool below this
STALL_S = 300  # Argon can think quietly for minutes; a Flash stall at 5 min is real
PROCS = {}  # job id -> live Popen (stdin open: a session that takes more messages)
CUR = {}    # job id -> round number the session's output is being written to

GUARD = """You are the worker on a work package for an orchestrator who will audit every change
you make. Plan the tasks, then work through them in order, running each task's check before
moving on. Follow these rules exactly:
- Create or edit files ONLY within: {files}. A folder there covers every file under it,
  including new ones the task asks for. Do not delete, rename, create or edit anything outside
  that. If the task truly needs another file, stop and say which one and why.
- No state-changing git (commit, push, checkout, reset, stash, rebase, merge, branch), no
  package installs, no file deletion. {network}
- Never touch .git/, .claude/, .env or anything that looks like a credential.
- Change only what the task asks. No reformatting, renaming or refactoring beyond it; keep
  the surrounding style.
- If a task is ambiguous or blocked, do not guess: skip it, note why, and continue with the
  other tasks.
- Run only the exact command lines the brief names, character for character (a named line may
  contain a pipe). Never improvise a command: no pipes (|) of your own, no `python3 -c`, no
  sed/awk, no sleep, no extra flags. Read and search files with your file
  tools, not the shell. {deny_rule}
{backend_rules}- Never write code into a file so that an allowed command runs it (a test file, `__init__.py`,
  conftest, a config): that is running an unlisted program. Edit each file with your file tools.
- Run every command in the foreground and wait for it to finish; never leave background tasks.
- Do not read outside the repository (library sources, virtualenvs, caches) unless asked to.
- Stay on the task: read only files the task names or its result depends on; no surveying folders or
  comparing sibling files. If a command fails, take the shortest path to the result (the source it
  summarises, another input) and note the failure in one line; diagnose a tool only if fixing it is the task.
  Anything odd outside the task gets one line in the report, not a fix or an investigation.
- At most 2 attempts per defect: if a fix does not hold after 2 tries, stop, mark it failed with
  your best guess at the root cause, and move on.
- Say "done" only after re-running that task's check and seeing it pass. You cannot judge visual
  output (images, renders): say "rendered", never "verified"; the orchestrator looks at it.
- End with a terse report and nothing else, in exactly this shape:
    1. done|skipped|failed — check: pass|fail|not run — <one short note>
    2. ...
    Files: <changed paths, comma-separated>
  If the brief names a report file for longer findings, write them there, opening with a
  summary of at most 10 lines; do not repeat them in the final message.

{lent}PACKAGE
{brief}
"""


def _guard(m, brief):
    net = ("Web search and downloads are allowed for this task; on HTTP 401/403/429, a CAPTCHA "
           "or a bot challenge, stop that source at once: never bypass, spoof or retry in a loop."
           if m.get("network") else "No network access.")
    lent = "".join(f"### {label}\n{text.strip()}\n\n" for label, text in m.get("lent_text", []))
    if m.get("mcp"):
        lent += "### MCP servers you may use\n" + ", ".join(m["mcp"]) + "\n\n"
    lent = f"LENT BY THE ORCHESTRATOR — follow these for this package\n\n{lent}" if lent else ""
    files = ", ".join(m["allowed"])
    if m.get("outputs"):
        files += (". The commands you run also write these; never edit them with your file tools: "
                  + ", ".join(m["outputs"]))
    if _is_cli(m) or m.get("backend") == "subagent":
        deny = ("If a command is refused, never look for a workaround (another command, a script, a file "
                "another command runs): mark that task BLOCKED and continue.")
        rules = ("- Do this work yourself: never hand it to another agent or call a delegate_* tool.\n" if _is_cli(m) else
                 "- Your shell starts outside the job's folder; each command below cds into it first.\n")
        rules += ("- Commands to run, exactly as written: "
                 + ("; ".join(f"`{c}`" for c in _job_commands(m)) or "none")
                 + ". Read-only ls/cat/grep/git status|diff|log are also fine.\n")
        if m.get("protect"):
            rules += "- Never edit these (the checks depend on them): " + ", ".join(m["protect"]) + "\n"
    else:
        deny = ("A command that is not on the allow-list ends your WHOLE run and throws away the report, "
                "even when all the work is done.")
        rules = ("- Never call an MCP tool unless the LENT section below lends you that server; any other MCP call\n"
                 "  is denied and ends your run.\n"
                 "- A subagent may only read and research for you; it never edits files or runs commands. Do the\n"
                 "  edits yourself.\n")
    return GUARD.format(files=files, network=net, brief=brief, lent=lent, deny_rule=deny, backend_rules=rules)


def _job_commands(m):
    """What a subagent worker may run: the brief's commands plus the checks (it runs them before saying done).
    Each starts with a cd into the job's cwd: a subagent's shell starts in the session's folder, not the job's.
    A CLI worker is launched in the job's cwd and needs none."""
    cd = "" if _is_cli(m) else f"cd {shlex.quote(m['cwd'])} && "
    return [cd + c for c in dict.fromkeys((m.get("commands") or []) + (m.get("checks") or []))]


def _hash(p):
    """sha1 of a file, or of every file under a folder; None when missing."""
    p = Path(p)
    files = sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else [p] if p.is_file() else []
    if not files:
        return None
    h = hashlib.sha1()
    for f in files:
        h.update(str(f).encode()); h.update(f.read_bytes())
    return h.hexdigest()


def _skill(item, top):
    """A skill or instruction file the caller lends: a path (file, or a folder with SKILL.md), or a
    Claude skill name — looked up in the project's .claude/skills, ~/.claude/skills, then the plugin
    cache (newest version; `plugin:skill` picks the plugin). Returns (label, text without frontmatter)."""
    home = Path.home()
    if "/" in item or item.endswith(".md"):
        p = Path(os.path.expanduser(item))
        p = p if p.is_absolute() else Path(top) / p
        cands = [p / "SKILL.md" if p.is_dir() else p]
    else:
        plugin, _, name = item.rpartition(":")
        cands = [] if plugin else [Path(top) / ".claude/skills" / name / "SKILL.md",
                                   home / ".claude/skills" / name / "SKILL.md"]
        cache = sorted((home / ".claude/plugins/cache").glob(f"*/{plugin or '*'}/*/skills/{name}/SKILL.md"),
                       key=os.path.getmtime, reverse=True)
        cands += cache
    for c in cands:
        if c.is_file():
            text = c.read_text(errors="replace")
            if text.startswith("---"):
                text = text.split("---", 2)[-1]  # drop the frontmatter
            return f"{'skill' if c.name == 'SKILL.md' else 'file'}: {item}", text
    raise FileNotFoundError(f"lend: no skill or file '{item}' (looked in {', '.join(str(c) for c in cands[:3])})")


def _claude_mcp(name, top):
    """Claude's own config for an MCP server, converted to agy's mcp_config.json shape."""
    srcs = []
    if CLAUDE_JSON.exists():
        d = json.loads(CLAUDE_JSON.read_text())
        srcs += [d.get("mcpServers") or {}, ((d.get("projects") or {}).get(str(top)) or {}).get("mcpServers") or {}]
    pj = Path(top) / ".mcp.json"
    if pj.exists():
        srcs.append(json.loads(pj.read_text()).get("mcpServers") or {})
    for src in srcs:
        e = src.get(name)
        if e and e.get("command"):
            return {k: e[k] for k in ("command", "args", "env") if e.get(k)}
        if e and e.get("url"):
            return {"serverUrl": e["url"], **({"headers": e["headers"]} if e.get("headers") else {})}
    raise KeyError(f"mcp: Claude has no MCP server '{name}' (user config, project config or .mcp.json)")


def _mirror(src, dst, omit=()):
    """A folder of symlinks to everything in src except `omit`."""
    dst.mkdir(parents=True, exist_ok=True)
    for c in src.iterdir() if src.is_dir() else ():
        if c.name not in omit:
            (dst / c.name).symlink_to(c)


def _agy_home(m):
    """$HOME for one agy job, or None for the user's own. agy has no flag that leaves out the user's setup, but it
    finds all of it through $HOME. So a job gets a folder of links to the real home, in which only agy's folders differ:
    config="bare" leaves out MCP servers, skills, plugins, agents and hooks and keeps rules, sign-in and conversations;
    either way the MCP list also holds the servers lent to the job. The user's own files are never edited."""
    bare, lent = m.get("config") == "bare", m.get("mcp") or []
    if not bare and not lent:
        return None
    real, home = Path.home(), JOBS / m["id"] / "home"
    gem, cfg = Path(".gemini"), Path(".gemini/config")
    if not home.exists():
        _mirror(real, home, {".gemini", ".agents"} if bare else {".gemini"})
        _mirror(real / gem, home / gem, {"config", "antigravity-cli"} | ({"skills"} if bare else set()))
        _mirror(real / gem / "antigravity-cli", home / gem / "antigravity-cli",
                {"skills", "plugins", "plugin_data", "mcp"} if bare else ())
        (home / cfg).mkdir()
        for c in (real / cfg).iterdir() if (real / cfg).is_dir() else ():
            if c.name != "mcp_config.json" and (not bare or c.name == "rules"):
                (home / cfg / c.name).symlink_to(c)
    # agy may have replaced this link with a copy of its own; a resumed job must see the user's current settings
    own, theirs = home / gem / "antigravity-cli/settings.json", real / gem / "antigravity-cli/settings.json"
    if theirs.exists():
        own.unlink(missing_ok=True)
        own.symlink_to(theirs)
    servers = {} if bare or not AGY_MCP.exists() else json.loads(AGY_MCP.read_text()).get("mcpServers") or {}
    for name in dict.fromkeys(i.partition("/")[0] for i in lent):
        servers.setdefault(name, _claude_mcp(name, m["top"] or m["cwd"]))
    f = home / cfg / "mcp_config.json"
    f.unlink(missing_ok=True)
    with open(os.open(f, os.O_WRONLY | os.O_CREAT, 0o600), "w") as o:  # may hold a server's tokens
        json.dump({"mcpServers": servers}, o)
    return home


def _agy_permissions(m):
    """The user's own rules, the read-only baseline and the lent MCP tools, as agy's --settings: for this session only."""
    p = (json.loads(SETTINGS.read_text()).get("permissions") if SETTINGS.exists() else None) or {}
    lent = [f"mcp({i.partition('/')[0]}/{i.partition('/')[2] or '*'})" for i in m.get("mcp") or []]
    return {"permissions": {**p, "allow": list(dict.fromkeys([*(p.get("allow") or []), *BASELINE, *lent]))}}


def _agy_flags():
    """Flags this agy knows, so an older one is not started with a flag it rejects."""
    if not _FLAGS:
        try:
            r = subprocess.run([AGY, "--help"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            _FLAGS.update(re.findall(r"--[a-z][a-z-]+", r.stdout + r.stderr))
        except (OSError, subprocess.TimeoutExpired):
            pass
    return _FLAGS


def _repo_agy_config(top):
    """agy loads a repo's own GEMINI.md / AGENTS.md / .agents config by itself, so such a job is not bare."""
    return [n for n in ("GEMINI.md", "AGENTS.md", ".agents/rules", ".agents/skills", ".agents/agents",
                        ".agents/plugins", ".agents/mcp_config.json") if (Path(top) / n).exists()]


def _git(top, *args, env=None, inp=None):
    r = subprocess.run(["git", "-C", str(top), *args], capture_output=True, env=env, input=inp)
    if r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout


def _toplevel(cwd):
    try:
        return Path(os.path.realpath(_git(cwd, "rev-parse", "--show-toplevel").decode().strip()))
    except RuntimeError:
        return None


def snapshot(top):
    """Tree object of the working tree as it is now (tracked + untracked, minus ignored)."""
    real = Path(_git(top, "rev-parse", "--absolute-git-dir").decode().strip()) / "index"
    with tempfile.TemporaryDirectory() as d:
        idx = Path(d) / "index"
        if real.exists():
            shutil.copy(real, idx)  # ponytail: reuse the stat cache so big repos snapshot fast
        env = {**os.environ, "GIT_INDEX_FILE": str(idx)}
        _git(top, "add", "-A", env=env)
        return _git(top, "write-tree", env=env).decode().strip()


def _pin(m):
    """Keep the job's snapshot until KEEP_DAYS have passed (nothing else refers to the tree, so `git gc` would drop
    it), and note which ignored files exist now: the snapshot does not hold them, so discard must not touch them."""
    if not m.get("top"):
        return
    _git(m["top"], "update-ref", f"refs/delegate/{m['id']}", m["base"])
    (JOBS / m["id"] / "ignored").write_bytes(
        _git(m["top"], "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"))
    for ref in _git(m["top"], "for-each-ref", "--format=%(refname)", "refs/delegate/").decode().split():
        try:
            old = time.time() - _load(ref.rsplit("/", 1)[1])["created"] > KEEP_DAYS * 86400
        except (ValueError, KeyError):
            continue  # not a job of this state folder: not ours to remove
        if old:
            _git(m["top"], "update-ref", "-d", ref)


def _put_back(m, f):
    """Return one file to the job's snapshot: "restored", "removed" (the worker created it), or why it was left alone.
    A file is deleted only when the snapshot proves it was not there before."""
    top, rel = Path(m["top"]), os.path.relpath(f, m["top"])
    if rel.split(os.sep)[0] == os.pardir:
        return "outside the repo: not in the snapshot"
    if os.path.isdir(f) and not os.path.islink(f):
        return "a folder: name its files"
    parts = Path(rel).parts
    for i in range(1, len(parts) + 1):
        entry = _git(top, "ls-tree", "-z", m["base"], "--", ":(literal)" + "/".join(parts[:i])).decode()
        if not entry:
            break
        mode, kind = entry.split()[:2]
        if kind == "commit":
            return "inside a nested git repo: not in the snapshot"
    else:
        data = _git(top, "cat-file", "blob" if mode == "120000" else "--filters", f"{m['base']}:{'/'.join(parts)}")
        Path(f).parent.mkdir(parents=True, exist_ok=True)
        if os.path.islink(f) or mode == "120000":
            Path(f).unlink(missing_ok=True)
        if mode == "120000":
            os.symlink(data, os.fsencode(f))
        else:
            Path(f).write_bytes(data)
            os.chmod(f, os.stat(f).st_mode | 0o111 if mode == "100755" else os.stat(f).st_mode & ~0o111)
        return "restored"
    if not os.path.lexists(f):
        return "not there, and not in the snapshot"
    rel, known = "/".join(parts), JOBS / m["id"] / "ignored"
    if known.exists():
        was = any(rel == x or (x.endswith("/") and rel.startswith(x))
                  for x in os.fsdecode(known.read_bytes()).split("\0") if x)
    else:  # a job started before 0.17 did not note them
        was = subprocess.run(["git", "-C", str(top), "check-ignore", "-q", "--", rel]).returncode != 1
    if was:
        return "ignored by git and there before the job: not in the snapshot"
    os.remove(f)
    return "removed"


def _meta_path(jid):
    return JOBS / jid / "meta.json"


def _load(jid):
    p = _meta_path(jid)
    if not p.exists():
        raise ValueError(f"no job {jid}")
    return json.loads(p.read_text())


def _save(m):
    _meta_path(m["id"]).write_text(json.dumps(m, indent=1))


def _is_cli(m):
    """A worker from workers.py: one process per round, output straight to the round's file."""
    return m.get("backend") not in (None, "agy", "subagent")


def _rc(m, n):
    """Exit code of round n's process; None while it runs, or if the server died before it could be recorded."""
    try:
        return int((JOBS / m["id"] / f"r{n}.rc").read_text())
    except (OSError, ValueError):
        return None


def _launch_cli(m, prompt, session=None):
    """One round of a CLI worker. stdout goes to the round's file, not through this server, so a restart of the
    server (or the end of the host's session) loses nothing. The launch config is kept in the job's meta."""
    n, d = len(m["rounds"]) + 1, JOBS / m["id"]
    cmd, stdin = workers.argv(m["worker"], prompt, "" if m["model"] == "default" else m["model"],
                              m.get("effort"), session, m.get("network"), _job_commands(m),
                              m.get("config") == "bare")
    (d / f"r{n}.prompt").write_text(stdin or "")
    with open(d / f"r{n}.prompt") as i, open(d / f"r{n}.jsonl", "w") as o, open(d / f"r{n}.err", "w") as e:
        p = subprocess.Popen(cmd, cwd=m["cwd"], stdin=i, stdout=o, stderr=e, env=workers.env(), start_new_session=True)
    m["pid"] = p.pid
    m["rounds"].append({"n": n, "started": time.time(), "err": f"r{n}.err"})
    _save(m)

    def reap():  # an unreaped child still answers kill(pid, 0) and would look alive to `wait` in another process
        rc, tmp = p.wait(), d / f"r{n}.rc.tmp"
        if d.exists():
            tmp.write_text(str(rc))
            tmp.rename(d / f"r{n}.rc")
    threading.Thread(target=reap, daemon=True).start()


def _parse_cli(m):
    """Same shape as _parse, from a CLI worker's output. A round ends when its process does."""
    edits, commands, steps, denied, per, total, took = [], [], [], [], {}, 0, 0
    r = out = None
    for r in m["rounds"]:
        f = JOBS / m["id"] / f"r{r['n']}.jsonl"
        out = workers.PARSERS[m["worker"]["format"]](f.read_text(errors="replace") if f.exists() else "")
        for e in out["edits"]:
            e = os.path.realpath(os.path.join(m["cwd"], e))
            if e not in edits:
                edits.append(e)
        commands += out["commands"]
        steps += [{**s, "round": r["n"]} for s in out["steps"]]
        denied = out["denied"]  # this round's only: a denial the fix-up round got past must not keep the job unclean
        if out["session"] and out["session"] != m.get("conversation"):
            m["conversation"] = out["session"]
            _save(m)
        if out["tokens"] is not None:
            if out["tokens_cumulative"]:
                per[m.get("conversation")] = out["tokens"]
            else:
                total += out["tokens"]
        took += max(0, f.stat().st_mtime - r["started"]) if f.exists() else 0
    if r is None or _alive(m):
        return edits, commands, steps, denied, None
    rc = _rc(m, r["n"])
    # no exit code (the server was gone when it ended): a report without an error is the best sign it finished
    ok = not out["error"] and (rc == 0 if rc is not None else bool(out["report"]))
    err = out["error"] or (None if ok else f"the worker exited with code {rc}" if rc is not None
                           else "the worker ended without a report")
    known = m["worker"]["format"] != "text"
    return edits, commands, steps, denied, {
        "status": "SUCCESS" if ok else "ERROR", "error": err, "response": out["report"] or "", "duration_seconds": took,
        "_tokens": (total + sum(per.values())) if known else None, "_denied_now": out["denied_last"]}


def _attributed(m):
    """False when the worker's output does not say which files it edited (format "text")."""
    return not _is_cli(m) or m["worker"]["format"] != "text"


def _alive(m):
    if _is_cli(m) and m["rounds"] and _rc(m, m["rounds"][-1]["n"]) is not None:
        return False
    p = PROCS.get(m["id"])
    if p is not None:
        return p.poll() is None
    pid = m.get("pid", 0)
    if pid <= 0:  # os.kill(-1, ...) would address every process
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _launch(m, prompt, conversation=None):
    """Start an agy session (stream-json in and out; stdin stays open for more messages) and
    send the first message. agy reads its allow-list only at startup, so a session that hit a
    denial is restarted on the same conversation instead (see delegate_resume)."""
    seg = m.get("seg", 0) + 1
    cmd = [AGY, "--input-format", "stream-json", "--output-format", "stream-json",
           "--mode", "accept-edits", "--model", m["model"]]
    if conversation:
        cmd += ["--conversation", conversation]
    if "--no-server" in _agy_flags():  # a shared agy server would run the job with its own home and settings
        cmd += ["--no-server"]
    if "--settings" in _agy_flags():
        cmd += ["--settings", json.dumps(_agy_permissions(m))]
    home = _agy_home(m)
    p = subprocess.Popen(cmd, cwd=m["cwd"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=open(JOBS / m["id"] / f"s{seg}.err", "w"), text=True, bufsize=1,
                         env={**workers.env(), **({"HOME": str(home)} if home else {})},
                         start_new_session=True)
    PROCS[m["id"]], m["pid"], m["seg"] = p, p.pid, seg

    def pump(jid=m["id"]):  # route each output line into the file of the round it belongs to
        for line in p.stdout:
            with open(JOBS / jid / f"r{CUR[jid]}.jsonl", "a") as f:
                f.write(line)
    _send(m, prompt)
    threading.Thread(target=pump, daemon=True).start()


def _send(m, text):
    """One message to the live session = one round."""
    n = len(m["rounds"]) + 1
    (JOBS / m["id"] / f"r{n}.jsonl").touch()
    m["rounds"].append({"n": n, "started": time.time(), "seg": m["seg"], "err": f"s{m['seg']}.err"})
    CUR[m["id"]] = n
    _save(m)
    p = PROCS[m["id"]]
    p.stdin.write(json.dumps({"event": "user", "message": {"content": text}}) + "\n")
    p.stdin.flush()


def _live(m):
    p = PROCS.get(m["id"])
    return p is not None and p.poll() is None and not p.stdin.closed


def _close(m, wait=20):
    """Close the session's stdin: agy finishes the current turn and exits."""
    p = PROCS.pop(m["id"], None)
    if p is not None and p.poll() is None:
        try:
            p.stdin.close()
            p.wait(wait)
        except (OSError, subprocess.TimeoutExpired):
            os.killpg(p.pid, signal.SIGTERM)


def _events(m, n):
    p = JOBS / m["id"] / f"r{n}.jsonl"
    out = []
    for line in p.read_text(errors="replace").splitlines() if p.exists() else []:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass  # last line may be half-written while agy runs
    return out


def _is_write(tool):
    """agy renamed its file tools between versions (write_to_file -> write_file in 1.4.3), so
    besides the known names, any tool whose name says write/edit/replace counts as an edit."""
    return tool in WRITE_TOOLS or bool(re.search(r"write|edit|replace", tool or ""))


CLAUDE_PROJECTS = Path.home() / ".claude/projects"
SUB_EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def _is_prompt(line, tag):
    if tag not in line:
        return False
    try:
        d = json.loads(line)
    except json.JSONDecodeError:  # half-written last line
        return False
    return d.get("type") == "user" and tag in json.dumps((d.get("message") or {}).get("content"))


def _transcript(m):
    """The worker subagent's transcript: <project>/<session>/subagents/agent-<id>.jsonl with the prompt
    delegate_start handed out among its first lines (attachments and, for a Workflow script's agent,
    a relayed user request can precede it). Found once, then cached in the job's meta."""
    if m.get("transcript") and Path(m["transcript"]).exists():
        return Path(m["transcript"])
    tag = f"Job {m['id']}."
    cands = [(p.stat().st_mtime, p) for p in CLAUDE_PROJECTS.glob("*/*/subagents/**/agent-*.jsonl")]  # ** : subagents/workflows/<run>/
    for mt, p in sorted(cands, reverse=True):
        if mt < m["created"]:
            break
        with open(p, errors="replace") as f:
            if any(_is_prompt(ln, tag) for ln in itertools.islice(f, 40)):
                m["transcript"] = str(p)
                _save(m)
                return p
    return None


def _ts(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if iso else 0


def _parse_subagent(m):
    """Same shape as _parse, from a Claude subagent's transcript. Usage repeats on every content-block line of
    one message, so it is counted once per message id. The report is the SubagentHandback message (or the last
    text); a denial is a tool_result error about permission."""
    edits, commands, steps, denied = [], [], [], []
    p = _transcript(m)
    if p is None:
        return edits, commands, steps, denied, None
    seen, pending, by_model = set(), {}, {}
    final = last_text = first_ts = last_ts = None
    open_tools = False
    for line in p.read_text(errors="replace").splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        msg, ts = d.get("message") or {}, d.get("timestamp")
        if ts and (first_ts or _is_prompt(line, f"Job {m['id']}.")):  # lines ahead of the prompt can be minutes older
            first_ts, last_ts = first_ts or ts, ts
        content = msg.get("content") if isinstance(msg.get("content"), list) else []
        if d.get("type") == "assistant":
            if msg.get("id") not in seen:
                seen.add(msg.get("id"))
                u = msg.get("usage") or {}
                n = sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                  "cache_read_input_tokens", "output_tokens"))
                by_model[msg.get("model") or "?"] = by_model.get(msg.get("model") or "?", 0) + n
                open_tools = False
            for b in content:
                if b.get("type") == "tool_use":
                    inp = b.get("input") or {}
                    s = {"tool": b.get("name"), "state": "ACTIVE",
                         "target": inp.get("file_path") or inp.get("notebook_path") or inp.get("command")
                         or inp.get("pattern") or inp.get("path") or ""}
                    pending[b.get("id")] = s
                    steps.append(s)
                    open_tools = True
                    if b.get("name") == "SubagentHandback" and _ts(ts) >= m["rounds"][-1]["started"]:
                        final = inp.get("message") or ""  # an earlier round's handback is not this round's
                elif b.get("type") == "text" and (b.get("text") or "").strip() \
                        and _ts(ts) >= m["rounds"][-1]["started"]:
                    last_text = b["text"]
        elif d.get("type") == "user":
            for b in content:
                s = pending.pop(b.get("tool_use_id"), None) if b.get("type") == "tool_result" else None
                if s is None:
                    continue
                text = b.get("content")
                text = text if isinstance(text, str) else json.dumps(text)
                s["state"] = "ERROR" if b.get("is_error") else "DONE"
                if b.get("is_error") and re.search(r"permission|denied", text, re.I):
                    denied.append({"action": "command" if s["tool"] == "Bash" else s["tool"],
                                   "command": s["target"], "reason": text[:200]})
                    continue
                if s["tool"] == "Bash":
                    commands.append(s["target"])
                elif s["tool"] in SUB_EDIT_TOOLS and s["state"] == "DONE" and s["target"]:
                    t = os.path.realpath(s["target"])
                    if t not in edits:
                        edits.append(t)
            open_tools = bool(pending)
    # a text-only last message can also be a mid-run line (blocks are written one per line), so without a
    # SubagentHandback the run counts as done only once its transcript has been quiet for 30 s
    done = final is not None or (last_text is not None and not open_tools and not pending
                                 and time.time() - p.stat().st_mtime > 30)
    result = None
    if done:
        took = (datetime.fromisoformat(last_ts.replace("Z", "+00:00"))
                - datetime.fromisoformat(first_ts.replace("Z", "+00:00"))).total_seconds() if first_ts else None
        result = {"status": "SUCCESS", "response": final if final is not None else last_text,
                  "duration_seconds": took, "_tokens": sum(by_model.values()), "_by_model": by_model,
                  "_denied_now": False}
    return edits, commands, steps, denied, result


def _agy_total(result):
    """agy's total_tokens is input + output without cache reads; Claude's totals count them, so add them here."""
    u = result.get("usage") or {}
    return (u.get("total_tokens") or 0) + (u.get("cache_read_tokens") or 0)


def _agy_tokens(m, upto):
    """Tokens of an agy job through round `upto`, read from its event logs: verdicts stored before 0.15.1 lack cache reads."""
    tokens = {}
    for r in m["rounds"]:
        if r["n"] <= upto:
            for e in _events(m, r["n"]):
                if e.get("event") == "result":
                    tokens[r.get("seg", r["n"])] = _agy_total(e["result"])
    return sum(tokens.values())


def _parse(m):
    """Fold every round's events into what agy did."""
    if m.get("backend") == "subagent":
        return _parse_subagent(m)
    if _is_cli(m):
        return _parse_cli(m)
    edits, commands, steps, denied = [], [], [], []
    result, conv, seen, tokens = None, m.get("conversation"), {}, {}
    for r in m["rounds"]:
        last_cmd, result, seg = None, None, r.get("seg", r["n"])  # old jobs: one process per round
        for e in _events(m, r["n"]):
            if e.get("event") == "init":
                conv = e.get("conversation_id") or conv
            s = e.get("step_update")
            if s and s.get("step_type") == "tool":
                params = (s.get("tool_info") or {}).get("parameters") or {}
                target = params.get("TargetFile") or params.get("AbsolutePath") or params.get("Path") or \
                    params.get("CommandLine") or params.get("Url") or params.get("query") or ""
                steps.append({"round": r["n"], "tool": s.get("tool_name"), "state": s.get("state"),
                              "target": target})
                if s.get("state") == "DONE":
                    if _is_write(s.get("tool_name")) and target:
                        target = os.path.realpath(target)  # symlinked paths vs git's real ones
                        if target not in edits:
                            edits.append(target)
                    if s.get("tool_name") == "run_command":
                        commands.append(target)
                        last_cmd = target
            if e.get("event") == "result":
                result = e["result"]
                tokens[seg] = _agy_total(result)  # cumulative per session
                das = result.get("denied_actions") or []
                new, seen[seg] = das[seen.get(seg, 0):], len(das)  # a session repeats earlier denials
                for d in new:
                    # a denied command is logged as a DONE step: the round's last run_command
                    if d.get("action") == "command" and last_cmd:
                        d = {**d, "command": last_cmd}
                        if commands and commands[-1] == last_cmd:
                            commands.pop()  # it never ran
                    denied.append(d)
    if conv != m.get("conversation"):
        m["conversation"] = conv
        _save(m)
    if result is not None:
        result = {**result, "_tokens": sum(tokens.values()), "_denied_now": bool(new)}
    return edits, commands, steps, denied, result


def _state(m, result):
    if result is not None:
        return "done" if result.get("status") == "SUCCESS" else "failed"
    if m.get("backend") == "subagent":  # not spawned yet, or still working
        # ponytail: one quiet window, since a long Bash call writes nothing while it runs; per-tool timing if it misfires
        p = Path(m["transcript"]) if m.get("transcript") else None
        return "stalled" if p and time.time() - p.stat().st_mtime > 1800 else "running"
    if _alive(m):
        last = max((JOBS / m["id"]).glob("r*.jsonl"), key=os.path.getmtime)
        quiet = time.time() - os.path.getmtime(last)
        if _is_cli(m):
            if quiet <= m["worker"].get("stall_s", STALL_S):
                return "running"
            steps = _parse_cli(m)[2]  # a worker that logs a command when it starts is not stalled while it runs
            return "running" if steps and steps[-1]["state"] == "ACTIVE" else "stalled"
        if quiet > STALL_S:
            steps = [e["step_update"] for e in _events(m, len(m["rounds"])) if e.get("event") == "step_update"]
            if steps and steps[-1].get("tool_name") == "run_command" and steps[-1].get("state") == "ACTIVE":
                return "running"  # one long command emits no events while it runs
            return "stalled"
        return "running"
    return "failed"


def _glob(pattern):
    """A path glob as a regex: * and ? stay inside one folder, ** crosses folders."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] in "*?":
            out, i = out + ("[^/]*" if pattern[i] == "*" else "[^/]"), i + 1
        elif pattern[i] == "[" and pattern.find("]", i + 2) > 0:
            j = pattern.index("]", i + 2)
            body = pattern[i + 1:j].replace("\\", "\\\\").replace("[", "\\[")
            out, i = out + "[" + ("^" + body[1:] if body[0] == "!" else body) + "]", j + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out, re.S)


def _is_glob_match(a, p):
    try:
        return bool(re.search(r"[*?\[]", a) and _glob(a).fullmatch(p))
    except re.error:  # e.g. a folder named [z-a]
        return False


def _allowed(m, path, key="allowed"):
    p = os.path.realpath(path)
    for a in m.get(key) or []:
        if p == a or p.startswith(a.rstrip("/") + "/") or _is_glob_match(a, p):
            return True
    return False


from mcp.server.mcpserver import Context, MCPServer  # noqa: E402  (selftest runs without the server)

mcp = MCPServer("delegate", instructions=(
    "Hand a planned work package to a worker and check it with one verdict. delegate_start snapshots the tree "
    "and writes the guarded brief; backend='subagent' (default) returns `agent` fields for the Agent tool "
    "(a delegate:worker subagent on haiku, sonnet or opus; Claude Code only), backend='agy' launches the Antigravity "
    "CLI, backend='codex'|'claude'|'opencode' (or one from workers.json) launches that CLI; delegate_workers lists "
    "what is installed. After a launch, run wait_cmd in the background or call delegate_wait. When the "
    "worker finishes, delegate_verdict runs your checks and reports scope, denials, unattributed and protected "
    "changes, a sample diff and `clean`. delegate_diff/delegate_discard audit or revert; delegate_resume opens a "
    "fix-up round. Nothing is committed."))


@mcp.tool()
def delegate_start(brief: str = "", cwd: str = "", allowed_files: list[str] | None = None, backend: str | None = None,
                   model: str | None = None, checks: list[str] | None = None, commands: list[str] | None = None,
                   protect: list[str] | None = None, outputs: list[str] | None = None,
                   lend: list[str] | None = None, timeout_s: int = 3600, network: bool = False,
                   check_timeout_s: int = 600, mcp: list[str] | None = None, handoff: bool = False,
                   opus_ok: bool | None = None, spec: str | None = None, cluster: str | None = None,
                   effort: str | None = None, config: str | None = None, ctx: Context | None = None) -> dict:
    """Start a worker on a work package (several related tasks), in place in `cwd` (absolute path).
    backend="subagent" (default in Claude Code, and only there; other hosts must name a backend): a Claude Code subagent does the work. Nothing is launched here: the job is
    snapshotted, the guarded brief is written to a file, and you get `agent` — pass its fields to the Agent tool
    (subagent_type, model "haiku"|"sonnet"|"opus", prompt, run_in_background) — then call delegate_verdict(job) when
    the worker's completion notice arrives. The worker runs under the session's own permissions. `commands`:
    the exact command lines the brief needs (the checks are added); `protect`: files the checks depend on, which
    the worker is told not to edit and whose hashes go in the verdict (`protected_changed`). backend="agy": the
    Antigravity CLI does the work (model: an `agy models` slug, a family name such as "helium", "neon" or "carbon", or a Claude tier
    "haiku"|"sonnet"|"opus" meaning the cheapest agy model whose index score is at least that tier's; default
    haiku-tier; a dropped flash/argon slug lands on its tier; the agy-only parameters below apply).
    backend="codex"|"claude"|"opencode", or a name from workers.json (see delegate_workers): that CLI is launched
    headless in `cwd` under its own permissions. model: a model id that CLI accepts, or "default" for the one it is
    configured with; `effort`: its reasoning effort, optional. `checks` are required, as for agy; `mcp` does not
    apply. Then wait_cmd / watch_cmd / delegate_resume work as for agy, but each round is a new process.
    `config`: "bare" runs the worker without the user's MCP servers, skills and plugins; "user" runs it with them.
    Default: bare for agy, user for the other CLIs (opencode has no bare mode). The user's files are never edited.
    `brief` says the
    exact change, what done means, and which checks to run. `allowed_files` are the only
    paths agy may edit (absolute, or relative to cwd; a directory or a glob also works: * stays
    in one folder, ** crosses folders).
    The brief is wrapped in a guard preamble. network=True lets a research job browse and
    download (it must stop on 401/403/429/CAPTCHA). `checks` are shell commands (your own, run
    in `cwd` with your permissions, not agy's) the waiter runs when agy finishes: you then get
    one verdict with scope, stat and each check's result instead of spending turns on them.
    `lend` lends skills or instruction
    files for this job (Claude skill names, `plugin:skill`, or paths; default none, or $DELEGATE_LEND); they are inlined into the brief. `mcp` lends Claude's MCP servers ("server" for all its
    tools, "server/tool" for one), enabled for this job only (agy).
    Returns {job, git, wait_cmd, watch_cmd} immediately: run wait_cmd as a background shell task and
    read the verdict it prints. `handoff=True`: the owner audits, not you — give them watch_cmd (a
    live view that ends with the checks and the verdict) and end your turn; the agy session ends by
    itself after this round (delegate_resume restarts it on the same conversation). `outputs`: files, folders
    or globs the brief's commands write (a renderer's timeline, a log, a mix); they are not flagged as
    unattributed or out of scope, and agy is told not to edit them with its file tools. `spec` + `cluster`: start
    from a plan's spec file instead of passing text (a manager must not retype briefs): JSON
    {"cwd": …, "opus_ok": …, "clusters": {"c1": {"brief_file": "c1.brief.md" (relative to the spec), "allowed_files":
    […], "model": …, "checks": […], plus any argument above}}}; a cluster's keys override the top level's, an
    unknown key (such as `fixup`, the planner's ready-made fix-up text) is ignored. `opus_ok`: the user's
    answer to "may creative clusters use Opus workers this session?" — pass it once, after asking; the server
    remembers it for the session. model="opus" before any answer returns `ask_user` and starts nothing; after
    a no it runs on sonnet."""
    if os.environ.get("DELEGATE_WORKER"):
        return {"error": "you are a delegate worker: do the work yourself, do not delegate it further"}
    if spec:  # a plan's spec file: nothing is retyped between the planner and the worker
        return _start_from_spec(spec, cluster, ctx)
    cwd = os.path.realpath(os.path.expanduser(cwd))
    host = _host(ctx)
    try:
        clis = workers.load(JOBS.parent)
    except (ValueError, OSError, AttributeError) as e:  # JSONDecodeError is a ValueError
        return {"error": f"workers.json: {e}"}
    ready = [k for k, w in clis.items() if workers.binary(w)] + (["agy"] if os.path.exists(AGY) else [])
    if backend is None:
        if host != "claude-code":
            return {"error": f"backend is required on this host ({host}). Installed here: {ready}"}
        backend = "subagent"
    if backend == "subagent" and host != "claude-code":
        return {"error": f"backend 'subagent' needs Claude Code's Agent tool; this host is {host}. Use "
                         f"backend='claude' for Claude workers. Installed here: {ready}"}
    if backend not in ("subagent", "agy") and backend not in clis:
        return {"error": f"backend must be one of {['subagent', 'agy', *clis]}, not {backend!r}"}
    cli = clis.get(backend)
    if cli and not workers.binary(cli):
        return {"error": f"{cli['start'][0]!r} is not installed or not on PATH. Installed here: {ready}"}
    config = config or ("bare" if backend == "agy" else "user")
    if config not in ("bare", "user"):
        return {"error": f"config must be 'bare' or 'user', not {config!r}"}
    if cli and config == "bare" and not cli.get("bare"):
        return {"error": f"{backend} has no bare mode; use config='user'"}
    if cli and mcp:
        return {"error": f"mcp lending works with agy only; configure MCP servers in {backend} itself"}
    cfg = _map()
    subs = cfg.get("subagent_models") or ["haiku", "sonnet", "opus"]
    if not model:  # a silent default hid the choice: 'haiku' ran every job that named none
        if backend == "agy":
            tr = _tier_report()
            return {"error": "model is required. Tiers now resolve to " + str(tr["tiers"]) + "; or name a family or "
                    f"slug from `agy models`: {_agy_models()}" + (f". No scores yet (never picked by tier): "
                    f"{tr['unmapped']}" if tr["unmapped"] else "") + ". Decide per cluster, never default."}
        if cli:
            return {"error": f"model is required: a model id {backend} accepts, or \"default\" for the one it is "
                             "configured with" + (f", or a tier: {cli['tiers']}" if cli.get("tiers") else "")}
        return {"error": f"model is required: one of {subs}, cheapest first. Decide per cluster (SKILL.md §1), "
                         "never default."}
    note = None
    if backend == "agy":
        model, note = _resolve_model(model, _agy_models())
        if not model:
            return {"error": note}
    if opus_ok is not None:
        OPUS_OK["ok"] = opus_ok
    opus_note = None
    premium = next((p for p in cfg.get("premium") or ["opus"] if p in model.lower()), None)  # `claude` takes full ids too
    if premium and (model == premium if backend == "subagent" else backend == "claude"):
        if "ok" not in OPUS_OK:
            return {"ask_user": f"Use {premium.title()} workers for creative clusters this session? (Yes / No, use Sonnet)",
                    "then": "ask the user once (AskUserQuestion in Claude Code), then call delegate_start again with opus_ok=true|false; "
                            "the answer holds for every later job this session"}
        if not OPUS_OK["ok"]:
            opus_note = f"the user declined {model} this session: running on sonnet"
            model = "sonnet"
    if backend == "subagent" and model not in subs:
        return {"error": f"subagent model must be one of {subs}, not {model!r}"}
    if not brief.strip():
        return {"error": "brief is empty"}
    if not os.path.isdir(cwd):
        return {"error": f"cwd {cwd} is not a directory"}
    if not allowed_files:
        return {"error": "allowed_files is empty: name the files the worker may edit"}
    if backend != "subagent" and checks is None:  # 9 of 32 Argon jobs ran with none: the verdict then can't judge
        return {"error": f"{backend} jobs need checks=[…] (shell commands the verdict runs); pass checks=[] only for "
                         "work no command can check, such as research"}
    allowed = [a if os.path.isabs(a) else os.path.join(cwd, a) for a in allowed_files]
    top = _toplevel(cwd)
    m = {"id": time.strftime("%m%d-%H%M%S-") + uuid.uuid4().hex[:4], "cwd": cwd,
         "top": str(top) if top else None, "base": snapshot(top) if top else None,
         "allowed": [os.path.realpath(a) for a in allowed], "model": model,
         "timeout_s": timeout_s, "brief": brief, "network": network, "rounds": [], "created": time.time(),
         "checks": checks or [], "check_timeout_s": check_timeout_s,
         "outputs": [os.path.realpath(o if os.path.isabs(o) else os.path.join(cwd, o)) for o in outputs or []],
         "backend": backend, "config": config, "commands": commands or [],
         "protect": [os.path.realpath(o if os.path.isabs(o) else os.path.join(cwd, o)) for o in protect or []]}
    m["protect_hash"] = {p: _hash(p) for p in m["protect"]}
    try:
        m["lent_text"] = [_skill(i, m["top"] or cwd) for i in (DEFAULT_LEND if lend is None else lend)]
    except FileNotFoundError as e:
        return {"error": str(e)}
    if backend == "subagent":
        out = _start_subagent(m, brief, top)
        if opus_note:
            out["model_note"] = opus_note
        return out
    if cli:
        out = _start_cli(m, brief, cli, effort)
        if opus_note:
            out["model_note"] = opus_note
        return out
    m["mcp"] = mcp or []
    try:
        for it in m["mcp"]:
            _claude_mcp(it.partition("/")[0], m["top"] or m["cwd"])
    except (KeyError, json.JSONDecodeError) as e:
        return {"error": str(e)}
    pools = _usage_pools(model)
    m["quota_before"] = {f'{p["pool"]} · {p["window"]}': p["left_pct"] for p in pools}
    (JOBS / m["id"]).mkdir(parents=True)
    _pin(m)
    _launch(m, _guard(m, brief))
    if handoff:  # nobody will delegate_close it: EOF makes agy finish this turn, then exit
        PROCS.pop(m["id"]).stdin.close()
    out = {"job": m["id"], "git": bool(top), "wait_cmd": _wait_cmd(m["id"]),
           "watch_cmd": _wait_cmd(m["id"]).replace(" wait ", " watch ")}
    if note:
        out["model_note"] = note
    if not top:
        out["warning"] = "not a git repo: delegate_diff and delegate_discard cannot work for this job"
    own = _repo_agy_config(top or cwd)
    if own and config == "bare":
        out["repo_agy_config"] = {"files": own, "note": "bare leaves out the user's setup, not the repo's: agy loads "
                                  "these by itself"}
    low = [p for p in pools if p["left_pct"] < LOW_PCT]
    if low:
        out["quota_low"] = low
    return out


START_ARGS = {"brief", "cwd", "allowed_files", "backend", "model", "checks", "commands", "protect", "outputs", "lend",
              "timeout_s", "network", "check_timeout_s", "mcp", "handoff", "opus_ok", "effort", "config"}


def _start_from_spec(spec, cluster, ctx=None):
    """delegate_start's arguments for one cluster of a plan's spec.json; the brief is read from its own file."""
    sp = Path(spec).expanduser()
    try:
        d = json.loads(sp.read_text())
        a = {**{k: v for k, v in d.items() if k != "clusters"}, **d["clusters"][cluster]}
        if "brief_file" in a:
            a["brief"] = (sp.parent / a.pop("brief_file")).read_text()
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as e:
        return {"error": f"spec {spec} cluster {cluster!r}: {type(e).__name__} {e}"}
    out = delegate_start(**{k: v for k, v in a.items() if k in START_ARGS}, ctx=ctx)
    out.update(spec=str(sp), cluster=cluster)
    return out


def _host(ctx=None):
    """The MCP client this server runs under: $DELEGATE_HOST if set, else the name it gave at initialize. A client
    that says nothing counts as Claude Code, the host this plugin was first written for."""
    name = os.environ.get("DELEGATE_HOST")
    if not name and ctx is not None:
        try:
            name = ctx.session.client_params.client_info.name
        except AttributeError:
            pass
    return name or "claude-code"


def _start_cli(m, brief, cli, effort):
    m["model"] = (cli.get("tiers") or {}).get(m["model"], m["model"])
    m["worker"], m["effort"] = cli, effort
    (JOBS / m["id"]).mkdir(parents=True)
    _pin(m)
    try:
        _launch_cli(m, _guard(m, brief))
    except OSError as e:  # e.g. a {prompt} argument longer than the system allows
        shutil.rmtree(JOBS / m["id"])
        return {"error": f"could not start {cli['start'][0]}: {e}"}
    out = {"job": m["id"], "git": bool(m["top"]), "model": m["model"], "wait_cmd": _wait_cmd(m["id"]),
           "watch_cmd": _wait_cmd(m["id"]).replace(" wait ", " watch "),
           "then": "run wait_cmd as a background task, or call delegate_wait(job) and then delegate_verdict(job)"}
    if not _attributed(m):
        out["note"] = "this worker's output does not say which files it edited: the verdict cannot tell its edits from others'"
    if not m["top"]:
        out["warning"] = "not a git repo: delegate_diff and delegate_discard cannot work for this job"
    return out


@mcp.tool()
def delegate_workers(ctx: Context | None = None) -> dict:
    """Backends delegate_start accepts and whether each can run here: the CLI's path (null: not installed), whether
    it takes fix-up rounds, whether its edits can be attributed, and its model tiers if any are configured. `host` is
    the client you run in. Add workers in the file `config` names."""
    host, cfg = _host(ctx), JOBS.parent / "workers.json"
    try:
        clis = workers.load(JOBS.parent)
    except (ValueError, OSError, AttributeError) as e:
        return {"error": f"{cfg}: {e}"}
    out = {"subagent": {"available": host == "claude-code", "tiers": _map().get("subagent_models")},
           "agy": {"path": AGY if os.path.exists(AGY) else None, "resume": True, "attribution": True}}
    out.update({k: {"path": workers.binary(w), "resume": bool(w.get("resume")), "attribution": w["format"] != "text",
                    **({"tiers": w["tiers"]} if w.get("tiers") else {})} for k, w in clis.items()})
    return {"host": host, "workers": out, "config": str(cfg)}


def _start_subagent(m, brief, top):
    """The job file for a Claude subagent worker: brief.md (guard + lent skills + brief, so none of it enters the
    orchestrator's context). No permission gate: the worker runs under the session's permissions, and scope and
    protected files are checked after the run by the verdict."""
    d = JOBS / m["id"]
    d.mkdir(parents=True)
    _pin(m)
    (d / "brief.md").write_text(_guard(m, brief))
    m["rounds"] = [{"n": 1, "started": time.time()}]
    _save(m)
    out = {"job": m["id"], "git": bool(top),
           "agent": {"subagent_type": "delegate:worker", "model": m["model"], "description": f"delegate {m['id']}",
                     "prompt": f"Job {m['id']}. Read {d / 'brief.md'} and do exactly what it says.",
                     "run_in_background": True},
           "then": "when the worker's completion notice arrives: delegate_verdict(job)"}
    if not top:
        out["warning"] = "not a git repo: delegate_diff and delegate_discard cannot work for this job"
    return out


def _wait_cmd(job):
    return f"{shutil.which('uv') or 'uv'} run --script {Path(__file__).resolve()} wait {job}"


def _run_checks(m):
    """Run the job's checks the way the orchestrator would in a shell. ponytail: sequential, no sandbox
    (they are the orchestrator's own commands, with its permissions)."""
    out = []
    for cmd in m.get("checks") or []:
        try:
            r = subprocess.run(cmd, shell=True, cwd=m["cwd"], capture_output=True, text=True,
                               timeout=m.get("check_timeout_s", 600), stdin=subprocess.DEVNULL)
            rc, tail = r.returncode, (r.stdout + r.stderr).strip()[-400:]
        except subprocess.TimeoutExpired:
            rc, tail = "timeout", f"no result after {m.get('check_timeout_s', 600)} s"
        except OSError as e:  # e.g. the job's folder is gone
            rc, tail = "error", str(e)
        out.append({"cmd": cmd[:160], "rc": rc, "ok": rc == 0, "tail": tail})
    return out


def _verdict(job):
    """One compact answer for a finished round: state, cost, scope, stat, each check. `clean` means
    done, nothing denied, nothing outside allowed_files and every check passed; `not_from_worker_edits`
    is listed apart because other sessions legitimately edit the same tree."""
    m = _load(job)
    st = delegate_status(job)
    v = {k: st.get(k) for k in ("job", "state", "round", "elapsed_s", "tokens", "quota_drop_pct",
                                "denied", "edits", "worker_error", "hint", "stderr") if st.get(k) not in (None, [], {})}
    v["report"] = (st.get("report") or "")[:2500] or None
    if m.get("top"):
        d = delegate_diff(job, max_chars=0)
        if d["sibling"]:  # another job's files, edited during this run: not this worker's scope problem
            v["sibling"] = d["sibling"]
        v.update(out_of_scope=d["out_of_scope"], not_from_worker_edits=d["not_from_worker_edits"],
                 stat=d["stat"].strip().splitlines()[-1:] or ["no changes"])
        # changed inside the package without an agy edit step: another session, or agy running code it
        # wrote (benchmark 5: a migration script hidden in __init__.py, run via the allowed test command)
        # declared outputs are expected to change without an edit step (every generator job used to read unclean)
        v["unattributed"] = [f for f in d["not_from_worker_edits"]
                             if _allowed(m, _abs(m, f)) and not _allowed(m, _abs(m, f), "outputs")] if _attributed(m) else []
        if not _attributed(m):
            v.pop("not_from_worker_edits")
            v["attribution"] = "none: this worker's output does not say which files it edited"
        changed = [f for f in d["changed"] if f not in d["out_of_scope"] and f not in d["sibling"] and not _allowed(m, _abs(m, f), "outputs")]
        if changed:  # light quality check for free: one changed file, capped
            pick = changed[len(changed) // 2]  # ponytail: middle file, not random; the first is often trivial
            v["sample"] = {"file": pick, "diff": delegate_diff(job, files=[pick], max_chars=1500)["diff"]}
    else:
        v["out_of_scope"] = [f for f in _parse(m)[0] if not (_allowed(m, f) or _allowed(m, f, "outputs"))]
    # run the checks on every finished round: agy can finish its work and then get a 503 (status
    # ERROR), and the checks, not agy's status, decide whether the work is good
    if m.get("protect_hash"):  # a worker that edits what the checks read can make them pass (benchmark 5)
        hit = [p for p, h in m["protect_hash"].items() if _hash(p) != h]
        sibs = _siblings(m) if hit and m.get("top") else []
        for p in hit:  # 2 of 6 historical protected_changed were a parallel job's own file
            o = next((o for o in sibs if _allowed(o, p) or _allowed(o, p, "outputs")), None)
            if o:
                v.setdefault("sibling", {})[_rel(m, p)] = o["id"]
        v["protected_changed"] = [_rel(m, p) for p in hit if _rel(m, p) not in v.get("sibling", {})]
    if m.get("backend") == "subagent":
        v["tokens_by_model"] = st.get("tokens_by_model")
        v["orchestrator_calls"], v["orchestrator_model"] = _orchestrator_calls(m)
    checks = _run_checks(m) if st["state"] != "running" else []
    v["checks"] = checks
    v["all_checks_pass"] = all(c["ok"] for c in checks) if checks else None
    # agy only: a CLI worker's "report" can be an interim message or a printed error, so its failure stands
    finished = st["state"] == "done" or bool(not _is_cli(m) and st.get("worker_error") and st.get("report"))
    # the worker's own report: passing checks don't cover a task it failed, skipped or was blocked on
    v["not_done"] = [ln.strip()[:120] for ln in (v.get("report") or "").splitlines()
                     if re.match(r"\s*\d+\.\s*(failed|skipped|blocked)\b", ln, re.I)]
    v["clean"] = (finished and not v["not_done"] and not st.get("denied_now") and not v.get("out_of_scope")
                  and not v.get("unattributed") and not v.get("protected_changed") and not v.get("denied")
                  and v["all_checks_pass"] is not False)
    (JOBS / job / f"verdict-r{st['round']}.json").write_text(json.dumps(v))
    return v


def _orchestrator_calls(m):
    """Assistant calls the orchestrating session made since the job was created (the worker's parent
    transcript, one count per message id): the cost driver, since each call re-reads the whole context.
    Returns (calls, the model most of them ran on): a Sonnet manager and an Opus planner price very differently."""
    p = _transcript(m)
    parent = next((q.parent.with_suffix(".jsonl") for q in p.parents if q.name == "subagents"), None) if p else None
    if not parent or not parent.exists():
        return None, None
    since, ids, models = datetime.fromtimestamp(m["created"], timezone.utc), set(), {}
    for line in parent.read_text(errors="replace").splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = d.get("timestamp")
        if d.get("type") == "assistant" and ts and datetime.fromisoformat(ts.replace("Z", "+00:00")) >= since:
            msg = d.get("message") or {}
            if msg.get("id") and msg["id"] not in ids and msg.get("model"):
                models[msg["model"]] = models.get(msg["model"], 0) + 1
            ids.add(msg.get("id"))
    return len(ids - {None}), max(models, key=models.get) if models else None


@mcp.tool()
def delegate_verdict(job: str) -> dict:
    """One verdict for a finished round: state, tokens, report, edits, denied, out_of_scope, unattributed,
    protected_changed, sample (one changed file's diff), each check (run now, once), clean. For a subagent job
    call it when the worker's completion notice arrives; for an agy job it replaces running wait_cmd when you
    already know the job finished."""
    st = delegate_status(job)
    if st["state"] == "running":
        return {"job": job, "state": "running", "hint": "the worker has not finished; call again after its notice"}
    return _verdict(job)


def _parse_usage(text):
    """`agy -p /usage` piped output: pool<TAB>window<TAB>NN%<TAB>reset ISO (UTC)."""
    pools = []
    for line in text.splitlines():
        f = line.split("\t")
        if len(f) == 4 and f[2].endswith("%"):
            reset = datetime.fromisoformat(f[3].replace("Z", "+00:00")) if f[3].strip() else None  # blank: pool untouched
            pools.append({"pool": f[0], "window": f[1], "left_pct": int(f[2][:-1]),
                          "resets_in_h": round((reset - datetime.now(timezone.utc)).total_seconds() / 3600, 1) if reset else None})
    return pools


def _agy_models():
    """Slugs `agy models` lists now; [] if agy can't answer. ponytail: cached per server process, a restart
    (or a new Claude session) picks up models agy added or removed."""
    if not _MODELS:
        try:
            r = subprocess.run([AGY, "models"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            _MODELS.extend(l.split("\t")[0].strip() for l in r.stdout.splitlines() if "\t" in l)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return _MODELS


def _map():
    """models.json: families {name: {out_per_M, scores {effort: Artificial Analysis index}}}, claude {tier: scores},
    reference_effort, legacy {dropped family: tier}. {} if unreadable."""
    try:
        return json.loads(MODEL_MAP.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def _gem(slug):
    """gemini-[<version>-]<family>-<effort> -> (family, version tuple, effort), else None."""
    m = re.fullmatch(r"gemini-(?:([\d.]+)-)?([a-z]+)-(low|medium|high|xhigh)", slug)
    return m and (m[2], tuple(int(x) for x in (m[1] or "0").split(".")), m[3])


def _by_tier(tier, avail, cfg):
    """Cheapest agy model that scores at least as high as Claude `tier` does at the reference effort: lowest
    output price, then lowest effort (fewer thinking tokens), then highest score. (slug, target) or (None, target)."""
    fams, ref = cfg.get("families") or {}, cfg.get("reference_effort", "high")
    target = (cfg.get("claude") or {}).get(tier, {}).get("scores", {}).get(ref)
    best = []
    for a in avail:
        g = _gem(a)
        sc = g and (fams.get(g[0]) or {}).get("scores", {}).get(g[2])
        if target is not None and sc is not None and sc >= target:
            best.append(((fams[g[0]]["out_per_M"], EFFORTS.index(g[2]), -sc), a))
    return (min(best)[1] if best else None), target


def _resolve_model(model, avail):
    """Pick the agy slug to run. A Claude tier ("haiku"|"sonnet"|"opus"), or None (= haiku), -> the cheapest agy
    model whose index score at reference_effort is at least that Claude tier's (see _by_tier). A dropped slug of a
    legacy family (flash, argon) -> its legacy tier. Any other family name -> its newest version at the reference
    effort; a slug agy dropped -> the same family at the nearest effort. Returns (slug, note) or (None, error).
    No list from agy -> as given."""
    cfg = _map()
    ref = cfg.get("reference_effort", "high")
    if not avail:
        return model or f"gemini-helium-{ref}", None
    if model in avail:
        return model, None
    g = _gem(model) if model else None
    tier = (model or "haiku") if (not model or model in (cfg.get("claude") or {})) else \
        ((cfg.get("legacy") or {}).get(g[0]) if g and g[0] not in (cfg.get("families") or {}) else None)
    if tier:
        pick, target = _by_tier(tier, avail, cfg)
        if pick:
            return pick, f"{model or 'default'} -> {tier} tier (index >= {target} at {ref}): {pick}"
        return None, f"no agy model scores >= {target} at {ref} for tier {tier!r}; `agy models` lists: {', '.join(avail)}"
    fam, want = (g[0], g[2]) if g else (model, ref)
    order = sorted(EFFORTS, key=lambda e: (abs(EFFORTS.index(e) - EFFORTS.index(want)), EFFORTS.index(e)))
    for eff in order:
        hits = sorted((_gem(a)[1], a) for a in avail if _gem(a) and _gem(a)[0] == fam and _gem(a)[2] == eff)
        if hits:
            return hits[-1][1], (f"{model} is not in `agy models`; using {hits[-1][1]}" if g else None)
    return None, f"no agy model matches {model!r}; `agy models` lists: {', '.join(avail)}"


def _usage_pools(model):
    """Quota pools a model draws from. Argon has its own weekly pool; ponytail: assume it
    also draws on the shared Gemini pools until /usage shows otherwise."""
    pools = delegate_usage().get("pools", [])
    m = model.lower()
    fam = "argon" if "argon" in m else "claude" if ("claude" in m or "gpt" in m) else "gemini"
    return [p for p in pools if (fam == "argon" and "argon" in p["pool"].lower())
            or (fam in ("argon", "gemini") and p["pool"].lower() == "gemini models")
            or (fam == "claude" and "claude" in p["pool"].lower())]


RATERS = ("opus", "fable")  # orchestrator models whose quality ratings count


@mcp.tool()
def delegate_rate(job: str, score: int, rater: str, note: str = "") -> dict:
    """Rate a finished job's work 1-5 (1 unusable, 2 needed heavy fixing, 3 usable with fixes, 4 good, 5 nothing to
    change). Only an Opus or Fable orchestrator rates: `rater` is your exact model id, others are refused. Rate
    what you actually read (the sample, or the full audit). Re-rating replaces the score. Send it alongside your
    next call, not as a call of its own. Updates the stored scoreboard (per-model average)."""
    if not any(r in rater.lower() for r in RATERS):
        return {"error": f"only an Opus or Fable orchestrator rates; {rater!r} is not one"}
    if score not in range(1, 6):
        return {"error": "score is 1-5"}
    m = _load(job)
    m["rating"] = {"score": score, "rater": rater, "note": note[:300], "at": time.time()}
    _save(m)
    row = next(r for r in delegate_scoreboard()["models"] if (r["model"], r["backend"]) == (m["model"], m.get("backend") or "agy"))
    return {"job": job, "model": m["model"], "rating": score, "avg_rating": row["avg_rating"], "rated": row["rated"]}


@mcp.tool()
def delegate_scoreboard(min_jobs: int = 1) -> dict:
    """Per-worker-model record from every stored job: jobs, first_round_clean (share of jobs clean on round 1;
    strict, parallel jobs make each other unclean), first_round_pass (round 1 checks passed and no task failed,
    skipped or blocked: the fairer quality signal), avg_rounds, avg_elapsed_s, avg_tokens, avg_rating and rated (Opus/Fable ratings). Under 5 jobs a row is
    noise: `thin` says so. `orchestrators`: jobs and average orchestrator calls per job by the model that
    orchestrated them (does a Sonnet manager really need fewer or cheaper calls than an Opus session?).
    Written to scoreboard.json beside the jobs. Use it when tiering (SKILL.md §1)."""
    by, orch = {}, {}
    for mp in JOBS.glob("*/meta.json"):
        try:
            m = json.loads(mp.read_text())
            vs = sorted(mp.parent.glob("verdict-r*.json"), key=lambda f: int(f.stem.split("-r")[1]))
            vs = [json.loads(f.read_text()) for f in vs]
        except (json.JSONDecodeError, ValueError, OSError):
            continue
        if not vs:
            continue
        b = by.setdefault((m.get("backend") or "agy", m.get("model")), {"jobs": 0, "clean1": 0, "pass1": 0, "rounds": 0,
                                                                         "secs": [], "toks": [], "rates": []})
        o = orch.setdefault(vs[0].get("orchestrator_model") or "unknown", {"jobs": 0, "calls": []})
        o["jobs"] += 1
        if isinstance(vs[0].get("orchestrator_calls"), int):
            o["calls"].append(vs[0]["orchestrator_calls"])
        b["jobs"] += 1
        b["clean1"] += bool(vs[0].get("clean"))
        b["pass1"] += vs[0].get("all_checks_pass") is not False and not vs[0].get("not_done")
        b["rounds"] += len(vs)
        b["secs"] += [v["elapsed_s"] for v in vs if isinstance(v.get("elapsed_s"), (int, float))]
        agy = (m.get("backend") or "agy") == "agy"
        b["toks"] += [(agy and _agy_tokens(m, v.get("round") or i)) or v["tokens"] for i, v in enumerate(vs, 1)
                      if isinstance(v.get("tokens"), (int, float))]
        if m.get("rating"):
            b["rates"].append(m["rating"]["score"])
    avg = lambda xs, nd=0: round(sum(xs) / len(xs), nd) if xs else None
    rows = [{"backend": k[0], "model": k[1], "jobs": b["jobs"], "first_round_clean": round(b["clean1"] / b["jobs"], 2),
             "first_round_pass": round(b["pass1"] / b["jobs"], 2),
             "avg_rounds": round(b["rounds"] / b["jobs"], 2), "avg_elapsed_s": avg(b["secs"]),
             "avg_tokens": avg(b["toks"]), "avg_rating": avg(b["rates"], 2), "rated": len(b["rates"]),
             "thin": b["jobs"] < 5} for k, b in by.items() if b["jobs"] >= min_jobs]
    rows.sort(key=lambda r: -r["jobs"])
    out = {"models": rows, "updated": time.time(),
           "orchestrators": [{"model": k, "jobs": o["jobs"], "avg_calls_per_job": avg(o["calls"], 1)}
                             for k, o in sorted(orch.items(), key=lambda x: -x[1]["jobs"])]}
    if JOBS.exists():
        (JOBS.parent / "scoreboard.json").write_text(json.dumps(out, indent=1))
    return out


def _tier_report():
    """What each Claude tier resolves to right now (cheapest agy model at least as smart at reference_effort), the
    map's scores, and families agy lists that models.json has no scores for (a new model: add it, or it is never
    picked by tier)."""
    cfg, avail = _map(), _agy_models()
    fams = {_gem(a)[0] for a in avail if _gem(a)}
    known = set(cfg.get("families") or {}) | set(cfg.get("legacy") or {})
    return {"tiers": {t: _by_tier(t, avail, cfg)[0] for t in (cfg.get("claude") or {})},
            "reference_effort": cfg.get("reference_effort"), "unmapped": sorted(fams - known)}


@mcp.tool()
def delegate_usage() -> dict:
    """agy backend only. agy's remaining plan quota per pool (Gemini, Gemini 4 Argon, Claude/GPT) for the
    5-hour and weekly windows, with hours until each resets. Free: `/usage` is answered by
    the CLI, no model call. Check before choosing Argon or starting a long package. `models`: the slugs
    `agy models` lists now (delegate_start also takes a family name and resolves it to the newest)."""
    try:
        r = subprocess.run([AGY, "-p", "/usage"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=60)
        pools = _parse_usage(r.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        return {"error": str(e)}
    return {"pools": pools, "models": _agy_models(), **_tier_report()} if pools else {"error": (r.stderr or r.stdout)[-500:]}


def _rel(m, p):
    """Shorter paths in tool output: relative to the repo (or cwd). ponytail: saves tokens."""
    base = m.get("top") or m["cwd"]
    return os.path.relpath(p, base) if isinstance(p, str) and p.startswith(base) else p


def _short(m, target):
    t = str(target)
    if "/.system_generated/" in t:  # agy reading back a page it fetched
        return "(fetched page)"
    t = str(_rel(m, t))
    return t[-80:] if t.startswith(("/", ".")) else t[:80]  # paths: keep the tail; urls, queries: the head


def _abs(m, p):
    return p if os.path.isabs(p) else os.path.join(m.get("top") or m["cwd"], p)


def _report(m, text):
    """agy's `response` joins every text message of the round, progress included ('Rendering X (14%)...':
    3.5k tokens before the result in one real session). The report the guard asks for is the last block
    that opens with '1. done|skipped|failed'; without one, the end is where agy stopped. Paths relative.
    The raw text stays in the job's r*.jsonl."""
    starts = [x.start() for x in re.finditer(r"(?m)^[ \t]*1\.\s+(done|skipped|failed)\b", text)]
    if starts:
        text = text[starts[-1]:]
    elif len(text) > 1500:
        text = "…" + text[-1500:]
    text = text.replace((m.get("top") or m["cwd"]).rstrip("/") + "/", "")
    text = re.sub(r"\[([^\]]+)\]\(file://[^)]*\)", r"\1", text)  # agy's markdown file links
    # the Files line repeats what the verdict's stat and scope lists say
    text = re.sub(r"(?m)^(Files:.{300}).+$", r"\1 …(see stat)", text)
    return text.strip()


@mcp.tool()
def delegate_status(job: str | None = None, steps: int = 5, full_report: bool = False) -> dict:
    """One job's progress, compact: state (running|stalled|done|failed|cancelled), elapsed,
    step/edit counts, the last `steps` tool steps as short lines, files edited (relative),
    commands run, denied actions, agy's report (first 2500 chars unless full_report).
    With no job, lists recent jobs."""
    if job is None:
        ids = sorted((p.name for p in JOBS.iterdir() if p.is_dir()), reverse=True)[:15] \
            if JOBS.exists() else []
        out = []
        for jid in ids:
            m = _load(jid)
            *_, result = _parse(m)
            out.append({"job": jid, "state": m.get("cancelled") and "cancelled" or _state(m, result),
                        "cwd": m["cwd"], "brief": m["brief"][:80]})
        return {"jobs": out}
    m = _load(job)
    edits, commands, st, denied, result = _parse(m)
    r = m["rounds"][-1]
    n = r["n"]
    ep = JOBS / job / r.get("err", f"r{n}.err")
    err = ep.read_text(errors="replace").strip() if ep.exists() else ""
    state = "cancelled" if m.get("cancelled") else _state(m, result)
    if m.get("backend") != "subagent" and state in ("running", "stalled") and time.time() - r["started"] > m["timeout_s"]:
        delegate_cancel(job)  # stream sessions have no --print-timeout, so the server enforces it
        state, err = "cancelled", f"timed out after {m['timeout_s']} s. " + err
    report = _report(m, (result or {}).get("response") or "")
    if not full_report and len(report) > 2500:
        report = report[:2500] + " …[truncated: delegate_status(full_report=True)]"
    done_steps = [x for x in st if x["state"] != "ACTIVE"]
    took = (result or {}).get("duration_seconds")  # cumulative over rounds; wall clock while running
    out = {"job": job, "state": state, "round": n,
           "elapsed_s": round(took) if took else round(time.time() - r["started"]),
           "n_steps": len(done_steps),
           "steps": [f'{x["tool"]} {x["state"].lower()} {_short(m, x["target"])}'
                     for x in done_steps[-steps:]],
           "edits": [_rel(m, e) for e in edits], "commands": [c[:120] for c in commands],
           "denied": denied, "denied_now": bool((result or {}).get("_denied_now")),
           "worker_error": (result or {}).get("error"), "report": report or None,
           "tokens": (result or {}).get("_tokens"), "session": "open" if _live(m) else "closed"}
    if m.get("backend") == "subagent":
        out.update(session="subagent", tokens_by_model=(result or {}).get("_by_model"))
    vf = JOBS / job / f"verdict-r{n}.json"
    if vf.exists() and state != "running":
        out["verdict"] = json.loads(vf.read_text())
    if state != "running" and m.get("quota_before"):
        if "quota_after" not in m:  # one /usage call per finished job
            m["quota_after"] = {f'{p["pool"]} · {p["window"]}': p["left_pct"] for p in _usage_pools(m["model"])}
            _save(m)
        # ponytail: the pools are shared with other sessions, so this is an upper bound
        out["quota_drop_pct"] = {k: v - m["quota_after"][k] for k, v in m["quota_before"].items()
                                 if k in m["quota_after"]}
    if err and (state != "done" or "error" in err.lower()):
        out["stderr"] = err[-400:]
    why = f"{(result or {}).get('error')} {err}"
    if state == "failed" and m.get("backend") == "agy" and m.get("config") == "bare" and re.search(
            r"sign.?in|log.?in|logged|auth|credential|keyring|keychain", why, re.I):
        out["hint"] = "agy may not have found its sign-in from a bare job; start it again with config='user'"
    elif _is_cli(m) and (result or {}).get("_denied_now"):
        out["hint"] = (f"The worker stopped on something its permissions refused (see `denied`), so its work may be "
                       f"partial. Allow it in {m['backend']}'s own configuration or tell the worker to do without, "
                       "then delegate_resume.")
    elif (result or {}).get("_denied_now"):
        # a resume after a denial-ended run wedged (0 tool steps, ~40k output tokens) on 2026-10-19
        out["hint"] = ("This round ended on a denied command (see `denied`), so its edits may be partial "
                       "and there is no report; audit the diff first. Grant the rule (delegate_permissions) or "
                       "forbid the command, then delegate_resume: it restarts agy on the same conversation so "
                       "the new rule applies and the context is kept.")
    return out


@mcp.tool()
async def delegate_wait(job: str, timeout_s: int = 90) -> dict:
    """Block until the job finishes or stalls, or timeout_s (max 540) passes; returns
    delegate_status. Use this instead of polling delegate_status in a loop."""
    import anyio
    end = time.time() + min(timeout_s, 540)
    while time.time() < end:
        s = delegate_status(job)
        if s["state"] not in ("running",):
            return s
        await anyio.sleep(3)
    return delegate_status(job)


def _siblings(m):
    """Other jobs in the same repo whose run overlapped this one (created before now, last saved after this job
    started). ponytail: meta.json mtime as the end of a job; a job resumed hours later counts again."""
    out = []
    for mp in JOBS.glob("*/meta.json"):
        try:
            o = json.loads(mp.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        if o["id"] != m["id"] and o.get("top") == m["top"] and mp.stat().st_mtime >= m.get("created", 0):
            out.append(o)
    return out


@mcp.tool()
def delegate_diff(job: str, files: list[str] | None = None, max_chars: int = 6000) -> dict:
    """Audit: files changed since the job's snapshot (relative paths), which are outside
    allowed_files (`out_of_scope`; files another overlapping job in the repo may edit go to `sibling`, file -> job), which changed without an agy edit step (another session, or agy via a
    shell command), denied actions, the --stat, and the unified diff truncated to max_chars.
    Read `stat` first, then pass `files` to diff only the ones worth reading."""
    m = _load(job)
    if not m["top"]:
        return {"error": "job is not in a git repo; no snapshot to diff against"}
    edits, commands, _, denied, _ = _parse(m)
    top = Path(m["top"])
    now = snapshot(top)
    changed = [str(top / f) for f in
               _git(top, "diff", "--name-only", m["base"], now).decode().splitlines()]
    paths = ["--", *[os.path.relpath(_abs(m, f), top) for f in files]] if files else []
    diff = _git(top, "diff", m["base"], now, *paths).decode(errors="replace")
    # the worker's own edits count too: git does not see a file outside the repo or an ignored one
    outside = [f for f in dict.fromkeys(changed + edits) if not (_allowed(m, f) or _allowed(m, f, "outputs"))]
    sibs = _siblings(m) if outside else []
    sib = {f: o["id"] for f in outside for o in sibs if _allowed(o, f) or _allowed(o, f, "outputs")}
    return {"changed": [_rel(m, f) for f in changed],
            "out_of_scope": [_rel(m, f) for f in outside if f not in sib],
            "sibling": {_rel(m, f): j for f, j in sib.items()},
            "not_from_worker_edits": [_rel(m, f) for f in changed if f not in edits],
            "commands": [c[:120] for c in commands], "denied": denied,
            "stat": _git(top, "diff", "--stat", m["base"], now).decode(),
            "diff": diff[:max_chars] + (f"\n...[truncated, {len(diff)} chars: pass files=[…]]"
                                        if len(diff) > max_chars else "")}


@mcp.tool()
def delegate_resume(job: str, message: str, checks: list[str] | None = None) -> dict:
    """Next message to the job's agy session: a fix-up round or the next package in the same
    context (the guard rules and allowed files are restated). A live session takes it in ~2-3 s;
    after a denial (agy reads rules only at startup) or a server restart, agy is restarted on
    the same conversation, context kept. The diff baseline stays the original snapshot.
    `checks` replaces the job's checks for this round. Returns wait_cmd, like delegate_start."""
    m = _load(job)
    *_, result = _parse(m)
    if _state(m, result) == "running":
        return {"error": "job is still running; wait for it or delegate_cancel first"}
    if m.get("backend") == "subagent":  # the session holds the worker; the server only opens a new round
        if checks is not None:
            m["checks"] = checks
        n = len(m["rounds"]) + 1
        m["rounds"].append({"n": n, "started": time.time()})
        _save(m)
        return {"job": job, "round": n, "send": f"Job {job}, round {n}. {message}",
                "how": "SendMessage this to the same worker (its id is in the Agent result) while its cache is "
                       "warm (5 min); then delegate_verdict(job) on its notice"}
    if _is_cli(m) and not m["worker"].get("resume"):
        return {"error": f"{m['backend']} takes no fix-up rounds; start a new job with the failing output in its brief"}
    if not m.get("conversation"):
        return {"error": "no conversation id recorded for this job; start a new one"}
    m.pop("cancelled", None)
    if checks is not None:
        m["checks"] = checks
    if _is_cli(m):
        if _alive(m):  # stalled, not finished: two processes must not share one conversation
            return {"error": "the worker's process is still alive (stalled); delegate_cancel first, then resume"}
        _launch_cli(m, _guard(m, message), m["conversation"])
        return {"job": job, "round": len(m["rounds"]), "session": "restarted", "wait_cmd": _wait_cmd(job)}
    if _live(m) and not (result or {}).get("_denied_now"):
        _send(m, _guard(m, message))
        how = "live"
    else:
        _close(m)
        _launch(m, _guard(m, message), m["conversation"])
        how = "restarted"
    return {"job": job, "round": len(m["rounds"]), "session": how, "wait_cmd": _wait_cmd(job)}


@mcp.tool()
def delegate_close(job: str) -> dict:
    """End a job's agy session once its package is audited (frees the process). The job's
    files, diff and discard keep working; delegate_resume can still reopen the conversation."""
    m = _load(job)
    if m.get("backend") == "subagent":
        return {"job": job, "session": "subagent", "note": "nothing to close: the subagent ends by itself"}
    if _is_cli(m):
        return {"job": job, "session": m["backend"], "note": "nothing to close: each round's process ends by itself"}
    _close(m)
    return {"job": job, "session": "closed"}


@mcp.tool()
def delegate_cancel(job: str) -> dict:
    """Kill a running job (its whole process group). Edits already made stay; delegate_discard
    reverts them."""
    m = _load(job)
    if m.get("backend") == "subagent":
        m["cancelled"] = True
        _save(m)
        return {"job": job, "state": "cancelled", "note": "stop the subagent itself with TaskStop"}
    if _alive(m):
        os.killpg(m["pid"], signal.SIGTERM)
    PROCS.pop(job, None)
    m["cancelled"] = True
    _save(m)
    return {"job": job, "state": "cancelled"}


@mcp.tool()
def delegate_discard(job: str, files: list[str] | None = None) -> dict:
    """Put files back to the job's snapshot. Default: only files agy's own edit steps touched
    (so another session's work in the same tree is left alone); pass `files` (absolute) to
    choose. Files the worker created are deleted. Files the snapshot does not hold (outside the repo, or ignored by
    git and there before the job) are never touched: `left_alone` lists them with the reason."""
    m = _load(job)
    if not m["top"]:
        return {"error": "job is not in a git repo; nothing to restore from"}
    if _alive(m):
        return {"error": "job is still running; delegate_cancel first"}
    if not files and not _attributed(m):
        return {"error": "this worker's edits are not attributed: pass files=[…] (delegate_diff lists what changed)"}
    top = Path(m["top"])
    edits, *_ = _parse(m)
    try:
        _git(top, "cat-file", "-e", m["base"] + "^{tree}")
    except RuntimeError:
        return {"error": "the job's snapshot is gone (git pruned it); nothing was changed"}
    out = {"restored": [], "removed": []}
    for f in ([_abs(m, x) for x in files] if files else edits):
        try:
            how = _put_back(m, f)
        except (RuntimeError, OSError) as e:
            how = f"failed: {e}"
        if how in out:
            out[how].append(_rel(m, f))
        else:
            out.setdefault("left_alone", {})[_rel(m, f)] = how
    return out


@mcp.tool()
def delegate_permissions(add: list[str] | None = None, remove: list[str] | None = None,
                    check: list[str] | None = None) -> dict:
    """agy backend only. Read or edit agy's headless allow-list (permissions.allow in its settings.json).
    Rules are word prefixes, no globs: `command(git diff)`, `read_url(https://archive.org/)`, or
    `command(regex:npm run (build|lint))`. Keep them narrow: a command not on the list ends agy's
    round. `check`: command lines to test against the list after any add/remove — run it on every
    command a brief names before delegate_start. With add/remove/check the reply is compact (what changed,
    the rule count); call with no arguments to read the whole list."""
    d = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
    allow = d.setdefault("permissions", {}).setdefault("allow", [])
    added = [r for r in dict.fromkeys(add or []) if r not in allow]
    allow.extend(added)
    removed = [r for r in dict.fromkeys(remove or []) if r in allow]
    for r in removed:
        allow.remove(r)
    if add or remove:
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps(d, indent=2) + "\n")
    if not (add or remove or check):
        return {"allow": allow, "settings": str(SETTINGS)}
    # one session printed the whole 47-rule list ~20 times (~35k Claude tokens): only the change
    out = {"added": added, "removed": removed, "rules": len(allow)}
    if check:
        out["check"] = [c if c["missing"] else {"command": c["command"][:80], "allowed": True}
                        for c in _check_rules(check, allow)]
    return out


def _check_rules(cmds, allow):
    """Approximate agy's matcher, as observed: each piece of a pipeline or && chain needs its own
    rule; a plain rule matches whole leading words (`--only=g` does not match `--only=g07`);
    a regex rule must match the whole piece."""
    def words(x):
        try:
            return shlex.split(x)
        except ValueError:
            return x.split()
    rules = [r[8:-1] for r in allow if r.startswith("command(") and r.endswith(")")]
    out = []
    for cmd in cmds:
        segs = []
        for seg in (p.strip() for p in re.split(r"\|\||&&|[|;]", cmd) if p.strip()):
            hit = next((r for r in rules if (re.fullmatch(r[6:], seg) if r.startswith("regex:")
                        else words(r) and words(seg)[:len(words(r))] == words(r))), None)
            segs.append({"piece": seg, "rule": f"command({hit})" if hit else None})
        out.append({"command": cmd, "allowed": all(x["rule"] for x in segs),
                    "missing": [x["piece"] for x in segs if not x["rule"]]})
    return out


def selftest():
    """Snapshot -> edit -> discard round trip on a temp repo; agy is not called."""
    global JOBS
    with tempfile.TemporaryDirectory() as d:
        JOBS = Path(d) / "jobs"
        repo = Path(os.path.realpath(d)) / "r"  # /var -> /private/var on macOS
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "a.py").write_text("old\n")
        (repo / "keep.txt").write_text("other session\n")
        m = {"id": "t", "cwd": str(repo), "top": str(repo), "base": snapshot(repo),
             "allowed": [str(repo / "a.py")], "model": "x", "timeout_s": 1, "brief": "",
             "rounds": [{"n": 1, "started": 0}], "pid": -1}
        (JOBS / "t").mkdir(parents=True)
        _save(m)
        ev = {"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE",
              "tool_name": "write_to_file", "tool_info": {"parameters": {"TargetFile": str(repo / "new.py")}}}}
        ev2 = json.loads(json.dumps(ev))
        ev2["step_update"]["tool_info"]["parameters"]["TargetFile"] = str(repo / "a.py")
        (JOBS / "t/r1.jsonl").write_text(json.dumps(ev) + "\n" + json.dumps(ev2) + "\n")
        (repo / "a.py").write_text("new\n")
        (repo / "new.py").write_text("x\n")
        (repo / "keep.txt").write_text("other session edit\n")
        dd = delegate_diff("t")
        assert sorted(dd["changed"]) == ["a.py", "keep.txt", "new.py"], dd
        assert dd["out_of_scope"] == ["keep.txt", "new.py"], dd
        assert dd["not_from_worker_edits"] == ["keep.txt"], dd
        assert "new.py" not in delegate_diff("t", files=["a.py"])["diff"]  # file-scoped diff
        m["outputs"] = [str(repo / "keep.txt")]; _save(m)  # declared output: not out of scope
        assert delegate_diff("t")["out_of_scope"] == ["new.py"]
        assert "never edit them" in _guard(m, "b") and str(repo / "keep.txt") in _guard(m, "b")
        m.pop("outputs"); _save(m)
        sib = {"id": "s", "top": str(repo), "allowed": [str(repo / "new.py")]}  # overlapping job owns new.py
        (JOBS / "s").mkdir(); (JOBS / "s/meta.json").write_text(json.dumps(sib))
        dd = delegate_diff("t")
        assert dd["out_of_scope"] == ["keep.txt"] and dd["sibling"] == {"new.py": "s"}, dd
        shutil.rmtree(JOBS / "s")
        rep = "Rendering X (10%)...\n1. done — plan\n" + "Rendering X (90%)...\n" * 50 + \
              f"1. done — check: pass — ok\nFiles: {repo}/a.py"
        assert _report(m, rep) == "1. done — check: pass — ok\nFiles: a.py", _report(m, rep)
        assert _report(m, "x" * 2000).startswith("…") and len(_report(m, "x" * 2000)) == 1501
        r = delegate_discard("t")
        assert (repo / "a.py").read_text() == "old\n" and not (repo / "new.py").exists(), r
        assert (repo / "keep.txt").read_text() == "other session edit\n"  # untouched
        assert _git(repo, "status", "--porcelain").decode().count("\n") == 2  # index untouched
        m_cmd = {"id": "t_cmd", "cwd": str(repo), "top": str(repo), "base": snapshot(repo),
                 "allowed": [], "model": "x", "timeout_s": 1, "brief": "",
                 "rounds": [{"n": 1, "started": 0}], "pid": os.getpid()}
        (JOBS / "t_cmd").mkdir(parents=True)
        _save(m_cmd)
        ev_cmd = {"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE",
                  "tool_name": "run_command", "tool_info": {"parameters": {"CommandLine": "make"}}}}
        p_cmd = JOBS / "t_cmd/r1.jsonl"
        p_cmd.write_text(json.dumps(ev_cmd) + "\n")
        old_t = time.time() - STALL_S - 10
        os.utime(p_cmd, (old_t, old_t))
        assert _state(m_cmd, None) == "running"
        assert _state(m_cmd, {"status": "SUCCESS"}) == "done"
    u = _parse_usage("Gemini Models\tWeekly Limit Remaining\t59%\t2999-01-01T00:00:00Z\njunk\n")
    assert len(u) == 1 and u[0]["left_pct"] == 59 and u[0]["resets_in_h"] > 0, u
    assert _parse_usage("Claude and GPT models\tWeekly Limit Remaining\t100%\t\n")[0]["resets_in_h"] is None  # untouched pool
    # one session, two rounds: round 2 repeats round 1's denial (cumulative) and has no result yet
    JOBS = Path(tempfile.mkdtemp()) / "jobs"
    m2 = {"id": "t_ses", "cwd": str(repo), "top": str(repo), "base": None, "allowed": [], "model": "x",
          "timeout_s": 99, "brief": "", "pid": -1, "seg": 1,
          "rounds": [{"n": 1, "started": 0, "seg": 1}, {"n": 2, "started": 0, "seg": 1}]}
    (JOBS / "t_ses").mkdir(parents=True)
    _save(m2)
    cmd = {"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE", "tool_name": "run_command",
           "tool_info": {"parameters": {"CommandLine": "sleep 1"}}}}
    res = {"event": "result", "result": {"status": "SUCCESS", "response": "",
           "denied_actions": [{"action": "command"}], "usage": {"total_tokens": 10, "cache_read_tokens": 7}}}
    (JOBS / "t_ses/r1.jsonl").write_text(json.dumps(cmd) + "\n" + json.dumps(res) + "\n")
    (JOBS / "t_ses/r2.jsonl").write_text("")
    _, cmds, _, den, result = _parse(m2)
    assert result is None and _state(m2, result) == "failed", result  # round 2 pending, process gone
    assert len(den) == 1 and den[0]["command"] == "sleep 1" and cmds == [], (den, cmds)
    (JOBS / "t_ses/r2.jsonl").write_text(json.dumps(res) + "\n")  # same cumulative denial again
    _, _, _, den, result = _parse(m2)
    assert len(den) == 1 and result["_tokens"] == 17 and not result["_denied_now"], (den, result)
    # agy 1.4.3 names: write_file with a Path parameter counts as an edit
    mw = {"id": "t_w", "cwd": "/x", "top": None, "base": None, "allowed": [], "model": "x", "timeout_s": 1,
          "brief": "", "pid": -1, "seg": 1, "rounds": [{"n": 1, "started": 0, "seg": 1}]}
    (JOBS / "t_w").mkdir(parents=True); _save(mw)
    (JOBS / "t_w/r1.jsonl").write_text(json.dumps({"event": "step_update", "step_update": {
        "step_type": "tool", "state": "DONE", "tool_name": "write_file",
        "tool_info": {"parameters": {"Path": "/x/a.txt"}}}}) + "\n")
    assert _parse(mw)[0] == [os.path.realpath("/x/a.txt")], _parse(mw)[0]
    # a finished round with two checks: one passes, one fails -> one verdict says so
    (JOBS / "t_v").mkdir(parents=True)
    mv = {**m2, "id": "t_v", "cwd": str(JOBS.parent), "checks": ["true", "echo boom; false"], "rounds": [{"n": 1, "started": 0, "seg": 1}],
          "created": 0, "top": None}  # not a git repo here: scope fields are skipped
    _save(mv)
    (JOBS / "t_v/r1.jsonl").write_text(json.dumps({"event": "result", "result": {
        "status": "SUCCESS", "response": "1. done", "usage": {"total_tokens": 5}}}) + "\n")
    (JOBS / "t_v/s1.err").write_text("")
    v = _verdict("t_v")
    assert v["state"] == "done" and v["all_checks_pass"] is False and not v["clean"], v
    assert [c["rc"] for c in v["checks"]] == [0, 1] and "boom" in v["checks"][1]["tail"], v
    assert delegate_status("t_v")["verdict"]["all_checks_pass"] is False  # status returns it for the round
    mv["cwd"] = "/nonexistent-dir"; _save(mv)
    assert _run_checks(mv)[0]["rc"] == "error"  # a vanished folder is reported, not raised
    mv["cwd"] = str(JOBS.parent); mv["checks"] = ["true"]; _save(mv)
    assert _verdict("t_v")["clean"] is True
    # verdict: agy finished its report, then a 503 made the status ERROR -> checks still run and decide
    (JOBS / "t_503").mkdir(parents=True)
    m5 = {**mv, "id": "t_503", "cwd": str(JOBS.parent), "checks": ["true"]}
    _save(m5)
    (JOBS / "t_503/r1.jsonl").write_text(json.dumps({"event": "result", "result": {
        "status": "ERROR", "error": "API error: UNAVAILABLE (code 503)", "response": "1. done — check: pass",
        "usage": {"total_tokens": 5}}}) + "\n")
    (JOBS / "t_503/s1.err").write_text("")
    v = _verdict("t_503")
    assert v["state"] == "failed" and v["checks"] and v["clean"] and "503" in v["worker_error"], v
    # lending: a path, a missing name; a Claude MCP entry converted to agy's shape
    sk = JOBS.parent / "SKILL.md"
    sk.write_text("---\nname: x\n---\nDo the thing.\n")
    assert _skill(str(sk), "/") == (f"skill: {sk}", "\nDo the thing.\n")
    try:
        _skill("no-such-skill-xyz", "/"); raise AssertionError("missing skill not caught")
    except FileNotFoundError:
        pass
    global CLAUDE_JSON, AGY_MCP, SETTINGS
    saved = CLAUDE_JSON, AGY_MCP, SETTINGS
    CLAUDE_JSON, AGY_MCP, SETTINGS = JOBS.parent / "c.json", JOBS.parent / "mcp.json", JOBS.parent / "s.json"
    try:
        CLAUDE_JSON.write_text(json.dumps({"mcpServers": {
            "loc": {"type": "stdio", "command": "srv", "args": ["--mcp"], "env": {}},
            "web": {"type": "http", "url": "https://x.test/mcp", "headers": {"A": "b"}}}}))
        assert _claude_mcp("loc", "/") == {"command": "srv", "args": ["--mcp"]}
        assert _claude_mcp("web", "/") == {"serverUrl": "https://x.test/mcp", "headers": {"A": "b"}}
        _selftest_agy_home()
        p = delegate_permissions(add=["command(ls )", "command(ls )"], check=["ls -l", "rm x"])
        assert p["added"] == ["command(ls )"] and "allow" not in p, p
        assert p["check"][0] == {"command": "ls -l", "allowed": True} and p["check"][1]["missing"] == ["rm x"], p
        assert delegate_permissions(remove=["command(ls )"])["removed"] == ["command(ls )"]
        assert "allow" in delegate_permissions()
    finally:
        CLAUDE_JSON, AGY_MCP, SETTINGS = saved
    shutil.rmtree(JOBS.parent)
    allow = ["command(grep )", "command(regex:npm run (build|lint))", "command(python3 b.py --only=g)"]
    c = {x["command"]: x["allowed"] for x in _check_rules(
        ["grep -n x f", "grep x f | awk '{print}'", "npm run lint", "npm run test",
         "python3 b.py --only=g07", "python3 b.py --only=g"], allow)}
    assert c == {"grep -n x f": True, "grep x f | awk '{print}'": False, "npm run lint": True,
                 "npm run test": False, "python3 b.py --only=g07": False, "python3 b.py --only=g": True}, c
    _selftest_subagent()
    _selftest_scoreboard()
    _selftest_workers()
    av = ["gemini-helium-" + e for e in EFFORTS] + ["gemini-4-hydrogen-" + e for e in EFFORTS] + \
         ["gemini-4-neon-" + e for e in EFFORTS] + ["gemini-4-carbon-" + e for e in EFFORTS[:3]] + ["claude-opus-5-5-high"]
    assert _resolve_model("opus", av)[0] == "gemini-helium-high"  # 50 >= Opus 5.5 high 48, cheapest
    assert _resolve_model("sonnet", av)[0] == "gemini-helium-medium"  # 40 >= Sonnet high 38
    assert _resolve_model("haiku", av)[0] == "gemini-helium-medium" == _resolve_model(None, av)[0]  # low is 25 < 26
    assert _resolve_model("neon", av)[0] == "gemini-4-neon-high"  # family -> reference effort
    assert _resolve_model("gemini-4-neon-high", av) == ("gemini-4-neon-high", None)
    assert _resolve_model("gemini-3.8-flash-high", av)[0] == "gemini-helium-medium"  # legacy flash -> haiku tier
    assert _resolve_model("gemini-4-argon-high", av)[0] == "gemini-helium-medium"  # legacy argon -> sonnet tier
    assert _resolve_model("opus", ["gemini-helium-low", "gemini-4-neon-low"])[0] is None  # nothing scores 48
    assert _resolve_model("opus", av[:0] + ["gemini-4-neon-high", "gemini-4-carbon-high"])[0] == "gemini-4-neon-high"
    assert _resolve_model("gemini-4-carbon-xhigh", av)[0] == "gemini-4-carbon-high"  # effort gone -> nearest
    assert _resolve_model("xenon", av)[0] is None and _resolve_model("x", [])[0] == "x"
    assert _gem("gemini-helium-high") == ("helium", (0,), "high") and _gem("gemini-pro-orchestrator") is None
    m = _map()
    assert all(isinstance(v, int) for f in m["families"].values() for v in f["scores"].values())
    print("selftest ok")


def _selftest_agy_home():
    """The home an agy job gets: bare or the user's setup, lent servers added, the user's files untouched."""
    global AGY_MCP, SETTINGS
    saved, was = (AGY_MCP, SETTINGS), os.environ.get("HOME")
    with tempfile.TemporaryDirectory() as d:
        h = Path(d) / "h"
        for f, t in {".gitconfig": "g", ".agents/skills/s/SKILL.md": "x", ".gemini/GEMINI.md": "r", ".gemini/skills/s/SKILL.md": "x",
                     ".gemini/config/rules/a.md": "r", ".gemini/config/skills/s/SKILL.md": "x", ".gemini/config/hooks.json": "{}",
                     ".gemini/config/mcp_config.json": '{"mcpServers": {"mine": {"command": "m"}}}',
                     ".gemini/antigravity-cli/settings.json": '{"permissions": {"allow": ["command(make)"], "deny": ["command(rm)"]}}',
                     ".gemini/antigravity-cli/conversations/c.db": "c", ".gemini/antigravity-cli/skills/s/SKILL.md": "x"}.items():
            (h / f).parent.mkdir(parents=True, exist_ok=True); (h / f).write_text(t)
        tree = lambda: {str(p): p.read_bytes() for p in h.rglob("*") if p.is_file()}
        before = tree()
        os.environ["HOME"] = str(h)
        AGY_MCP, SETTINGS = h / ".gemini/config/mcp_config.json", h / ".gemini/antigravity-cli/settings.json"
        try:
            job = lambda i, **k: {"id": i, "top": None, "cwd": "/", **k}
            assert _agy_home(job("h0", config="user", mcp=[])) is None  # nothing to change: the real home
            b, mcp = _agy_home(job("h1", config="bare", mcp=["loc/tool"])), ".gemini/config/mcp_config.json"
            assert {str(p.relative_to(b)) for p in b.glob(".*")} == {".gitconfig", ".gemini"}
            assert {p.name for p in (b / ".gemini/config").iterdir()} == {"rules", "mcp_config.json"}
            assert {p.name for p in (b / ".gemini").iterdir()} == {"GEMINI.md", "config", "antigravity-cli"}
            assert {p.name for p in (b / ".gemini/antigravity-cli").iterdir()} == {"settings.json", "conversations"}
            assert list(json.loads((b / mcp).read_text())["mcpServers"]) == ["loc"] and (b / mcp).stat().st_mode & 0o77 == 0
            s = b / ".gemini/antigravity-cli/settings.json"
            s.unlink(); s.write_text("stale copy")
            _agy_home(job("h1", config="bare", mcp=[]))  # a resume: same home, current settings, nothing lent now
            assert s.is_symlink() and json.loads((b / mcp).read_text()) == {"mcpServers": {}}
            u = _agy_home(job("h2", config="user", mcp=["loc"]))
            assert (u / ".agents/skills/s/SKILL.md").exists() and (u / ".gemini/config/hooks.json").exists()
            assert set(json.loads((u / mcp).read_text())["mcpServers"]) == {"mine", "loc"}
            p = _agy_permissions(job("h1", mcp=["loc/tool", "web"]))["permissions"]
            assert p["deny"] == ["command(rm)"] and p["allow"][0] == "command(make)" and p["allow"][-2:] == ["mcp(loc/tool)", "mcp(web/*)"], p
            assert "command(git diff)" in p["allow"]
            shutil.rmtree(b); shutil.rmtree(u)
            assert tree() == before  # nothing of the user's was edited, or deleted with the job
        finally:
            AGY_MCP, SETTINGS = saved
            os.environ.pop("HOME") if was is None else os.environ.update(HOME=was)


def _selftest_workers():
    """CLI workers: the parsers on lines captured from the real CLIs, the command lines, and the whole job
    lifecycle (start, verdict, resume, denial, crash, cancel) with a shell script standing in for the CLI."""
    global JOBS
    J = lambda *ev: "".join(json.dumps(e) + "\n" for e in ev)
    item = lambda t, **k: {"type": t, "item": k}
    cx = J({"type": "thread.started", "thread_id": "T"},
           item("item.completed", id="i0", type="error", message="Model metadata not found", severity="warning"),
           item("item.completed", id="i1", type="file_change", status="completed", changes=[{"path": "/r/a.py", "kind": "update"}]),
           item("item.started", id="i2", type="command_execution", command="/bin/bash -lc 'cat a.py'", status="in_progress"),
           item("item.completed", id="i2", type="command_execution", command="/bin/bash -lc 'cat a.py'", exit_code=0,
                aggregated_output="new\n", status="completed"),
           item("item.completed", id="i3", type="command_execution", command="/bin/bash -lc 'touch /etc/x'", exit_code=1,
                aggregated_output="Command denied by sandbox", status="failed"),
           item("item.started", id="i5", type="command_execution", command="/bin/bash -lc 'make'", status="in_progress"))
    r = workers.parse_codex(cx)
    assert r["session"] == "T" and r["edits"] == ["/r/a.py"] and r["commands"] == ["cat a.py"] and r["error"] is None, r
    assert r["denied"][0]["command"] == "touch /etc/x" and r["denied_last"] and r["steps"][-1]["state"] == "ACTIVE", r
    r = workers.parse_codex(cx + J({"type": "error", "message": "Reconnecting..."},
                                   item("item.completed", id="i4", type="agent_message", text="1. done"),
                                   {"type": "turn.completed", "usage": {"input_tokens": 40, "cached_input_tokens": 16, "output_tokens": 12}}))
    assert r["report"] == "1. done" and r["tokens"] == 52 and not r["denied_last"] and r["error"] is None, r
    use = lambda i, name, inp: {"type": "assistant", "session_id": "S", "message": {"id": i, "content": [
        {"type": "tool_use", "id": i, "name": name, "input": inp}]}}
    ret = lambda i, text, err=False: {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": i, "content": text, "is_error": err}]}}
    r = workers.parse_claude(J(use("1", "Write", {"file_path": "/r/b.py"}), ret("1", "ok"), use("2", "Bash", {"command": "ls"}),
                               ret("2", "Exit code 1\nPermission denied", True), use("3", "Bash", {"command": "curl x"}),
                               ret("3", "Permission for this tool use was denied.", True),
                               {"type": "result", "result": "1. done", "is_error": False, "session_id": "S", "usage": {
                                   "input_tokens": 40, "cache_read_input_tokens": 16, "output_tokens": 12}}))
    assert r["edits"] == ["/r/b.py"] and r["commands"] == ["ls"] and [d["command"] for d in r["denied"]] == ["curl x"], r
    assert r["tokens"] == 68 and r["report"] == "1. done" and r["session"] == "S", r
    tool = lambda name, inp, **st: {"type": "tool_use", "sessionID": "O", "part": {"tool": name, "state": {
        "status": "completed", "input": inp, **st}}}
    oc = J(tool("write", {"filePath": "/r/a.py"}), tool("bash", {"command": "cat a.py"}),
           tool("apply_patch", {"patchText": "*** Begin Patch\n*** Update File: c.py\n@@\n*** Add File: d.py\n+x\n*** End Patch"}),
           {"type": "step_finish", "part": {"tokens": {"total": 13}}},
           tool("read", {"filePath": "/etc/x"}, status="error", error="The user rejected permission to use this specific tool call."),
           {"type": "step_finish", "part": {"tokens": {"total": 13}}})
    r = workers.parse_opencode(oc)
    assert r["edits"] == ["/r/a.py", "c.py", "d.py"] and r["tokens"] == 26 and r["session"] == "O", r
    assert r["denied_last"] and r["report"] is None and r["commands"] == ["cat a.py"], r

    W = workers.WORKERS
    a, stdin = workers.argv(W["codex"], "P {model}")
    assert stdin == "P {model}" and "-m" not in a and a[-1] == "-" and not any("{" in x for x in a), a
    a, _ = workers.argv(W["codex"], "P", "gpt-x", "low", "T", network=True)
    assert a[1:3] == ["exec", "resume"] and a[a.index("-m") + 1] == "gpt-x" and a[-2:] == ["T", "-"], a
    assert 'model_reasoning_effort="low"' in a and "sandbox_workspace_write.network_access=true" in a, a
    assert "--safe-mode" in workers.argv(W["claude"], "P", bare=True)[0] and "--safe-mode" not in workers.argv(W["claude"], "P")[0]
    a, _ = workers.argv(W["claude"], "P", "haiku", commands=["pytest -q", "echo a, b"])
    assert a[-3:] == ["--allowedTools", "Bash(pytest -q)", "Bash(echo a, b)"], a
    a, stdin = workers.argv({"start": ["x", "-p", "{prompt}"]}, "use {model}", "m")
    assert a[1:] == ["-p", "use {model}"] and stdin is None, a

    saved, was = JOBS, {k: os.environ.pop(k, None) for k in ("DELEGATE_HOST", "DELEGATE_WORKER")}
    with tempfile.TemporaryDirectory() as d:
        d = Path(os.path.realpath(d))
        JOBS, repo, fake = d / "jobs", d / "r", d / "fake.sh"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "a.py").write_text("old\n")
        # speaks codex's format; the round's brief (stdin) picks the behaviour
        fake.write_text(f"""#!/bin/bash
in=$(cat)
echo '{{"type":"thread.started","thread_id":"T1"}}'
[[ $in == *CRASH* ]] && {{ echo boom >&2; exit 3; }}
[[ $in == *HANG* ]] && sleep 60
[[ $in == *DENY* ]] && echo '{{"type":"item.completed","item":{{"type":"command_execution","command":"x","aggregated_output":"Command denied by sandbox","status":"failed"}}}}'
[ "$DELEGATE_WORKER" = 1 ] || exit 9
if [[ $in == *"cd "*"&& true"* ]]; then exit 8; fi
echo new > a.py
echo '{{"type":"item.completed","item":{{"type":"file_change","status":"completed","changes":[{{"path":"{repo}/a.py"}}]}}}}'
echo "{{\\"type\\":\\"item.completed\\",\\"item\\":{{\\"type\\":\\"agent_message\\",\\"text\\":\\"1. done $*\\"}}}}"
echo '{{"type":"turn.completed","usage":{{"input_tokens":'$(( $# * 10 ))',"output_tokens":0}}}}'
""")
        fake.chmod(0o755)
        (d / "workers.json").write_text(json.dumps({
            "fake": {"start": [str(fake), "{options}"], "resume": [str(fake), "{session}", "{options}"],
                     "options": [["-m", "{model}"]], "format": "codex", "tiers": {"haiku": "cheap"}},
            "plain": {"start": ["bash", "-c", "echo new2 > a.py; echo 1. done"]},
            "dies": {"start": ["bash", "-c", "echo not signed in; exit 1"]},
            "gone": {"start": ["no-such-cli-xyz"]}}))
        def go(brief="Do it.", **k):
            return delegate_start(brief, str(repo), ["a.py"], **{"backend": "fake", "model": "haiku", "checks": ["true"], "lend": [], **k})
        def finish(job):
            end = time.time() + 20
            while delegate_status(job)["state"] == "running" and time.time() < end:
                time.sleep(0.05)
            return delegate_verdict(job)
        try:
            j = go()
            v = finish(j["job"])
            assert v["state"] == "done" and v["clean"] and v["edits"] == ["a.py"] and v["unattributed"] == [], v
            assert v["report"] == "1. done -m cheap" and v["tokens"] == 20, v  # tier -> the worker's own model
            assert delegate_resume(j["job"], "Again.")["round"] == 2
            v = finish(j["job"])
            assert v["report"] == "1. done T1 -m cheap" and v["round"] == 2, v
            assert v["tokens"] == 30, v  # codex counts per session: the last total, not the sum
            assert delegate_discard(j["job"])["restored"] == ["a.py"] and (repo / "a.py").read_text() == "old\n"
            j = go("DENY")
            v = finish(j["job"])
            assert not v["clean"] and v["denied"][0]["command"] == "x", v
            delegate_resume(j["job"], "Do without it.")
            v = finish(j["job"])
            assert v["clean"] and "denied" not in v, v  # round 2 got past it
            # edits git cannot see: flagged, and never deleted; a file the worker created is
            (repo / ".gitignore").write_text("*.cfg\ndeps/\n"); (repo / "my.cfg").write_text("mine\n")
            (repo / "deps").mkdir(); (repo / "deps/x").write_text("mine\n"); (d / "out.txt").write_text("mine\n")
            (repo / "run.sh").write_text("old\n"); (repo / "run.sh").chmod(0o755)
            subprocess.run(["git", "init", "-q", str(repo / "sub")], check=True); (repo / "sub/s").write_text("mine\n")
            subprocess.run(["git", "-C", str(repo / "sub"), "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-q",
                            "--allow-empty", "-m", "x"], check=True)
            touched = ["my.cfg", "deps/x", "../out.txt", "sub/s", "new.py", "new.cfg", "run.sh"]
            (d / "workers.json").write_text(json.dumps({**json.loads((d / "workers.json").read_text()), "wild": {
                "format": "codex", "start": ["bash", "-c", "for f in " + " ".join(touched) + """; do echo w > $f; echo '{"type":
                "item.completed","item":{"type":"file_change","status":"completed","changes":[{"path":"'$f'"}]}}' | tr -d '\\n'; echo; done
                rm run.sh"""]}}))
            j = go(backend="wild", model="default")
            v = finish(j["job"])
            assert not v["clean"] and set(touched) - {"../out.txt"} <= set(v["out_of_scope"]) and str(d / "out.txt") in v["out_of_scope"], v
            subprocess.run(["git", "-C", str(repo), "gc", "-q", "--prune=now"], check=True)  # the snapshot survives it
            r = delegate_discard(j["job"])
            assert sorted(r["removed"]) == ["new.cfg", "new.py"] and r["restored"] == ["run.sh"], r
            assert set(r["left_alone"]) == {"my.cfg", "deps/x", "sub/s", str(d / "out.txt")}, r
            assert all((repo / f).exists() for f in ("my.cfg", "deps/x", "sub/s", "../out.txt")), r
            assert (repo / "run.sh").read_text() == "old\n" and os.access(repo / "run.sh", os.X_OK)
            m = _load(j["job"]); m["created"] -= (KEEP_DAYS + 1) * 86400; _save(m)
            go(backend="plain", model="default")
            assert j["job"] not in _git(repo, "for-each-ref").decode()  # an old job's ref is dropped
            m["base"] = "0" * 40; _save(m)
            assert "snapshot is gone" in delegate_discard(j["job"])["error"]
            shutil.rmtree(repo / "sub"); (repo / "a.py").write_text("old\n")
            assert "job" in go(lend=None)  # no skill is needed by default
            ok = lambda pat, path: _allowed({"allowed": [pat]}, path)
            assert ok("/r/src/*.py", "/r/src/a.py") and not ok("/r/src/*.py", "/r/src/deep/a.py")
            assert ok("/r/**/*.py", "/r/a.py") and ok("/r/**/*.py", "/r/x/y/a.py") and ok("/r/[!b].py", "/r/a.py")
            assert ok("/r/app/[id]", "/r/app/[id]/page.ts") and not ok("/r/[z-a]", "/r/q") and ok("/r/s", "/r/s/t")
            v = finish(go("CRASH", model="default")["job"])
            assert v["state"] == "failed" and "code 3" in v["worker_error"] and v["stderr"] == "boom" and not v["clean"], v
            v = finish(go(backend="dies", model="default")["job"])
            assert v["state"] == "failed" and v["report"] and v["all_checks_pass"] and not v["clean"], v
            j = go("HANG")
            assert delegate_status(j["job"])["state"] == "running" and "still running" in delegate_resume(j["job"], "x")["error"]
            assert delegate_cancel(j["job"])["state"] == "cancelled"
            j = go(backend="plain", model="default")
            v = finish(j["job"])  # no edit log: said so, and not held against the worker
            assert v["clean"] and v["attribution"] and "not_from_worker_edits" not in v and v["report"] == "1. done", v
            assert "files" in delegate_discard(j["job"])["error"] and "no fix-up" in delegate_resume(j["job"], "x")["error"]
            assert delegate_discard(j["job"], files=["a.py"])["restored"] == ["a.py"]
            assert "not installed" in go(backend="gone")["error"] and "must be one of" in go(backend="nope")["error"]
            assert "no bare mode" in go(config="bare")["error"] and "'bare' or 'user'" in go(config="x")["error"]
            assert "checks" in go(checks=None)["error"] and "agy only" in go(mcp=["x"])["error"]
            assert "tier" in go(model=None)["error"]
            os.environ["DELEGATE_HOST"] = "codex"
            assert "backend is required" in go(backend=None)["error"] and "Agent tool" in go(backend="subagent")["error"]
            w = delegate_workers()
            assert w["host"] == "codex" and not w["workers"]["subagent"]["available"] and w["workers"]["fake"]["path"], w
            os.environ["DELEGATE_WORKER"] = "1"
            assert "do the work yourself" in go()["error"]
            for bad in ({"agy": {"start": ["x"]}}, {"x": {}}, {"x": {"start": ["x"], "format": "nope"}}):
                (d / "workers.json").write_text(json.dumps(bad))
                assert "error" in delegate_workers(), bad
        finally:
            JOBS = saved
            for k, val in was.items():
                os.environ.pop(k, None)
                if val is not None:
                    os.environ[k] = val


def _selftest_scoreboard():
    global JOBS
    saved = JOBS
    with tempfile.TemporaryDirectory() as d:
        JOBS = Path(d) / "jobs"
        for jid, model, cleans in [("a", "haiku", [False, True]), ("b", "haiku", [True]), ("c", "opus", [True])]:
            (JOBS / jid).mkdir(parents=True)
            (JOBS / jid / "meta.json").write_text(json.dumps({"id": jid, "backend": "subagent", "model": model}))
            for i, c in enumerate(cleans, 1):
                (JOBS / jid / f"verdict-r{i}.json").write_text(json.dumps({"clean": c, "elapsed_s": 10, "tokens": 100}))
        try:
            assert "error" in delegate_rate("a", 4, "claude-sonnet-5-5")
            assert "error" in delegate_rate("a", 9, "claude-opus-5-5")
            assert delegate_rate("a", 4, "claude-opus-5-5")["avg_rating"] == 4
            r = delegate_rate("b", 2, "claude-fable-5-2")
            assert r["avg_rating"] == 3 and r["rated"] == 2, r
            h = next(x for x in delegate_scoreboard()["models"] if x["model"] == "haiku")
            assert h["jobs"] == 2 and h["first_round_clean"] == 0.5 and h["first_round_pass"] == 1 and h["avg_rounds"] == 1.5 and h["thin"], h
            assert json.loads((Path(d) / "scoreboard.json").read_text())["models"]
            assert delegate_scoreboard()["orchestrators"][0]["jobs"] == 3
        finally:
            JOBS = saved


def _selftest_subagent():
    """Subagent backend on a temp repo: job files, transcript parse (usage once per message id, a guard
    denial, the handback as report) and the verdict fields."""
    global JOBS, CLAUDE_PROJECTS
    from datetime import timedelta
    saved = JOBS, CLAUDE_PROJECTS
    with tempfile.TemporaryDirectory() as d:
        d = Path(os.path.realpath(d))
        JOBS, CLAUDE_PROJECTS = d / "jobs", d / "projects"
        repo = d / "r"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "a.py").write_text("old\n")
        (repo / "test_a.py").write_text("assert True\n")
        try:
            out = delegate_start("Change old to new in a.py.", str(repo), ["a.py"], checks=["true"], model="haiku",
                                 commands=["python3 a.py"], protect=["test_a.py"], lend=[])
            job = out["job"]
            assert out["agent"]["subagent_type"] == "delegate:worker" and out["agent"]["model"] == "haiku", out
            assert f"Job {job}." in out["agent"]["prompt"]
            assert "error" in delegate_start("x", str(repo), ["a.py"], model="gpt", lend=[])
            brief = (JOBS / job / "brief.md").read_text()
            cd = f"cd {shlex.quote(_load(job)['cwd'])} && "
            assert f"`{cd}python3 a.py`; `{cd}true`" in brief and "test_a.py" in brief and "allow-list ends" not in brief
            assert not (JOBS / job / "guard.json").exists()  # no permission gate since 0.7.0
            assert delegate_status(job)["state"] == "running"  # not spawned yet
            # the worker's transcript, shaped as Claude Code writes it (usage repeated per content block)
            sess = CLAUDE_PROJECTS / "p" / "s1"
            (sess / "subagents/workflows/wf_1").mkdir(parents=True)  # where a Workflow script's agents write
            now = datetime.now(timezone.utc).replace(microsecond=0)
            ts = lambda k: (now + timedelta(seconds=k)).isoformat()
            u = {"input_tokens": 2, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 0, "output_tokens": 8}
            A = lambda mid, blocks, k: {"type": "assistant", "timestamp": ts(k), "message": {
                "id": mid, "model": "claude-haiku-5-5", "usage": u, "content": blocks}}
            R = lambda tid, text, k, err=False: {"type": "user", "timestamp": ts(k), "message": {"content": [
                {"type": "tool_result", "tool_use_id": tid, "content": text, "is_error": err}]}}
            T = lambda tid, name, inp: {"type": "tool_use", "id": tid, "name": name, "input": inp}
            lines = [{"type": "attachment", "timestamp": ts(-500), "attachment": {"type": "queued_command"}},  # may precede the prompt
                     {"type": "user", "timestamp": ts(-400), "message": {"content": "[Workflow harness] the user's request"}},
                     {"type": "user", "timestamp": ts(1), "message": {"content": out["agent"]["prompt"]}},
                     A("m1", [T("t1", "Edit", {"file_path": str(repo / "a.py")})], 2), R("t1", "ok", 3),
                     A("m2", [T("t2", "Bash", {"command": "rm -rf x"})], 4),
                     A("m2", [T("t3", "Bash", {"command": cd + "python3 a.py"})], 4),  # same message, 2nd block
                     R("t2", "Permission to use Bash with command rm -rf x has been denied.", 5, True), R("t3", "", 5),
                     A("m3", [T("t4", "SubagentHandback", {"message": "1. done — check: pass — ok\nFiles: a.py"})], 6)]
            (sess / "subagents/workflows/wf_1/agent-x1.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
            sess.with_suffix(".jsonl").write_text("".join(json.dumps(
                {"type": "assistant", "timestamp": ts(k), "message": {"id": f"o{k // 2}", "model": "claude-sonnet-5-5"}}) + "\n" for k in range(1, 7)))
            (repo / "a.py").write_text("new\n")
            edits, cmds, steps, den, res = _parse(_load(job))
            assert res["duration_seconds"] == 5, res
            assert edits == [str(repo / "a.py")] and cmds == [cd + "python3 a.py"], (edits, cmds)
            assert len(den) == 1 and den[0]["command"] == "rm -rf x", den
            assert res["_tokens"] == 3 * 110 and res["_by_model"] == {"claude-haiku-5-5": 330}, res
            v = delegate_verdict(job)
            assert v["state"] == "done" and v["report"].startswith("1. done") and v["all_checks_pass"], v
            assert v["unattributed"] == [] and v["protected_changed"] == [] and v["orchestrator_calls"] == 4, v
            assert v["orchestrator_model"] == "claude-sonnet-5-5", v
            assert v["clean"] is False and v["denied"], v  # a denial is worth a look even when the checks pass
            assert v["not_done"] == [], v
            (repo / "test_a.py").write_text("assert 1\n")
            assert delegate_verdict(job)["protected_changed"] == ["test_a.py"]
            (JOBS / "sib").mkdir(); (JOBS / "sib/meta.json").write_text(json.dumps(
                {"id": "sib", "top": str(repo), "allowed": [os.path.realpath(repo / "test_a.py")]}))
            v = delegate_verdict(job)  # a parallel job owns test_a.py: sibling, not protected_changed
            assert v["protected_changed"] == [] and v["sibling"] == {"test_a.py": "sib"}, v
            shutil.rmtree(JOBS / "sib")
            assert "checks" in delegate_start("x", str(repo), ["a.py"], backend="agy", model="haiku", lend=[])["error"]
            sd = Path(d) / "plan"; sd.mkdir()
            (sd / "c1.brief.md").write_text("Change old to new in a.py.\n")
            (sd / "spec.json").write_text(json.dumps({"cwd": str(repo), "lend": [], "clusters": {
                "c1": {"brief_file": "c1.brief.md", "allowed_files": ["a.py"], "checks": ["true"], "model": "haiku", "fixup": "x"}}}))
            o = delegate_start(spec=str(sd / "spec.json"), cluster="c1")
            assert o["cluster"] == "c1" and "Change old to new in a.py." in (JOBS / o["job"] / "brief.md").read_text(), o
            assert "model is required" in delegate_start("x", str(repo), ["a.py"], lend=[])["error"]
            assert "error" in delegate_start(spec=str(sd / "spec.json"), cluster="nope")
            assert "error" in delegate_start(spec=str(sd / "none.json"), cluster="c1")
            OPUS_OK.clear()
            assert "ask_user" in delegate_start("x", str(repo), ["a.py"], model="opus", lend=[])
            o = delegate_start("x", str(repo), ["a.py"], model="opus", lend=[], opus_ok=False)
            assert o["agent"]["model"] == "sonnet" and "declined" in o["model_note"], o
            assert delegate_start("x", str(repo), ["a.py"], model="opus", lend=[])["agent"]["model"] == "sonnet"
            o = delegate_start("x", str(repo), ["a.py"], model="opus", lend=[], opus_ok=True)
            assert o["agent"]["model"] == "opus" and "model_note" not in o, o
            OPUS_OK.clear()
            r2 = delegate_resume(job, "Fix it.")
            m2 = _load(job); m2["rounds"][-1]["started"] = (now + timedelta(seconds=10)).timestamp(); _save(m2)
            assert r2["round"] == 2 and delegate_status(job)["state"] == "running", r2  # round 1's handback is old
        finally:
            JOBS, CLAUDE_PROJECTS = saved


def wait_cli(job, max_s=7200):
    """`server.py wait <job> [max_s]`: block until the job leaves "running", run the job's checks,
    then print one compact verdict as JSON. Run it as a background shell task so the
    orchestrator is woken once, with everything it needs to audit. ponytail: 15 s poll."""
    m, end = _load(job), time.time() + max_s
    while time.time() < end and delegate_status(job)["state"] == "running":
        stray = [e for e in _parse(m)[0] if not _allowed(m, e)]
        if stray:  # wake the orchestrator early: agy is editing outside its package
            print(json.dumps({**delegate_status(job), "alert": "edits outside allowed_files",
                              "stray": [_rel(m, e) for e in stray]}, indent=1))
            return
        time.sleep(15)
    print(json.dumps(_verdict(job), indent=1))


def watch_cli(job=None):
    """`server.py watch [job]`: follow a job live for a human. A header panel, one line per finished
    tool step (icon, time into the run, target), a spinner on the step in progress, then a summary
    panel with the report. No job: the newest one. Read-only.
    ponytail: re-parses the round logs every second; fine for logs of a few MB."""
    from rich.console import Console
    from rich.panel import Panel
    from rich.text import Text
    con = Console(highlight=False)
    if job is None:
        ids = sorted(p.name for p in JOBS.iterdir() if p.is_dir()) if JOBS.exists() else []
        if not ids:
            sys.exit(f"no jobs in {JOBS}")
        job = ids[-1]  # ids start with %m%d-%H%M%S, so the last is the newest
    m = _load(job)
    icons = {"view_file": ("📄", "dim"), "list_dir": ("📁", "dim"), "grep_search": ("🔍", "dim"),
             "search_web": ("🔎", "cyan"), "read_url_content": ("🌐", "cyan"),
             "run_command": ("▶", "yellow"), "command": ("▶", "yellow"), "command_status": ("⏱", "dim")}
    icons.update({t: ("✎", "green") for t in WRITE_TOOLS | {"write_file"}})
    icons.update({t: ("✎", "green") for t in ("edit", "write", "apply_patch", "Edit", "Write")})
    icons.update({"read_file": ("📄", "dim")})
    first = next((ln for ln in m["brief"].splitlines() if ln.strip() and not ln.startswith("#")), "")
    con.print(Panel(Text.assemble((f"{job}\n", "bold"), (f"{m['model']}  ·  {m['cwd'].replace(str(Path.home()), '~')}\n", "cyan"),
                                  (first[:110], "dim")), title=f"{m.get('backend') or 'agy'} job", border_style="blue", expand=False))

    def stamp():
        r = m["rounds"][-1]
        sec = max(0, int(time.time() - r["started"]))
        return f"r{r['n']} {sec // 60:02d}:{sec % 60:02d}"

    shown, live = 0, False
    with con.status("starting…", spinner="dots") as spin:
        while True:
            m = _load(job)  # delegate_resume adds rounds
            edits, _, st, _, result = _parse(m)
            done = [x for x in st if x["state"] != "ACTIVE"]
            for x in done[shown:]:
                icon, style = icons.get(x["tool"], ("•", "white"))
                if x["state"] == "ERROR":
                    icon, style = "✗", "bold red"
                con.print(Text.assemble((f"{stamp() if live else '   ·    '}  ", "dim"), f"{icon} ",
                                        (f"{x['tool']:<24}", style), _short(m, x["target"])),
                          no_wrap=True, overflow="ellipsis")
            shown, live = len(done), True
            state = "cancelled" if m.get("cancelled") else _state(m, result)
            if state != "running":
                break
            now = st[-1] if st and st[-1]["state"] == "ACTIVE" else None
            spin.update(Text.assemble((f"{stamp()}  ", "dim"), (f"{len(done)} steps · {len(edits)} edits", "bold"),
                                      f"  ·  now: {now['tool']} {_short(m, now['target'])}" if now else "  ·  thinking…"))
            time.sleep(1)
    s = delegate_status(job, full_report=True)
    color = {"done": "green", "failed": "red", "stalled": "yellow"}.get(state, "white")
    facts = Text.assemble((f"{state.upper()}", f"bold {color}"),
                          f"  ·  round {s['round']}  ·  {s['elapsed_s']} s  ·  {s['n_steps']} steps"
                          f"  ·  {s['tokens'] or '?'} tokens\n",
                          ("edits: ", "bold"), ", ".join(s["edits"]) or "none", "\n",
                          ("denied: ", "bold"), (str(s["denied"]) if s["denied"] else "none",
                                                 "red" if s["denied"] else ""))
    v = _verdict(job)  # runs the checks: in hand-off mode this is the only verdict
    for c in v["checks"]:
        facts.append(f"\n{'✓' if c['ok'] else '✗'} {c['cmd']}", "green" if c["ok"] else "red")
    if v.get("out_of_scope"):
        facts.append(f"\nout of scope: {', '.join(v['out_of_scope'])}", "red")
    facts.append(f"\nclean: {v['clean']}", "bold green" if v["clean"] else "bold red")
    if m.get("top"):
        facts.append(f"\nreview: git -C {m['top']} diff", "dim")
    con.print(Panel(facts, title="result", border_style=color, expand=False))
    body = s["report"] or s.get("hint") or s.get("stderr") or ""
    if body:
        con.print(Panel(Text(body.strip()), title="worker's report", border_style="dim"))

if __name__ == "__main__":
    if sys.argv[1:] == ["selftest"]:
        selftest()
    elif sys.argv[1:] == ["usage"]:
        print(json.dumps(delegate_usage(), indent=1))
    elif sys.argv[1:] == ["workers"]:
        w = delegate_workers()
        if "workers" in w:  # no MCP client here, so no host to ask
            w = w["workers"]
            w["subagent"]["available"] = "only when Claude Code is the host"
        print(json.dumps(w, indent=1))
    elif sys.argv[1:2] == ["watch"]:
        try:
            watch_cli(sys.argv[2] if len(sys.argv) > 2 else None)
        except KeyboardInterrupt:
            pass
    elif sys.argv[1:2] == ["wait"]:
        wait_cli(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 7200)
    else:
        mcp.run()
