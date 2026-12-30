---
name: delegate
description: Plan a multi-file job, cut it into clusters of related tasks, and hand each cluster to another command-line agent (Codex, Claude Code, opencode, agy or a configured one) through the delegate MCP server, which snapshots the tree, runs your checks and returns one verdict. Use when the user says "delegate this", "hand this to codex/claude/agy", or for multi-file builds and the same change across many files. Not for work you can finish in a few calls.
---

# delegate — plan here, another agent builds, one verdict comes back

You plan, decide and check. A worker edits the files in place. Nothing is committed.

1. **Decide.** Under about 3 tool calls, or a matter of judgment (design, naming, how something looks): do it yourself.
2. **Pick the worker.** `delegate_workers()` lists what is installed. Use the one the user named; otherwise ask once
   which worker and model to use. `model="default"` runs a CLI's configured model. Never guess a model id.
3. **Cut into clusters.** A cluster is tasks that share files or one repeated pattern. Run clusters in parallel (2–3 at
   most) only when their files don't overlap; start a dependent one after its prerequisite passes. Tell the user which
   files with uncommitted changes will be touched.
4. **Start.** `delegate_start(backend, model, cwd, brief, allowed_files, checks, commands, protect, outputs)`, `cwd` absolute.
   - `brief`: context with exact paths, the goal in one sentence, numbered tasks with the exact change and what done
     means. The server adds the rules on scope, git and the report; don't repeat them.
   - `checks`: commands that fail when the work is wrong. The server runs them after the worker.
   - `commands`: every other command line the worker needs, exactly as written.
   - `protect`: tests and fixtures the checks depend on.
   - `lend=[]` unless you want a skill or file inlined into the brief.
   - `config="bare"` leaves out the user's own MCP servers, skills and plugins, `"user"` keeps them (default: bare for
     agy, user for other CLIs). Pass it only when the user asks for one.
   - If it returns `ask_user`, put that question to the user, then start again with `opus_ok`.
5. **Wait.** Call `delegate_wait(job, timeout_s=540)` until the state is no longer `running` (use a smaller timeout if
   your client cuts tool calls short). Don't edit the job's files, tests or checks meanwhile.
6. **Verdict.** `delegate_verdict(job)`. `clean: true` with `all_checks_pass: true` is done. Otherwise look at the failing
   check, `denied`, `out_of_scope`, `unattributed`, `protected_changed` and `not_done`, and read `delegate_diff(job, files=[…])`
   for the files concerned. Read the whole diff for facts, user-visible text and security code.
7. **Fix up once.** `delegate_resume(job, "<numbered fixes with the failing output>")`, then wait and take the verdict again.
   If it still fails, start a new job on a stronger model or do it yourself. `delegate_discard(job)` reverts the worker's edits.
8. **Report** per cluster: what changed, what the checks showed, the worker used, what is left.
